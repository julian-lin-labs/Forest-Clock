"""
适配层测试：验证 research.costs_v1_1a_adapter 的 CostConfig/
estimate_round_trip_cost_rate 与 research.costs 的原生函数在数学上等价，
以及资金费结算次数折算（holding_hours -> 次数）的边界处理。
"""

from __future__ import annotations

import pytest

from research.costs import CostAssumptions, funding_cost, total_round_trip_cost
from research.costs_v1_1a_adapter import CostConfig, estimate_round_trip_cost_rate


class TestCostConfigIsCostAssumptions:
    """CostConfig 必须是 CostAssumptions 的类型别名，不是重新定义的字段集合。"""

    def test_cost_config_is_cost_assumptions_alias(self):
        assert CostConfig is CostAssumptions

    def test_default_values_match_cost_spec(self):
        cfg = CostConfig()
        assert cfg.maker_fee_rate == 0.0002
        assert cfg.taker_fee_rate == 0.0004
        assert cfg.spread_bps == 1.0
        assert cfg.slippage_bps == 2.0


class TestEstimateRoundTripCostRateEquivalence:
    """验证归一化成本率 × 名义金额 == 直接用 total_round_trip_cost 算绝对成本。"""

    def test_rate_times_notional_equals_absolute_cost_no_funding(self):
        config = CostConfig()
        notional = 50_000.0

        rate = estimate_round_trip_cost_rate(config, holding_hours=0.0, funding_rate_per_8h=0.0)
        rate_based = rate * notional

        absolute = total_round_trip_cost(notional, notional, config, funding_payments=None)

        assert rate_based == pytest.approx(absolute)

    def test_rate_times_notional_equals_absolute_cost_with_funding(self):
        config = CostConfig()
        notional = 50_000.0
        holding_hours = 24.0
        funding_rate_per_8h = 0.0001

        rate = estimate_round_trip_cost_rate(config, holding_hours=holding_hours, funding_rate_per_8h=funding_rate_per_8h)
        rate_based = rate * notional

        n_settlements = 3  # ceil(24/8) = 3
        funding_payments = [funding_cost(notional, funding_rate_per_8h, is_long=True) for _ in range(n_settlements)]
        absolute = total_round_trip_cost(notional, notional, config, funding_payments=funding_payments)

        assert rate_based == pytest.approx(absolute)

    def test_zero_holding_hours_means_zero_funding_settlements(self):
        config = CostConfig()
        rate_with_funding = estimate_round_trip_cost_rate(config, holding_hours=0.0, funding_rate_per_8h=0.01)
        rate_without_funding = estimate_round_trip_cost_rate(config, holding_hours=0.0, funding_rate_per_8h=0.0)

        # holding_hours=0 时不应有任何资金费结算，无论 funding_rate_per_8h 多大都不影响结果。
        assert rate_with_funding == pytest.approx(rate_without_funding)

    def test_partial_8h_period_rounds_up_settlements(self):
        """持仓 9 小时应按 ceil(9/8)=2 次结算计提，保守估计不低估成本。"""
        config = CostConfig()
        rate_9h = estimate_round_trip_cost_rate(config, holding_hours=9.0, funding_rate_per_8h=0.0001)
        rate_8h = estimate_round_trip_cost_rate(config, holding_hours=8.0, funding_rate_per_8h=0.0001)

        # 9小时应比8小时多算一次结算（2次 vs 1次），成本应更高。
        assert rate_9h > rate_8h

    def test_negative_holding_hours_raises(self):
        with pytest.raises(ValueError):
            estimate_round_trip_cost_rate(CostConfig(), holding_hours=-1.0)
