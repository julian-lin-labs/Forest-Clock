"""
时间泄漏检查（Look-ahead Bias Check）测试骨架。

对应 docs/time_spec.md 第 4 节的要求：
    验证统一时间过滤函数在截止时间 t 查询时，不会返回任何
    available_at > t 的记录；且 available_at == t 的记录应被包含
    （边界闸门是 <=，不是 <）。

Phase 0 阶段：只用构造数据测试 src/common/time_utils.py 中的核心过滤函数，
不依赖任何真实采集或网络请求（符合"全程未使用任何 API Key"的验收标准）。
Phase 1 实现采集器后，应在本文件或新文件中追加针对真实管道的集成测试。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pytest

from common.time_utils import (
    NaiveDatetimeError,
    assert_no_lookahead,
    ensure_utc,
    filter_available_as_of,
)


@dataclass(frozen=True)
class FakeBar:
    """构造用于测试的最小 K 线记录：只保留本测试需要的字段。"""

    label: str
    available_at: datetime


def _utc(*args, **kwargs) -> datetime:
    """构造一个带 UTC 时区的 datetime，减少测试中的样板代码。"""
    return datetime(*args, tzinfo=timezone.utc, **kwargs)


class TestFilterAvailableAsOf:
    """核心时间过滤函数 filter_available_as_of 的行为验证。"""

    def test_excludes_future_records(self):
        """截止时间之后（available_at > t）的记录必须被排除——核心反前视偏差断言。"""
        cutoff = _utc(2026, 1, 1, 12, 0, 0)
        records = [
            FakeBar("past", _utc(2026, 1, 1, 11, 0, 0)),
            FakeBar("future", _utc(2026, 1, 1, 13, 0, 0)),
        ]

        result = filter_available_as_of(records, cutoff)

        labels = [r.label for r in result]
        assert "future" not in labels
        assert "past" in labels

    def test_boundary_equal_is_included(self):
        """边界条件：available_at == t 的记录应被包含（闸门是 <=，不是 <）。"""
        cutoff = _utc(2026, 1, 1, 12, 0, 0)
        records = [FakeBar("exact_boundary", _utc(2026, 1, 1, 12, 0, 0))]

        result = filter_available_as_of(records, cutoff)

        assert len(result) == 1
        assert result[0].label == "exact_boundary"

    def test_preserves_input_order(self):
        """过滤后保留记录的原始顺序，不做重排序（下游时序逻辑可能依赖顺序）。"""
        cutoff = _utc(2026, 1, 1, 12, 0, 0)
        records = [
            FakeBar("t1", _utc(2026, 1, 1, 10, 0, 0)),
            FakeBar("t2", _utc(2026, 1, 1, 9, 0, 0)),
            FakeBar("t3", _utc(2026, 1, 1, 11, 0, 0)),
        ]

        result = filter_available_as_of(records, cutoff)

        assert [r.label for r in result] == ["t1", "t2", "t3"]

    def test_empty_input_returns_empty(self):
        """空输入应返回空列表，不抛异常。"""
        cutoff = _utc(2026, 1, 1, 12, 0, 0)

        result = filter_available_as_of([], cutoff)

        assert result == []

    def test_dict_records_via_custom_getter(self):
        """支持 dict 形式的记录（真实数据管道中常见），通过自定义 getter 取字段。"""
        cutoff = _utc(2026, 1, 1, 12, 0, 0)
        records = [
            {"symbol": "BTCUSDT", "available_at": _utc(2026, 1, 1, 11, 59, 59)},
            {"symbol": "ETHUSDT", "available_at": _utc(2026, 1, 1, 12, 0, 1)},
        ]

        result = filter_available_as_of(
            records, cutoff, available_at_getter=lambda r: r["available_at"]
        )

        assert len(result) == 1
        assert result[0]["symbol"] == "BTCUSDT"

    def test_naive_cutoff_raises(self):
        """截止时间若缺少时区信息（裸时间），必须拒绝而不是静默按本地时区猜测。"""
        naive_cutoff = datetime(2026, 1, 1, 12, 0, 0)  # 无 tzinfo

        with pytest.raises(NaiveDatetimeError):
            filter_available_as_of([], naive_cutoff)

    def test_naive_record_available_at_raises(self):
        """记录本身的 available_at 若缺少时区信息，同样必须拒绝。"""
        cutoff = _utc(2026, 1, 1, 12, 0, 0)
        naive_record = FakeBar("bad", datetime(2026, 1, 1, 11, 0, 0))

        with pytest.raises(NaiveDatetimeError):
            filter_available_as_of([naive_record], cutoff)


class TestAssertNoLookahead:
    """防御性断言函数 assert_no_lookahead 的行为验证。"""

    def test_passes_when_no_violation(self):
        """全部记录都满足 available_at <= t 时，不应抛出任何异常。"""
        cutoff = _utc(2026, 1, 1, 12, 0, 0)
        records = [
            FakeBar("a", _utc(2026, 1, 1, 10, 0, 0)),
            FakeBar("b", _utc(2026, 1, 1, 12, 0, 0)),
        ]

        assert_no_lookahead(records, cutoff)  # 不应抛出

    def test_raises_on_violation(self):
        """存在 available_at > t 的记录时必须抛出 AssertionError。"""
        cutoff = _utc(2026, 1, 1, 12, 0, 0)
        records = [FakeBar("leaked_future", _utc(2026, 1, 1, 12, 0, 1))]

        with pytest.raises(AssertionError):
            assert_no_lookahead(records, cutoff)


class TestEnsureUtc:
    """时区工具函数 ensure_utc 的行为验证。"""

    def test_converts_non_utc_timezone_to_utc(self):
        """非 UTC 但带时区的时间，应被正确换算为等价的 UTC 时刻。"""
        plus_eight = timezone(timedelta(hours=8))
        dt = datetime(2026, 1, 1, 20, 0, 0, tzinfo=plus_eight)

        result = ensure_utc(dt)

        assert result == _utc(2026, 1, 1, 12, 0, 0)

    def test_naive_datetime_raises(self):
        """裸时间必须拒绝。"""
        with pytest.raises(NaiveDatetimeError):
            ensure_utc(datetime(2026, 1, 1, 12, 0, 0))
