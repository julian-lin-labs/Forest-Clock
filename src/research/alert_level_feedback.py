"""阶段 6 子项 1：告警级反馈核心（纯函数，无 IO）。

口径（与任务书逐项对应）：
- 数据源：`alert_events` 全量落盘事件（阶段 4 子项 1 起）。主统计口径为
  **实际推送**事件（channels 不含 suppressed:）；被抑制事件单列计数、不进命中率。
- 按提醒类型 × 前向周期（15m/1h/4h/24h）统计：样本数、命中率
  （方向 × 前向收益 > 0）、平均方向收益、相对 0.5 随机基准的二项检验
  双侧 p 值（含 Bonferroni 校正显著性）。
- 方向：事件落盘 direction（+1/-1）；无方向（如链上转账类）计入
  excluded_no_direction，不臆测方向。
- 价格：事件自带 price 优先，否则取该品种 1m 价格序列在事件时刻的收盘价；
  前向价取 ts+horizon 的 1m 收盘价，间隔 >60s 视为缺口不可用。
- 品种映射：BTCUSDT 式直接用；BTC/ETH 短名补 USDT；新闻多标签
  （BTC/ETH）计入 excluded_news_multi 不强行归因；xyz: 前缀走 HL
  candleSnapshot 序列（由 CLI 供给）；其余计入 excluded_unsupported。
- 样本不足（n<30 的格子）在报告中如实标注，数值仍给出但不下结论。
"""
from __future__ import annotations

import bisect
import math
import re

HORIZONS_MIN = (15, 60, 240, 1440)
MINUTE_MS = 60_000
INSUFFICIENT_N = 30


def map_symbol(raw) -> tuple[str | None, str]:
    """alert_events.symbol → 价格序列键。返回 (序列键, 映射来源说明)。"""
    if raw is None or str(raw).strip() == "":
        return None, "empty"
    s = str(raw).strip()
    if s.startswith("xyz:"):
        return s, "hl_xyz"
    if "/" in s:
        parts = [p for p in s.split("/") if p]
        if len(parts) == 1:
            return parts[0] + "USDT", "news_single"
        return None, "news_multi"
    if re.fullmatch(r"[A-Z0-9]{2,15}USDT", s):
        return s, "binance"
    if re.fullmatch(r"[A-Z]{2,10}", s):
        return s + "USDT", "short_alias"
    return None, "unsupported"


class _Series:
    """1m 收盘价序列（ms 时间戳升序），price_at 取 ≤t 的最近根，间隔 >60s 视为缺口。"""

    def __init__(self, points: list[tuple[int, float]]):
        pts = sorted(points)
        self._ts = [int(t) for t, _ in pts]
        self._px = [float(p) for _, p in pts]

    def price_at(self, t_ms: int) -> float | None:
        i = bisect.bisect_right(self._ts, t_ms) - 1
        if i < 0 or t_ms - self._ts[i] > MINUTE_MS:
            return None
        return self._px[i]


def _binom_two_sided_p(hits: int, n: int) -> float:
    """双侧二项检验 p 值（成功概率 0.5）：观测概率不高于实际的全部结果概率和。"""
    if n <= 0:
        return 1.0

    def logp(k: int) -> float:
        return (math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)
                - n * math.log(2.0))

    p_obs = math.exp(logp(hits))
    total = 0.0
    for k in range(n + 1):
        pk = math.exp(logp(k))
        if pk <= p_obs * (1 + 1e-12):
            total += pk
    return min(1.0, total)


def _signed_rets(events, series_map: dict[str, _Series], horizon_min: int):
    """返回 (signed_rets_by_type, unavailable_by_type, excluded_counts)。"""
    by_type: dict[str, list[float]] = {}
    unavailable: dict[str, int] = {}
    excluded: dict[str, int] = {}
    for ev in events:
        atype = str(ev.get("type") or "")
        direction = ev.get("direction")
        if direction not in (1, -1):
            excluded["no_direction"] = excluded.get("no_direction", 0) + 1
            continue
        sym_key, reason = map_symbol(ev.get("symbol"))
        if sym_key is None:
            excluded[reason] = excluded.get(reason, 0) + 1
            continue
        series = series_map.get(sym_key)
        if series is None:
            excluded["no_series"] = excluded.get("no_series", 0) + 1
            continue
        ts = int(ev.get("ts") or 0)
        price0 = ev.get("price")
        if not price0:
            price0 = series.price_at(ts)
        if not price0:
            excluded["no_price0"] = excluded.get("no_price0", 0) + 1
            continue
        price_h = series.price_at(ts + horizon_min * MINUTE_MS)
        if not price_h:
            unavailable[atype] = unavailable.get(atype, 0) + 1
            continue
        by_type.setdefault(atype, []).append(direction * (price_h / float(price0) - 1.0))
    return by_type, unavailable, excluded


def evaluate_alert_events(events: list[dict], series_by_symbol: dict[str, list[tuple[int, float]]],
                          horizons_min=HORIZONS_MIN) -> dict:
    """主入口：events 为 alert_events 行 dict（含 ts/type/direction/symbol/price/channels）。"""
    pushed = [e for e in events if "suppressed:" not in str(e.get("channels") or "")]
    counts: dict[str, dict] = {}
    for e in events:
        c = counts.setdefault(str(e.get("type") or ""), {"total": 0, "pushed": 0, "suppressed": 0})
        c["total"] += 1
        if "suppressed:" in str(e.get("channels") or ""):
            c["suppressed"] += 1
        else:
            c["pushed"] += 1
    series_map = {k: _Series(v) for k, v in series_by_symbol.items() if v}
    cells = []
    excluded_all: dict[str, int] = {}
    for hz in horizons_min:
        by_type, unavailable, excluded = _signed_rets(pushed, series_map, hz)
        for k, v in excluded.items():
            excluded_all[k] = excluded_all.get(k, 0) + (v if hz == horizons_min[0] else 0)
        for atype in sorted(set(list(by_type) + list(unavailable) + list(counts))):
            rets = by_type.get(atype, [])
            n = len(rets)
            hits = sum(1 for r in rets if r > 0)
            p = _binom_two_sided_p(hits, n) if n else 1.0
            cells.append({
                "alert_type": atype, "horizon_min": hz, "n": n, "hits": hits,
                "hit_rate": round(hits / n, 6) if n else None,
                "mean_signed_ret": round(sum(rets) / n, 8) if n else None,
                "p_binom_two_sided": round(p, 8),
                "significant_05": bool(n and p < 0.05),
                "unavailable_fwd_price": unavailable.get(atype, 0),
                "insufficient_sample": bool(n < INSUFFICIENT_N),
            })
    active = sum(1 for c in cells if c["n"] > 0)
    alpha_b = 0.05 / active if active else 0.05
    for c in cells:
        c["alpha_bonferroni"] = round(alpha_b, 8)
        c["significant_bonferroni"] = bool(c["n"] and c["p_binom_two_sided"] < alpha_b)
    cells.sort(key=lambda c: (c["alert_type"], c["horizon_min"]))
    return {
        "horizons_min": list(horizons_min),
        "events_total": len(events),
        "events_pushed": len(pushed),
        "counts_by_type": counts,
        "excluded_pushed_events_first_horizon": excluded_all,
        "cells": cells,
        "insufficient_threshold_n": INSUFFICIENT_N,
    }
