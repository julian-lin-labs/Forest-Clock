"""阶段 6 子项 1：告警级反馈报告 CLI（用 alert_events 全量事件统计命中率）。

用法（仓库根目录）：
    .venv/bin/python scripts/run_alert_level_report.py [--as-of <ISO>] \\
        [--db-path data/dashboard/history.db] [--out-dir experiments]

- 事件：只读打开 history.db 的 alert_events（ts ≤ as-of 的全部行）。
- 价格：所需品种的 Binance 公开 1m 收盘价（已收盘根）；xyz:* 品种走
  Hyperliquid candleSnapshot 1m（dex 参数按 coin 前缀本身即可）。
- 统计口径见 src/research/alert_level_feedback.py；双跑同 as-of 数据哈希一致。
- 产出 experiments/<YYYYMMDD>_stage6_alertlevel_<hash8>.{json,md}。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from ingest.binance_client import BinancePublicClient  # noqa: E402
from research.alert_level_feedback import evaluate_alert_events, map_symbol  # noqa: E402
from research.experiment_record import get_current_git_commit  # noqa: E402

MINUTE_MS = 60_000
HL_INFO = "https://api.hyperliquid.xyz/info"


def _parse_iso_ms(value: str) -> int:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _fmt_ms(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def fetch_binance_closes(client, symbol: str, start_ms: int, end_ms: int) -> list[tuple[int, float]]:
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
            if open_ms + MINUTE_MS <= end_ms:  # 只取已收盘根，保证 as-of 快照双跑可复现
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


def fetch_hl_candles(coin: str, start_ms: int, end_ms: int) -> list[tuple[int, float]]:
    points: dict[int, float] = {}
    cur = start_ms
    while cur <= end_ms:
        body = json.dumps({"type": "candleSnapshot", "req": {
            "coin": coin, "interval": "1m", "startTime": cur, "endTime": end_ms}}).encode()
        req = urllib.request.Request(HL_INFO, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            rows = json.load(resp)
        if not rows:
            break
        last_t = None
        for row in rows:
            t = int(row["t"])
            if t + MINUTE_MS <= end_ms:  # 只取已收盘根，同上
                points[t] = float(row["c"])
                last_t = t
        if last_t is None:
            break
        nxt = last_t + MINUTE_MS
        if nxt <= cur or len(rows) < 5000:
            break
        cur = nxt
    return sorted(points.items())


def load_events(db_path: str, as_of_ms: int) -> list[dict]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT id,ts,type,key,direction,symbol,price,channels FROM alert_events "
            "WHERE ts<=? ORDER BY id", (as_of_ms,)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def needed_series(events: list[dict]) -> tuple[list[str], list[str]]:
    """实际推送且有方向事件所需的序列键：拆成 Binance 品种与 HL xyz 品种。"""
    bn, hl = set(), set()
    for e in events:
        if "suppressed:" in str(e.get("channels") or ""):
            continue
        if e.get("direction") not in (1, -1):
            continue
        key, _reason = map_symbol(e.get("symbol"))
        if key is None:
            continue
        (hl if key.startswith("xyz:") else bn).add(key)
    return sorted(bn), sorted(hl)


def _series_hash(series: dict[str, list[tuple[int, float]]]) -> str:
    h = hashlib.sha256()
    for sym in sorted(series):
        pts = series[sym]
        h.update(sym.encode())
        h.update(f"|{len(pts)}|{pts[0][0] if pts else 0}|{pts[-1][0] if pts else 0}|".encode())
        h.update(",".join(f"{c:.8f}" for _, c in pts).encode())
    return h.hexdigest()[:16]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="阶段 6 子项 1：告警级反馈报告")
    ap.add_argument("--as-of", default=None, help="快照时刻 ISO（缺省当前整分钟）")
    ap.add_argument("--db-path", default="data/dashboard/history.db")
    ap.add_argument("--out-dir", default="experiments")
    ap.add_argument("--extra-symbols", default="", help="额外取数的 Binance 品种，逗号分隔")
    args = ap.parse_args(argv)
    as_of_ms = _parse_iso_ms(args.as_of) if args.as_of else (int(time.time()) // 60) * 1000
    events = load_events(args.db_path, as_of_ms)
    if not events:
        print("ALERT_EVENTS_EMPTY: 无事件行（history.db 无 alert_events 数据），无法产出报告")
        return 2
    start_ms = min(int(e["ts"]) for e in events) - MINUTE_MS
    bn_syms, hl_coins = needed_series(events)
    for s in [x.strip() for x in args.extra_symbols.split(",") if x.strip()]:
        if s not in bn_syms:
            bn_syms.append(s)
    series: dict[str, list[tuple[int, float]]] = {}
    series_meta: dict[str, dict] = {}
    client = BinancePublicClient()
    for sym in bn_syms:
        pts = fetch_binance_closes(client, sym, start_ms, as_of_ms)
        series[sym] = pts
        series_meta[sym] = {"source": "binance_1m_close", "bars": len(pts),
                            "first": _fmt_ms(pts[0][0]) if pts else None,
                            "last": _fmt_ms(pts[-1][0]) if pts else None}
    for coin in hl_coins:
        pts = fetch_hl_candles(coin, start_ms, as_of_ms)
        series[coin] = pts
        series_meta[coin] = {"source": "hyperliquid_candleSnapshot_1m", "bars": len(pts),
                             "first": _fmt_ms(pts[0][0]) if pts else None,
                             "last": _fmt_ms(pts[-1][0]) if pts else None}
    result = evaluate_alert_events(events, series)
    events_hash = hashlib.sha256(json.dumps(
        [[e["id"], e["ts"], e["type"], e["key"], e["direction"], e["symbol"], e["price"], e["channels"]]
         for e in events], separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()[:16]
    data_hash = hashlib.sha256(f"{events_hash}|{_series_hash(series)}|{as_of_ms}".encode()).hexdigest()[:16]
    gaps = []
    if result["events_pushed"] == 0:
        gaps.append("实际推送事件为 0：alert_events 尚无达推送口径样本，命中率不可计算")
    for c in result["cells"]:
        if c["insufficient_sample"] and c["n"]:
            gaps.append(f"{c['alert_type']}/{c['horizon_min']}m 仅 n={c['n']}（<{result['insufficient_threshold_n']}），样本不足")
    excl = result["excluded_pushed_events_first_horizon"]
    for reason, cnt in sorted(excl.items()):
        if cnt:
            gaps.append(f"推送事件排除 {reason}: {cnt} 条（口径见模块 docstring）")
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "as_of": _fmt_ms(as_of_ms),
        "git_commit": get_current_git_commit(),
        "data_hash": data_hash,
        "events_hash": events_hash,
        "config_snapshot": {"db_path": args.db_path, "horizons_min": result["horizons_min"],
                            "binance_symbols": bn_syms, "hl_coins": hl_coins},
        "series_meta": series_meta,
        "gaps": gaps,
        **result,
    }
    os.makedirs(args.out_dir, exist_ok=True)
    stamp = datetime.fromtimestamp(as_of_ms / 1000, tz=timezone.utc).strftime("%Y%m%d")
    base = os.path.join(args.out_dir, f"{stamp}_stage6_alertlevel_{data_hash[:8]}")
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    lines = [
        "# 阶段 6 子项 1：告警级反馈报告（alert_events 全量事件）",
        "",
        f"- as_of: `{report['as_of']}`；data_hash: `{data_hash}`；git: `{report['git_commit']}`",
        f"- 事件共 {result['events_total']} 条，实际推送 {result['events_pushed']} 条；"
        "主统计只用实际推送事件（channels 不含 suppressed:），被抑制单列计数。",
        "- 命中 = 方向 × 前向收益 > 0（0 收益记未命中）；p 为相对 0.5 基准的二项双侧检验，"
        "另报 Bonferroni 校正（格子数含 n>0 者）显著性；n<30 标记「样本不足」，不下结论。",
        "- 方向取事件落盘 direction；无方向/新闻多标签/无价格序列事件计入排除并在缺口列明。",
        "",
        "## 按类型 × 周期",
        "",
        "| 类型 | 周期(min) | n | 命中率 | 平均方向收益 | p(二项) | Bonf显著 | 样本 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for c in result["cells"]:
        lines.append(
            f"| {c['alert_type']} | {c['horizon_min']} | {c['n']} | "
            f"{c['hit_rate'] if c['hit_rate'] is not None else '-'} | "
            f"{c['mean_signed_ret'] if c['mean_signed_ret'] is not None else '-'} | "
            f"{c['p_binom_two_sided']} | {c['significant_bonferroni']} | "
            f"{'样本不足' if c['insufficient_sample'] else '充足'} |")
    lines += ["", "## 各类型事件计数（total/pushed/suppressed）", ""]
    for t in sorted(result["counts_by_type"]):
        c = result["counts_by_type"][t]
        lines.append(f"- {t}: total={c['total']}, pushed={c['pushed']}, suppressed={c['suppressed']}")
    if gaps:
        lines += ["", "## 缺口（样本不足/排除如实标注）", ""]
        lines += [f"- {g}" for g in gaps]
    with open(base + ".md", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("REPORT", base + ".json")
    print("REPORT", base + ".md")
    print("DATA_HASH", data_hash)
    print(f"EVENTS total={result['events_total']} pushed={result['events_pushed']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
