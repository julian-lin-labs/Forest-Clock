"""
dashboard_server.py 真实数据接入测试：验证 _load_market_series/build_payload
用真实 StorageLayer 查询（不是硬编码样例数据），以及空数据场景的安全降级
（不抛异常，返回空结果 + 提示信息）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from common.schema import AssetClass, CryptoDerivative, CryptoOhlcv1m, DerivativeMetricType, QualityFlag
from storage.layered_storage import StorageLayer
from ui.dashboard_server import _load_market_series, build_payload


def _utc(*args, **kwargs) -> datetime:
    return datetime(*args, tzinfo=timezone.utc, **kwargs)


def _make_raw_bar(minute_offset: int, close: float, ingested_at: datetime, base: datetime, symbol: str) -> CryptoOhlcv1m:
    et = base + timedelta(minutes=minute_offset)
    return CryptoOhlcv1m(
        event_time=et, exchange_time=et, received_at=et, available_at=et,
        ingested_at=ingested_at, asset_class=AssetClass.CRYPTO, symbol=symbol,
        source="binance_public", open=close, high=close, low=close, close=close,
        volume=1.0, quote_volume=close, trade_count=1, quality_flag=QualityFlag.OK,
    )


def _make_funding_record(minute_offset: int, value: float, base: datetime, symbol: str) -> CryptoDerivative:
    et = base + timedelta(minutes=minute_offset)
    return CryptoDerivative(
        event_time=et, exchange_time=et, received_at=et, available_at=et,
        ingested_at=et, asset_class=AssetClass.CRYPTO, symbol=symbol,
        source="binance_public", metric_type=DerivativeMetricType.FUNDING_RATE,
        value=value, quality_flag=QualityFlag.OK,
    )


def _seed_clean_data(data_root: str, symbol: str, base: datetime, n_bars: int = 200) -> None:
    storage = StorageLayer(data_root=data_root)
    bars = [
        _make_raw_bar(i, 100.0 + i * 0.1, ingested_at=base + timedelta(minutes=5), base=base, symbol=symbol)
        for i in range(n_bars)
    ]
    storage.write_raw_ohlcv(bars)
    storage.materialize_clean_ohlcv(symbol, base.date().isoformat())


class TestLoadMarketSeriesRealData:
    """验证 _load_market_series 从真实 StorageLayer 查询数据，而不是硬编码样例。"""

    def test_loads_real_closes_from_clean_layer(self, tmp_path):
        data_root = str(tmp_path / "data")
        base = _utc(2026, 12, 2, 0, 0, 0)
        _seed_clean_data(data_root, "BTCUSDT", base, n_bars=150)
        storage = StorageLayer(data_root=data_root)

        as_of = base + timedelta(minutes=149)
        closes, funding = _load_market_series(storage, "BTCUSDT", as_of)

        assert len(closes) == 150
        assert closes[0] == 100.0
        assert closes[-1] == 100.0 + 149 * 0.1

    def test_includes_real_funding_rates_when_available(self, tmp_path):
        data_root = str(tmp_path / "data")
        base = _utc(2026, 12, 2, 0, 0, 0)
        _seed_clean_data(data_root, "BTCUSDT", base, n_bars=150)
        storage = StorageLayer(data_root=data_root)
        funding_records = [_make_funding_record(i, 0.0001 * (i + 1), base, "BTCUSDT") for i in range(3)]
        storage.write_raw_derivatives(funding_records)

        as_of = base + timedelta(minutes=149)
        closes, funding = _load_market_series(storage, "BTCUSDT", as_of)

        # 浮点数比较用 pytest.approx，避免 0.0001*3 的 IEEE754 表示
        # （0.00030000000000000003）导致精确相等断言失败（同类问题此前已出现过两次）。
        assert funding == pytest.approx([0.0001, 0.0002, 0.0003])

    def test_empty_data_root_returns_empty_lists_not_exception(self, tmp_path):
        """核心验证：空 Clean 层数据应安全降级为空列表，不抛异常。"""
        data_root = str(tmp_path / "empty_data")
        storage = StorageLayer(data_root=data_root)

        closes, funding = _load_market_series(storage, "BTCUSDT", datetime.now(timezone.utc))

        assert closes == []
        assert funding == []

    def test_as_of_strictly_respects_pit_boundary(self, tmp_path):
        """验证截止时间之后的数据不会泄漏进序列（看板也必须遵守 PIT 铁律）。"""
        data_root = str(tmp_path / "data")
        base = _utc(2026, 12, 2, 0, 0, 0)
        _seed_clean_data(data_root, "ETHUSDT", base, n_bars=150)
        storage = StorageLayer(data_root=data_root)

        as_of = base + timedelta(minutes=50)
        closes, _ = _load_market_series(storage, "ETHUSDT", as_of)

        assert len(closes) == 51  # 0..50分钟，共51根
        assert closes[-1] == 100.0 + 50 * 0.1


class TestBuildPayloadRealDataAndEmptyFallback:
    """验证 build_payload 用真实数据生成建议卡，空数据时安全降级不报错。"""

    def test_builds_cards_with_real_data(self, tmp_path):
        data_root = str(tmp_path / "data")
        base = _utc(2026, 12, 2, 0, 0, 0)
        _seed_clean_data(data_root, "ETHUSDT", base, n_bars=150)
        storage = StorageLayer(data_root=data_root)

        payload = build_payload(
            storage, "ETHUSDT", base + timedelta(minutes=149), equity=10000.0, dd_budget=0.02
        )

        assert len(payload["cards"]) == 2  # 长线 + 短中线
        assert payload.get("warning") is None or "warning" not in payload
        for card in payload["cards"]:
            assert card["symbol"] == "ETHUSDT"
            assert "entry_low" in card and "entry_high" in card

    def test_empty_data_returns_warning_not_exception(self, tmp_path):
        """核心验证：空数据根目录不应导致 build_payload 抛异常（例如 value_signals
        的 'closes must not be empty' ValueError），而是返回带 warning 的空结果。"""
        data_root = str(tmp_path / "empty_data")
        storage = StorageLayer(data_root=data_root)

        payload = build_payload(
            storage, "BTCUSDT", datetime.now(timezone.utc), equity=10000.0, dd_budget=0.02
        )

        assert payload["cards"] == []
        assert payload["news"] == []
        assert "warning" in payload
        assert "BTCUSDT" in payload["warning"]
