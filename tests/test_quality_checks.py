"""
数据质量检查逻辑单元测试（quality.checks）。

对应基线 Phase 1 验收标准：
    "人为制造缺口与重复数据后，质量检查能发现并报告。"
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from common.schema import AssetClass, CryptoOhlcv1m, QualityFlag
from quality.checks import (
    apply_quality_flags,
    check_duplicates,
    check_extreme_moves,
    check_missing_bars,
    check_out_of_order,
    check_volume_outliers,
    run_quality_checks,
)


def _utc(*args, **kwargs) -> datetime:
    return datetime(*args, tzinfo=timezone.utc, **kwargs)


def _make_bar(minute_offset: int, close: float = 100.0, volume: float = 10.0) -> CryptoOhlcv1m:
    """构造一条测试用 K 线，event_time 为基准时间 + minute_offset 分钟。"""
    base = _utc(2026, 12, 1, 0, 0, 0)
    event_time = base + timedelta(minutes=minute_offset)
    return CryptoOhlcv1m(
        event_time=event_time,
        exchange_time=event_time,
        received_at=event_time,
        available_at=event_time,
        ingested_at=event_time,
        asset_class=AssetClass.CRYPTO,
        symbol="BTCUSDT",
        source="binance_public",
        open=close,
        high=close,
        low=close,
        close=close,
        volume=volume,
        quote_volume=close * volume,
        trade_count=10,
        quality_flag=QualityFlag.OK,
    )


class TestCheckMissingBars:
    def test_detects_gap(self):
        """人为制造一个缺口（跳过第 2 分钟），应被检测到。"""
        bars = [_make_bar(0), _make_bar(1), _make_bar(3), _make_bar(4)]  # 缺 2
        issues = check_missing_bars(bars)
        assert len(issues) == 1
        assert issues[0].issue_type == "missing_gap"
        assert issues[0].extra["missing_count"] == 1

    def test_no_gap_when_continuous(self):
        bars = [_make_bar(i) for i in range(5)]
        issues = check_missing_bars(bars)
        assert issues == []


class TestCheckDuplicates:
    def test_detects_duplicate_event_time(self):
        """人为制造重复数据（同一 event_time 两条记录），应被检测到。"""
        bars = [_make_bar(0), _make_bar(1), _make_bar(1), _make_bar(2)]
        issues = check_duplicates(bars)
        assert len(issues) == 1
        assert issues[0].extra["duplicate_count"] == 2

    def test_no_duplicates(self):
        bars = [_make_bar(i) for i in range(3)]
        assert check_duplicates(bars) == []


class TestCheckOutOfOrder:
    def test_detects_out_of_order(self):
        bars = [_make_bar(0), _make_bar(2), _make_bar(1)]  # 乱序
        issues = check_out_of_order(bars)
        assert len(issues) == 1

    def test_sorted_input_has_no_issue(self):
        bars = [_make_bar(i) for i in range(3)]
        assert check_out_of_order(bars) == []


class TestCheckExtremeMoves:
    def test_detects_extreme_jump(self):
        bars = [_make_bar(0, close=100.0), _make_bar(1, close=130.0)]  # +30%
        issues = check_extreme_moves(bars, threshold=0.20)
        assert len(issues) == 1

    def test_normal_move_not_flagged(self):
        bars = [_make_bar(0, close=100.0), _make_bar(1, close=101.0)]  # +1%
        issues = check_extreme_moves(bars, threshold=0.20)
        assert issues == []


class TestCheckVolumeOutliers:
    def test_detects_volume_spike(self):
        bars = [_make_bar(i, volume=10.0) for i in range(5)] + [_make_bar(5, volume=500.0)]
        issues = check_volume_outliers(bars, multiplier=10.0)
        assert len(issues) == 1
        assert issues[0].extra["volume"] == 500.0


class TestRunQualityChecksIntegration:
    def test_combined_gap_and_duplicate_detection(self):
        """综合场景：缺口 + 重复同时存在，run_quality_checks 应全部捕获。"""
        bars = [
            _make_bar(0),
            _make_bar(1),
            _make_bar(1),  # 重复
            _make_bar(4),  # 跳过 2,3 -> 缺口
        ]
        summary = run_quality_checks("BTCUSDT", bars)

        assert summary.by_type("duplicate")
        assert summary.by_type("missing_gap")
        report = summary.to_report_dict()
        assert report["symbol"] == "BTCUSDT"
        assert report["total_issues"] >= 2

    def test_clean_data_produces_no_issues(self):
        bars = [_make_bar(i) for i in range(10)]
        summary = run_quality_checks("ETHUSDT", bars)
        assert summary.issue_count == 0


class TestApplyQualityFlags:
    def test_duplicate_records_get_flagged(self):
        bars = [_make_bar(0), _make_bar(1), _make_bar(1)]
        summary = run_quality_checks("BTCUSDT", bars)

        flagged = apply_quality_flags(bars, summary)

        duplicate_flagged = [r for r in flagged if r.event_time == bars[1].event_time]
        assert all(r.quality_flag == QualityFlag.DUPLICATE_RESOLVED for r in duplicate_flagged)

    def test_clean_records_keep_original_flag(self):
        bars = [_make_bar(i) for i in range(5)]
        summary = run_quality_checks("BTCUSDT", bars)

        flagged = apply_quality_flags(bars, summary)

        assert all(r.quality_flag == QualityFlag.OK for r in flagged)
