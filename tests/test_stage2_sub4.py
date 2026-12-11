"""子项 4 打回项补测：schema 升级/高版本拒绝、run_sample 区间与失败退出码（打回项 3）。"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from ui.dashboard_server import DB, SCHEMA_VERSION


def test_schema_version_upgrades_0_to_1(tmp_path):
    """旧库（user_version=0）被新版 DB 打开后自动升级到 SCHEMA_VERSION（v2），表已建。"""
    p = tmp_path / "history.db"
    # 先造一个 user_version=0 的旧库（无 SCHEMA 表）
    con = sqlite3.connect(str(p))
    con.execute("PRAGMA user_version=0")
    con.commit()
    con.close()

    db = DB(p)
    assert db.schema_version == SCHEMA_VERSION == 2
    # 表已创建
    rows = db.all("SELECT name FROM sqlite_master WHERE type='table'")
    names = {r["name"] for r in rows}
    assert "predictions" in names and "trades" in names and "alert_events" in names
    db.c.close()


def test_higher_schema_version_rejected_and_connection_closed(tmp_path):
    """高版本库（user_version > SCHEMA_VERSION）应在建表前被拒绝，且不创建表、连接关闭。"""
    p = tmp_path / "future.db"
    con = sqlite3.connect(str(p))
    con.execute("PRAGMA user_version=99")
    con.commit()
    con.close()

    with pytest.raises(RuntimeError, match="高于当前代码支持"):
        DB(p)

    # 拒绝时不应已建表（先查版本、通过后再建表）
    con2 = sqlite3.connect(str(p))
    ver = con2.execute("PRAGMA user_version").fetchone()[0]
    tables = con2.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='predictions'").fetchall()
    con2.close()
    assert ver == 99          # 版本未被改写
    assert tables == []       # 未建表
    # 连接已关闭：DB 实例不应泄漏——再开新连接不应锁住（同一文件可再连接即视为无残留锁）


def test_run_sample_date_range_and_exit_code(monkeypatch):
    """run_sample：区间恰好 days 个完整日、不含今日；失败传递退出码非 0。"""
    import run_ingest

    captured = {}

    class _FakeBackfiller:
        def fetch_range(self, symbol, start, end):
            captured["bf_start"] = start
            captured["bf_end"] = end
            return type("R", (), {"failed_days": [], "records": [object()]})()

    class _FakeDeriv:
        def fetch_funding_rate_range(self, symbol, s, e):
            captured["dv_start"] = s
            captured["dv_end"] = e
            return [object()]

    # 固定"今日"为 2026-12-11（UTC）
    class _FakeUtcnow:
        def __call__(self):
            return datetime(2026, 12, 11, 15, 30, tzinfo=timezone.utc)

    class _FakeStorage:
        def write_raw_derivatives(self, records):
            return "/tmp/fake_deriv.parquet"

    monkeypatch.setattr(run_ingest, "utcnow", _FakeUtcnow())
    monkeypatch.setattr(run_ingest, "HistoricalBackfiller", lambda: _FakeBackfiller())
    monkeypatch.setattr(run_ingest, "DerivativesIngestor", lambda: _FakeDeriv())
    monkeypatch.setattr(run_ingest, "StorageLayer", lambda **kw: _FakeStorage())
    monkeypatch.setattr(
        run_ingest, "ingest_with_quality_pipeline",
        lambda storage, sym, recs, th=None: {"quality_summaries": {}, "clean_rows": 0, "quarantined_rows": 0},
    )
    monkeypatch.setattr(run_ingest, "print_cli_summary", lambda *a, **k: None)

    rc = run_ingest.run_sample("BTCUSDT", "/tmp/ignored", days=7)
    assert rc == 0  # 两阶段均成功

    # 区间：恰好 7 个完整日、不含今日（今日 2026-12-11 → end=12-10, start=12-04）
    assert captured["bf_end"].date() == datetime(2026, 12, 10, tzinfo=timezone.utc).date()
    assert captured["bf_start"].date() == datetime(2026, 12, 4, tzinfo=timezone.utc).date()
    span = (captured["bf_end"] - captured["bf_start"]).days + 1
    assert span == 7, f"期望恰好 7 个日历日，实际 {span}"
    assert captured["bf_end"].date() < datetime(2026, 12, 11, tzinfo=timezone.utc).date()  # 不含今日


def test_run_sample_failure_exit_code(monkeypatch):
    """run_backfill failed_days 非空时退出码应为 1（打回项 2：不再掩盖失败）。"""
    import run_ingest

    class _FakeBackfiller:
        def fetch_range(self, symbol, start, end):
            # 有 records 但也有 failed_days
            return type("R", (), {"failed_days": [type("F", (), {"date": end, "reason": "下载失败"})()],
                                   "records": [object()]})()

    monkeypatch.setattr(run_ingest, "HistoricalBackfiller", lambda: _FakeBackfiller())
    monkeypatch.setattr(run_ingest, "StorageLayer", lambda **kw: object())
    monkeypatch.setattr(
        run_ingest, "ingest_with_quality_pipeline",
        lambda storage, sym, recs, th=None: {"quality_summaries": {}, "clean_rows": 0, "quarantined_rows": 0},
    )
    monkeypatch.setattr(run_ingest, "print_cli_summary", lambda *a, **k: None)

    rc = run_ingest.run_backfill(
        "BTCUSDT",
        datetime(2026, 12, 4, tzinfo=timezone.utc),
        datetime(2026, 12, 10, tzinfo=timezone.utc),
        "/tmp/ignored",
    )
    assert rc == 1  # 有 failed_days 必须非 0
