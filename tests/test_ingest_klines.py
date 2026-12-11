"""
K 线解析逻辑单元测试（ingest.klines）。

本测试不发起任何网络请求：用构造的"仿真 Binance 原始响应"验证解析函数
本身的正确性（字段映射、时间计算），这是测试纯函数逻辑，不是用 Mock
冒充采集器的真实业务逻辑（真实网络采集的集成测试见 test_ingest_integration.py）。
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from common.schema import AssetClass, QualityFlag
from ingest.klines import parse_kline_row


def _utc(*args, **kwargs) -> datetime:
    return datetime(*args, tzinfo=timezone.utc, **kwargs)


class TestParseKlineRow:
    def test_parses_all_fields_correctly(self):
        """验证标准 12 字段原始行能被正确映射到 CryptoOhlcv1m 的各字段。"""
        # 2026-12-01 00:00:00 UTC 开盘, 00:01:00 UTC 收盘（1 分钟 K 线）
        open_time_ms = 1796169600000
        close_time_ms = 1796169659999
        raw_row = [
            open_time_ms,
            "95000.00",  # open
            "95100.50",  # high
            "94950.25",  # low
            "95050.00",  # close
            "12.345",  # volume
            close_time_ms,
            "1173456.78",  # quote_volume
            321,  # trade_count
            "6.0",
            "570000.0",
            "0",
        ]
        received_at = _utc(2026, 12, 1, 0, 1, 2)
        ingested_at = _utc(2026, 12, 1, 0, 1, 3)

        record = parse_kline_row(raw_row, "BTCUSDT", received_at, ingested_at)

        assert record.symbol == "BTCUSDT"
        assert record.asset_class == AssetClass.CRYPTO
        assert record.source == "binance_public"
        assert record.open == 95000.00
        assert record.high == 95100.50
        assert record.low == 94950.25
        assert record.close == 95050.00
        assert record.volume == 12.345
        assert record.quote_volume == 1173456.78
        assert record.trade_count == 321
        assert record.quality_flag == QualityFlag.OK
        assert record.received_at == received_at
        assert record.ingested_at == ingested_at

    def test_event_time_uses_close_time(self):
        """event_time 必须取收盘时间，而非开盘时间（见 time_spec.md §2.1）。"""
        open_time_ms = 1796169600000
        close_time_ms = 1796169659999
        raw_row = [open_time_ms, "1", "1", "1", "1", "1", close_time_ms, "1", 1, "0", "0", "0"]
        received_at = _utc(2026, 12, 1, 0, 1, 0)

        record = parse_kline_row(raw_row, "BTCUSDT", received_at, received_at)

        expected_event_time = datetime.fromtimestamp(close_time_ms / 1000, tz=timezone.utc)
        assert record.event_time == expected_event_time

    def test_available_at_is_max_of_event_time_and_received_at(self):
        """available_at = max(event_time, received_at)，见 time_spec.md §2.1。"""
        close_time_ms = 1796169659999
        event_time = datetime.fromtimestamp(close_time_ms / 1000, tz=timezone.utc)
        raw_row = [0, "1", "1", "1", "1", "1", close_time_ms, "1", 1, "0", "0", "0"]

        # 场景 1：received_at 晚于 event_time（轮询延迟场景）
        late_received_at = event_time.replace(microsecond=0) + __import__("datetime").timedelta(
            seconds=5
        )
        record_late = parse_kline_row(raw_row, "BTCUSDT", late_received_at, late_received_at)
        assert record_late.available_at == max(event_time, late_received_at)

        # 场景 2：received_at 早于 event_time（理论上不该发生，但函数应仍返回较晚值）
        early_received_at = event_time - __import__("datetime").timedelta(seconds=5)
        record_early = parse_kline_row(raw_row, "BTCUSDT", early_received_at, early_received_at)
        assert record_early.available_at == event_time

    def test_insufficient_fields_raises(self):
        """字段数不足的原始行应抛出 ValueError，而不是静默产生错误数据。"""
        received_at = _utc(2026, 12, 1, 0, 0, 0)
        with pytest.raises(ValueError):
            parse_kline_row([1, 2, 3], "BTCUSDT", received_at, received_at)
