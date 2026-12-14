"""反馈循环默认 as-of 回归：曾把秒当毫秒，cron（不带 --as-of）永远查不到记录。"""
from __future__ import annotations

import importlib.util
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent


def _load_cycle_module():
    spec = importlib.util.spec_from_file_location("run_feedback_cycle", ROOT / "scripts" / "run_feedback_cycle.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_default_as_of_is_milliseconds():
    mod = _load_cycle_module()
    v = mod._default_as_of_ms()
    assert v > 10**12, v  # 毫秒尺度（2026 年约 1.8e12），错算时只有 1.8e9
    assert abs(v - int(time.time() * 1000)) < 2 * 60_000


def test_default_as_of_loads_records(tmp_path):
    mod = _load_cycle_module()
    dbp = tmp_path / "history.db"
    c = sqlite3.connect(str(dbp))
    c.execute("CREATE TABLE predictions(id INTEGER PRIMARY KEY, ts INTEGER, k TEXT, hz TEXT, t_pred INTEGER,"
              " matures INTEGER, price0 REAL, p REAL, direction INTEGER, src TEXT, resolved INTEGER,"
              " ret REAL, y REAL, hit INTEGER, cover INTEGER)")
    c.execute("CREATE TABLE trades(id INTEGER PRIMARY KEY, k TEXT, ts INTEGER, pnl REAL, p REAL, reason TEXT)")
    now_ms = int(time.time() * 1000)
    c.execute("INSERT INTO predictions(ts,k,hz,t_pred,matures,price0,p,direction,src,resolved,y,hit,cover)"
              " VALUES(?,?,?,?,?,?,?,?,?,1,0.01,1,1)", (now_ms - 60000, "BTC_short", "short", now_ms - 60000, now_ms + 3600000, 100.0, 0.6, 1, "live"))
    c.commit(); c.close()
    raf = mod._load_stage3_runner()
    records, _trades = raf.load_records(str(dbp), mod._default_as_of_ms())
    assert len(records) == 1
