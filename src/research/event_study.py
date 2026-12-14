"""市场事件研究（阶段 8 子项 3，核心模型第三层配套，只进私有仓）。

对 EventStore 已入库事件，按类别×重要程度分桶，统计事件后 15m/1h/4h/24h 的
真实前向收益（用真实 K 线收盘价，不用回测冒充线上）。样本不足（n<10）的桶
只报样本量、不下方向结论——「样本够了才给历史上这类消息后通常怎么走」。
"""
from __future__ import annotations

import bisect
from datetime import timezone

HORIZONS_S = (900, 3600, 14400, 86400)
SYMBOL_MAP = {"BTC": "BTCUSDT", "ETH": "ETHUSDT", "BTCUSDT": "BTCUSDT", "ETHUSDT": "ETHUSDT"}


def _close_at(series_ts, series_close, ts_ms):
    i = bisect.bisect_right(series_ts, ts_ms) - 1
    return series_close[i] if i >= 0 else None


def event_forward_returns(events, closes_by_symbol):
    """events: [{ts(秒), category, importance, symbols}]；
    closes_by_symbol: {BTCUSDT: [(ts_ms, close), ...] 已排序}。
    返回分桶统计：{(category, importance): {n, horizons: {900: {mean, median, win_rate}, ...}}}"""
    prepared = {}
    for sym, bars in (closes_by_symbol or {}).items():
        bars = sorted(bars)
        prepared[sym] = ([b[0] for b in bars], [b[1] for b in bars])
    buckets: dict = {}
    for ev in events or []:
        sym_raw = str(ev.get("symbols") or "").split(",")[0].strip().upper()
        sym = SYMBOL_MAP.get(sym_raw, "BTCUSDT")
        if sym not in prepared:
            continue
        ts_list, cl_list = prepared[sym]
        ts_ms = int(ev["ts"]) * 1000
        p0 = _close_at(ts_list, cl_list, ts_ms)
        if not p0:
            continue
        key = (str(ev.get("category") or "news"), int(ev.get("importance") or 1))
        b = buckets.setdefault(key, {"n": 0, "by_horizon": {h: [] for h in HORIZONS_S}})
        b["n"] += 1
        for h in HORIZONS_S:
            p1 = _close_at(ts_list, cl_list, ts_ms + h * 1000)
            if p1:
                b["by_horizon"][h].append(p1 / p0 - 1.0)
    out = []
    for (cat, imp), b in sorted(buckets.items()):
        horizons = {}
        for h, vals in b["by_horizon"].items():
            if vals:
                svals = sorted(vals)
                horizons[str(h)] = {
                    "n": len(vals),
                    "mean": round(sum(vals) / len(vals), 5),
                    "median": round(svals[len(svals) // 2], 5),
                    "win_rate": round(sum(1 for v in vals if v > 0) / len(vals), 4),
                }
        out.append({"category": cat, "importance": imp, "n": b["n"],
                    "conclusive": b["n"] >= 10, "horizons": horizons})
    return out


def summarize_study(buckets) -> list[str]:
    """人话摘要行：样本够的桶给方向性结论，不够只报样本量。"""
    lines = []
    for b in buckets or []:
        label = {"news": "新闻", "chain": "链上大额", "whale": "巨鲸动作", "policy": "政策"}.get(b["category"], b["category"])
        if not b.get("conclusive"):
            lines.append(f"{label}（重要程度{b['importance']}）：样本 {b['n']} 条，暂不下结论，继续积累。")
            continue
        h1 = (b.get("horizons") or {}).get("3600") or {}
        if h1:
            word = "偏涨" if h1.get("median", 0) > 0 else "偏跌" if h1.get("median", 0) < 0 else "无明显方向"
            lines.append(f"{label}（重要程度{b['importance']}，{b['n']} 条）：事件后 1 小时中位涨跌 {h1['median'] * 100:+.2f}%，{word}。")
    return lines or ["事件样本尚不足以分桶统计。"]
