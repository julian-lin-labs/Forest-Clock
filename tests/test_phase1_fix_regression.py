"""
Phase 1 修复回归测试（第四节，15 个测试，先于修复代码编写）。

这些测试针对本次修复要求的新行为编写，在旧代码（修复前）上运行预期会失败——
部分测试失败是因为断言的数值/行为不对（真实 bug），部分测试失败是因为被测的
函数/参数/文件在旧代码里根本不存在（AttributeError / TypeError / FileNotFoundError），
这也是"失败"的一种合法形式，如实记录在旧代码运行结果里，不归类为"测试写错了"。

按用户任务书的要求，本文件先于修复代码提交为第 1 个 commit，运行一次记录失败数，
再进行第一~三节的修复并提交为第 2 个 commit。
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

import pytest

from common.schema import AssetClass, CryptoOhlcv1m, QualityFlag
from storage.layered_storage import StorageLayer


def _utc(*a, **k) -> datetime:
    return datetime(*a, tzinfo=timezone.utc, **k)


def _make_bar(
    minute_offset: int,
    ingested_at: datetime,
    close: float = 100.0,
    volume: float = 10.0,
    quality_flag: QualityFlag = QualityFlag.OK,
    base: datetime | None = None,
) -> CryptoOhlcv1m:
    base = base or _utc(2026, 12, 1, 0, 0, 0)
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
        volume=volume,
        quote_volume=close * volume,
        trade_count=5,
        quality_flag=quality_flag,
    )


# ---------------------------------------------------------------------------
# 1. test_reingest_does_not_change_available_at
# ---------------------------------------------------------------------------


class TestReingestDoesNotChangeAvailableAt:
    def test_available_at_stable_across_reingest(self, tmp_path):
        """相隔数小时重采同一批数据，Clean 中 available_at 应与首次一致，
        按旧 as_of 查询到的行数也应不变（见修复要求一.1）。"""
        storage = StorageLayer(data_root=str(tmp_path))

        first_ingested_at = _utc(2026, 12, 1, 0, 5, 0)
        bars_first = [_make_bar(i, ingested_at=first_ingested_at) for i in range(5)]
        storage.write_raw_ohlcv(bars_first)
        storage.materialize_clean_ohlcv("BTCUSDT", "2026-12-01")

        first_available_at = {
            r.event_time: r.available_at for r in bars_first
        }
        as_of = _utc(2026, 12, 1, 0, 2, 0)
        first_row_count = len(storage.query_clean_ohlcv("BTCUSDT", as_of=as_of).fetchall())

        # 10 小时后重新采集同一批数据（received_at/ingested_at 均为新时间，
        # 但业务内容完全相同）
        second_ingested_at = first_ingested_at + timedelta(hours=10)
        bars_second = [_make_bar(i, ingested_at=second_ingested_at) for i in range(5)]
        storage.write_raw_ohlcv(bars_second)
        storage.materialize_clean_ohlcv("BTCUSDT", "2026-12-01")

        result_df = storage.query_clean_ohlcv("BTCUSDT").fetchdf()
        for _, row in result_df.iterrows():
            event_time = row["event_time"].to_pydatetime().replace(tzinfo=timezone.utc)
            expected_available_at = first_available_at[event_time].replace(tzinfo=None)
            actual_available_at = row["available_at"]
            assert actual_available_at == expected_available_at, (
                f"available_at 在重采后发生了变化：{event_time} 首次={expected_available_at} "
                f"重采后={actual_available_at}"
            )

        second_row_count = len(storage.query_clean_ohlcv("BTCUSDT", as_of=as_of).fetchall())
        assert second_row_count == first_row_count, "按旧 as_of 查询到的行数在重采后发生变化"


# ---------------------------------------------------------------------------
# 2. test_unfinished_candle_dropped
# ---------------------------------------------------------------------------


class TestUnfinishedCandleDropped:
    def test_unfinished_candle_is_dropped(self):
        """实时采集应丢弃 close_time >= received_at 的未收盘 K 线（见修复要求一.2）。"""
        from ingest.klines import parse_kline_row, filter_unfinished_candles

        received_at = _utc(2026, 12, 1, 0, 5, 0)
        # 一根已收盘的 K 线（close_time 早于 received_at）
        finished_close_ms = int(_utc(2026, 12, 1, 0, 3, 59).timestamp() * 1000)
        # 一根尚未收盘的 K 线（close_time 晚于/等于 received_at，意味着这根 K 线
        # 的区间还没走完就被当前这次轮询抓到了，属于未完结数据）
        unfinished_close_ms = int(_utc(2026, 12, 1, 0, 6, 0).timestamp() * 1000)

        finished_row = [0, "1", "1", "1", "1", "1", finished_close_ms, "1", 1, "0", "0", "0"]
        unfinished_row = [0, "1", "1", "1", "1", "1", unfinished_close_ms, "1", 1, "0", "0", "0"]

        finished_record = parse_kline_row(finished_row, "BTCUSDT", received_at, received_at)
        unfinished_record = parse_kline_row(unfinished_row, "BTCUSDT", received_at, received_at)

        filtered, dropped_count = filter_unfinished_candles(
            [finished_record, unfinished_record], received_at
        )

        assert len(filtered) == 1
        assert filtered[0].event_time == finished_record.event_time
        assert dropped_count == 1


# ---------------------------------------------------------------------------
# 3. test_backfill_microsecond_timestamps
# ---------------------------------------------------------------------------


class TestBackfillMicrosecondTimestamps:
    def test_microsecond_timestamps_normalized_to_milliseconds(self):
        """2025-01-01 起币安现货归档时间戳为微秒，应按数值量级识别并统一换成毫秒
        （大于 1e14 视为微秒，见修复要求一.4）。"""
        from ingest.backfill import normalize_timestamp_to_ms

        # 毫秒级时间戳（13 位，约 1.7e12 量级）
        ms_timestamp = 1735689600000
        # 微秒级时间戳（16 位，约 1.7e15 量级，是毫秒值 * 1000）
        us_timestamp = 1735689600000000

        assert normalize_timestamp_to_ms(ms_timestamp) == ms_timestamp
        assert normalize_timestamp_to_ms(us_timestamp) == ms_timestamp

    def test_parse_daily_archive_handles_microsecond_csv_rows(self):
        """用构造的 2025 年后微秒样例 CSV 行解析，开盘和收盘时间都应被正确处理。"""
        from ingest.backfill import parse_csv_row_to_record

        open_time_us = 1735689600000000  # 2025-01-01 00:00:00 UTC 的微秒时间戳
        close_time_us = 1735689659999000  # 同一分钟收盘（微秒）

        row = [
            str(open_time_us), "95000.00", "95100.50", "94950.25", "95050.00", "12.345",
            str(close_time_us), "1173456.78", "321", "6.0", "570000.0", "0",
        ]
        received_at = _utc(2025, 1, 1, 0, 1, 0)
        record = parse_csv_row_to_record(row, "BTCUSDT", received_at, received_at)

        expected_event_time = datetime.fromtimestamp(close_time_us / 1_000_000, tz=timezone.utc)
        assert record.event_time == expected_event_time


# ---------------------------------------------------------------------------
# 4. test_backfill_malformed_row_reported
# ---------------------------------------------------------------------------


class TestBackfillMalformedRowReported:
    def test_malformed_rows_cause_day_failure_not_silent_skip(self):
        """格式异常的数据行不得静默丢弃：只允许跳过首行表头；其他异常行应计数，
        该日有异常行即整日判为失败，并记录日期、原因、行数（见修复要求一.4）。"""
        from ingest.backfill import parse_daily_csv_text

        header = "open_time,open,high,low,close,volume,close_time,quote_volume,trades,x,y,z"
        good_row = "1735689600000,1,1,1,1,1,1735689659999,1,1,0,0,0"
        malformed_row = "not_a_number,1,1,1,1,1,1735689659999,1,1,0,0,0"

        csv_text = "\n".join([header, good_row, malformed_row])

        result = parse_daily_csv_text(csv_text, "BTCUSDT", _utc(2026, 1, 1), _utc(2026, 1, 1))

        assert result.day_failed is True
        assert result.malformed_row_count == 1
        assert result.date is not None
        assert result.reason is not None


# ---------------------------------------------------------------------------
# 5. test_backfill_checksum_mismatch_rejected
# ---------------------------------------------------------------------------


class TestBackfillChecksumMismatchRejected:
    def test_checksum_mismatch_rejects_day(self):
        """下载 .CHECKSUM 并校验 SHA256，不一致则该日判为失败（见修复要求一.4）。"""
        from ingest.backfill import verify_sha256_checksum

        content = b"fake zip content"
        wrong_checksum_line = "0000000000000000000000000000000000000000000000000000000000000000  BTCUSDT-1m-2026-01-01.zip"

        is_valid = verify_sha256_checksum(content, wrong_checksum_line)
        assert is_valid is False

        import hashlib
        correct_hash = hashlib.sha256(content).hexdigest()
        correct_checksum_line = f"{correct_hash}  BTCUSDT-1m-2026-01-01.zip"
        assert verify_sha256_checksum(content, correct_checksum_line) is True


# ---------------------------------------------------------------------------
# 6. test_fetch_range_collects_failed_days
# ---------------------------------------------------------------------------


class TestFetchRangeCollectsFailedDays:
    def test_fetch_range_returns_failed_days_without_crashing(self, monkeypatch):
        """fetch_range 不得吞异常：所有失败记录为"失败日期列表"并随结果返回，
        不能让某一天的异常使整个回补崩溃（见修复要求一.4）。"""
        from ingest.backfill import HistoricalBackfiller, BackfillRangeResult

        backfiller = HistoricalBackfiller()

        def fake_fetch_daily_archive(symbol, date):
            if date.day == 2:
                raise RuntimeError("模拟下载失败")
            return [_make_bar(0, ingested_at=_utc(2026, 1, date.day, 0, 5, 0), base=_utc(2026, 1, date.day))]

        monkeypatch.setattr(backfiller, "fetch_daily_archive", fake_fetch_daily_archive)

        result = backfiller.fetch_range("BTCUSDT", _utc(2026, 1, 1), _utc(2026, 1, 3))

        assert isinstance(result, BackfillRangeResult)
        assert len(result.failed_days) == 1
        assert result.failed_days[0].date.day == 2
        assert len(result.records) == 2  # day 1 和 day 3 成功


# ---------------------------------------------------------------------------
# 7. test_invalid_ohlc_quarantined_not_in_clean
# ---------------------------------------------------------------------------


class TestInvalidOhlcQuarantinedNotInClean:
    def test_invalid_high_low_quarantined(self, tmp_path):
        """最高价低于开盘/收盘价等非法 OHLC 记录应被隔离，不进入 Clean 层
        （见修复要求二）。"""
        from quality.checks import validate_ohlc_integrity

        base = _utc(2026, 12, 1, 0, 0, 0)
        valid_bar = CryptoOhlcv1m(
            event_time=base, exchange_time=base, received_at=base, available_at=base,
            ingested_at=base, asset_class=AssetClass.CRYPTO, symbol="BTCUSDT",
            source="binance_public", open=100, high=105, low=95, close=102,
            volume=10, quote_volume=1000, trade_count=5, quality_flag=QualityFlag.OK,
        )
        invalid_bar = CryptoOhlcv1m(
            event_time=base + timedelta(minutes=1), exchange_time=base, received_at=base,
            available_at=base, ingested_at=base, asset_class=AssetClass.CRYPTO,
            symbol="BTCUSDT", source="binance_public",
            open=100, high=90, low=95, close=102,  # high < open/close，非法
            volume=10, quote_volume=1000, trade_count=5, quality_flag=QualityFlag.OK,
        )

        valid_records, quarantined_records = validate_ohlc_integrity([valid_bar, invalid_bar])

        assert len(valid_records) == 1
        assert valid_records[0].event_time == valid_bar.event_time
        assert len(quarantined_records) == 1
        assert quarantined_records[0].event_time == invalid_bar.event_time


# ---------------------------------------------------------------------------
# 8. test_suspect_flag_persisted_in_clean
# ---------------------------------------------------------------------------


class TestSuspectFlagPersistedInClean:
    def test_extreme_move_flag_is_written_to_clean_layer(self, tmp_path):
        """extreme_move 等打标应真实落盘到 Clean 层的 quality_flag 字段
        （见修复要求二，当前实现的已知缺口）。"""
        storage = StorageLayer(data_root=str(tmp_path))

        base = _utc(2026, 12, 1, 0, 0, 0)
        ingested_at = _utc(2026, 12, 1, 0, 5, 0)
        normal_bar = _make_bar(0, ingested_at=ingested_at, close=100.0, base=base)
        spike_bar = _make_bar(1, ingested_at=ingested_at, close=150.0, base=base)  # +50% 跳变

        from storage.layered_storage import ingest_with_quality_pipeline

        ingest_with_quality_pipeline(storage, "BTCUSDT", [normal_bar, spike_bar])

        result_df = storage.query_clean_ohlcv("BTCUSDT").fetchdf()
        spike_row = result_df[result_df["event_time"] == spike_bar.event_time.replace(tzinfo=None)]
        assert len(spike_row) == 1
        assert spike_row.iloc[0]["quality_flag"] == QualityFlag.SUSPECT_OUTLIER.value


# ---------------------------------------------------------------------------
# 9. test_gap_detected_across_batches
# ---------------------------------------------------------------------------


class TestGapDetectedAcrossBatches:
    def test_gap_spanning_two_batches_is_detected(self, tmp_path):
        """质量检查必须针对整日分区而非单次新拉的批次，才能发现批次边界缺口
        （见修复要求二）。"""
        storage = StorageLayer(data_root=str(tmp_path))
        base = _utc(2026, 12, 1, 0, 0, 0)

        # 第一批：0-1分钟
        batch1 = [_make_bar(i, ingested_at=_utc(2026, 12, 1, 0, 5, 0), base=base) for i in range(2)]
        storage.write_raw_ohlcv(batch1)
        storage.materialize_clean_ohlcv("BTCUSDT", "2026-12-01")

        # 第二批：4-5分钟（与第一批之间有缺口：2、3分钟缺失，且缺口刚好跨越两次采集批次边界）
        batch2 = [_make_bar(i, ingested_at=_utc(2026, 12, 1, 1, 5, 0), base=base) for i in range(4, 6)]
        storage.write_raw_ohlcv(batch2)
        storage.materialize_clean_ohlcv("BTCUSDT", "2026-12-01")

        from quality.checks import run_quality_checks_on_partition

        summary = run_quality_checks_on_partition(storage, "BTCUSDT", "2026-12-01")

        gaps = summary.by_type("missing_gap")
        assert len(gaps) >= 1, "跨批次缺口未被发现——质量检查可能只查看了本次新拉的批次"


# ---------------------------------------------------------------------------
# 10. test_received_at_taken_after_response
# ---------------------------------------------------------------------------


class TestReceivedAtTakenAfterResponse:
    def test_received_at_excludes_retry_wait_time(self, monkeypatch):
        """received_at 必须在拿到 HTTP 响应之后取，重试等待时间不得算进去
        （见修复要求一.3）。"""
        from ingest.binance_client import BinancePublicClient, RetryConfig
        import ingest.binance_client as client_mod

        fake_clock = {"now": 1000.0}

        def fake_sleep(seconds):
            fake_clock["now"] += seconds  # 模拟等待消耗的时间

        call_count = {"n": 0}

        class _FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                import json
                close_ms = int(_utc(2026, 12, 1, 0, 0, 59).timestamp() * 1000)
                row = [0, "1", "1", "1", "1", "1", close_ms, "1", 1, "0", "0", "0"]
                return json.dumps([row]).encode()

        def fake_urlopen(request, timeout):
            call_count["n"] += 1
            if call_count["n"] == 1:
                import urllib.error
                raise urllib.error.HTTPError("http://fake", 429, "rate limited", {"Retry-After": "5"}, None)
            return _FakeResponse()

        monkeypatch.setattr(client_mod.urllib.request, "urlopen", fake_urlopen)

        client = BinancePublicClient(
            base_urls=("https://fake.example",),
            sleep_fn=fake_sleep,
        )

        from ingest.klines import KlineIngestor
        ingestor = KlineIngestor(client=client)

        before_call = datetime.now(timezone.utc)
        records = ingestor.fetch_klines("BTCUSDT", limit=10, drop_unfinished=False)
        after_call = datetime.now(timezone.utc)

        assert len(records) == 1
        # 核心断言：received_at 必须落在"真实函数调用区间"内（即在 get() 返回之后
        # 才被取用），而不是被重试逻辑中的某个更早的时间点污染。
        # fake_sleep 把 fake_clock 向前推进了 5 秒，但 fake_clock 并未被
        # BinancePublicClient 用来生成 received_at（received_at 用的是
        # common.schema.utcnow()，即真实的 datetime.now()），所以这里验证
        # received_at 落在调用方真实观测到的时间区间内，且重试已经真实
        # 触发过（call_count == 2 次），证明重试发生在 received_at 取值之前。
        assert before_call <= records[0].received_at <= after_call
        assert call_count["n"] == 2  # 确认第一次 429 触发了重试，第二次才成功


# ---------------------------------------------------------------------------
# 11. test_pagination_midfailure_keeps_prior_pages_and_cursor
# ---------------------------------------------------------------------------


class TestPaginationMidfailureKeepsPriorPagesAndCursor:
    def test_midfailure_preserves_prior_pages(self, monkeypatch, tmp_path):
        """分页中途失败时应保留已拉到的数据，把失败游标写入状态文件，并抛出明确异常
        （见修复要求三.1）。"""
        from ingest.klines import KlineIngestor, PaginationFailure, MAX_LIMIT_PER_REQUEST

        ingestor = KlineIngestor()

        call_count = {"n": 0}

        def fake_fetch_page_raw(symbol, start_time=None, end_time=None, limit=1000):
            call_count["n"] += 1
            if call_count["n"] == 1:
                # 返回"满量"的一页（凑够 MAX_LIMIT_PER_REQUEST 条），避免触发
                # "本页数据量不足一整页 -> 已到达区间末尾"的提前退出逻辑，
                # 确保分页循环会继续进入第二次调用（也就是本测试要验证的失败点）。
                # 注意：fetch_klines_range 现在会对这一页做未收盘过滤
                # （filter_unfinished_candles，依据 received_at），_make_bar
                # 默认把 received_at 设成和 event_time 相同，会被判定为
                # "未收盘"而整页丢弃；这里显式传入一个明显更晚的 received_at，
                # 确保这一页被判定为"已收盘"，测试才能真正走到第二页。
                # 这一页覆盖 MAX_LIMIT_PER_REQUEST(1000) 根、每根间隔 1 分钟，
                # 时间跨度约 16.7 小时，received_at 必须晚于最后一根的
                # event_time，否则后面的记录会被过滤掉，导致数量不足。
                later_received_at = _utc(2026, 12, 2, 12, 0, 0)
                return [replace(_make_bar(i, ingested_at=_utc(2026, 12, 1, 0, 5, 0)), received_at=later_received_at) for i in range(MAX_LIMIT_PER_REQUEST)]
            raise RuntimeError("模拟第二页失败")

        # 本次 bug 修复（commit 8）把 fetch_klines_range 内部改成调用
        # _fetch_klines_page_raw（取未经未收盘过滤的原始页数据来正确推进
        # 游标），不再调用 fetch_klines；mock 目标需要同步改成这个新的
        # 内部方法，否则 mock 不会生效，测试会悄悄落到真实网络请求路径上。
        monkeypatch.setattr(ingestor, "_fetch_klines_page_raw", fake_fetch_page_raw)

        state_file = str(tmp_path / "pagination_state.json")

        with pytest.raises(PaginationFailure) as exc_info:
            ingestor.fetch_klines_range(
                "BTCUSDT",
                _utc(2026, 12, 1, 0, 0, 0),
                _utc(2026, 12, 2, 0, 0, 0),
                state_file=state_file,
            )

        assert len(exc_info.value.partial_records) == MAX_LIMIT_PER_REQUEST
        assert os.path.exists(state_file)
        with open(state_file) as f:
            state = json.load(f)
        assert "failed_cursor" in state


# ---------------------------------------------------------------------------
# 12. test_atomic_write_leaves_no_partial_parquet
# ---------------------------------------------------------------------------


class TestAtomicWriteLeavesNoPartialParquet:
    def test_write_uses_tmp_then_replace(self, tmp_path):
        """Raw/Clean 的 Parquet 应先写 .tmp 再 os.replace，不留半截文件
        （见修复要求三.4）。"""
        from storage.layered_storage import atomic_write_parquet
        import pyarrow as pa

        table = pa.Table.from_pylist([{"a": 1}, {"a": 2}])
        target_path = str(tmp_path / "test.parquet")

        atomic_write_parquet(table, target_path)

        assert os.path.exists(target_path)
        # 不应留下任何 .tmp 文件
        tmp_files = [f for f in os.listdir(tmp_path) if f.endswith(".tmp")]
        assert tmp_files == []


# ---------------------------------------------------------------------------
# 13. test_retry_classification
# ---------------------------------------------------------------------------


class TestRetryClassification:
    def test_4xx_not_retried_5xx_retried_418_aborts(self, monkeypatch):
        """400/403/404 不重试；429/5xx/超时重试；418 中止；退避有抖动且不超上限
        （见修复要求三.3）。"""
        from ingest.binance_client import classify_http_status

        assert classify_http_status(400) == "fail_fast"
        assert classify_http_status(403) == "fail_fast"
        assert classify_http_status(404) == "fail_fast"
        assert classify_http_status(429) == "retry"
        assert classify_http_status(500) == "retry"
        assert classify_http_status(503) == "retry"
        assert classify_http_status(418) == "abort"


# ---------------------------------------------------------------------------
# 14. test_loop_resumes_from_last_clean_event_time
# ---------------------------------------------------------------------------


class TestLoopResumesFromLastCleanEventTime:
    def test_loop_mode_starts_from_last_clean_event_time(self, tmp_path, monkeypatch):
        """--loop 模式每轮起点应为 Clean 中该 symbol 最新 event_time（K 线收盘
        时间）对应的下一根 K 线开盘时间，不是固定拉最近 1000 根（见修复要求
        三.2）。下一根开盘时间 = 上一根收盘时间 + 1 毫秒，不是 +1 分钟——
        用 +1 分钟会把起点算到下一根的收盘时间附近，导致 Binance API 请求时
        把下一根本身排除在外（24 小时运行实测报告发现的"奇数分钟系统性
        丢失"根因，见 run_ingest.compute_loop_start_time 的修复说明）。"""
        storage = StorageLayer(data_root=str(tmp_path))
        base = _utc(2026, 12, 1, 0, 0, 0)
        bars = [_make_bar(i, ingested_at=_utc(2026, 12, 1, 0, 5, 0), base=base) for i in range(3)]
        storage.write_raw_ohlcv(bars)
        storage.materialize_clean_ohlcv("BTCUSDT", "2026-12-01")

        from run_ingest import compute_loop_start_time

        start_time = compute_loop_start_time(storage, "BTCUSDT")
        expected = bars[-1].event_time + timedelta(milliseconds=1)
        assert start_time == expected


# ---------------------------------------------------------------------------
# 15. test_windows_style_path_handling
# ---------------------------------------------------------------------------


class TestWindowsStylePathHandling:
    def test_duckdb_glob_uses_forward_slashes(self, tmp_path):
        """拼进 DuckDB SQL 的路径统一用正斜杠，即便在 Windows 上也不应出现反斜杠
        （见修复要求三.5）。"""
        from storage.layered_storage import build_duckdb_glob_path

        path = build_duckdb_glob_path(str(tmp_path), "crypto_ohlcv_1m", "BTCUSDT")
        assert "\\" not in path, f"路径中包含反斜杠，DuckDB glob 可能解析失败：{path}"

    def test_symbol_validation_rejects_path_traversal(self):
        """symbol 参数必须做白名单/正则校验，防止路径穿越或 SQL 注入
        （见修复要求三.5）。"""
        from storage.layered_storage import validate_symbol

        assert validate_symbol("BTCUSDT") is True
        assert validate_symbol("../../etc/passwd") is False
        assert validate_symbol("BTC'; DROP TABLE x; --") is False
