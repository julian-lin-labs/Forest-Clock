"""回补路径必须使用 per-symbol 质量阈值（原则 1：数据可信；此前不传→按默认 10×/20%）。"""
from __future__ import annotations

from datetime import datetime, timezone

import run_ingest
from quality.checks import QualityThresholds


class _FakeResult:
    failed_days: list = []
    records = [object(), object()]  # 非空即可


class _FakeBackfiller:
    def fetch_range(self, symbol, start, end):
        return _FakeResult()


def test_run_backfill_passes_thresholds_into_pipeline(monkeypatch):
    captured = {}

    def fake_pipeline(storage, symbol, records, thresholds=None):
        captured["thresholds"] = thresholds
        return {"quality_summaries": {}, "clean_rows": 0, "quarantined_rows": 0}

    monkeypatch.setattr(run_ingest, "HistoricalBackfiller", lambda: _FakeBackfiller())
    monkeypatch.setattr(run_ingest, "StorageLayer", lambda **kw: object())
    monkeypatch.setattr(run_ingest, "ingest_with_quality_pipeline", fake_pipeline)
    monkeypatch.setattr(run_ingest, "print_cli_summary", lambda *a, **k: None)

    th = QualityThresholds(
        extreme_move_threshold=0.15, volume_outlier_multiplier=15.0,
        expected_interval_minutes=1,
    )
    rc = run_ingest.run_backfill(
        "BTCUSDT",
        datetime(2026, 12, 1, tzinfo=timezone.utc),
        datetime(2026, 12, 2, tzinfo=timezone.utc),
        "/tmp/ignored",
        th,
    )
    assert rc == 0
    # 关键断言：阈值被真正传进了质量流水线
    assert captured["thresholds"] is th
    assert captured["thresholds"].volume_outlier_multiplier == 15.0
