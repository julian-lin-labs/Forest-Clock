from __future__ import annotations

import math
from dataclasses import dataclass

# 对接说明（V1.1-A，2026-12-06）：原文件写的是 src.research.costs 下的
# CostConfig/estimate_round_trip_cost_rate，但本仓库 costs.py 没有这两个名字
# （已验收的接口是 CostAssumptions/trade_cost 等，不改动）。这里改为从适配层
# research.costs_v1_1a_adapter 导入，同时把 import 路径改成仓库统一风格
# （不带 src. 前缀，因为 sys.path 插入的是 src 目录本身）。
from research.costs_v1_1a_adapter import CostConfig, estimate_round_trip_cost_rate


@dataclass(frozen=True)
class LeveragePlan:
    recommended_leverage: float
    max_risk_budget_pct: float
    stop_distance_pct: float
    estimated_cost_rate: float
    net_risk_per_unit: float
    rationale: str


def compute_recommended_leverage(
    entry_price: float,
    stop_loss_price: float,
    horizon: str,
    account_equity: float = 10_000.0,
    max_drawdown_pct: float = 0.02,
    max_leverage_cap: float = 3.0,
    volatility: float | None = None,
    cost_config: CostConfig | None = None,
    holding_hours: float = 24.0,
    funding_rate_per_8h: float = 0.0,
) -> LeveragePlan:
    """按单笔最大允许回撤与止损距离反推杠杆，并计入四项摩擦成本。"""
    if entry_price <= 0:
        raise ValueError("entry_price must be positive")
    if account_equity <= 0:
        raise ValueError("account_equity must be positive")
    if max_drawdown_pct <= 0:
        raise ValueError("max_drawdown_pct must be positive")

    stop_dist = abs(entry_price - stop_loss_price) / entry_price
    if stop_dist <= 0:
        stop_dist = 0.02

    cfg = cost_config or CostConfig()
    cost_rate = estimate_round_trip_cost_rate(
        config=cfg,
        holding_hours=holding_hours,
        funding_rate_per_8h=funding_rate_per_8h,
    )

    net_risk_per_unit = max(1e-6, stop_dist + cost_rate)
    raw_lev = max_drawdown_pct / net_risk_per_unit

    if horizon == "long_term":
        cap = 1.0
    else:
        cap = max_leverage_cap
        if volatility is not None and volatility > 0:
            # 高波动自动压低杠杆上限
            vol_cap = max(1.0, 0.03 / volatility)
            cap = min(cap, vol_cap)

    lev = min(cap, max(0.0, raw_lev))
    # 向下取 0.1 步长，避免高估风险
    lev = math.floor(lev * 10.0) / 10.0
    if lev < 1.0 and horizon != "long_term":
        lev = 1.0 if raw_lev >= 0.8 else 0.0

    rationale = (
        f"回撤预算={max_drawdown_pct:.2%}, 止损距离={stop_dist:.2%}, "
        f"预估4项成本={cost_rate:.4%}, 上限={cap:.2f}x -> 建议杠杆={lev:.1f}x"
    )

    return LeveragePlan(
        recommended_leverage=lev,
        max_risk_budget_pct=max_drawdown_pct,
        stop_distance_pct=stop_dist,
        estimated_cost_rate=cost_rate,
        net_risk_per_unit=net_risk_per_unit,
        rationale=rationale,
    )