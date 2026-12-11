"""账本绩效复盘（原则 6：绩效复盘闭环）单元测试。"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from research.ledger import AdviceLedger
from research.value_signals import AdviceCard


def _card(symbol="BTCUSDT", side="long", as_of=None):
    as_of = as_of or datetime(2026, 12, 1, tzinfo=timezone.utc)
    # AdviceCard 字段按 value_signals 定义构造
    return AdviceCard(
        symbol=symbol, horizon="short", side=side, as_of=as_of,
        entry_low=50000.0, entry_high=50100.0, target_low=52000.0,
        target_high=53000.0, stop_loss=48000.0, confidence=0.7, reasons=[],
    )


@pytest.fixture()
def ledger(tmp_path):
    return AdviceLedger(db_path=tmp_path / "ledger.duckdb")


def _record_and_settle(led, symbol, side, exit_price, settled_at=None):
    aid = led.record_advice(_card(symbol=symbol, side=side), leverage=1.0, notional=1000.0)
    led.settle_advice(
        aid, exit_price=exit_price,
        settled_at=settled_at or datetime(2026, 12, 2, tzinfo=timezone.utc),
    )
    return aid


def test_empty_ledger_review(ledger):
    r = ledger.performance_review()
    assert r.total == 0
    assert r.settled == 0
    assert r.win_rate is None
    assert r.profit_factor is None


def test_review_counts_wins_and_pnl(ledger):
    # 一个盈利（exit 55000 > 入场均价 50050）、一个亏损（exit 48000）
    _record_and_settle(ledger, "BTCUSDT", "long", 55000.0)
    _record_and_settle(ledger, "BTCUSDT", "long", 48000.0)
    r = ledger.performance_review()
    assert r.total == 2
    assert r.settled == 2
    assert r.open == 0
    assert r.wins == 1
    assert r.win_rate == pytest.approx(0.5)
    # 净盈亏 = 两笔之和（可能含成本），盈利笔 > 亏损笔
    assert r.total_net_pnl == pytest.approx(r.total_gross_pnl - r.total_cost)


def test_review_open_count(ledger):
    _record_and_settle(ledger, "ETHUSDT", "long", 55000.0)
    # 只登记不结算 → open
    ledger.record_advice(_card(symbol="ETHUSDT"), leverage=1.0, notional=1000.0)
    r = ledger.performance_review()
    assert r.total == 2
    assert r.settled == 1
    assert r.open == 1


def test_review_by_symbol_and_attribution(ledger):
    _record_and_settle(ledger, "BTCUSDT", "long", 55000.0)
    _record_and_settle(ledger, "ETHUSDT", "long", 48000.0)
    r = ledger.performance_review()
    assert set(r.by_symbol) == {"BTCUSDT", "ETHUSDT"}
    assert r.by_symbol["BTCUSDT"]["n"] == 1
    assert sum(r.by_attribution.values()) == r.settled
