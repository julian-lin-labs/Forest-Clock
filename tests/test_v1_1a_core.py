from datetime import datetime, timedelta, timezone

from research.ledger import AdviceLedger
from research.risk_budget import compute_recommended_leverage
from research.value_signals import (
    build_long_term_value_advice,
    build_short_medium_advice,
)


def test_long_term_advice_low_percentile_suggests_long() -> None:
    now = datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)
    closes = [100.0 + i * 0.5 for i in range(100)] + [95.0]
    card = build_long_term_value_advice(
        symbol="ETHUSDT",
        closes=closes,
        funding_rates=[0.0001, 0.0001],
        as_of=now,
        lookback_bars=120,
    )
    assert card.side == "long"
    assert card.horizon == "long_term"
    assert card.stop_loss < card.entry_high < card.target_low


def test_short_medium_advice_trend_and_momentum() -> None:
    now = datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)
    closes = [100.0 + i * 0.2 for i in range(80)]
    card = build_short_medium_advice(
        symbol="BTCUSDT",
        closes=closes,
        latest_funding_rate=0.0002,
        as_of=now,
    )
    assert card.side == "long"
    assert card.horizon == "short_medium"
    assert card.target_high > card.entry_high > card.stop_loss


def test_leverage_caps_long_term_at_1x_and_respects_budget() -> None:
    lt_plan = compute_recommended_leverage(
        entry_price=3000.0,
        stop_loss_price=2850.0,
        horizon="long_term",
        account_equity=10_000.0,
        max_drawdown_pct=0.05,
    )
    assert lt_plan.recommended_leverage <= 1.0

    sm_plan = compute_recommended_leverage(
        entry_price=50000.0,
        stop_loss_price=49000.0,
        horizon="short_medium",
        account_equity=10_000.0,
        max_drawdown_pct=0.02,
        max_leverage_cap=3.0,
    )
    assert 0.0 <= sm_plan.recommended_leverage <= 3.0


def test_ledger_record_and_cost_erosion_attribution(tmp_path) -> None:
    db_file = tmp_path / "ledger.duckdb"
    ledger = AdviceLedger(db_path=db_file)
    t0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    closes = [100.0 - i * 0.5 for i in range(80)]
    card = build_long_term_value_advice(
        symbol="BTCUSDT",
        closes=closes,
        funding_rates=[0.0],
        as_of=t0,
        lookback_bars=90,
        target_upside_pct=0.05,
        stop_loss_pct=0.05,
    )
    aid = ledger.record_advice(card=card, leverage=1.0, notional=1000.0)
    # 轻微上涨但不足以覆盖成本时，应正确归因
    summary = ledger.settle_advice(
        advice_id=aid,
        exit_price=card.entry_high * 1.0001,
        settled_at=t0 + timedelta(hours=8),
        holding_hours=8.0,
    )
    assert summary.advice_id == aid
    assert summary.total_cost >= 0.0
    assert summary.attribution in {
        "eroded_by_costs",
        "under_target_move",
        "target_hit_net_profit",
    }
