"""
V1.1-A 对接适配层：把外部提供的 value_signals.py / risk_budget.py / ledger.py
对 CostConfig / estimate_round_trip_cost_rate 的接口期望，映射到本仓库已验收、
不改动的 research.costs（CostAssumptions / trade_cost / funding_cost /
total_round_trip_cost）之上。

为什么单独建这个文件，而不是改 costs.py 本身：
- costs.py 是 Phase 2/3 的核心基础设施，Phase 2/3 的全部回测、滚动验证、
  显著性检验都依赖它现在的签名（CostAssumptions/trade_cost/funding_cost/
  total_round_trip_cost），改动它会牵连已经验收通过的历史测试与实验记录。
- 用户已明确要求"不改已验收的 costs.py，写轻量适配层"（2026-12-06）。

接口差异说明：
- CostConfig 是外部代码期望的成本配置类型，字段名与 CostAssumptions 完全一致
  （maker_fee_rate/taker_fee_rate/spread_bps/slippage_bps），这里做的是类型别名
  而非重新定义字段，避免数值口径产生第二套事实来源。
- estimate_round_trip_cost_rate(config, holding_hours, funding_rate_per_8h)
  返回的是"按 1 单位名义金额归一化的往返成本比例"（即 total_round_trip_cost
  在 entry_notional=exit_notional=1.0 时的结果），而不是绝对金额——这是
  risk_budget.py/ledger.py 的调用方式决定的：它们先算出一个成本率，再乘以
  实际名义金额，而不是先知道名义金额再算绝对成本。两种计算方式在数学上等价
  （cost_spec.md 的四项成本全部是名义金额的线性比例，不存在非线性项），
  这里只是确认并复用这个等价性，不是引入新的成本模型。
- funding_rate_per_8h 到持仓期间资金费次数的折算：Binance USDT 本位合约每
  8 小时结算一次，这里用 holding_hours / 8.0 估算结算次数（向上取整，保守
  估计：哪怕只持仓超过一点点也按下一次结算计入，不低估资金费成本）。
"""

from __future__ import annotations

import math

from research.costs import CostAssumptions, funding_cost, total_round_trip_cost

# 类型别名：外部代码里的 CostConfig 就是本仓库的 CostAssumptions，字段名完全一致，
# 不新增/不重命名任何字段，避免产生第二套成本参数定义。
CostConfig = CostAssumptions


def estimate_round_trip_cost_rate(
    config: CostConfig,
    holding_hours: float = 24.0,
    funding_rate_per_8h: float = 0.0,
) -> float:
    """按 1 单位名义金额归一化的往返摩擦成本比例（手续费+点差+滑点+资金费率）。

    等价于对 entry_notional=exit_notional=1.0 调用
    research.costs.total_round_trip_cost，资金费率部分按
    ceil(holding_hours / 8) 次 8 小时结算周期估算（保守：向上取整不低估）。

    Args:
        config: 成本假设参数（即 CostAssumptions，见上方类型别名）。
        holding_hours: 预计持仓小时数，必须为非负数。
        funding_rate_per_8h: 每 8 小时结算一次的资金费率估计值（原始符号，
            与 research.costs.funding_cost 的方向约定一致：多头和费率同
            符号为支出）。

    Returns:
        往返摩擦成本占名义金额的比例（正数）。
    """
    if holding_hours < 0:
        raise ValueError(f"holding_hours 不能为负数：{holding_hours}")

    n_settlements = math.ceil(holding_hours / 8.0) if holding_hours > 0 else 0
    funding_payments = [
        funding_cost(1.0, funding_rate_per_8h, is_long=True) for _ in range(n_settlements)
    ]

    return total_round_trip_cost(
        entry_notional=1.0,
        exit_notional=1.0,
        assumptions=config,
        funding_payments=funding_payments,
    )
