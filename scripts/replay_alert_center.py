"""告警中心回放验证（阶段 4 子项 2）：真实 1m 价格流 → 触发流 → 新旧门控对比。

用法（仓库根目录）：
    .venv/bin/python scripts/replay_alert_center.py [--days 3] [--as-of <ISO>] \
        [--ack-window-hours 4] [--out-dir experiments]

方法（口径如实标注，属触发流回放而非线上事件回放——alert_events 自子项 1
上线起才有真实行，样本尚不足）：
- 价格：Binance 公开 1m 收盘价（已收盘根），as-of 快照取数，双跑哈希一致。
- 原始触发：10 分钟涨跌幅 |ret| ≥ 阈值（BTC 1.0% / ETH 1.5%，与看板
  ALERT_PCT 同口径）；|ret| ≥ 2 倍阈值记为重要事件（critical）。
- 旧门控：现行冷却——同品种同方向 3600s 内只推一次。
- 新门控（情景）：旧冷却 + 「首次推送后自动 ack」4h 窗口（参数可调），
  窗口内同品种同方向普通事件不再推送；重要事件绕过 ack 照常推送。
- 重复占比：推送中「同品种同方向上一次推送在 4h 内」的占比。

产出 experiments/<YYYYMMDD>_stage4_alert_replay_<hash8>.{json,md}。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from ingest.binance_client import BinancePublicClient
from research.experiment_record import get_current_git_commit

MINUTE_MS = 60_000
THRESHOLDS = {"BTCUSDT": 1.0, "ETHUSDT": 1.5}
COOLDOWN_SEC = 3600


def _parse_iso_ms(value: str) -> int:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def fetch_closes(client, symbol: str, start_ms: int, end_ms: int) -> list[tuple[int, float]]:
    points: dict[int, float] = {}
    cur = start_ms
    while cur <= end_ms:
        rows = client.get("/api/v3/klines", {
            "symbol": symbol, "interval": "1m",
            "startTime": cur, "endTime": end_ms, "limit": 1000})
        if not rows:
            break
        in_range = 0
        last_open = None
        for row in rows:
            open_ms, close = int(row[0]), float(row[4])
            if open_ms <= end_ms:
                points[open_ms] = close
                in_range += 1
                last_open = open_ms
        if last_open is None:
            break
        nxt = last_open + MINUTE_MS
        if nxt <= cur or in_range < 1000:
            break
        cur = nxt
    return sorted(points.items())


def gen_triggers(series: dict[str, list[tuple[int, float]]]) -> list[dict]:
    """10 分钟窗口原始触发流（无冷却），按时间排序。"""
    out = []
    for symbol, pts in series.items():
        thr = THRESHOLDS.get(symbol, 1.5)
        closes = dict(pts)
        for open_ms, close in pts:
            base = closes.get(open_ms - 10 * MINUTE_MS)
            if not base:
                continue
            ret = (close / base - 1) * 100
            if abs(ret) >= thr:
                out.append({
                    "ts": open_ms, "symbol": symbol,
                    "direction": 1 if ret > 0 else -1,
                    "ret_pct": round(ret, 4),
                    "critical": abs(ret) >= 2 * thr,
                })
    out.sort(key=lambda t: t["ts"])
    return out


def apply_gate(triggers: list[dict], ack_window_sec: int | None) -> list[dict]:
    """门控：ack_window_sec=None 为旧口径（仅冷却）；非 None 为告警中心口径
    （冷却 + 推送后自动 ack 窗口，重要事件同时绕过 ack 与冷却）。"""
    pushed = []
    last_push: dict[tuple, int] = {}
    last_crit: dict[tuple, int] = {}
    ack_until: dict[tuple, int] = {}
    center = ack_window_sec is not None
    for t in triggers:
        k = (t["symbol"], t["direction"])
        ts_s = t["ts"] // 1000
        if center and t["critical"]:
            # 重要事件绕过 ack 与冷却，但仅本簇首次：1h 内的后续重要分钟不再重复推
            if ts_s - last_crit.get(k, 0) > COOLDOWN_SEC:
                pushed.append(t)
                last_push[k] = ts_s
                last_crit[k] = ts_s
            continue
        if center and ts_s <= ack_until.get(k, 0):
            continue
        if ts_s - last_push.get(k, 0) > COOLDOWN_SEC:
            pushed.append(t)
            last_push[k] = ts_s
            if center and not t["critical"]:
                ack_until[k] = ts_s + ack_window_sec
    return pushed


def duplicate_share(pushed: list[dict], window_sec: int = 4 * 3600) -> float | None:
    if not pushed:
        return None
    last: dict[tuple, int] = {}
    dups = 0
    for t in pushed:
        k = (t["symbol"], t["direction"])
        ts_s = t["ts"] // 1000
        if k in last and ts_s - last[k] <= window_sec:
            dups += 1
        last[k] = ts_s
    return round(dups / len(pushed), 4)


def critical_episodes(triggers: list[dict]) -> list[tuple[str, int, int]]:
    """把原始重要触发按 (品种,方向) 以冷却间隔聚簇：(key, 起始秒, 末次秒)——同一突发只算一簇。"""
    eps: list[tuple[str, int, int]] = []
    last: dict[str, int] = {}
    idx: dict[str, int] = {}
    for t in triggers:
        if not t["critical"]:
            continue
        k = f"{t['symbol']}:{t['direction']:+d}"
        ts_s = t["ts"] // 1000
        if k in last and ts_s - last[k] <= COOLDOWN_SEC:
            i = idx[k]
            eps[i] = (k, eps[i][1], ts_s)
        else:
            idx[k] = len(eps)
            eps.append((k, ts_s, ts_s))
        last[k] = ts_s
    return eps


def summarize(pushed: list[dict], raw_critical: int, episodes: list[tuple[str, int, int]] | None = None) -> dict:
    by_key: dict[str, int] = {}
    for t in pushed:
        kk = f"{t['symbol']}:{t['direction']:+d}"
        by_key[kk] = by_key.get(kk, 0) + 1
    crit_pushed = sum(1 for t in pushed if t["critical"])
    covered = None
    if episodes is not None:
        covered = sum(1 for (k, s, e) in episodes
                      if any(t["critical"] and f"{t['symbol']}:{t['direction']:+d}" == k
                             and s <= t["ts"] // 1000 <= e for t in pushed))
    return {
        "pushes": len(pushed),
        "duplicate_share_4h": duplicate_share(pushed),
        "critical_pushed": crit_pushed,
        "critical_episodes": len(episodes) if episodes is not None else None,
        "critical_episodes_covered": covered,
        "critical_episodes_missed": (len(episodes) - covered) if covered is not None else None,
        "pushes_by_symbol_dir": dict(sorted(by_key.items())),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="告警中心回放（阶段 4 子项 2）")
    parser.add_argument("--symbols", default="BTCUSDT,ETHUSDT")
    parser.add_argument("--days", type=float, default=3)
    parser.add_argument("--as-of", default=None)
    parser.add_argument("--ack-window-hours", type=float, default=4)
    parser.add_argument("--out-dir", default="experiments")
    args = parser.parse_args()

    now_ms = int(time.time() * 1000)
    as_of_ms = _parse_iso_ms(args.as_of) if args.as_of else (now_ms // MINUTE_MS) * MINUTE_MS
    end_ms = as_of_ms - MINUTE_MS  # 只取已收盘根
    start_ms = int((as_of_ms - args.days * 86400_000) // MINUTE_MS * MINUTE_MS)
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]

    client = BinancePublicClient()
    series = {}
    for sym in symbols:
        series[sym] = fetch_closes(client, sym, start_ms, end_ms)
        print(f"[{sym}] {len(series[sym])} 根 1m K 线")
        if not series[sym]:
            return 2

    h = hashlib.sha256()
    for sym in sorted(series):
        for open_ms, close in series[sym]:
            h.update(f"{sym}|{open_ms}|{close!r}\n".encode())
    data_hash = h.hexdigest()

    triggers = gen_triggers(series)
    raw_critical = sum(1 for t in triggers if t["critical"])
    episodes = critical_episodes(triggers)
    legacy = apply_gate(triggers, None)
    ack_sec = int(args.ack_window_hours * 3600)
    center = apply_gate(triggers, ack_sec)

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "git_commit": get_current_git_commit(),
        "data_hash": data_hash,
        "window": {
            "start": datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc).isoformat(),
            "end": datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc).isoformat(),
            "bars": {s: len(series[s]) for s in sorted(series)},
        },
        "config": {"thresholds_pct": THRESHOLDS, "cooldown_sec": COOLDOWN_SEC,
                   "ack_window_hours_scenario": args.ack_window_hours, "window_min": 10},
        "raw_triggers": len(triggers),
        "raw_critical": raw_critical,
        "legacy_cooldown_only": summarize(legacy, raw_critical, episodes),
        "alert_center_ack_scenario": summarize(center, raw_critical, episodes),
        "notes": [
            "触发流由真实 1m 价格回放生成，不是线上 alert_events 事件样本（该表自子项 1 上线起积累，尚不足以回放）。",
            "新门控情景为「推送后自动 ack 4h」，用于量化 ack 机制对重复推送的压制上限；真实 ack 由操作员经 /api/alerts/ack 触发。",
            "重要事件按冷却间隔聚簇计数（同一突发多分钟触发只算一簇）；簇内至少推送一次记为覆盖。",
            "回放同时暴露旧口径的漏推路径：重要簇若发生在普通推送冷却内会被整体吞掉；新口径下重要事件绕过冷却与 ack，引擎 fast/dip 路径同步此规则。",
        ],
    }

    os.makedirs(args.out_dir, exist_ok=True)
    date_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    stem = os.path.join(args.out_dir, f"{date_str}_stage4_alert_replay_{data_hash[:8]}")
    with open(stem + ".json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    leg, cen = report["legacy_cooldown_only"], report["alert_center_ack_scenario"]
    md = f"""# 告警中心回放报告（阶段 4 子项 2）

- 生成时间（UTC）：{report['generated_at']}
- Git commit：{report['git_commit']}
- 数据哈希：`{data_hash}`
- 窗口：{report['window']['start']} ~ {report['window']['end']}（1m K 线 {report['window']['bars']}）

## 结果（10 分钟窗口原始触发流回放）

| 口径 | 推送数 | 重复占比(4h) | 重要事件推送 | 重要簇覆盖/总数 |
|---|---|---|---|---|
| 原始触发 | {len(triggers)} | {duplicate_share(triggers)} | {raw_critical}（分钟触发） | {len(episodes)} 簇 |
| 旧门控（仅冷却） | {leg['pushes']} | {leg['duplicate_share_4h']} | {leg['critical_pushed']} | {leg['critical_episodes_covered']}/{leg['critical_episodes']} |
| 新门控（冷却+ack {args.ack_window_hours:g}h 情景） | {cen['pushes']} | {cen['duplicate_share_4h']} | {cen['critical_pushed']} | {cen['critical_episodes_covered']}/{cen['critical_episodes']} |

## 注记

""" + "\n".join(f"- {n}" for n in report["notes"]) + "\n"
    with open(stem + ".md", "w", encoding="utf-8") as f:
        f.write(md)
    print(f"原始触发 {len(triggers)}（重要 {raw_critical} 分钟触发 / {len(episodes)} 簇）→ 旧门控推送 {leg['pushes']}（重复占比 {leg['duplicate_share_4h']}）"
          f"→ 新门控推送 {cen['pushes']}（重复占比 {cen['duplicate_share_4h']}，重要簇覆盖 {cen['critical_episodes_covered']}/{cen['critical_episodes']}）")
    print(f"报告 JSON：{stem}.json")
    print(f"报告 MD ：{stem}.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
