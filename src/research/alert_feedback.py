"""告警/预测反馈闭环（阶段 3 子项 4）：对已落盘的预测记录做前向评估与校准。

数据来源（均为线上服务已持久化的真实记录，不用回测结果冒充线上表现）：
- `predictions` 表（dashboard history.db）：`p` 为涨概率、`direction`∈{-1,0,1}、
  `price0` 为预测时价格、`resolved/ret/y/hit/cover` 为到期结算字段；
  `src='live'` 是线上实时预测，`src='warm'` 是启动时登记的历史滚动回测预测，
  两者严格分开统计，warm 只作对照并显式标注「非线上」。
- `trades` 表：模拟盘已结算成交（方向性参考，非实盘）。
- 前向价格：由调用方注入 1m 收盘价序列（CLI 用共享 BinancePublicClient 拉取
  历史 K 线），对每条预测算 t+15m/1h/4h/24h 的实际收益。

已知缺口（如实标注，不编造）：
- `alerts` 表只有每个 key 的最后触发时间（key 为哈希）、无事件级历史与文案，
  告警级（急涨急跌/回撤/整数关口/巨鲸/链上）的逐条前向统计无数据可算；
  本报告的反馈对象是 predictions（预测本身经由整点摘要/决策推送，属已推送记录）。
- long 周期预测（15 天）大量未到期：其自身 horizon 的 resolved 统计为空缺，
  15m–24h 前向评估用价格序列算，与到期结算口径分开呈现。

确定性：纯函数，相同记录+价格序列两次构建数值一致；报告带数据哈希
（记录+价格序列规范化 SHA256）、配置快照哈希与 Git commit（调用方传入）。
"""

from __future__ import annotations

import bisect
import hashlib
import json
import re
from collections import defaultdict

DEFAULT_HORIZONS_MIN = (15, 60, 240, 1440)
CALIBRATION_BUCKETS = 10  # p∈[0,1] 等宽分箱

ALERTS_GAP_NOTE = (
    "alerts 表仅存每个 key 的最后触发时间（key 为哈希值），无事件级历史（时间/类型/文案），"
    "告警级 15m/1h/4h/24h 命中与重复统计无数据可算；本报告未用预测数据冒充告警表现。"
)


def _ms_to_iso(ms) -> str | None:
    if ms is None:
        return None
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def compute_records_hash(records: list[dict], trades: list[dict],
                         price_series: dict[str, list[tuple[int, float]]]) -> str:
    """记录+交易+价格序列的规范化 SHA256（任一变化哈希必变）。"""
    h = hashlib.sha256()
    for r in sorted(records, key=lambda x: x.get("id", 0)):
        fields = ("id", "ts", "t_pred", "k", "hz", "src", "p", "direction", "price0",
                  "matures", "resolved", "ret", "y", "hit", "cover")
        h.update("|".join(repr(r.get(f)) for f in fields).encode() + b"\n")
    h.update(b"trades:\n")
    for t in sorted(trades, key=lambda x: x.get("id", 0)):
        h.update("|".join(repr(t.get(f)) for f in ("id", "k", "pnl", "p", "reason")).encode() + b"\n")
    for symbol in sorted(price_series):
        h.update(f"prices:{symbol}\n".encode())
        for open_ms, close in price_series[symbol]:
            h.update(f"{open_ms}|{close!r}\n".encode())
    return h.hexdigest()


def compute_config_hash(horizons_min, dedup_window_min: int) -> str:
    payload = {"horizons_min": list(horizons_min), "dedup_window_min": dedup_window_min,
               "calibration_buckets": CALIBRATION_BUCKETS}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest(), payload


class _PriceIndex:
    """1m 收盘价序列索引：按 open_ms 二分，目标时刻落在某根 K 线内取其收盘价。"""

    def __init__(self, points: list[tuple[int, float]]):
        self.opens = [p[0] for p in points]
        self.closes = [p[1] for p in points]
        self.points = points

    def price_at(self, target_ms: int) -> float | None:
        i = bisect.bisect_right(self.opens, target_ms) - 1
        if i < 0:
            return None
        if target_ms - self.opens[i] >= 60_000:  # 数据缺口：最近一根远早于目标时刻
            return None
        return self.closes[i]


def _horizon_label(minutes: int) -> str:
    if minutes % 60 == 0:
        return f"{minutes // 60}h"
    return f"{minutes}m"


def _directional_stats(items: list[dict]) -> dict:
    """items: [{direction, signed_ret}] 已剔除中性/不可评估后的方向性样本。"""
    n = len(items)
    if n == 0:
        return {"n": 0, "hit_rate": None, "false_alarm_rate": None, "mean_signed_ret": None}
    hits = sum(1 for it in items if it["signed_ret"] > 0)
    return {
        "n": n,
        "hits": hits,
        "hit_rate": hits / n,
        "false_alarm_rate": 1 - hits / n,
        "mean_signed_ret": sum(it["signed_ret"] for it in items) / n,
    }


def _eval_horizon(records: list[dict], indexes: dict[str, _PriceIndex],
                    symbol_of, horizons_min) -> dict:
    """对一组预测记录逐 horizon 前向评估（调用方决定传 live 还是 warm）。"""
    out = {}
    for hmin in horizons_min:
        label = _horizon_label(hmin)
        evaluated: list[dict] = []
        by_k_items: dict[str, list[dict]] = defaultdict(list)
        n_neutral = n_unavailable = 0
        for r in records:
            direction = r.get("direction") or 0
            if direction == 0:
                n_neutral += 1
                continue
            t_pred = r.get("t_pred") or r.get("ts")
            price0 = r.get("price0")
            idx = indexes.get(symbol_of(r))
            fwd = idx.price_at(t_pred + hmin * 60_000) if (idx and t_pred and price0) else None
            if fwd is None or not price0:
                n_unavailable += 1
                continue
            signed = direction * (fwd / price0 - 1)
            item = {"direction": direction, "signed_ret": signed}
            evaluated.append(item)
            by_k_items[r.get("k")].append(item)
        out[label] = {
            "overall": _directional_stats(evaluated),
            "n_neutral_excluded": n_neutral,
            "n_unavailable_price": n_unavailable,
            "by_k": {k: _directional_stats(v) for k, v in sorted(by_k_items.items())},
        }
    return out


def _duplicate_stats(records: list[dict], dedup_window_min: int) -> dict:
    """重复率：同一 k、同一方向、距上一条同方向预测 ≤ 窗口的记录占比。"""
    window_ms = dedup_window_min * 60_000
    by_k: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        if (r.get("direction") or 0) != 0:
            by_k[r.get("k")].append(r)
    total_repeats = 0
    total_n = 0
    per_k = {}
    for k in sorted(by_k):
        rows = sorted(by_k[k], key=lambda x: x.get("t_pred") or x.get("ts") or 0)
        last_by_dir: dict[int, int] = {}
        repeats = 0
        for r in rows:
            t = r.get("t_pred") or r.get("ts") or 0
            d = r["direction"]
            if d in last_by_dir and t - last_by_dir[d] <= window_ms:
                repeats += 1
            last_by_dir[d] = t
        per_k[k] = {"n_directional": len(rows), "n_repeats": repeats,
                    "duplicate_rate": (repeats / len(rows)) if rows else None}
        total_repeats += repeats
        total_n += len(rows)
    return {
        "dedup_window_min": dedup_window_min,
        "n_directional": total_n,
        "n_repeats": total_repeats,
        "duplicate_rate": (total_repeats / total_n) if total_n else None,
        "by_k": per_k,
    }


def _calibration(records: list[dict]) -> dict:
    """已结算记录的概率校准：等宽分箱的平均 p vs 实际上涨频率 + Brier + 区间覆盖。"""
    resolved = [r for r in records if r.get("resolved") == 1 and r.get("y") is not None and r.get("p") is not None]
    buckets = []
    for b in range(CALIBRATION_BUCKETS):
        lo, hi = b / CALIBRATION_BUCKETS, (b + 1) / CALIBRATION_BUCKETS
        in_b = [r for r in resolved if lo <= r["p"] < hi or (b == CALIBRATION_BUCKETS - 1 and r["p"] == 1.0)]
        if in_b:
            mean_p = sum(r["p"] for r in in_b) / len(in_b)
            up_rate = sum(r["y"] for r in in_b) / len(in_b)
        else:
            mean_p = up_rate = None
        buckets.append({"bucket": f"{lo:.1f}-{hi:.1f}", "n": len(in_b),
                        "mean_p": mean_p, "realized_up_rate": up_rate,
                        "gap": (mean_p - up_rate) if mean_p is not None else None})
    n = len(resolved)
    return {
        "n_resolved": n,
        "brier": (sum((r["p"] - r["y"]) ** 2 for r in resolved) / n) if n else None,
        "own_horizon_hit_rate": (sum(1 for r in resolved if r.get("hit") == 1) / n) if n else None,
        "interval_coverage": (
            sum(1 for r in resolved if r.get("cover") == 1) / n) if n else None,
        "buckets": buckets,
    }


def _trade_stats(trades: list[dict]) -> dict:
    def agg(rows):
        if not rows:
            return {"n": 0, "win_rate": None, "total_pnl": 0.0}
        return {"n": len(rows),
                "win_rate": sum(1 for t in rows if (t.get("pnl") or 0) > 0) / len(rows),
                "total_pnl": sum(t.get("pnl") or 0.0 for t in rows)}

    by_reason: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        by_reason[t.get("reason")].append(t)
    return {**agg(trades),
            "by_k": {k: agg([t for t in trades if t.get("k") == k])
                     for k in sorted({t.get("k") for t in trades})},
            "by_reason": {k: agg(v) for k, v in sorted(by_reason.items())}}


def build_feedback_report(
    *,
    records: list[dict],
    trades: list[dict],
    price_series: dict[str, list[tuple[int, float]]],
    horizons_min=DEFAULT_HORIZONS_MIN,
    dedup_window_min: int = 60,
    git_commit: str | None = None,
    generated_at: str | None = None,
) -> dict:
    """构建反馈报告（纯函数）。symbol 由 k 前缀映射：短名_周期 → 短名+USDT（如 SOL_short→SOLUSDT）。"""
    def symbol_of(r):
        m = re.match(r"^([A-Z0-9]+)_(?:short|long)$", str(r.get("k") or ""))
        return f"{m.group(1)}USDT" if m else None

    indexes = {s: _PriceIndex(pts) for s, pts in price_series.items()}
    live = [r for r in records if r.get("src") == "live"]
    warm = [r for r in records if r.get("src") == "warm"]
    other = [r for r in records if r.get("src") not in ("live", "warm")]

    horizons = _eval_horizon(live, indexes, symbol_of, horizons_min)
    dup = _duplicate_stats(live, dedup_window_min)

    ts_all = [r.get("t_pred") or r.get("ts") for r in records
              if (r.get("t_pred") or r.get("ts"))]

    gaps = [ALERTS_GAP_NOTE]
    long_live_unresolved = [r for r in live if r.get("hz") == "long" and r.get("resolved") != 1]
    if long_live_unresolved:
        gaps.append(
            f"long 周期 live 预测 unresolved n={len(long_live_unresolved)}（15 天 horizon 未到期），"
            "自身 horizon 的结算统计为空缺；表中 15m–24h 为价格序列前向评估，与到期结算口径分开。")
    if warm:
        gaps.append(
            f"warm 记录 n={len(warm)} 为启动时登记的历史滚动回测预测，仅出现在 warm 校准对照中，不计入线上口径。")
    if other:
        gaps.append(f"src 非 live/warm 的记录 n={len(other)} 未纳入任何口径，已在计数中单列。")
    for label, section in horizons.items():
        if section["n_unavailable_price"]:
            gaps.append(
                f"{label} horizon 有 n={section['n_unavailable_price']} 条 live 方向性预测无可用前向价格"
                "（超出价格序列范围或序列缺口），已在该 horizon 的 n_unavailable_price 如实计数。")
    if not price_series:
        gaps.append("未注入价格序列：前向 horizon 评估全部不可用，仅校准/重复/成交统计可用。")

    hints = []
    for label, section in horizons.items():
        n = section["overall"]["n"]
        if 0 < n < 30:
            hints.append(f"{label} 可评估样本偏少（n={n}），命中率仅作参考。")
        elif n == 0:
            hints.append(f"{label} 无可评估的 live 方向性样本。")

    config_hash, config_payload = compute_config_hash(horizons_min, dedup_window_min)
    return {
        "schema_version": 1,
        "generated_at": generated_at,
        "git_commit": git_commit,
        "config": {**config_payload, "config_hash": config_hash},
        "data_hash": compute_records_hash(records, trades, price_series),
        "sources": {
            "n_predictions": len(records),
            "n_live": len(live), "n_warm": len(warm), "n_other_src": len(other),
            "range_start": _ms_to_iso(min(ts_all)) if ts_all else None,
            "range_end": _ms_to_iso(max(ts_all)) if ts_all else None,
            "n_trades": len(trades),
            "price_series": {s: {"n_bars": len(pts),
                                 "start": _ms_to_iso(pts[0][0]) if pts else None,
                                 "end": _ms_to_iso(pts[-1][0]) if pts else None}
                             for s, pts in sorted(price_series.items())},
        },
        "forward_horizons_live": horizons,
        "duplicate_rate_live": dup,
        "calibration": {
            "live": _calibration(live),
            "warm_historical_not_online": _calibration(warm),
        },
        "sim_trades": _trade_stats(trades),
        "gaps": gaps,
        "hints": hints,
    }


def build_feedback_markdown(report: dict) -> str:
    """反馈报告 Markdown 渲染（确定性，无随机内容）。"""
    def fmt(x, nd=2):
        return "—" if x is None else f"{x:.{nd}f}"

    lines = [
        "# Forest Clock 告警/预测反馈报告（阶段 3 子项 4）",
        "",
        f"- **生成时间（UTC）：** {report.get('generated_at') or '（未记录）'}",
        f"- **Git commit：** {report.get('git_commit') or '（未能自动获取）'}",
        f"- **数据哈希：** `{report['data_hash']}`",
        f"- **配置哈希：** `{report['config']['config_hash']}`",
        f"- **配置：** horizons={report['config']['horizons_min']} 分钟，重复判定窗口={report['config']['dedup_window_min']} 分钟",
        "",
        "## 数据来源与口径",
        "",
    ]
    src = report["sources"]
    lines.append(
        f"- predictions 共 {src['n_predictions']} 条（live={src['n_live']}，warm={src['n_warm']}，其他src={src['n_other_src']}），"
        f"时间范围 {src['range_start']} ~ {src['range_end']}；模拟成交 {src['n_trades']} 条。")
    for sym, ps in src["price_series"].items():
        lines.append(f"- 价格序列 {sym}：{ps['n_bars']} 根 1m K 线（{ps['start']} ~ {ps['end']}）。")
    lines += ["", "## 前向评估（live 方向性预测，中性预测已剔除）", "",
              "| horizon | 可评估 n | 命中率 | 误报率 | 平均方向收益 | 无价格不可评估 |",
              "|---|---|---|---|---|---|"]
    for label, sec in report["forward_horizons_live"].items():
        o = sec["overall"]
        lines.append(
            f"| {label} | {o['n']} | {fmt(o['hit_rate'])} | {fmt(o['false_alarm_rate'])} | "
            f"{fmt(o['mean_signed_ret'], 4)} | {sec['n_unavailable_price']} |")
    dup = report["duplicate_rate_live"]
    lines += ["", "## 重复率（live）", "",
              f"- 方向性预测 {dup['n_directional']} 条，重复（同 k 同方向、窗口内）{dup['n_repeats']} 条，"
              f"重复率 {fmt(dup['duplicate_rate'])}（窗口 {dup['dedup_window_min']} 分钟）。",
              "", "## 概率校准（已结算记录：平均 p vs 实际上涨频率）", ""]
    for scope in ("live", "warm_historical_not_online"):
        cal = report["calibration"][scope]
        tag = "live（线上）" if scope == "live" else "warm（历史回测登记，非线上，仅对照）"
        lines.append(
            f"- {tag}：已结算 n={cal['n_resolved']}，Brier={fmt(cal['brier'], 4)}，"
            f"自身 horizon 命中率={fmt(cal['own_horizon_hit_rate'])}，区间覆盖率（q10–q90）={fmt(cal['interval_coverage'])}")
        for b in cal["buckets"]:
            if b["n"]:
                lines.append(
                    f"  - p∈{b['bucket']}：n={b['n']}，平均p={fmt(b['mean_p'])}，实际上涨率={fmt(b['realized_up_rate'])}，差={fmt(b['gap'])}")
    st = report["sim_trades"]
    lines += ["", "## 模拟成交结算（方向性参考，非实盘）", "",
              f"- 共 {st['n']} 条，胜率 {fmt(st['win_rate'])}，总盈亏 {fmt(st['total_pnl'])}。", ""]
    if report["gaps"]:
        lines += ["## 数据缺口与口径声明", ""]
        lines += [f"- {g}" for g in report["gaps"]]
        lines.append("")
    if report["hints"]:
        lines += ["## 提示", ""]
        lines += [f"- {h}" for h in report["hints"]]
        lines.append("")
    return "\n".join(lines)
