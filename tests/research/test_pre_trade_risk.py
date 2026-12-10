"""交易前风险检查（原则 5）单元测试：强平距离、止损亏损、极端行情损失。"""
from __future__ import annotations

import pytest

from research.risk_budget import pre_trade_risk_check


def test_long_ok_when_within_budget():
    r = pre_trade_risk_check(
        side=1, entry_price=50000.0, stop_loss_price=48500.0,  # -3%
        leverage=3.0, account_equity=10000.0, notional=9000.0,
        max_adverse_move_pct=0.15, max_acceptable_loss_pct=0.05,
    )
    # 止损亏损 = 9000*0.03 = 270 < 500(5%)；强平距离约 32.8% > 3%
    assert r.ok is True
    assert r.warnings == ()
    assert r.stop_distance_pct == pytest.approx(0.03, rel=1e-6)
    assert r.max_loss_at_stop == pytest.approx(270.0, rel=1e-6)


def test_liq_price_long_formula():
    r = pre_trade_risk_check(
        side=1, entry_price=50000.0, stop_loss_price=40000.0,
        leverage=10.0, account_equity=10000.0, notional=10000.0,
        maintenance_margin_rate=0.005,
    )
    # 多单强平 = 50000*(1 - 1/10 + 0.005) = 45250
    assert r.liquidation_price == pytest.approx(45250.0, rel=1e-9)


def test_liq_price_short_formula():
    r = pre_trade_risk_check(
        side=-1, entry_price=50000.0, stop_loss_price=60000.0,
        leverage=10.0, account_equity=10000.0, notional=10000.0,
        maintenance_margin_rate=0.005,
    )
    # 空单强平 = 50000*(1 + 1/10 - 0.005) = 54750
    assert r.liquidation_price == pytest.approx(54750.0, rel=1e-9)


def test_warns_when_stop_loss_exceeds_budget():
    r = pre_trade_risk_check(
        side=1, entry_price=50000.0, stop_loss_price=40000.0,  # -20%
        leverage=3.0, account_equity=10000.0, notional=15000.0,
        max_acceptable_loss_pct=0.05,
    )
    assert r.ok is False
    assert any("超过单笔预算" in w for w in r.warnings)


def test_warns_when_liq_before_stop():
    # 高杠杆：强平距离 ~10%，止损距离 12% → 先爆仓
    r = pre_trade_risk_check(
        side=1, entry_price=50000.0, stop_loss_price=44000.0,
        leverage=10.0, account_equity=10000.0, notional=10000.0,
    )
    assert r.ok is False
    assert any("先爆仓" in w for w in r.warnings)


def test_warns_wrong_stop_direction():
    r = pre_trade_risk_check(
        side=1, entry_price=50000.0, stop_loss_price=51000.0,  # 多单止损价高于开仓，方向错
        leverage=2.0, account_equity=10000.0, notional=5000.0,
    )
    assert any("多单止损价应低于开仓价" in w for w in r.warnings)


def test_warns_extreme_move_exceeds_equity():
    # 名义 20000，15% 不利 = 3000；权益 2000 → 极端行情亏损超过权益
    r = pre_trade_risk_check(
        side=1, entry_price=100.0, stop_loss_price=99.0,
        leverage=10.0, account_equity=2000.0, notional=20000.0,
        max_adverse_move_pct=0.15,
    )
    assert any("穿仓" in w or "超过账户权益" in w for w in r.warnings)


def test_invalid_inputs_raise():
    with pytest.raises(ValueError):
        pre_trade_risk_check(side=1, entry_price=0, stop_loss_price=1, leverage=1, account_equity=100)
    with pytest.raises(ValueError):
        pre_trade_risk_check(side=1, entry_price=100, stop_loss_price=90, leverage=0, account_equity=100)
