"""
Phase 2 数学基线的共享回测骨架：信号 -> 下一根K线开盘价成交 -> 扣四项成本。

三个基线（buy_and_hold / sma_crossover / momentum_reversal）共享这一套撮合与
成本结算逻辑，只有"信号生成"这一步不同。这避免每个基线重复实现同一套容易出错的
撮合规则，也让"信号在 K 线 i 产生、成交价用 K 线 i+1 的开盘价"这条防未来数据
泄漏的铁律只有一处实现。

持仓状态只有两态：多头（position=1）或空仓（position=0），不加杠杆、不做
仓位管理——保持 Phase 2 的"最简单可读"范围（不是不加仓位管理的能力，而是这个
阶段故意不做，交给后续阶段）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from research.costs import CostAssumptions, funding_cost, trade_cost
from research.data_access import FundingPayment, OhlcvBar


class Signal(Enum):
    """某个时间步的交易信号：HOLD 表示维持当前状态不动，GO_LONG/GO_FLAT 表示切换。"""

    HOLD = "hold"
    GO_LONG = "go_long"
    GO_FLAT = "go_flat"


@dataclass
class Trade:
    """一次完整的开仓-平仓记录（用于结果汇总与单元测试断言）。"""

    entry_time: datetime
    entry_price: float
    exit_time: datetime
    exit_price: float
    funding_payments: list[float] = field(default_factory=list)

    @property
    def gross_pnl(self) -> float:
        """未扣成本的毛收益（名义金额为 1 单位基础资产时的价格差）。"""
        return self.exit_price - self.entry_price

    def net_pnl(self, assumptions: CostAssumptions) -> float:
        """扣除开仓/平仓手续费+点差+滑点+资金费率后的净收益。"""
        entry_cost = trade_cost(self.entry_price, assumptions)
        exit_cost = trade_cost(self.exit_price, assumptions)
        funding_total = sum(self.funding_payments)
        return self.gross_pnl - entry_cost - exit_cost - funding_total


@dataclass
class BacktestResult:
    """一次基线回测的完整结果。"""

    symbol: str
    baseline_name: str
    trades: list[Trade]
    assumptions: CostAssumptions

    @property
    def total_net_pnl(self) -> float:
        return sum(t.net_pnl(self.assumptions) for t in self.trades)

    @property
    def total_gross_pnl(self) -> float:
        return sum(t.gross_pnl for t in self.trades)

    @property
    def total_cost(self) -> float:
        return self.total_gross_pnl - self.total_net_pnl

    @property
    def trade_count(self) -> int:
        return len(self.trades)


def run_signal_backtest(
    *,
    symbol: str,
    baseline_name: str,
    bars: list[OhlcvBar],
    funding_payments: list[FundingPayment],
    signal_fn,
    assumptions: CostAssumptions,
) -> BacktestResult:
    """按"信号 -> 下一根K线开盘价成交"的规则跑一次回测。

    Args:
        symbol: 交易对名称，仅用于结果标注。
        baseline_name: 基线名称，仅用于结果标注。
        bars: 按 event_time 升序排列的 K 线列表（通常是
            data_access.load_ohlcv_bars_for_backtest 的结果，已满足 PIT 约束）。
        funding_payments: 按 event_time 升序排列的资金费率结算记录。
        signal_fn: 签名为 `(bars_so_far: list[OhlcvBar]) -> Signal` 的函数。
            bars_so_far 是从序列开头到当前 K 线（包含当前）的切片，signal_fn
            只能看到这个切片，天然不可能看到未来的 K 线——这是除了"下一根
            开盘价成交"规则之外的第二层防未来数据泄漏保护。
        assumptions: 成本假设参数集合（仅用于资金费率结算的名义金额计算，
            实际成本扣除发生在 Trade.net_pnl，此处只是把资金费现金流归集
            到正确的持仓区间）。

    Returns:
        BacktestResult，包含全部已完成的 Trade（如果回测结束时仍持有多头
        仓位，会在最后一根K线强制平仓结算，避免"悬空持仓不计入结果"的误导）。
    """
    if len(bars) < 2:
        return BacktestResult(symbol=symbol, baseline_name=baseline_name, trades=[], assumptions=assumptions)

    position = 0  # 0 = 空仓，1 = 多头
    entry_time: datetime | None = None
    entry_price: float | None = None
    pending_funding: list[float] = []
    trades: list[Trade] = []

    funding_idx = 0

    for i in range(len(bars) - 1):
        bars_so_far = bars[: i + 1]
        signal = signal_fn(bars_so_far)
        next_bar = bars[i + 1]

        # 持仓期间按结算时点逐笔计提资金费率（只在有多头仓位时计提）。
        while funding_idx < len(funding_payments) and funding_payments[funding_idx].event_time <= bars[i].event_time:
            fp = funding_payments[funding_idx]
            funding_idx += 1
            if position == 1:
                pending_funding.append(
                    funding_cost(entry_price, fp.funding_rate, is_long=True)
                )

        if signal == Signal.GO_LONG and position == 0:
            position = 1
            entry_time = next_bar.event_time
            entry_price = next_bar.open
            pending_funding = []
        elif signal == Signal.GO_FLAT and position == 1:
            exit_time = next_bar.event_time
            exit_price = next_bar.open
            trades.append(
                Trade(
                    entry_time=entry_time,
                    entry_price=entry_price,
                    exit_time=exit_time,
                    exit_price=exit_price,
                    funding_payments=list(pending_funding),
                )
            )
            position = 0
            entry_time = None
            entry_price = None
            pending_funding = []
        # Signal.HOLD：不改变持仓状态，继续累积资金费率。

    # 回测结束时仍持有仓位，用最后一根K线收盘价强制平仓，避免悬空持仓不计入结果。
    if position == 1:
        last_bar = bars[-1]
        trades.append(
            Trade(
                entry_time=entry_time,
                entry_price=entry_price,
                exit_time=last_bar.event_time,
                exit_price=last_bar.close,
                funding_payments=list(pending_funding),
            )
        )

    return BacktestResult(symbol=symbol, baseline_name=baseline_name, trades=trades, assumptions=assumptions)
