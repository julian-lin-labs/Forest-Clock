"""阶段 6 子项 3：预测反馈漂移对比（纯函数）。

比较两期阶段 3 反馈报告（build_feedback_report 产物）的关键指标：
- 各前向周期（15m/1h/4h/24h）live 整体命中率；
- 校准层 live 的 Brier 分数；
- 校准 ECE（由分箱 mean_p 与 realized_up_rate 按 n 加权计算，无分箱则不可比）。
阈值预先登记：命中率 |Δ|≥0.05、Brier |Δ|≥0.02、ECE |Δ|≥0.03；
样本门槛：两侧 n 均 ≥100（或已结算数 ≥100）才判定漂移，样本不足只记录不告警。
"""
from __future__ import annotations

HIT_THRESH = 0.05
BRIER_THRESH = 0.02
ECE_THRESH = 0.03
MIN_N = 100


def _ece(cal_live: dict | None) -> float | None:
    if not cal_live:
        return None
    buckets = cal_live.get("buckets") or []
    tot_n = 0
    acc = 0.0
    for b in buckets:
        n = b.get("n") or 0
        if n and b.get("mean_p") is not None and b.get("realized_up_rate") is not None:
            acc += abs(b["mean_p"] - b["realized_up_rate"]) * n
            tot_n += n
    return acc / tot_n if tot_n else None


def _row(metric, prev_v, curr_v, thresh, comparable, note=""):
    delta = (curr_v - prev_v) if (comparable and prev_v is not None and curr_v is not None) else None
    alert = bool(delta is not None and abs(delta) >= thresh)
    return {"metric": metric, "prev": prev_v, "current": curr_v, "delta": delta,
            "threshold": thresh, "comparable": comparable, "alert": alert, "note": note}


def compare_feedback_reports(prev: dict | None, current: dict,
                             hit_thresh=HIT_THRESH, brier_thresh=BRIER_THRESH,
                             ece_thresh=ECE_THRESH, min_n=MIN_N) -> dict:
    rows = []
    if not prev:
        return {"thresholds": {"hit_rate": hit_thresh, "brier": brier_thresh, "ece": ece_thresh},
                "min_n": min_n, "rows": rows, "alerts": ["无上期报告，漂移不可比（本期为基线）"],
                "comparable_cells": 0}
    pf = prev.get("forward_horizons_live") or {}
    cf = current.get("forward_horizons_live") or {}
    for hz in sorted(set(pf) | set(cf), key=lambda s: (len(s), s)):
        po = (pf.get(hz) or {}).get("overall") or {}
        co = (cf.get(hz) or {}).get("overall") or {}
        comparable = (po.get("n") or 0) >= min_n and (co.get("n") or 0) >= min_n
        rows.append(_row(f"hit_rate:{hz}", po.get("hit_rate"), co.get("hit_rate"), hit_thresh,
                         comparable, "" if comparable else f"两侧 n 需均≥{min_n}（prev={po.get('n')}, curr={co.get('n')}）"))
    pcal = (prev.get("calibration") or {}).get("live") or {}
    ccal = (current.get("calibration") or {}).get("live") or {}
    comparable_cal = (pcal.get("n_resolved") or 0) >= min_n and (ccal.get("n_resolved") or 0) >= min_n
    rows.append(_row("brier:live", pcal.get("brier"), ccal.get("brier"), brier_thresh, comparable_cal,
                     "" if comparable_cal else f"已结算数需均≥{min_n}"))
    rows.append(_row("ece:live", _ece(pcal), _ece(ccal), ece_thresh, comparable_cal,
                     "" if comparable_cal else f"已结算数需均≥{min_n}"))
    alerts = []
    for r in rows:
        if r["alert"]:
            alerts.append(f"漂移告警 {r['metric']}: {r['prev']} → {r['current']}（Δ{r['delta']:+.4f}，阈值 {r['threshold']}）")
    return {"thresholds": {"hit_rate": hit_thresh, "brier": brier_thresh, "ece": ece_thresh},
            "min_n": min_n, "rows": rows, "alerts": alerts,
            "comparable_cells": sum(1 for r in rows if r["comparable"])}
