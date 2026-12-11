"""
Phase 3 验证模块：固定窗口滚动切分、跨品种对比、整合统计检验与实验记录。

设计原则（延续 Phase 2）：不新建回测引擎，复用 research.backtest.run_signal_backtest
作为每个子区间的回测执行器；不自己写时间过滤 SQL，复用 research.data_access 的
PIT 安全读取；成本假设全区间统一，不为单个子区间定制参数。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from research.backtest import BacktestResult, run_signal_backtest
from research.costs import CostAssumptions
from research.data_access import FundingPayment, OhlcvBar, bars_as_of, funding_payments_as_of
from research.stats import (
    BinomialTestResult,
    SubintervalConsistencyResult,
    TTestResult,
    binomial_win_rate_test,
    one_sample_t_test,
    subinterval_consistency,
)


@dataclass(frozen=True)
class SubintervalWindow:
    """一个滚动子区间的时间边界（可复现性要求：必须能完整还原切分方式）。"""

    start: datetime
    end: datetime  # 该子区间的 as_of_end，即该子区间内所有数据的 PIT 截止时间


def build_rolling_windows(
    data_start: datetime,
    data_end: datetime,
    window: timedelta,
) -> list[SubintervalWindow]:
    """按固定窗口长度把 [data_start, data_end] 切分成若干不重叠的子区间。

    最后一个子区间若不足一个完整 window，仍会保留（截止到 data_end），
    不会因为"凑不满一个窗口"而丢弃末尾数据——这与 PIT 读取层"不读入任何
    理论上未来才可见的行"的原则一致：只截断到 data_end，不凭空延伸。

    Args:
        data_start: 整个可用数据区间的起点。
        data_end: 整个可用数据区间的终点（即最终的 as_of_end 上限）。
        window: 每个子区间的固定长度（如 timedelta(hours=24)）。

    Returns:
        按时间升序排列的子区间列表，边界不重叠、完整覆盖
        [data_start, data_end]（最后一段可能短于 window）。
    """
    if window.total_seconds() <= 0:
        raise ValueError(f"window 必须为正时长，收到：{window}")
    if data_end <= data_start:
        return []

    windows: list[SubintervalWindow] = []
    cursor = data_start
    while cursor < data_end:
        window_end = min(cursor + window, data_end)
        windows.append(SubintervalWindow(start=cursor, end=window_end))
        cursor = window_end
    return windows


@dataclass
class SubintervalResult:
    """一个子区间的回测结果 + 该子区间的时间边界（供实验记录可复现地还原）。"""

    window: SubintervalWindow
    backtest_result: BacktestResult

    @property
    def net_return_rate(self) -> float:
        """净收益率 = 净收益 / 初始名义金额（第一笔交易的开仓价）。

        没有任何交易时（trade_count=0）返回 0.0，不抛除零异常
        （边界处理要求 1）。
        """
        if self.backtest_result.trade_count == 0:
            return 0.0
        first_entry_price = self.backtest_result.trades[0].entry_price
        if first_entry_price == 0:
            return 0.0
        return self.backtest_result.total_net_pnl / first_entry_price


@dataclass
class RollingValidationResult:
    """一次完整的滚动验证结果：多个子区间 + 整合后的统计检验。"""

    symbol: str
    baseline_name: str
    subinterval_results: list[SubintervalResult]
    win_rate_test: BinomialTestResult
    return_t_test: TTestResult
    consistency: SubintervalConsistencyResult

    @property
    def total_trades(self) -> int:
        return sum(r.backtest_result.trade_count for r in self.subinterval_results)

    @property
    def total_net_pnl(self) -> float:
        return sum(r.backtest_result.total_net_pnl for r in self.subinterval_results)


def run_rolling_validation(
    *,
    symbol: str,
    baseline_name: str,
    bars: list[OhlcvBar],
    funding_payments: list[FundingPayment],
    signal_fn,
    assumptions: CostAssumptions,
    window: timedelta,
) -> RollingValidationResult:
    """对一个 symbol + 基线组合，在已加载到内存的全区间数据上做固定窗口滚动验证。

    Args:
        bars: 已按 data_access.load_ohlcv_bars_for_backtest 加载到内存的全区间
            K 线（必须已经是 PIT 安全的，即 available_at <= 区间右端点）。
        funding_payments: 同理，已加载到内存的全区间资金费率记录。
        window: 每个子区间的固定长度。
        其余参数同 run_signal_backtest。

    Returns:
        RollingValidationResult，包含每个子区间的独立回测结果，以及基于
        全部子区间净收益汇总出的胜率检验、t 检验、一致性占比。

    边界处理（要求 1）：bars 为空或少于 2 根时，返回空的子区间列表，
    三项统计检验均走各自的"样本量不足"分支，不抛异常。
    """
    if len(bars) < 2:
        empty_win_rate = binomial_win_rate_test(0, 0)
        empty_t_test = one_sample_t_test([])
        empty_consistency = subinterval_consistency([])
        return RollingValidationResult(
            symbol=symbol, baseline_name=baseline_name, subinterval_results=[],
            win_rate_test=empty_win_rate, return_t_test=empty_t_test,
            consistency=empty_consistency,
        )

    data_start = bars[0].event_time
    data_end = bars[-1].event_time
    windows = build_rolling_windows(data_start, data_end, window)

    subinterval_results: list[SubintervalResult] = []
    for w in windows:
        # 每个子区间独立做一次 PIT 过滤 + assert_no_lookahead（复用 data_access
        # 的断言函数，不因为 bars 本身已经是全区间 PIT 安全数据就跳过二次校验）。
        window_bars_all = bars_as_of(bars, w.end)
        window_bars = [b for b in window_bars_all if b.event_time >= w.start]
        window_funding_all = funding_payments_as_of(funding_payments, w.end)
        window_funding = [f for f in window_funding_all if f.event_time >= w.start]

        result = run_signal_backtest(
            symbol=symbol,
            baseline_name=baseline_name,
            bars=window_bars,
            funding_payments=window_funding,
            signal_fn=signal_fn,
            assumptions=assumptions,
        )
        subinterval_results.append(SubintervalResult(window=w, backtest_result=result))

    total_wins = sum(
        1 for r in subinterval_results for t in r.backtest_result.trades
        if t.net_pnl(assumptions) > 0
    )
    total_trades = sum(r.backtest_result.trade_count for r in subinterval_results)
    win_rate_test = binomial_win_rate_test(total_trades, total_wins)

    return_rates = [r.net_return_rate for r in subinterval_results]
    return_t_test = one_sample_t_test(return_rates)

    net_pnls = [r.backtest_result.total_net_pnl for r in subinterval_results]
    consistency = subinterval_consistency(net_pnls)

    return RollingValidationResult(
        symbol=symbol, baseline_name=baseline_name,
        subinterval_results=subinterval_results,
        win_rate_test=win_rate_test, return_t_test=return_t_test,
        consistency=consistency,
    )


@dataclass(frozen=True)
class CrossSymbolComparison:
    """跨品种对比：同一基线在不同品种上的滚动验证结果汇总对比。"""

    baseline_name: str
    results_by_symbol: dict[str, RollingValidationResult] = field(default_factory=dict)

    def ranked_by_total_net_pnl(self) -> list[tuple[str, float]]:
        """按总净收益从高到低排序的 (symbol, net_pnl) 列表。"""
        return sorted(
            ((symbol, r.total_net_pnl) for symbol, r in self.results_by_symbol.items()),
            key=lambda pair: pair[1],
            reverse=True,
        )


def compare_across_symbols(
    baseline_name: str,
    results_by_symbol: dict[str, RollingValidationResult],
) -> CrossSymbolComparison:
    """把同一基线在多个品种上的 RollingValidationResult 组装成跨品种对比结构。"""
    return CrossSymbolComparison(baseline_name=baseline_name, results_by_symbol=results_by_symbol)
