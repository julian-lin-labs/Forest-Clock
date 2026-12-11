"""
Phase 2 的三个最基础数学基线：买入持有 / 简单移动均线交叉 / 动量反转。

全部故意保持单一组固定参数、不做任何网格搜索或调参——它们的价值在于
"可解释、可复现、作为更复杂方法的下限对照"，不是追求收益最大化。
每个基线都只返回一个 Signal（HOLD/GO_LONG/GO_FLAT），具体撮合与成本结算
统一走 research.backtest.run_signal_backtest。
"""

from __future__ import annotations

from research.backtest import Signal
from research.data_access import OhlcvBar

# ---------------------------------------------------------------------------
# 基线一：买入持有（Buy & Hold）—— 作为"零信号"对照组
# ---------------------------------------------------------------------------


def buy_and_hold_signal(bars_so_far: list[OhlcvBar]) -> Signal:
    """第一根K线立即建多头仓位，之后一路持有不动，直到回测结束。"""
    if len(bars_so_far) == 1:
        return Signal.GO_LONG
    return Signal.HOLD


# ---------------------------------------------------------------------------
# 基线二：简单移动均线交叉（SMA Crossover）
# ---------------------------------------------------------------------------

DEFAULT_SMA_FAST_WINDOW = 20
DEFAULT_SMA_SLOW_WINDOW = 60


def _sma(values: list[float], window: int) -> float | None:
    if len(values) < window:
        return None
    return sum(values[-window:]) / window


def make_sma_crossover_signal(
    fast_window: int = DEFAULT_SMA_FAST_WINDOW,
    slow_window: int = DEFAULT_SMA_SLOW_WINDOW,
):
    """构造一个固定周期的 SMA 金叉/死叉信号函数。

    金叉（快线上穿慢线）时开多，死叉（快线下穿慢线）时平仓。固定使用
    20/60 分钟两个周期，不做参数搜索——这是本基线"可解释"的核心：
    任何人都能用这两个数字手算验证金叉死叉发生的时间点。
    """
    if fast_window >= slow_window:
        raise ValueError(
            f"fast_window ({fast_window}) 必须小于 slow_window ({slow_window})，"
            "否则'快线'和'慢线'的概念不成立。"
        )

    def signal_fn(bars_so_far: list[OhlcvBar]) -> Signal:
        closes = [b.close for b in bars_so_far]
        fast = _sma(closes, fast_window)
        slow = _sma(closes, slow_window)
        if fast is None or slow is None or len(closes) < slow_window + 1:
            return Signal.HOLD

        prev_closes = closes[:-1]
        prev_fast = _sma(prev_closes, fast_window)
        prev_slow = _sma(prev_closes, slow_window)
        if prev_fast is None or prev_slow is None:
            return Signal.HOLD

        golden_cross = prev_fast <= prev_slow and fast > slow
        death_cross = prev_fast >= prev_slow and fast < slow

        if golden_cross:
            return Signal.GO_LONG
        if death_cross:
            return Signal.GO_FLAT
        return Signal.HOLD

    return signal_fn


# 默认参数的现成信号函数，方便直接 import 使用。
sma_crossover_signal = make_sma_crossover_signal()


# ---------------------------------------------------------------------------
# 基线三：动量/反转（过去 N 分钟收益率符号）
# ---------------------------------------------------------------------------

DEFAULT_MOMENTUM_WINDOW_MINUTES = 30


def make_momentum_signal(window_minutes: int = DEFAULT_MOMENTUM_WINDOW_MINUTES):
    """构造一个固定窗口的动量信号函数：过去 N 分钟收益率为正则做多，为负则空仓。

    只做"趋势延续"假设（动量），不做反转方向的仓位（本基线不做空，
    Phase 2 持仓状态只有多头/空仓两态）。固定一组参数，不调参。
    """
    if window_minutes < 1:
        raise ValueError(f"window_minutes 必须 >= 1，收到：{window_minutes}")

    def signal_fn(bars_so_far: list[OhlcvBar]) -> Signal:
        if len(bars_so_far) <= window_minutes:
            return Signal.HOLD

        current_close = bars_so_far[-1].close
        past_close = bars_so_far[-1 - window_minutes].close
        if past_close == 0:
            return Signal.HOLD

        past_return = (current_close - past_close) / past_close
        if past_return > 0:
            return Signal.GO_LONG
        if past_return < 0:
            return Signal.GO_FLAT
        return Signal.HOLD

    return signal_fn


# 默认参数的现成信号函数，方便直接 import 使用。
momentum_signal = make_momentum_signal()
