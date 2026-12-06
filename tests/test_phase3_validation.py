"""
Phase 3 验证模块测试：滚动窗口切分、统计检验（二项/t检验/一致性）、
跨品种对比、滚动验证实验记录生成。

另含一项端到端回归测试（见 TestDataAccessTimezoneRegression）：验证从真实
DuckDB 查询加载的时间字段带有 UTC 时区，可以安全传入 bars_as_of/PIT 过滤。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from common.schema import AssetClass, CryptoOhlcv1m, QualityFlag
from research.backtest import Signal
from research.baselines import buy_and_hold_signal
from research.costs import CostAssumptions
from research.data_access import FundingPayment, OhlcvBar, bars_as_of, load_ohlcv_bars_for_backtest
from storage.layered_storage import StorageLayer
from research.experiment_record import ExperimentContext, write_validation_experiment_record
from research.stats import (
    binomial_win_rate_test,
    one_sample_t_test,
    subinterval_consistency,
)
from research.validation import (
    CrossSymbolComparison,
    SubintervalWindow,
    build_rolling_windows,
    compare_across_symbols,
    run_rolling_validation,
)


def _utc(*args, **kwargs) -> datetime:
    return datetime(*args, tzinfo=timezone.utc, **kwargs)


def _make_raw_bar(minute_offset: int, close: float, ingested_at: datetime) -> CryptoOhlcv1m:
    base = _utc(2026, 12, 2, 0, 0, 0)
    et = base + timedelta(minutes=minute_offset)
    return CryptoOhlcv1m(
        event_time=et, exchange_time=et, received_at=et, available_at=et,
        ingested_at=ingested_at, asset_class=AssetClass.CRYPTO, symbol="BTCUSDT",
        source="binance_public", open=close, high=close, low=close, close=close,
        volume=1.0, quote_volume=close, trade_count=1, quality_flag=QualityFlag.OK,
    )


class TestDataAccessTimezoneRegression:
    """回归测试：2026-12-06 Phase 3 验收时发现，从真实 DuckDB 查询加载的 K 线
    时间字段是裸时间（无 tzinfo），传入 bars_as_of 时会被 ensure_utc 拒绝。
    Phase 2 从未暴露这个问题是因为 run_signal_backtest 本身不做时区校验调用；
    Phase 3 的 run_rolling_validation 是第一个真正触发 bars_as_of 的调用路径。
    """

    def test_loaded_bars_have_utc_timezone_and_pass_bars_as_of(self, tmp_path):
        storage = StorageLayer(data_root=str(tmp_path))
        raw_bars = [_make_raw_bar(i, 100.0 + i, ingested_at=_utc(2026, 12, 2, 0, 5, 0)) for i in range(5)]
        storage.write_raw_ohlcv(raw_bars)
        storage.materialize_clean_ohlcv("BTCUSDT", "2026-12-02")

        as_of_end = _utc(2026, 12, 2, 0, 4, 0)
        bars = load_ohlcv_bars_for_backtest(storage, "BTCUSDT", as_of_end)

        assert len(bars) == 5
        for bar in bars:
            assert bar.event_time.tzinfo is not None, "event_time 必须带时区，否则 bars_as_of 会报 NaiveDatetimeError"
            assert bar.available_at.tzinfo is not None

        # 端到端验证：不应抛出 NaiveDatetimeError（这正是 Phase 3 验收时的真实崩溃点）。
        cutoff = as_of_end - timedelta(hours=24)  # 模拟滚动窗口的某个子区间边界
        visible = bars_as_of(bars, as_of_end)
        assert len(visible) == 5


def _make_bar(minute_offset: int, close: float, open_: float | None = None, base=None) -> OhlcvBar:
    base = base or _utc(2026, 12, 2, 0, 0, 0)
    et = base + timedelta(minutes=minute_offset)
    return OhlcvBar(
        event_time=et, available_at=et,
        open=open_ if open_ is not None else close,
        high=close, low=close, close=close, volume=1.0,
    )


# ---------------------------------------------------------------------------
# test_rolling_window_split_boundaries
# ---------------------------------------------------------------------------


class TestRollingWindowSplitBoundaries:
    """固定窗口切分：边界正确、不重叠、覆盖完整区间。"""

    def test_split_boundaries_do_not_overlap_and_cover_full_range(self):
        start = _utc(2026, 12, 2, 11, 58, 59)
        end = _utc(2026, 12, 6, 6, 40, 59)
        windows = build_rolling_windows(start, end, timedelta(hours=24))

        assert len(windows) == 4
        # 不重叠：每个窗口的 start 等于前一个窗口的 end。
        for i in range(1, len(windows)):
            assert windows[i].start == windows[i - 1].end
        # 完整覆盖。
        assert windows[0].start == start
        assert windows[-1].end == end

    def test_last_window_may_be_shorter_than_full_window(self):
        start = _utc(2026, 12, 2, 0, 0, 0)
        end = start + timedelta(hours=30)  # 1.25 个 24h 窗口
        windows = build_rolling_windows(start, end, timedelta(hours=24))

        assert len(windows) == 2
        assert windows[0].end - windows[0].start == timedelta(hours=24)
        assert windows[1].end - windows[1].start == timedelta(hours=6)

    def test_end_equal_start_returns_empty(self):
        t = _utc(2026, 12, 2, 0, 0, 0)
        assert build_rolling_windows(t, t, timedelta(hours=24)) == []

    def test_end_before_start_returns_empty(self):
        start = _utc(2026, 12, 2, 0, 0, 0)
        end = start - timedelta(hours=1)
        assert build_rolling_windows(start, end, timedelta(hours=24)) == []

    def test_non_positive_window_raises(self):
        start = _utc(2026, 12, 2, 0, 0, 0)
        end = start + timedelta(hours=24)
        with pytest.raises(ValueError):
            build_rolling_windows(start, end, timedelta(hours=0))


# ---------------------------------------------------------------------------
# test_rolling_window_split_pit_safe
# ---------------------------------------------------------------------------


class TestRollingWindowSplitPitSafe:
    """每个子区间内的数据必须满足 PIT 约束（available_at <= 该子区间end）。"""

    def test_subinterval_bars_respect_available_at_boundary(self):
        base = _utc(2026, 12, 2, 0, 0, 0)
        bars = [_make_bar(i, 100.0 + i, base=base) for i in range(2880)]  # 2天数据

        result = run_rolling_validation(
            symbol="BTCUSDT", baseline_name="buy_and_hold", bars=bars,
            funding_payments=[], signal_fn=buy_and_hold_signal,
            assumptions=CostAssumptions(), window=timedelta(hours=24),
        )

        for sub in result.subinterval_results:
            window_bars = sub.backtest_result.trades  # 通过交易的 entry/exit_time 间接验证
            for trade in window_bars:
                assert trade.entry_time <= sub.window.end
                assert trade.exit_time <= sub.window.end


# ---------------------------------------------------------------------------
# test_binomial_z_score_known_values
# ---------------------------------------------------------------------------


class TestBinomialZScoreKnownValues:
    """用手算的已知输入验证二项 z 值计算结果。"""

    def test_known_case_n100_w60(self):
        # win_rate=0.6, se=sqrt(0.25/100)=0.05, z=(0.6-0.5)/0.05=2.0
        result = binomial_win_rate_test(100, 60)
        assert result.z_score == pytest.approx(2.0)
        assert result.is_significant_05 is True

    def test_known_case_n100_w50_not_significant(self):
        # win_rate=0.5, z=0
        result = binomial_win_rate_test(100, 50)
        assert result.z_score == pytest.approx(0.0)
        assert result.is_significant_05 is False

    def test_zero_trades_returns_none_not_exception(self):
        result = binomial_win_rate_test(0, 0)
        assert result.z_score is None
        assert result.is_significant_05 is False
        assert "无交易" in result.note

    def test_invalid_wins_raises(self):
        with pytest.raises(ValueError):
            binomial_win_rate_test(10, 20)  # wins > trades
        with pytest.raises(ValueError):
            binomial_win_rate_test(-1, 0)


# ---------------------------------------------------------------------------
# test_t_statistic_known_values
# ---------------------------------------------------------------------------


class TestTStatisticKnownValues:
    """用手算的已知收益率序列验证 t 统计量计算结果。"""

    def test_known_case_1_to_10(self):
        data = [float(x) for x in range(1, 11)]  # mean=5.5
        result = one_sample_t_test(data)

        assert result.mean == pytest.approx(5.5)
        # 手算：std≈3.0277，se=std/sqrt(10)，t=mean/se≈5.7446
        assert result.t_statistic == pytest.approx(5.7446, abs=0.001)
        assert result.is_significant_05 is True

    def test_empty_list_returns_none_not_exception(self):
        result = one_sample_t_test([])
        assert result.t_statistic is None
        assert "不足" in result.note

    def test_single_value_returns_none_not_exception(self):
        """n=1 时自由度为 0，样本标准差无定义——边界处理要求 1。"""
        result = one_sample_t_test([3.0])
        assert result.t_statistic is None
        assert "不足" in result.note

    def test_zero_variance_returns_none_not_zero_division_error(self):
        """全部观测值相同（std=0），不应抛 ZeroDivisionError——边界处理要求 1。"""
        result = one_sample_t_test([5.0, 5.0, 5.0, 5.0])
        assert result.t_statistic is None
        assert result.std == 0.0
        assert "标准差为 0" in result.note

    def test_all_zero_returns_results_without_exception(self):
        """全部收益率恰好为 0（也是 std=0 的特例），同样不应抛异常。"""
        result = one_sample_t_test([0.0, 0.0, 0.0])
        assert result.t_statistic is None
        assert result.mean == 0.0


# ---------------------------------------------------------------------------
# test_subinterval_consistency_ratio
# ---------------------------------------------------------------------------


class TestSubintervalConsistencyRatio:
    """验证"净收益为正占比"的统计口径正确（边界：全正/全负/各半）。"""

    def test_all_positive(self):
        result = subinterval_consistency([1.0, 2.0, 3.0])
        assert result.positive_ratio == pytest.approx(1.0)
        assert result.is_consistent is True

    def test_all_negative(self):
        result = subinterval_consistency([-1.0, -2.0, -3.0])
        assert result.positive_ratio == pytest.approx(0.0)
        assert result.is_consistent is False

    def test_half_positive_half_negative(self):
        result = subinterval_consistency([1.0, -1.0, 2.0, -2.0])
        assert result.positive_ratio == pytest.approx(0.5)
        # 默认阈值 0.4，0.5 >= 0.4 应判定为一致
        assert result.is_consistent is True

    def test_zero_pnl_not_counted_as_positive(self):
        """净收益恰好为 0 既不是正也不是负，不应计入 n_positive。"""
        result = subinterval_consistency([0.0, 1.0, -1.0])
        assert result.n_positive == 1

    def test_empty_list_returns_none_not_exception(self):
        """边界处理要求 1：无子区间数据时不应除零异常。"""
        result = subinterval_consistency([])
        assert result.positive_ratio is None
        assert result.is_consistent is False
        assert "无子区间数据" in result.note

    def test_custom_threshold(self):
        result = subinterval_consistency([1.0, -1.0, -2.0], consistency_threshold=0.5)
        assert result.positive_ratio == pytest.approx(1 / 3)
        assert result.is_consistent is False


# ---------------------------------------------------------------------------
# test_cross_symbol_comparison_output_shape
# ---------------------------------------------------------------------------


class TestCrossSymbolComparisonOutputShape:
    """验证跨品种对比结果结构完整（两个品种、三个基线都有对应条目）。"""

    def test_comparison_contains_both_symbols(self):
        base = _utc(2026, 12, 2, 0, 0, 0)
        bars_btc = [_make_bar(i, 100.0 + i, base=base) for i in range(1500)]
        bars_eth = [_make_bar(i, 50.0 + i * 0.5, base=base) for i in range(1500)]

        result_btc = run_rolling_validation(
            symbol="BTCUSDT", baseline_name="buy_and_hold", bars=bars_btc,
            funding_payments=[], signal_fn=buy_and_hold_signal,
            assumptions=CostAssumptions(), window=timedelta(hours=24),
        )
        result_eth = run_rolling_validation(
            symbol="ETHUSDT", baseline_name="buy_and_hold", bars=bars_eth,
            funding_payments=[], signal_fn=buy_and_hold_signal,
            assumptions=CostAssumptions(), window=timedelta(hours=24),
        )

        comparison = compare_across_symbols(
            "buy_and_hold", {"BTCUSDT": result_btc, "ETHUSDT": result_eth}
        )

        assert isinstance(comparison, CrossSymbolComparison)
        assert "BTCUSDT" in comparison.results_by_symbol
        assert "ETHUSDT" in comparison.results_by_symbol
        ranked = comparison.ranked_by_total_net_pnl()
        assert len(ranked) == 2
        assert {s for s, _ in ranked} == {"BTCUSDT", "ETHUSDT"}


# ---------------------------------------------------------------------------
# test_validation_experiment_record_written
# ---------------------------------------------------------------------------


class TestValidationExperimentRecordWritten:
    """验证跑完一次滚动验证后生成的实验记录包含切分方法与显著性检验结果字段。"""

    def test_record_contains_split_method_and_significance_results(self, tmp_path):
        base = _utc(2026, 12, 2, 0, 0, 0)
        bars = [_make_bar(i, 100.0 + (i % 50), base=base) for i in range(2880)]

        result = run_rolling_validation(
            symbol="BTCUSDT", baseline_name="buy_and_hold", bars=bars,
            funding_payments=[], signal_fn=buy_and_hold_signal,
            assumptions=CostAssumptions(), window=timedelta(hours=24),
        )

        context = ExperimentContext(
            experiment_id="EXP-PHASE3-TEST-01", executed_by="pytest",
            experiment_type="滚动验证", phase="Phase 3", data_symbol="BTCUSDT",
            data_time_range="test range", config_path="configs/cost_defaults.yaml",
        )

        file_path = write_validation_experiment_record(
            context, result, goal="测试滚动验证记录生成",
            window_description="固定24小时窗口滚动切分",
            short_topic="unit_test_validation",
            experiments_dir=str(tmp_path / "experiments"),
        )

        content = open(file_path, encoding="utf-8").read()
        assert "固定24小时窗口滚动切分" in content
        assert "胜率二项检验" in content
        assert "收益率单样本t检验" in content
        assert "子区间一致性" in content
        assert "子区间明细" in content

    def test_empty_bars_does_not_crash_record_generation(self, tmp_path):
        """边界处理要求 1：无交易/无数据时仍能正常生成记录（统计字段显示"无法检验"而非报错）。"""
        result = run_rolling_validation(
            symbol="BTCUSDT", baseline_name="buy_and_hold", bars=[],
            funding_payments=[], signal_fn=buy_and_hold_signal,
            assumptions=CostAssumptions(), window=timedelta(hours=24),
        )

        context = ExperimentContext(
            experiment_id="EXP-PHASE3-TEST-02", executed_by="pytest",
            experiment_type="滚动验证", phase="Phase 3", data_symbol="BTCUSDT",
            data_time_range="empty", config_path="configs/cost_defaults.yaml",
        )

        file_path = write_validation_experiment_record(
            context, result, goal="空数据边界测试",
            window_description="固定24小时窗口滚动切分",
            short_topic="unit_test_empty",
            experiments_dir=str(tmp_path / "experiments"),
        )

        assert file_path  # 不抛异常即为通过


# ---------------------------------------------------------------------------
# 补充：SubintervalWindow 与 net_return_rate 的边界场景
# ---------------------------------------------------------------------------


class TestSubintervalResultNetReturnRate:
    """净收益率计算的边界场景（无交易时不除零）。"""

    def test_no_trades_returns_zero_not_exception(self):
        from research.backtest import BacktestResult
        from research.validation import SubintervalResult

        empty_result = BacktestResult(
            symbol="BTCUSDT", baseline_name="test", trades=[], assumptions=CostAssumptions()
        )
        sub = SubintervalResult(
            window=SubintervalWindow(start=_utc(2026, 12, 2, 0, 0, 0), end=_utc(2026, 12, 3, 0, 0, 0)),
            backtest_result=empty_result,
        )

        assert sub.net_return_rate == 0.0
