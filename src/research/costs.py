"""
摩擦成本计算（对应 docs/cost_spec.md）。

本模块只负责"给定交易动作和方向，算出应扣除的四项成本"，不涉及任何信号生成
或回测循环逻辑。四项成本——手续费（maker/taker）、点差、滑点、资金费率——
必须全部显式计入净收益，不允许只算手续费（cost_spec.md §3 的使用约束）。

默认参数值与 docs/cost_spec.md §2 的默认假设表逐字对应：
    maker_fee_rate = 0.0002  (0.02%)
    taker_fee_rate = 0.0004  (0.04%)
    spread_bps     = 1.0
    slippage_bps   = 2.0
修改默认值必须先改 docs/cost_spec.md 再改这里（cost_spec.md 是唯一事实来源）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass

import yaml

DEFAULT_MAKER_FEE_RATE = 0.0002
DEFAULT_TAKER_FEE_RATE = 0.0004
DEFAULT_SPREAD_BPS = 1.0
DEFAULT_SLIPPAGE_BPS = 2.0

# 基于本模块文件位置解析为绝对路径（与 quality/checks.py 的配置路径修复同理，
# 2026-12-05/06 的事故表明相对路径在不同工作目录下会静默失效），不依赖进程 cwd。
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_COST_CONFIG_PATH = os.path.join(_REPO_ROOT, "configs", "cost_defaults.yaml")


@dataclass(frozen=True)
class CostAssumptions:
    """一组摩擦成本假设参数（对应 cost_spec.md §1 的四类成本字段）。"""

    maker_fee_rate: float = DEFAULT_MAKER_FEE_RATE
    taker_fee_rate: float = DEFAULT_TAKER_FEE_RATE
    spread_bps: float = DEFAULT_SPREAD_BPS
    slippage_bps: float = DEFAULT_SLIPPAGE_BPS


def load_cost_assumptions(config_path: str = DEFAULT_COST_CONFIG_PATH) -> CostAssumptions:
    """从 configs/cost_defaults.yaml 加载成本假设，文件不存在时回退到内置默认值。

    配置文件格式示例：
        maker_fee_rate: 0.0002
        taker_fee_rate: 0.0004
        spread_bps: 1.0
        slippage_bps: 2.0
    未配置的字段回退到 CostAssumptions 的 dataclass 默认值。
    """
    if not os.path.exists(config_path):
        return CostAssumptions()

    with open(config_path, encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}

    return CostAssumptions(
        maker_fee_rate=config.get("maker_fee_rate", DEFAULT_MAKER_FEE_RATE),
        taker_fee_rate=config.get("taker_fee_rate", DEFAULT_TAKER_FEE_RATE),
        spread_bps=config.get("spread_bps", DEFAULT_SPREAD_BPS),
        slippage_bps=config.get("slippage_bps", DEFAULT_SLIPPAGE_BPS),
    )


def trade_cost(
    notional: float,
    assumptions: CostAssumptions,
    *,
    is_taker: bool = True,
) -> float:
    """计算一次交易（开仓或平仓）应扣除的手续费+点差+滑点成本（不含资金费率）。

    Args:
        notional: 本次交易的名义金额（成交价 * 数量），必须为非负数。
        assumptions: 成本假设参数集合。
        is_taker: 本基线的信号成交方式均为"下一根K线开盘价市价成交"
            （见 docs/experiment_spec.md 要求的撮合规则，避免未来数据泄漏），
            因此默认按 taker 费率计算；如果策略改为限价挂单，调用方应传 False。

    Returns:
        本次交易产生的手续费 + 点差 + 滑点三项成本之和（正数，单位与 notional 一致）。
        资金费率不在这里计算——持仓期间的资金费率按结算时点逐笔计提，见 funding_cost()。
    """
    if notional < 0:
        raise ValueError(f"notional 不能为负数：{notional}")

    fee_rate = assumptions.taker_fee_rate if is_taker else assumptions.maker_fee_rate
    fee_cost = notional * fee_rate
    spread_cost = notional * (assumptions.spread_bps / 10_000.0)
    slippage_cost = notional * (assumptions.slippage_bps / 10_000.0)
    return fee_cost + spread_cost + slippage_cost


def funding_cost(
    position_notional: float,
    funding_rate: float,
    *,
    is_long: bool,
) -> float:
    """计算一次资金费率结算对持仓产生的现金流（正数=支出，负数=收入）。

    方向规则（严格对应 docs/cost_spec.md §3 的约束——"计提方向必须与
    crypto_derivatives 表中实际记录的符号保持一致，不得凭假设反向处理"）：
    - funding_rate 为正：多头向空头支付资金费（多头支出，空头收入）；
    - funding_rate 为负：空头向多头支付资金费（多头收入，空头支出）。
    这与 Binance USDT 本位合约的资金费率惯例一致：持仓方向与费率符号相同则支付，
    相反则收取。

    Args:
        position_notional: 持仓名义金额，必须为非负数（方向由 is_long 单独表达，
            不通过正负号表达——避免"名义金额的符号"与"持仓方向"产生双重编码歧义）。
        funding_rate: 本次结算的资金费率（来自 crypto_derivatives 表的 value 字段，
            原始符号，不做任何转换）。
        is_long: True 表示多头持仓，False 表示空头持仓。

    Returns:
        本次结算对该持仓产生的现金流出（正数表示要支付的成本，负数表示收到的资金）。
    """
    if position_notional < 0:
        raise ValueError(f"position_notional 不能为负数：{position_notional}")

    raw_cost = position_notional * funding_rate
    # 多头和 funding_rate 同符号时为支出（正成本）；空头则反向。
    return raw_cost if is_long else -raw_cost


def total_round_trip_cost(
    entry_notional: float,
    exit_notional: float,
    assumptions: CostAssumptions,
    funding_payments: list[float] | None = None,
) -> float:
    """汇总一次完整交易（开仓+持有+平仓）的全部四项成本。

    Args:
        entry_notional: 开仓名义金额。
        exit_notional: 平仓名义金额。
        assumptions: 成本假设参数集合。
        funding_payments: 持仓期间逐次结算产生的资金费现金流列表
            （每项来自 funding_cost() 的返回值，可正可负），默认无资金费（如持仓
            期间没有跨越任何结算时点，或资产本身不是永续合约）。

    Returns:
        四项成本之和：开仓手续费/点差/滑点 + 平仓手续费/点差/滑点 + 资金费净额。
        这是净收益计算中必须扣除的总摩擦成本（cost_spec.md §3：不允许只算手续费）。
    """
    cost = trade_cost(entry_notional, assumptions) + trade_cost(exit_notional, assumptions)
    if funding_payments:
        cost += sum(funding_payments)
    return cost
