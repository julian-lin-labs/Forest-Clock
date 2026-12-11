"""跨市场环境验证（原则 4）：按行情状态（趋势/震荡/高波动/低波动）分段评估策略表现。

设计原则
- **PIT 安全**：每一根 K 线的行情状态只用该点及之前的已收盘数据判定，不使用未来信息。
- **不新建回测引擎**：复用 research.backtest.run_signal_backtest，只负责"分段 + 归类 + 汇总"。
- **可复现**：状态判定参数（回看根数、波动分位阈值）显式传入并可记录。

行情状态定义（两个维度，均为滚动窗口，不含未来）：
- 波动维度：滚动日收益率标准差，> 阈值 → 高波动；否则低波动。
- 趋势维度：滚动窗口内 |净涨跌| / 区间总振幅（效率比 Efficiency Ratio），
  ≥ 阈值 → 趋势（方向明确）；否则震荡（来回拉锯）。

默认给出 4 类：trend_high_vol / trend_low_vol / range_high_vol / range_low_vol，
便于观察"策略是否只在某种环境下有效"（跨市场环境稳定性）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import timedelta

from research.data_access import OhlcvBar

REGIMES = ("trend_high_vol", "trend_low_vol", "range_high_vol", "range_low_vol")


@dataclass(frozen=True)
class RegimeConfig:
    """行情状态判定参数（显式可复现）。

    默认阈值按 BTC 1m 数据实测分位标定（2026-12-10，5211 根）：
    - 60 根滚动收益率 std：p75≈0.0025 → 高波动取该值（约 1/4 时间为高波动）
    - 240 根效率比：p75≈0.10 → 趋势取该值（约 1/4 时间为趋势）
    这样四类状态都能落到有意义的样本量，而不是几乎全归一类。
    """
    vol_window_bars: int = 60           # 波动率回看根数（1m K 线，60≈1小时）
    trend_window_bars: int = 240        # 趋势效率比回看根数（240≈4小时）
    vol_high_threshold: float = 0.0025  # 滚动收益率标准差阈值（>此为高波动；按 1m 数据 p75 标定）
    efficiency_threshold: float = 0.10  # 效率比阈值（≥此为趋势；按 1m 数据 p75 标定）


def _rolling_std_returns(closes: list[float], i: int, window: int) -> float | None:
    if i < window:
        return None
    seg = closes[i - window: i + 1]
    rets = [math.log(seg[j] / seg[j - 1]) for j in range(1, len(seg)) if seg[j - 1] > 0]
    if len(rets) < 2:
        return None
    m = sum(rets) / len(rets)
    return math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1))


def _efficiency_ratio(closes: list[float], i: int, window: int) -> float | None:
    """净变动绝对值 / 路径总长（0=完全拉锯，1=单边直上直下）。"""
    if i < window:
        return None
    seg = closes[i - window: i + 1]
    net = abs(seg[-1] - seg[0])
    path = sum(abs(seg[j] - seg[j - 1]) for j in range(1, len(seg)))
    if path <= 0:
        return None
    return net / path


def _classify_with_closes(closes: list[float], i: int, cfg: RegimeConfig) -> str | None:
    """用已算好的 closes 列表判定第 i 根的状态（只看 closes[:i+1]，PIT 安全）。

    classify_regime_at 与 segment_bars_by_regime 共用这一份判定逻辑，避免两处
    分类规则漂移；后者可预先算好 closes 把总复杂度从 O(n²) 降到 O(n·window)。
    """
    std = _rolling_std_returns(closes, i, cfg.vol_window_bars)
    er = _efficiency_ratio(closes, i, cfg.trend_window_bars)
    if std is None or er is None:
        return None
    high_vol = std > cfg.vol_high_threshold
    trend = er >= cfg.efficiency_threshold
    if trend and high_vol:
        return "trend_high_vol"
    if trend and not high_vol:
        return "trend_low_vol"
    if (not trend) and high_vol:
        return "range_high_vol"
    return "range_low_vol"


def classify_regime_at(bars: list[OhlcvBar], i: int, cfg: RegimeConfig | None = None) -> str | None:
    """判定第 i 根 K 线收盘时刻的行情状态。数据不足返回 None。只用 bars[:i+1]（PIT 安全）。"""
    cfg = cfg or RegimeConfig()
    closes = [b.close for b in bars[: i + 1]]
    return _classify_with_closes(closes, i, cfg)


def segment_bars_by_regime(
    bars: list[OhlcvBar], cfg: RegimeConfig | None = None,
) -> dict[str, list[OhlcvBar]]:
    """把 K 线按行情状态分组（每根 K 线归入其收盘时刻的状态；数据不足的归 None 丢弃）。"""
    cfg = cfg or RegimeConfig()
    groups: dict[str, list[OhlcvBar]] = {r: [] for r in REGIMES}
    closes = [b.close for b in bars]
    for i, bar in enumerate(bars):
        reg = _classify_with_closes(closes, i, cfg)
        if reg is not None:
            groups[reg].append(bar)
    return groups


@dataclass
class RegimeStats:
    regime: str
    n_bars: int
    trade_count: int
    total_gross_pnl: float
    total_net_pnl: float
    win_trades: int

    @property
    def win_rate(self) -> float | None:
        return (self.win_trades / self.trade_count) if self.trade_count else None


@dataclass
class RegimeValidationResult:
    """跨市场环境验证结果：各状态下的策略表现 + 稳定性观察。"""
    symbol: str
    baseline_name: str
    per_regime: dict[str, RegimeStats] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def regimes_with_trades(self) -> list[str]:
        return [r for r, s in self.per_regime.items() if s.trade_count > 0]

    def only_profitable_in(self) -> list[str]:
        """净收益为正的状态列表——若只在单一状态盈利，说明环境依赖性强。"""
        return [r for r, s in self.per_regime.items() if s.trade_count > 0 and s.total_net_pnl > 0]

    def is_environment_stable(self, min_traded_regimes: int = 2) -> bool:
        """是否在 ≥min_traded_regimes 个不同环境下都有交易且至少两个为正。"""
        profitable = self.only_profitable_in()
        return len(self.regimes_with_trades()) >= min_traded_regimes and len(profitable) >= 2


def run_regime_validation(
    symbol: str,
    baseline_name: str,
    bars: list[OhlcvBar],
    signal_fn,
    funding_payments: list | None = None,
    assumptions=None,
    cfg: RegimeConfig | None = None,
) -> RegimeValidationResult:
    """在每种行情状态下分别跑同一策略，观察其跨环境表现（原则 4）。

    说明：按状态分组的 K 线在时间上不连续，最后一个状态的收益不可与连续回测直接
    相加；本函数用于对比"不同环境下策略的相对表现与方向一致性"，而非精确净值。
    每个状态内仍走 run_signal_backtest（四成本 + 资金费口径不变）。
    """
    from research.backtest import run_signal_backtest
    from research.costs import load_cost_assumptions

    assumptions = assumptions or load_cost_assumptions()
    groups = segment_bars_by_regime(bars, cfg)
    result = RegimeValidationResult(symbol=symbol, baseline_name=baseline_name)

    for reg in REGIMES:
        seg = groups.get(reg, [])
        if len(seg) < 2:
            result.per_regime[reg] = RegimeStats(reg, len(seg), 0, 0.0, 0.0, 0)
            continue
        try:
            bt = run_signal_backtest(
                symbol=symbol, baseline_name=baseline_name, bars=seg,
                funding_payments=funding_payments or [], signal_fn=signal_fn,
                assumptions=assumptions,
            )
        except Exception:
            result.per_regime[reg] = RegimeStats(reg, len(seg), 0, 0.0, 0.0, 0)
            continue
        wins = sum(1 for t in bt.trades if t.net_pnl(assumptions) > 0) if assumptions else 0
        result.per_regime[reg] = RegimeStats(
            regime=reg, n_bars=len(seg), trade_count=bt.trade_count,
            total_gross_pnl=bt.total_gross_pnl, total_net_pnl=bt.total_net_pnl,
            win_trades=wins,
        )

    traded = result.regimes_with_trades()
    profitable = result.only_profitable_in()
    if len(traded) >= 2 and len(profitable) == 1:
        result.notes.append(
            f"策略仅在 {profitable[0]} 环境盈利，其余环境不盈利——存在环境依赖性，实盘需警惕。"
        )
    elif len(traded) == 0:
        result.notes.append("各行情状态下均无成交，样本不足，无法判断跨环境稳定性。")
    elif result.is_environment_stable():
        result.notes.append("在多个行情环境下均有交易且非单一环境盈利，跨环境相对稳定（仍需更多样本）。")

    return result
