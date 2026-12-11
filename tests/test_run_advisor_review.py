"""run_advisor review 子命令（绩效复盘 CLI）测试。"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import run_advisor
from research.ledger import AdviceLedger
from research.value_signals import AdviceCard


def _card(sym="BTCUSDT", side="long"):
    return AdviceCard(
        symbol=sym, horizon="short", side=side, as_of=datetime(2026, 12, 1, tzinfo=timezone.utc),
        entry_low=50000, entry_high=50100, target_low=52000, target_high=53000,
        stop_loss=48000, confidence=0.7, reasons=[],
    )


def test_review_cli_json(tmp_path, capsys):
    db = tmp_path / "l.duckdb"
    led = AdviceLedger(db_path=db)
    aid = led.record_advice(_card(), leverage=2.0, notional=1000)
    led.settle_advice(aid, exit_price=55000.0, settled_at=datetime(2026, 12, 2, tzinfo=timezone.utc))

    rc = run_advisor.main(["review", "--ledger-path", str(db), "--format", "json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["total"] == 1
    assert out["settled"] == 1
    assert out["wins"] == 1
    assert "BTCUSDT" in out["by_symbol"]


def test_review_cli_empty(tmp_path, capsys):
    db = tmp_path / "empty.duckdb"
    rc = run_advisor.main(["review", "--ledger-path", str(db)])
    assert rc == 0
    assert "暂无" in capsys.readouterr().out
