"""
分层存储（Raw → Clean）集成测试（storage.layered_storage）。

本测试使用真实的 DuckDB 与 Parquet 文件读写（写入 pytest tmp_path 临时目录），
不使用任何 Mock/模拟替身——这是基线"真实可运行"要求在存储层的体现。

对应基线 Phase 1 验收标准：
    - "同一时间范围重复采集两次，结果完全一致（幂等）。"
    - "从 Raw 重放得到的 Clean 与原 Clean 逐行一致。"
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from common.schema import AssetClass, CryptoDerivative, CryptoOhlcv1m, DerivativeMetricType, QualityFlag
from storage.layered_storage import StorageLayer


def _utc(*args, **kwargs) -> datetime:
    return datetime(*args, tzinfo=timezone.utc, **kwargs)


def _make_bar(
    minute_offset: int,
    ingested_at: datetime,
    close: float = 100.0,
) -> CryptoOhlcv1m:
    base = _utc(2026, 12, 1, 0, 0, 0)
    event_time = base + timedelta(minutes=minute_offset)
    return CryptoOhlcv1m(
        event_time=event_time,
        exchange_time=event_time,
        received_at=event_time,
        available_at=event_time,
        ingested_at=ingested_at,
        asset_class=AssetClass.CRYPTO,
        symbol="BTCUSDT",
        source="binance_public",
        open=close,
        high=close,
        low=close,
        close=close,
        volume=10.0,
        quote_volume=close * 10.0,
        trade_count=5,
        quality_flag=QualityFlag.OK,
    )


def _make_funding_record(
    minute_offset: int,
    value: float = 0.0001,
    symbol: str = "BTCUSDT",
) -> CryptoDerivative:
    base = _utc(2026, 12, 1, 0, 0, 0)
    event_time = base + timedelta(minutes=minute_offset)
    return CryptoDerivative(
        event_time=event_time,
        exchange_time=event_time,
        received_at=event_time,
        available_at=event_time,
        ingested_at=event_time,
        asset_class=AssetClass.CRYPTO,
        symbol=symbol,
        source="binance_public",
        metric_type=DerivativeMetricType.FUNDING_RATE,
        value=value,
        quality_flag=QualityFlag.OK,
    )


class TestRawWriteAndCleanMaterialize:
    def test_single_write_materializes_correctly(self, tmp_path):
        storage = StorageLayer(data_root=str(tmp_path))
        bars = [_make_bar(i, ingested_at=_utc(2026, 12, 1, 0, 5, 0)) for i in range(5)]

        storage.write_raw_ohlcv(bars)
        row_count = storage.materialize_clean_ohlcv("BTCUSDT", "2026-12-01")

        assert row_count == 5

    def test_idempotent_duplicate_ingestion(self, tmp_path):
        """同一批记录写入两次（模拟重复采集两次），Clean 层去重后行数不变、内容一致。"""
        storage = StorageLayer(data_root=str(tmp_path))
        bars = [_make_bar(i, ingested_at=_utc(2026, 12, 1, 0, 5, 0)) for i in range(5)]

        # 第一次写入
        storage.write_raw_ohlcv(bars)
        row_count_1 = storage.materialize_clean_ohlcv("BTCUSDT", "2026-12-01")

        # 第二次写入完全相同的数据（不同的 part 文件，因 ingested_at 相同会生成同名文件，
        # 这里故意用稍晚的 ingested_at 模拟"重复运行"产生的新 part 文件）
        bars_rerun = [_make_bar(i, ingested_at=_utc(2026, 12, 1, 0, 10, 0)) for i in range(5)]
        storage.write_raw_ohlcv(bars_rerun)
        row_count_2 = storage.materialize_clean_ohlcv("BTCUSDT", "2026-12-01")

        assert row_count_1 == row_count_2 == 5  # 幂等：重复采集不产生重复数据

    def test_replay_from_raw_matches_original_clean(self, tmp_path):
        """从 Raw 层重新生成 Clean 层，结果应与首次物化逐行一致（重放能力）。"""
        storage = StorageLayer(data_root=str(tmp_path))
        bars = [_make_bar(i, ingested_at=_utc(2026, 12, 1, 0, 5, 0)) for i in range(10)]

        storage.write_raw_ohlcv(bars)
        storage.materialize_clean_ohlcv("BTCUSDT", "2026-12-01")

        original_result = storage.query_clean_ohlcv("BTCUSDT").fetchall()

        # 重放：再次从 Raw 物化（模拟"重新生成 Clean 层"）
        storage.materialize_clean_ohlcv("BTCUSDT", "2026-12-01")
        replayed_result = storage.query_clean_ohlcv("BTCUSDT").fetchall()

        assert original_result == replayed_result

    def test_duplicate_event_time_keeps_latest_ingested(self, tmp_path):
        """同一 event_time 出现两次但值不同（模拟数据更新重采），应保留 ingested_at 更新的那条。"""
        storage = StorageLayer(data_root=str(tmp_path))

        old_bar = _make_bar(0, ingested_at=_utc(2026, 12, 1, 0, 1, 0), close=100.0)
        new_bar = _make_bar(0, ingested_at=_utc(2026, 12, 1, 0, 2, 0), close=105.0)

        storage.write_raw_ohlcv([old_bar])
        storage.write_raw_ohlcv([new_bar])
        storage.materialize_clean_ohlcv("BTCUSDT", "2026-12-01")

        result = storage.query_clean_ohlcv("BTCUSDT").fetchdf()
        assert len(result) == 1
        assert result.iloc[0]["close"] == 105.0  # 保留了 ingested_at 更新的记录


class TestQueryWithAsOfFilter:
    def test_as_of_filter_excludes_future_available_at(self, tmp_path):
        """query_clean_ohlcv 的 as_of 参数应正确过滤 available_at > as_of 的记录
        （与 docs/time_spec.md 的 Point-in-Time 查询层约束一致）。"""
        storage = StorageLayer(data_root=str(tmp_path))
        bars = [_make_bar(i, ingested_at=_utc(2026, 12, 1, 0, 5, 0)) for i in range(5)]

        storage.write_raw_ohlcv(bars)
        storage.materialize_clean_ohlcv("BTCUSDT", "2026-12-01")

        cutoff = _utc(2026, 12, 1, 0, 2, 0)  # 只应包含 event_time <= 00:02:00 的记录（0,1,2分钟）
        result = storage.query_clean_ohlcv("BTCUSDT", as_of=cutoff).fetchdf()

        assert len(result) == 3
        assert all(result["event_time"] <= cutoff.replace(tzinfo=None))


class TestQueryRawDerivatives:
    """query_raw_derivatives：衍生品 Raw 层只读查询（含目录不存在的边界场景）。

    回归背景（2026-12-06）：Phase 2 真实数据验收运行时，BTCUSDT/ETHUSDT 从未
    采集过衍生品数据（接口本机不可达），query_raw_derivatives 对一个完全不存在
    的 glob 路径调用 read_parquet() 直接抛 duckdb.IOException，而不是像
    query_clean_ohlcv_partition 那样优雅返回空结果——这是本次新增的回归测试。
    """

    def test_missing_directory_returns_empty_result_not_exception(self, tmp_path):
        """symbol+metric_type 完全没有被采集过时，应返回空结果而不是抛异常。"""
        storage = StorageLayer(data_root=str(tmp_path))

        relation = storage.query_raw_derivatives("BTCUSDT", "funding_rate")
        rows = relation.fetchall()

        assert rows == []

    def test_missing_directory_result_has_correct_columns(self, tmp_path):
        """空结果仍应带有正确的列结构，调用方按列名取值不应 KeyError。"""
        storage = StorageLayer(data_root=str(tmp_path))

        relation = storage.query_raw_derivatives("ETHUSDT", "funding_rate")
        columns = [desc[0] for desc in relation.description]

        for expected_col in ("event_time", "available_at", "value"):
            assert expected_col in columns

    def test_existing_data_queries_correctly(self, tmp_path):
        """正常写入衍生品数据后，应能查询到且按 event_time 排序。"""
        storage = StorageLayer(data_root=str(tmp_path))
        records = [_make_funding_record(i, value=0.0001 * (i + 1)) for i in range(3)]

        storage.write_raw_derivatives(records)
        result = storage.query_raw_derivatives("BTCUSDT", "funding_rate").fetchdf()

        assert len(result) == 3
        # 浮点数比较用 pytest.approx，避免 0.0001*3 的 IEEE754 表示
        # （0.00030000000000000003）导致精确相等断言失败。
        import pytest
        assert list(result["value"]) == pytest.approx([0.0001, 0.0002, 0.0003])

    def test_as_of_filter_excludes_future_funding_records(self, tmp_path):
        """as_of 参数应正确过滤 available_at > as_of 的资金费率记录。"""
        storage = StorageLayer(data_root=str(tmp_path))
        records = [_make_funding_record(i) for i in range(5)]
        storage.write_raw_derivatives(records)

        cutoff = _utc(2026, 12, 1, 0, 2, 0)
        result = storage.query_raw_derivatives("BTCUSDT", "funding_rate", as_of=cutoff).fetchdf()

        assert len(result) == 3
        assert all(result["event_time"] <= cutoff.replace(tzinfo=None))

    def test_invalid_metric_type_raises(self, tmp_path):
        storage = StorageLayer(data_root=str(tmp_path))

        import pytest
        with pytest.raises(ValueError):
            storage.query_raw_derivatives("BTCUSDT", "not_a_real_metric")
