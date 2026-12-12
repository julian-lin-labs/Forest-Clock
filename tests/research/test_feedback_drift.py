"""阶段 6 子项 3：反馈漂移纯函数（合成报告）。"""
from __future__ import annotations

from research.feedback_drift import compare_feedback_reports


def _report(hits, brier=0.26):
    overall = {hz: {"n": 500, "hit_rate": h} for hz, h in hits.items()}
    buckets = [{"n": 200, "mean_p": 0.5, "realized_up_rate": 0.5}]
    return {"forward_horizons_live": {hz: {"overall": o} for hz, o in overall.items()},
            "calibration": {"live": {"n_resolved": 400, "brier": brier, "buckets": buckets}}}


def test_no_prev_baseline():
    r = compare_feedback_reports(None, _report({"1h": 0.51}))
    assert r["rows"] == [] and r["alerts"]


def test_drift_alerts_and_insufficient():
    prev = _report({"1h": 0.51, "15m": 0.50})
    curr = _report({"1h": 0.44, "15m": 0.49}, brier=0.285)
    r = compare_feedback_reports(prev, curr)
    metrics = {row["metric"]: row for row in r["rows"]}
    assert metrics["hit_rate:1h"]["alert"] is True       # Δ -0.07 ≥ 0.05
    assert metrics["hit_rate:15m"]["alert"] is False
    assert metrics["brier:live"]["alert"] is True        # Δ +0.025 ≥ 0.02
    assert metrics["ece:live"]["alert"] is False         # 两期 ECE 均为 0
    assert len(r["alerts"]) == 2
    # 小样本：两侧 n<100 不告警
    small_prev = _report({"1h": 0.51}); small_prev["forward_horizons_live"]["1h"]["overall"]["n"] = 50
    small_curr = _report({"1h": 0.30}); small_curr["forward_horizons_live"]["1h"]["overall"]["n"] = 60
    r2 = compare_feedback_reports(small_prev, small_curr)
    row = [x for x in r2["rows"] if x["metric"] == "hit_rate:1h"][0]
    assert row["comparable"] is False and row["alert"] is False and row["delta"] is None
