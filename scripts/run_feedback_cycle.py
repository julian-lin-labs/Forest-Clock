"""阶段 6 子项 3：预测反馈自动化循环。

每次运行：按阶段 3 口径重跑反馈报告并落盘（experiments/ 按日期归档）→
与上期报告做漂移对比（research/feedback_drift.py）→ 超阈值经 Telegram
告警 julian（凭据与看板同一来源：TB_TELEGRAM_* 环境变量或
~/.forest-clock/telegram.json）→ 更新 data/dashboard/feedback_cycle_state.json
（供 /api/health 子项 5 读取；失败也写状态并保留上次成功时刻）。

用法（仓库根目录）：.venv/bin/python scripts/run_feedback_cycle.py [--as-of ISO]
cron 见 scripts/install_feedback_cron.sh。双跑同 as-of：报告与漂移确定性一致
（JSON 的 generated_at 除外），状态文件随运行更新。
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from ingest.binance_client import BinancePublicClient  # noqa: E402
from research.alert_feedback import DEFAULT_HORIZONS_MIN, build_feedback_markdown, build_feedback_report  # noqa: E402
from research.experiment_record import get_current_git_commit  # noqa: E402
from research.feedback_drift import compare_feedback_reports  # noqa: E402

MINUTE_MS = 60_000
STATE_PATH = ROOT / "data" / "dashboard" / "feedback_cycle_state.json"


def _load_stage3_runner():
    spec = importlib.util.spec_from_file_location("run_alert_feedback", ROOT / "scripts" / "run_alert_feedback.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse_iso_ms(value: str) -> int:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _send_telegram(text: str) -> tuple[str, str]:
    token = os.environ.get("TB_TELEGRAM_TOKEN", "").strip()
    chat = os.environ.get("TB_TELEGRAM_CHAT", "").strip()
    if not (token and chat):
        try:
            d = json.loads((Path.home() / ".forest-clock" / "telegram.json").read_text(encoding="utf-8"))
            token, chat = str(d.get("token", "")).strip(), str(d.get("chat_id", "")).strip()
        except (OSError, ValueError):
            token = chat = ""
    if not (token and chat):
        return "skipped_no_credentials", "未配置 Telegram 凭据"
    try:
        body = json.dumps({"chat_id": chat, "text": text[:3500]}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage",
                                       data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            return "sent", f"HTTP {resp.status}"
    except Exception as e:
        return "failed", f"{type(e).__name__}: {str(e)[:120]}"


def _write_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_PATH)


def _read_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _latest_report(out_dir: Path, exclude: Path | None) -> tuple[Path, dict] | None:
    cands = sorted(out_dir.glob("*_stage3_feedback_*.json"))
    for p in reversed(cands):
        if exclude is not None and p.resolve() == exclude.resolve():
            continue
        try:
            return p, json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return None


def run_cycle(as_of_ms: int, db_path: str, symbols: list[str], out_dir: Path, notify: bool = True) -> dict:
    raf = _load_stage3_runner()
    records, trades = raf.load_records(db_path, as_of_ms)
    if not records:
        raise RuntimeError(f"{db_path} 在 as-of 前无 predictions 记录")
    last_closed_open = as_of_ms - MINUTE_MS
    live_ts = [r.get("t_pred") or r.get("ts") for r in records if r.get("src") == "live"]
    ts_all = live_ts or [r.get("t_pred") or r.get("ts") for r in records]
    start_ms = (min(ts_all) // MINUTE_MS) * MINUTE_MS
    price_series = raf.fetch_price_series(BinancePublicClient(), symbols, start_ms, last_closed_open)
    report = build_feedback_report(
        records=records, trades=trades, price_series=price_series,
        horizons_min=tuple(DEFAULT_HORIZONS_MIN), dedup_window_min=60,
        git_commit=get_current_git_commit(),
        generated_at=datetime.now(timezone.utc).isoformat())
    out_dir.mkdir(parents=True, exist_ok=True)
    date_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    stem = out_dir / f"{date_str}_stage3_feedback_{report['data_hash'][:8]}"
    stem.with_suffix(".json").write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    stem.with_suffix(".md").write_text(build_feedback_markdown(report), encoding="utf-8")

    found = _latest_report(out_dir, stem.with_suffix(".json"))
    prev_path, prev_report = (found if found else (None, None))
    drift = compare_feedback_reports(prev_report, report)
    alerts = drift["alerts"]
    delivery = {"status": "not_needed", "detail": "无漂移告警"}
    if alerts and notify:
        delivery = {"status": "", "detail": ""}
        status, detail = _send_telegram("⚠ 预测反馈漂移告警（阶段 6 子项 3）\n" + "\n".join(alerts[:10]))
        delivery = {"status": status, "detail": detail}
    elif alerts:
        delivery = {"status": "skipped_no_notify_flag", "detail": "--no-notify"}
    cycle_hash = hashlib.sha256(f"{report['data_hash']}|{(prev_report or {}).get('data_hash', '')}|{as_of_ms}".encode()).hexdigest()[:16]
    cycle = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "as_of": datetime.fromtimestamp(as_of_ms / 1000, tz=timezone.utc).isoformat(),
        "git_commit": get_current_git_commit(),
        "data_hash": cycle_hash,
        "current_report": {"path": str(stem.with_suffix(".json")), "data_hash": report["data_hash"]},
        "previous_report": ({"path": str(prev_path), "data_hash": prev_report.get("data_hash")} if prev_path else None),
        "drift": drift, "delivery": delivery,
    }
    cstem = out_dir / f"{date_str}_stage6_feedback_cycle_{cycle_hash[:8]}"
    cstem.with_suffix(".json").write_text(json.dumps(cycle, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    lines = ["# 阶段 6 子项 3：预测反馈循环与漂移对比", "",
             f"- as_of: `{cycle['as_of']}`；data_hash: `{cycle_hash}`",
             f"- 本期报告: `{cycle['current_report']['path']}`（{report['data_hash']}）",
             f"- 上期报告: `{cycle['previous_report']['path'] if cycle['previous_report'] else '无'}`",
             f"- 漂移告警: {len(alerts)} 条；投递: {delivery['status']}（{delivery['detail']}）", "",
             "| 指标 | 上期 | 本期 | Δ | 阈值 | 可比 | 告警 |", "|---|---|---|---|---|---|---|"]
    for r in drift["rows"]:
        lines.append(f"| {r['metric']} | {r['prev']} | {r['current']} | {r['delta']} | {r['threshold']} | {r['comparable']} | {r['alert']} |")
    if alerts:
        lines += ["", "## 告警明细", ""] + [f"- {a}" for a in alerts]
    cstem.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    now_iso = cycle["generated_at"]
    _write_state({
        "last_run_at": now_iso, "last_success_at": now_iso, "error": None,
        "as_of": cycle["as_of"], "data_hash": report["data_hash"],
        "previous_data_hash": (prev_report or {}).get("data_hash"),
        "drift_alerts": alerts, "delivery": delivery,
        "report_path": str(stem.with_suffix(".json")), "cycle_path": str(cstem.with_suffix(".json")),
    })
    cycle["_report_stem"] = str(stem)
    cycle["_cycle_stem"] = str(cstem)
    return cycle


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="阶段 6 子项 3：预测反馈自动化循环")
    ap.add_argument("--as-of", default=None)
    ap.add_argument("--db-path", default=str(ROOT / "data" / "dashboard" / "history.db"))
    ap.add_argument("--symbols", default="BTCUSDT,ETHUSDT")
    ap.add_argument("--out-dir", default=str(ROOT / "experiments"))
    ap.add_argument("--no-notify", action="store_true")
    args = ap.parse_args(argv)
    as_of_ms = _parse_iso_ms(args.as_of) if args.as_of else (int(time.time()) // MINUTE_MS) * MINUTE_MS
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    try:
        cycle = run_cycle(as_of_ms, args.db_path, symbols, Path(args.out_dir), notify=not args.no_notify)
    except Exception as e:
        prev_state = _read_state()
        _write_state({**prev_state, "last_run_at": datetime.now(timezone.utc).isoformat(),
                      "error": f"{type(e).__name__}: {str(e)[:200]}"})
        print(f"FEEDBACK_CYCLE_FAILED {type(e).__name__}: {e}")
        return 1
    print("REPORT", cycle["_report_stem"] + ".json")
    print("CYCLE", cycle["_cycle_stem"] + ".json")
    print("DATA_HASH", cycle["data_hash"])
    print(f"DRIFT_ALERTS {len(cycle['drift']['alerts'])} DELIVERY {cycle['delivery']['status']}")
    for a in cycle["drift"]["alerts"]:
        print("ALERT", a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

def _default_as_of_ms():
    return int(time.time() * 1000)
