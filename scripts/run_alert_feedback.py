"""告警/预测反馈报告入口（阶段 3 子项 4）：一条命令生成可复现反馈报告。

用法（仓库根目录）：
    .venv/bin/python scripts/run_alert_feedback.py --db-path data/dashboard/history.db \
        [--symbols BTCUSDT,ETHUSDT] [--as-of 2026-12-11T15:00:00Z] \
        [--horizons-min 15,60,240,1440] [--dedup-window-min 60] [--out-dir experiments]

数据来源（均为已落盘的线上真实记录，不用回测结果冒充线上表现）：
- predictions/trades 表（dashboard history.db，只读打开，不写线上库）；
- 前向价格：Binance 公开 1m K 线（共享 BinancePublicClient 分页拉取），
  只取已收盘的 K 线根。本地 Clean 数据根（data/ingest）止于 2026-12-06，
  与 live 预测起始（2026-12-09）零重叠，故前向价格不走本地数据根。

可复现口径：--as-of 给定快照时刻后，记录按 t_pred<=as-of 过滤、价格只拉
as-of 之前已收盘的根，相同 as-of 双跑报告数值一致（JSON 仅 generated_at
与生成时的 git_commit 可能不同，数据哈希/配置哈希一致）。默认 as-of 为
当前时刻向下取整到分钟（已收盘根边界）。

核心逻辑在 src/research/alert_feedback.py（纯函数，可单测）；本脚本只是
SQLite 只读加载、Binance 价格拉取与落盘。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from ingest.binance_client import BinancePublicClient
from research.alert_feedback import (
    DEFAULT_HORIZONS_MIN,
    build_feedback_markdown,
    build_feedback_report,
)
from research.experiment_record import get_current_git_commit

MINUTE_MS = 60_000


def _parse_iso_ms(value: str) -> int:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def load_records(db_path: str, as_of_ms: int | None = None) -> tuple[list[dict], list[dict]]:
    """只读加载 predictions/trades（WAL 库以 mode=ro 打开，不触碰线上写路径）。"""
    uri = f"file:{os.path.abspath(db_path)}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        pred_cols = "id,ts,k,hz,t_pred,matures,price0,p,direction,src,resolved,ret,y,hit,cover"
        sql = f"SELECT {pred_cols} FROM predictions"
        params: tuple = ()
        if as_of_ms is not None:
            sql += " WHERE t_pred IS NULL OR t_pred <= ?"
            params = (as_of_ms,)
        sql += " ORDER BY id"
        records = [dict(r) for r in conn.execute(sql, params)]
        tsql = "SELECT id,k,pnl,p,reason FROM trades"
        tparams: tuple = ()
        if as_of_ms is not None:
            tsql += " WHERE ts IS NULL OR ts <= ?"
            tparams = (as_of_ms,)
        trades = [dict(r) for r in conn.execute(tsql + " ORDER BY id", tparams)]
        return records, trades
    finally:
        conn.close()


def fetch_price_series(client, symbols: list[str], start_ms: int, end_ms: int) -> dict[str, list[tuple[int, float]]]:
    """分页拉 1m K 线收盘价：start_ms..end_ms（均为 open_time，end 为最后一根已收盘根）。"""
    out: dict[str, list[tuple[int, float]]] = {}
    for symbol in symbols:
        points: dict[int, float] = {}
        cur = start_ms
        while cur <= end_ms:
            rows = client.get("/api/v3/klines", {
                "symbol": symbol, "interval": "1m",
                "startTime": cur, "endTime": end_ms, "limit": 1000,
            })
            if not rows:
                break
            in_range = 0
            last_open = None
            for row in rows:
                open_ms, close = int(row[0]), float(row[4])
                if open_ms <= end_ms:  # 只保留已收盘根，丢弃未收盘根
                    points[open_ms] = close
                    in_range += 1
                    last_open = open_ms
            if last_open is None:
                break
            nxt = last_open + MINUTE_MS
            if nxt <= cur or in_range < 1000:
                break
            cur = nxt
        out[symbol] = sorted(points.items())
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="告警/预测反馈报告（阶段 3 子项 4）")
    parser.add_argument("--db-path", default="data/dashboard/history.db", help="dashboard history.db 路径（只读）")
    parser.add_argument("--symbols", default="BTCUSDT,ETHUSDT", help="逗号分隔的交易对（拉前向价格用）")
    parser.add_argument("--as-of", default=None, help="快照时刻 ISO（UTC）；默认当前时刻向下取整到分钟")
    parser.add_argument("--horizons-min", default=",".join(str(h) for h in DEFAULT_HORIZONS_MIN),
                        help="前向评估 horizon（分钟，逗号分隔）")
    parser.add_argument("--dedup-window-min", type=int, default=60, help="重复判定窗口（分钟）")
    parser.add_argument("--out-dir", default="experiments", help="报告输出目录")
    args = parser.parse_args()

    now_ms = int(time.time() * 1000)
    as_of_ms = _parse_iso_ms(args.as_of) if args.as_of else (now_ms // MINUTE_MS) * MINUTE_MS
    # 前向价格只用到已收盘根：最后一根 K 线的 open_time <= as_of - 1 分钟
    last_closed_open = as_of_ms - MINUTE_MS
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    horizons = tuple(int(x) for x in args.horizons_min.split(",") if x.strip())

    if not os.path.exists(args.db_path):
        print(f"[db] 不存在：{args.db_path}，终止。")
        return 2
    try:
        records, trades = load_records(args.db_path, as_of_ms)
    except sqlite3.Error as exc:
        print(f"[db] 读取失败（{type(exc).__name__}: {exc}），终止。")
        return 2
    if not records:
        print(f"[db] {args.db_path} 在 as-of={args.as_of} 前无 predictions 记录，终止。")
        return 2

    live_ts = [r.get("t_pred") or r.get("ts") for r in records
               if r.get("src") == "live" and (r.get("t_pred") or r.get("ts"))]
    ts_all = live_ts or [r.get("t_pred") or r.get("ts") for r in records if (r.get("t_pred") or r.get("ts"))]
    start_ms = (min(ts_all) // MINUTE_MS) * MINUTE_MS if ts_all else last_closed_open
    for symbol in symbols:
        print(f"[{symbol}] 拉取 1m K 线 {datetime.fromtimestamp(start_ms/1000, tz=timezone.utc).isoformat()} .. "
              f"{datetime.fromtimestamp(last_closed_open/1000, tz=timezone.utc).isoformat()}")
    price_series = fetch_price_series(BinancePublicClient(), symbols, start_ms, last_closed_open)
    for symbol in symbols:
        print(f"[{symbol}] {len(price_series[symbol])} 根已收盘 1m K 线")

    report = build_feedback_report(
        records=records,
        trades=trades,
        price_series=price_series,
        horizons_min=horizons,
        dedup_window_min=args.dedup_window_min,
        git_commit=get_current_git_commit(),
        generated_at=datetime.now(timezone.utc).isoformat(),
    )

    os.makedirs(args.out_dir, exist_ok=True)
    date_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    stem = os.path.join(args.out_dir, f"{date_str}_stage3_feedback_{report['data_hash'][:8]}")
    with open(stem + ".json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    with open(stem + ".md", "w", encoding="utf-8") as f:
        f.write(build_feedback_markdown(report))

    src = report["sources"]
    print(f"predictions {src['n_predictions']}（live={src['n_live']} warm={src['n_warm']}） trades={src['n_trades']}")
    for label, sec in report["forward_horizons_live"].items():
        o = sec["overall"]
        print(f"  [{label}] n={o['n']} 命中率={o['hit_rate']} 误报率={o['false_alarm_rate']} "
              f"无价格={sec['n_unavailable_price']} 中性剔除={sec['n_neutral_excluded']}")
    print(f"  重复率={report['duplicate_rate_live']['duplicate_rate']} "
          f"live已结算={report['calibration']['live']['n_resolved']} Brier={report['calibration']['live']['brier']}")
    print(f"报告 JSON：{stem}.json")
    print(f"报告 MD ：{stem}.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
