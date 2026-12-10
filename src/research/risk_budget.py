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


@dataclass(frozen=True)
class PreTradeRiskCheck:
    """交易前风险体检结果（原则 5）：仓位、杠杆、止损、强平距离、极端行情损失。"""
    ok: bool
    warnings: tuple[str, ...]
    notional: float
    leverage: float
    margin: float
    liquidation_price: float
    distance_to_liq_pct: float        # 现价到强平价的距离(%)
    stop_loss_price: float
    stop_distance_pct: float
    max_loss_at_stop: float           # 触发止损时的最大亏损(USDT)，含双边成本
    extreme_move_loss: float          # 极端行情（max_adverse_move_pct）下的估算亏损(USDT)
    extreme_move_pct: float


def pre_trade_risk_check(
    side: int,
    entry_price: float,
    stop_loss_price: float,
    leverage: float,
    account_equity: float,
    notional: float | None = None,
    max_adverse_move_pct: float = 0.15,
    max_acceptable_loss_pct: float = 0.05,
    maintenance_margin_rate: float = 0.005,
    cost_rate: float = 0.0,
) -> PreTradeRiskCheck:
    """交易前风险检查：逐仓口径计算强平距离与极端行情损失，超预算则警告。

    Args:
        side: 1=多, -1=空。
        entry_price: 开仓价。
        stop_loss_price: 止损价（多单应 < 开仓，空单应 > 开仓）。
        leverage: 杠杆（逐仓）。
        account_equity: 账户权益（USDT）。
        notional: 名义价值；None 时按 account_equity * leverage（满仓）估算。
        max_adverse_move_pct: 极端行情的不利波动幅度（默认 15%）。
        max_acceptable_loss_pct: 单笔可接受最大亏损占权益比例（默认 5%）。
        maintenance_margin_rate: 维持保证金率（逐仓强平估算，默认 0.5%）。
        cost_rate: 往返成本率（手续费+滑点+资金费，占名义比例）。
    """
    if entry_price <= 0 or leverage <= 0 or account_equity <= 0:
        raise ValueError("entry_price / leverage / account_equity 必须为正")
    side = 1 if side >= 0 else -1
    notional = notional if notional is not None else account_equity * leverage
    margin = notional / leverage
    warnings: list[str] = []

    # 逐仓强平价估算：多单 = entry*(1 - 1/lev + mmr)，空单 = entry*(1 + 1/lev - mmr)
    # 保证金全部亏光再扣维持保证金即强平；这是近似（未考虑资金费累积），足够做交易前预警。
    if side > 0:
        liq = entry_price * (1 - 1.0 / leverage + maintenance_margin_rate)
    else:
        liq = entry_price * (1 + 1.0 / leverage - maintenance_margin_rate)
    distance_to_liq_pct = abs(entry_price - liq) / entry_price * 100

    stop_dist = abs(entry_price - stop_loss_price) / entry_price
    # 止损方向合理性
    if side > 0 and stop_loss_price >= entry_price:
        warnings.append("多单止损价应低于开仓价")
    if side < 0 and stop_loss_price <= entry_price:
        warnings.append("空单止损价应高于开仓价")

    max_loss_at_stop = notional * (stop_dist + cost_rate)
    extreme_move_loss = notional * (max_adverse_move_pct + cost_rate)

    if max_loss_at_stop > account_equity * max_acceptable_loss_pct:
        warnings.append(
            f"止损亏损 {max_loss_at_stop:,.0f} USDT 超过单笔预算 "
            f"{account_equity * max_acceptable_loss_pct:,.0f} USDT"
        )
    # 强平距离小于止损距离 → 止损还没触发就先爆仓
    if distance_to_liq_pct <= stop_dist * 100:
        warnings.append(
            f"强平距离 {distance_to_liq_pct:.1f}% 不大于止损距离 {stop_dist * 100:.1f}%，"
            f"可能先爆仓再止损"
        )
    if extreme_move_loss > account_equity:
        warnings.append(
            f"极端行情({max_adverse_move_pct:.0%})下亏损 {extreme_move_loss:,.0f} USDT 超过账户权益，可能穿仓"
        )

    return PreTradeRiskCheck(
        ok=not warnings,
        warnings=tuple(warnings),
        notional=notional,
        leverage=leverage,
        margin=margin,
        liquidation_price=liq,
        distance_to_liq_pct=distance_to_liq_pct,
        stop_loss_price=stop_loss_price,
        stop_distance_pct=stop_dist,
        max_loss_at_stop=max_loss_at_stop,
        extreme_move_loss=extreme_move_loss,
        extreme_move_pct=max_adverse_move_pct,
    )