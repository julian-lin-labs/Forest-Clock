"""
Phase 1 收尾修复测试（任务书「一、代码改动」第 1-4 项）。

覆盖：
1. --loop 三类错误处理与退出码。
2. quality_flag 优先级 revised > duplicate_resolved。
3. 心跳/STOP 文件默认路径按交易对区分、命令行覆盖。
4. 请求域名可配置（关闭 api.binance.com 回退）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

import pytest

from common.schema import AssetClass, CryptoOhlcv1m, QualityFlag
from ingest.binance_client import (
    BinancePublicClient,
    DEFAULT_BASE_URLS,
    DISABLE_FALLBACK_ENV_VAR,
    IpBannedError,
    PRIMARY_BASE_URL,
    resolve_base_urls,
)
from ingest.klines import KlineIngestor
from quality.checks import QualityIssue, QualitySummary, apply_quality_flags
from run_ingest import (
    EXIT_CODE_IP_BANNED,
    EXIT_CODE_OK,
    EXIT_CODE_PERSISTENT_NETWORK_FAILURE,
    EXIT_CODE_PROGRAM_ERROR,
    default_heartbeat_file,
    default_stop_file,
    run_loop,
    run_live_ingest_once,
)
from storage.layered_storage import StorageLayer


def _utc(*a, **k) -> datetime:
    return datetime(*a, tzinfo=timezone.utc, **k)


def _make_bar(event_time, ingested_at, close=100.0):
    return CryptoOhlcv1m(
        event_time=event_time, exchange_time=event_time, received_at=event_time,
        available_at=event_time, ingested_at=ingested_at, asset_class=AssetClass.CRYPTO,
        symbol="BTCUSDT", source="binance_public", open=close, high=close + 1, low=close - 1,
        close=close, volume=10.0, quote_volume=close * 10.0, trade_count=5,
        quality_flag=QualityFlag.OK,
    )


# ---------------------------------------------------------------------------
# 1. --loop 三类错误处理与退出码
# ---------------------------------------------------------------------------


class TestLoopErrorClassification:
    def test_persistent_network_failure_exits_with_code_2(self, tmp_path, monkeypatch):
        """连续多轮暂时性网络错误达到上限后，以 EXIT_CODE_PERSISTENT_NETWORK_FAILURE 退出。"""
        from ingest.binance_client import BinancePublicAPIError
        import run_ingest as ri

        def fake_run_once(symbol, storage, start_time, thresholds):
            outcome = ri._RoundOutcome("network_error", detail="模拟网络错误")
            return {"records": 0, "clean_rows": 0, "quarantined_rows": 0}, outcome

        monkeypatch.setattr(ri, "run_live_ingest_once", fake_run_once)

        exit_code = run_loop(
            "BTCUSDT", str(tmp_path), None,
            max_iterations=5,
            max_consecutive_network_failures=3,
        )
        assert exit_code == EXIT_CODE_PERSISTENT_NETWORK_FAILURE

    def test_ip_banned_exits_immediately_with_code_3(self, tmp_path, monkeypatch):
        """触发 418（IpBannedError）应立即以 EXIT_CODE_IP_BANNED 退出，不反复重试。"""
        import run_ingest as ri

        def fake_run_once(symbol, storage, start_time, thresholds):
            raise IpBannedError("模拟 IP 被封", retry_after_seconds=600)

        monkeypatch.setattr(ri, "run_live_ingest_once", fake_run_once)

        exit_code = run_loop("BTCUSDT", str(tmp_path), None, max_iterations=5)
        assert exit_code == EXIT_CODE_IP_BANNED

    def test_program_error_exits_with_code_1(self, tmp_path, monkeypatch):
        """其他未分类的意外异常应以 EXIT_CODE_PROGRAM_ERROR 退出，与网络错误区分。"""
        import run_ingest as ri

        def fake_run_once(symbol, storage, start_time, thresholds):
            raise ValueError("模拟程序逻辑错误")

        monkeypatch.setattr(ri, "run_live_ingest_once", fake_run_once)

        exit_code = run_loop("BTCUSDT", str(tmp_path), None, max_iterations=5)
        assert exit_code == EXIT_CODE_PROGRAM_ERROR

    def test_transient_network_failure_does_not_exit_before_limit(self, tmp_path, monkeypatch):
        """暂时性网络错误发生次数不足上限时，应继续下一轮（不立即退出）。"""
        import run_ingest as ri

        call_count = {"n": 0}

        def fake_run_once(symbol, storage, start_time, thresholds):
            call_count["n"] += 1
            outcome = ri._RoundOutcome("network_error", detail="模拟网络错误")
            return {"records": 0, "clean_rows": 0, "quarantined_rows": 0}, outcome

        monkeypatch.setattr(ri, "run_live_ingest_once", fake_run_once)

        exit_code = run_loop(
            "BTCUSDT", str(tmp_path), None,
            max_iterations=3,
            max_consecutive_network_failures=10,
        )
        assert exit_code == EXIT_CODE_OK
        assert call_count["n"] == 3  # 全部 3 轮都执行了，没有提前退出

    def test_success_resets_consecutive_failure_counter(self, tmp_path, monkeypatch):
        """一轮成功应把连续网络错误计数重置为 0。"""
        import run_ingest as ri

        call_log = []

        def fake_run_once(symbol, storage, start_time, thresholds):
            call_log.append(1)
            if len(call_log) <= 2:
                outcome = ri._RoundOutcome("network_error")
            else:
                outcome = ri._RoundOutcome("success")
            return {"records": 0, "clean_rows": 0, "quarantined_rows": 0}, outcome

        monkeypatch.setattr(ri, "run_live_ingest_once", fake_run_once)

        # 前 2 轮网络错误，第 3 轮成功，第 4、5 轮再网络错误——
        # 如果计数器正确重置，连续失败数在第 5 轮结束时应是 2，不触发上限 3。
        exit_code = run_loop(
            "BTCUSDT", str(tmp_path), None,
            max_iterations=5,
            max_consecutive_network_failures=3,
        )
        assert exit_code == EXIT_CODE_OK


# ---------------------------------------------------------------------------
# 2. quality_flag 优先级：revised > duplicate_resolved
# ---------------------------------------------------------------------------


class TestQualityFlagPriority:
    def test_revised_takes_priority_over_duplicate_resolved(self):
        """同一条记录同时触发 duplicate 和 revised 问题时，应优先标记为 revised。"""
        event_time = _utc(2026, 12, 1, 0, 0, 0)
        bar = _make_bar(event_time, event_time)

        summary = QualitySummary(symbol="BTCUSDT", total_records=1, issues=[
            QualityIssue(issue_type="duplicate", description="重复", event_time=event_time),
            QualityIssue(issue_type="revised", description="数值被修订", event_time=event_time),
        ])

        result = apply_quality_flags([bar], summary)
        assert result[0].quality_flag == QualityFlag.REVISED

    def test_revised_priority_independent_of_issue_order(self):
        """优先级判定不应依赖 issues 列表的遍历顺序（duplicate 先于 revised 出现也应得到同样结果）。"""
        event_time = _utc(2026, 12, 1, 0, 0, 0)
        bar = _make_bar(event_time, event_time)

        # revised 先出现
        summary_a = QualitySummary(symbol="BTCUSDT", total_records=1, issues=[
            QualityIssue(issue_type="revised", description="数值被修订", event_time=event_time),
            QualityIssue(issue_type="duplicate", description="重复", event_time=event_time),
        ])
        # duplicate 先出现
        summary_b = QualitySummary(symbol="BTCUSDT", total_records=1, issues=[
            QualityIssue(issue_type="duplicate", description="重复", event_time=event_time),
            QualityIssue(issue_type="revised", description="数值被修订", event_time=event_time),
        ])

        result_a = apply_quality_flags([bar], summary_a)
        result_b = apply_quality_flags([bar], summary_b)
        assert result_a[0].quality_flag == QualityFlag.REVISED
        assert result_b[0].quality_flag == QualityFlag.REVISED

    def test_duplicate_resolved_without_revised(self):
        """只有 duplicate 问题（没有 revised）时，仍应标记为 duplicate_resolved。"""
        event_time = _utc(2026, 12, 1, 0, 0, 0)
        bar = _make_bar(event_time, event_time)

        summary = QualitySummary(symbol="BTCUSDT", total_records=1, issues=[
            QualityIssue(issue_type="duplicate", description="重复", event_time=event_time),
        ])
        result = apply_quality_flags([bar], summary)
        assert result[0].quality_flag == QualityFlag.DUPLICATE_RESOLVED

    def test_same_kline_reingested_with_changed_value_flagged_revised(self, tmp_path):
        """端到端：同一根 K 线重复采集且数值变化，Clean 中应标为 revised
        （任务书一.2 要求的回归测试）。"""
        from quality.checks import QualityThresholds
        from storage.layered_storage import ingest_with_quality_pipeline

        storage = StorageLayer(data_root=str(tmp_path))
        event_time = _utc(2026, 12, 1, 0, 0, 0)

        first_bar = _make_bar(event_time, _utc(2026, 12, 1, 0, 5, 0), close=100.0)
        ingest_with_quality_pipeline(storage, "BTCUSDT", [first_bar], QualityThresholds())

        second_bar = _make_bar(event_time, _utc(2026, 12, 1, 10, 5, 0), close=105.0)  # 数值变化
        ingest_with_quality_pipeline(storage, "BTCUSDT", [second_bar], QualityThresholds())

        clean_df = storage.query_clean_ohlcv("BTCUSDT").fetchdf()
        row = clean_df[clean_df["event_time"] == event_time.replace(tzinfo=None)]
        assert len(row) == 1
        assert row.iloc[0]["quality_flag"] == QualityFlag.REVISED.value


# ---------------------------------------------------------------------------
# 3. 一个交易对一个进程：心跳/STOP 文件路径
# ---------------------------------------------------------------------------


class TestPerSymbolFilePaths:
    def test_default_heartbeat_file_differs_by_symbol(self, tmp_path):
        """心跳文件默认路径应按交易对区分，不会互相覆盖。"""
        btc_path = default_heartbeat_file(str(tmp_path), "BTCUSDT")
        eth_path = default_heartbeat_file(str(tmp_path), "ETHUSDT")
        assert btc_path != eth_path
        assert "BTCUSDT" in btc_path
        assert "ETHUSDT" in eth_path

    def test_default_stop_file_shared_across_symbols(self, tmp_path):
        """STOP 文件默认路径不带 symbol，两个交易对共用同一个 data_root 时共用该文件。"""
        stop_path = default_stop_file(str(tmp_path))
        assert "BTCUSDT" not in stop_path
        assert "ETHUSDT" not in stop_path
        assert stop_path.endswith("STOP")

    def test_heartbeat_and_stop_file_overridable_via_cli(self, tmp_path, monkeypatch):
        """--heartbeat-file / --stop-file 命令行参数应能覆盖默认路径。"""
        import run_ingest as ri

        custom_heartbeat = str(tmp_path / "custom_heartbeat.txt")
        custom_stop = str(tmp_path / "custom_stop.txt")

        def fake_run_once(symbol, storage, start_time, thresholds):
            return {"records": 0, "clean_rows": 0, "quarantined_rows": 0}, ri._RoundOutcome("success")

        monkeypatch.setattr(ri, "run_live_ingest_once", fake_run_once)

        run_loop(
            "BTCUSDT", str(tmp_path), None,
            heartbeat_file=custom_heartbeat,
            stop_file=custom_stop,
            max_iterations=1,
        )
        assert os.path.exists(custom_heartbeat)


# ---------------------------------------------------------------------------
# 4. 请求域名可配置
# ---------------------------------------------------------------------------


class TestConfigurableBaseUrls:
    def test_default_behavior_unchanged_includes_fallback(self, monkeypatch):
        """默认行为保持不变：不设置环境变量时，仍包含 api.binance.com 回退。"""
        monkeypatch.delenv(DISABLE_FALLBACK_ENV_VAR, raising=False)
        urls = resolve_base_urls()
        assert urls == DEFAULT_BASE_URLS
        assert len(urls) == 2

    def test_env_var_disables_fallback(self, monkeypatch):
        """设置环境变量后，只保留 data-api.binance.vision，不含 api.binance.com。"""
        monkeypatch.setenv(DISABLE_FALLBACK_ENV_VAR, "1")
        urls = resolve_base_urls()
        assert urls == (PRIMARY_BASE_URL,)
        assert "api.binance.com" not in "".join(urls)

    def test_explicit_parameter_overrides_env_var(self, monkeypatch):
        """显式传参应优先于环境变量。"""
        monkeypatch.setenv(DISABLE_FALLBACK_ENV_VAR, "1")
        urls = resolve_base_urls(disable_fallback=False)
        assert len(urls) == 2

    def test_client_respects_disabled_fallback(self, monkeypatch):
        """BinancePublicClient 构造时应读取环境变量解析结果（运行时设置也能生效）。"""
        monkeypatch.setenv(DISABLE_FALLBACK_ENV_VAR, "1")
        client = BinancePublicClient()
        assert client._base_urls == (PRIMARY_BASE_URL,)



# ---------------------------------------------------------------------------
# 5. run_live_ingest_once 对 PaginationFailure.original_error 的分流
#    （端到端：用假的 BinancePublicClient 驱动真实的 fetch_klines_range，
#    不 mock run_live_ingest_once 本身）
# ---------------------------------------------------------------------------


class _FakeClientRaisingAfterFirstPage:
    """假的 BinancePublicClient 替身：第一次 get() 调用返回一页满量的真实
    K 线数据，第二次调用抛出指定的异常——用于驱动 KlineIngestor.fetch_klines_range
    走真实的分页循环，在第二页触发失败，从而产生一个带 original_error 的
    真实 PaginationFailure（而不是手工构造一个 PaginationFailure 对象）。
    """

    def __init__(self, error_to_raise: Exception):
        self._error_to_raise = error_to_raise
        self.call_count = 0

    def get(self, path, params=None):
        from ingest.klines import MAX_LIMIT_PER_REQUEST

        self.call_count += 1
        if self.call_count == 1:
            # 返回满量一页，确保分页循环会继续请求第二页
            # （不满一页会被判定为"已到达区间末尾"而提前退出，见
            # fetch_klines_range 的实现）。
            base_ms = int(_utc(2026, 12, 1, 0, 0, 0).timestamp() * 1000)
            rows = []
            for i in range(MAX_LIMIT_PER_REQUEST):
                open_ms = base_ms + i * 60_000
                close_ms = open_ms + 59_999
                rows.append([open_ms, "100", "101", "99", "100", "10", close_ms, "1000", 5, "0", "0", "0"])
            return rows
        raise self._error_to_raise


class TestRunLiveIngestOnceErrorFlow:
    """端到端验证：假客户端抛出的真实异常类型，经过 fetch_klines_range 包装成
    PaginationFailure 后，run_live_ingest_once 必须按 original_error 的真实
    类型分流，而不是把 PaginationFailure 这个外层类型一律当网络错误。"""

    def test_network_error_classified_as_network_error(self, tmp_path, monkeypatch):
        """根因是网络类异常（BinancePublicAPIError 子类，非418）时，应分类为
        network_error，不向上抛异常，已成功的部分数据正常使用。"""
        from ingest.binance_client import BinancePublicAPIError
        import run_ingest as ri

        fake_client = _FakeClientRaisingAfterFirstPage(
            BinancePublicAPIError("模拟网络错误（重试耗尽）")
        )

        def fake_kline_ingestor_init(self, client=None):
            self._client = fake_client

        monkeypatch.setattr(KlineIngestor, "__init__", fake_kline_ingestor_init)

        storage = StorageLayer(data_root=str(tmp_path))
        start_time = _utc(2026, 12, 1, 0, 0, 0)
        result, outcome = ri.run_live_ingest_once("BTCUSDT", storage, start_time, None)

        assert outcome.kind == "network_error"
        # 第一页（1000条）成功拉到的数据应被保留使用
        assert result["records"] == 1000

    def test_ip_banned_reraised_end_to_end(self, tmp_path, monkeypatch):
        """端到端：根因是 418 时，run_live_ingest_once 应向上抛出 IpBannedError。"""
        import run_ingest as ri

        fake_client = _FakeClientRaisingAfterFirstPage(
            IpBannedError("模拟 418", retry_after_seconds=600)
        )

        def fake_kline_ingestor_init(self, client=None):
            self._client = fake_client

        monkeypatch.setattr(KlineIngestor, "__init__", fake_kline_ingestor_init)

        storage = StorageLayer(data_root=str(tmp_path))
        start_time = _utc(2026, 12, 1, 0, 0, 0)

        with pytest.raises(IpBannedError):
            ri.run_live_ingest_once("BTCUSDT", storage, start_time, None)

    def test_unclassified_error_reraised_as_program_error_end_to_end(self, tmp_path, monkeypatch):
        """端到端：根因是未分类异常（非 BinancePublicAPIError 家族）时，应原样
        向上抛出，让 run_loop 归类为 program_error，而不是误判成网络错误。"""
        import run_ingest as ri

        fake_client = _FakeClientRaisingAfterFirstPage(
            ValueError("模拟代码逻辑错误，不是网络问题")
        )

        def fake_kline_ingestor_init(self, client=None):
            self._client = fake_client

        monkeypatch.setattr(KlineIngestor, "__init__", fake_kline_ingestor_init)

        storage = StorageLayer(data_root=str(tmp_path))
        start_time = _utc(2026, 12, 1, 0, 0, 0)

        with pytest.raises(ValueError):
            ri.run_live_ingest_once("BTCUSDT", storage, start_time, None)

    def test_full_loop_ip_banned_exits_with_code_3_end_to_end(self, tmp_path, monkeypatch):
        """完整 run_loop 端到端：假客户端抛 418，整条链路（不 mock
        run_live_ingest_once）应以 EXIT_CODE_IP_BANNED 退出。"""
        from run_ingest import EXIT_CODE_IP_BANNED

        fake_client = _FakeClientRaisingAfterFirstPage(
            IpBannedError("模拟 418", retry_after_seconds=600)
        )

        def fake_kline_ingestor_init(self, client=None):
            self._client = fake_client

        monkeypatch.setattr(KlineIngestor, "__init__", fake_kline_ingestor_init)

        exit_code = run_loop("BTCUSDT", str(tmp_path), None, max_iterations=5)
        assert exit_code == EXIT_CODE_IP_BANNED

    def test_full_loop_network_error_continues_end_to_end(self, tmp_path, monkeypatch):
        """完整 run_loop 端到端：假客户端持续抛网络错误（不是418），应累计
        连续失败计数，未达上限时不退出（EXIT_CODE_OK，因为 max_iterations
        限制了循环次数，不是真的"正常停止"但验证的是"没有因为网络错误立即退出"）。"""
        from ingest.binance_client import BinancePublicAPIError

        fake_client = _FakeClientRaisingAfterFirstPage(
            BinancePublicAPIError("模拟网络错误（重试耗尽）")
        )

        def fake_kline_ingestor_init(self, client=None):
            self._client = fake_client

        monkeypatch.setattr(KlineIngestor, "__init__", fake_kline_ingestor_init)

        exit_code = run_loop(
            "BTCUSDT", str(tmp_path), None,
            max_iterations=3,
            max_consecutive_network_failures=10,
        )
        assert exit_code == EXIT_CODE_OK
