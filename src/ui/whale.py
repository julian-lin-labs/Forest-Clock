"""Hyperliquid 巨鲸地址监控（采集 / 开仓时间还原 / 异动检测 / 缓存）。

对接官方公开接口 https://api.hyperliquid.xyz/info（无需 API Key）：
- clearinghouseState：当前永续持仓（coin/szi/entryPx/leverage/uPnl/liq）。
- userFills：历史成交，按币种与当前方向回溯「当前仓位建立/最近加仓」的时间与价格
  （持仓快照不直接带开仓时间，只能靠成交记录还原）。

防抖与门槛（避免资金费结算 / 碎单刷屏）：
- 同一「秒」内的连续碎单合并为一条（按 time 取整到秒聚合）。
- 仅当持仓变动价值 ≥ MOVE_THRESHOLD_USD（默认 $10,000）才视为有效异动。

异动检测：对比前后快照，识别 新开仓 / 平仓 / 方向反转 / 增减仓。
本模块只负责采集与判定，不直接发消息；由调用方（Engine）决定如何推送。
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request

HL_INFO_URL = "https://api.hyperliquid.xyz/info"
DEFAULT_ADDRESS = os.environ.get("TB_WHALE_ADDRESS", "")  # 由用户配置要监控的 Hyperliquid 地址
POLL_SEC = 20                 # 后台轮询间隔
MOVE_THRESHOLD_USD = 10_000.0  # 有效异动门槛：持仓变动价值阈值
DEDUP_SEC = 2                 # 碎单合并窗口（秒）
EVENT_MAX_AGE_SEC = 900       # 成交时间超过 15 分钟的异动不推送（视为历史成交，防重启误报旧消息）


def _post(body: dict, timeout: int = 15) -> object:
    req = urllib.request.Request(
        HL_INFO_URL, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "ForestClock/whale"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class HyperliquidWhale:
    """单个 Hyperliquid 地址的持仓监控器（线程安全，缓存最新快照）。"""

    def __init__(self, address: str = DEFAULT_ADDRESS, poll_sec: int = POLL_SEC,
                 on_event=None, label: str = "巨鲸") -> None:
        self.address = address
        self.label = label
        self.poll_sec = poll_sec
        self._on_event = on_event          # 回调：on_event(event_dict)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self.snapshot: dict = {"ok": False, "positions": [], "ts": 0}
        self.last_change: dict = {}        # coin -> 最近变动信息
        self._prev_positions: dict[str, float] = {}   # coin -> szi（上次快照，用于对比）
        self._primed = False               # 首轮只登记不推送（避免重启后把既有持仓误报为「新开仓」）

    # ---------- 采集 ----------

    def _fetch_state(self) -> dict:
        d = _post({"type": "clearinghouseState", "user": self.address})
        ms = d.get("marginSummary", {}) or {}
        positions = []
        for ap in d.get("assetPositions", []) or []:
            p = ap.get("position", {}) or {}
            szi = float(p.get("szi") or 0)
            if szi == 0:
                continue
            lev = p.get("leverage") or {}
            positions.append({
                "coin": p.get("coin"), "szi": szi,
                "side": "多" if szi > 0 else "空",
                "entry_px": float(p.get("entryPx") or 0),
                "leverage": lev.get("value") if isinstance(lev, dict) else lev,
                "leverage_type": lev.get("type") if isinstance(lev, dict) else "",
                "upnl": float(p.get("unrealizedPnl") or 0),
                "liq_px": float(p.get("liquidationPx") or 0) if p.get("liquidationPx") else None,
                "notional": abs(szi) * float(p.get("entryPx") or 0),
            })
        return {"ok": True, "account_value": float(ms.get("accountValue") or 0),
                "margin_used": float(ms.get("totalMarginUsed") or 0),
                "positions": positions, "ts": time.time()}

    def _fetch_fills(self) -> list[dict]:
        d = _post({"type": "userFills", "user": self.address})
        return d if isinstance(d, list) else []

    @staticmethod
    def _open_time_for(fills: list[dict], coin: str, side: str) -> dict | None:
        """按币种 + 当前方向，从最新往前回溯当前仓位的建立/最近加仓时间与价格。

        规则：找最近一笔同方向的 Open 成交（dir='Open Long'/'Open Short'）。
        同秒碎单合并：把时间戳（ms）取整到秒，累加成交量、以量加权均价。
        """
        want_dir = "Open Long" if side == "多" else "Open Short"
        bucket: dict[int, dict] = {}
        for f in fills:
            if f.get("coin") != coin or f.get("dir") != want_dir:
                continue
            sec = int(f.get("time", 0)) // 1000
            px, sz = float(f.get("px") or 0), abs(float(f.get("sz") or 0))
            b = bucket.setdefault(sec, {"ts_ms": int(f.get("time", 0)), "px_sz": 0.0, "sz_sum": 0.0})
            b["px_sz"] += px * sz
            b["sz_sum"] += sz
        if not bucket:
            return None
        latest = max(bucket.values(), key=lambda b: b["ts_ms"])
        avg_px = latest["px_sz"] / latest["sz_sum"] if latest["sz_sum"] else 0.0
        return {"open_ms": latest["ts_ms"], "avg_px": round(avg_px, 6), "open_sz": round(latest["sz_sum"], 6)}

    # ---------- 异动检测 ----------

    def _detect_change(self, positions: list[dict]) -> list[dict]:
        """对比前后 szi，识别新开仓/平仓/反转/增减仓；仅返回超阈值的有效异动。"""
        cur = {p["coin"]: p for p in positions}
        events = []
        for coin, p in cur.items():
            prev = self._prev_positions.get(coin, 0.0)
            delta = p["szi"] - prev
            if abs(delta) * p["entry_px"] < MOVE_THRESHOLD_USD:
                continue  # 低于门槛：碎单/资金费变动，忽略
            if prev == 0:
                kind = "新开仓"
            elif p["szi"] == 0:
                kind = "平仓"
            elif (prev > 0) != (p["szi"] > 0):
                kind = "方向反转"
            else:
                kind = "加仓" if abs(p["szi"]) > abs(prev) else "减仓"
            events.append({"kind": kind, "coin": coin, "side": p["side"], "label": self.label,
                           "szi": p["szi"], "prev_szi": prev, "delta_szi": delta,
                           "entry_px": p["entry_px"], "notional": p["notional"],
                           "leverage": p.get("leverage"), "upnl": p.get("upnl", 0.0),
                           "liq_px": p.get("liq_px"),
                           "delta_usd": abs(delta) * p["entry_px"], "ts": time.time()})
        for coin, prev in self._prev_positions.items():
            if coin not in cur and prev != 0:
                events.append({"kind": "平仓", "coin": coin, "side": "-", "label": self.label,
                               "szi": 0.0, "prev_szi": prev, "delta_szi": -prev, "entry_px": 0.0,
                               "notional": 0.0, "delta_usd": 0.0, "ts": time.time()})
        return events

    # ---------- 主循环 ----------

    def _tick(self) -> None:
        try:
            state = self._fetch_state()
            fills = self._fetch_fills()
        except Exception:
            return
        with self._lock:
            for p in state["positions"]:
                info = self._open_time_for(fills, p["coin"], p["side"])
                if info:
                    p["open_ms"] = info["open_ms"]
                    p["open_avg_px"] = info["avg_px"]
            first = not self._primed
            events = self._detect_change(state["positions"])
            # 事件时间用真实开/加仓成交时间（有则用），否则用采集时刻
            now_s = time.time()
            open_ms_map = {p["coin"]: p.get("open_ms") for p in state["positions"]}
            for e in events:
                e["ts"] = (open_ms_map.get(e["coin"]) or int(now_s * 1000)) / 1000.0
                e["trade_s"] = e["ts"]   # 明确：这是成交时间
            self._prev_positions = {p["coin"]: p["szi"] for p in state["positions"]}
            self.snapshot = state
            self._primed = True
        if first:
            return   # 首轮只登记，不推送（重启后不误报既有持仓为新开仓）
        # 只推"最近发生"的异动：成交时间超过 EVENT_MAX_AGE_SEC 的视为历史成交，丢弃（防止重启/补数据把旧成交当新异动）
        now_s = time.time()
        events = [e for e in events if now_s - e.get("ts", now_s) <= EVENT_MAX_AGE_SEC]
        if events and self._on_event:
            for e in events:
                try:
                    self._on_event(e)
                except Exception:
                    pass

    def run(self) -> None:
        while not self._stop.is_set():
            self._tick()
            self._stop.wait(self.poll_sec)

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self.run, daemon=True, name="whale")
        t.start()
        return t

    def stop(self) -> None:
        self._stop.set()

    def get_snapshot(self) -> dict:
        with self._lock:
            return dict(self.snapshot)

    def format_digest(self, zh: bool = True) -> str:
        """格式化为电报汇报段（拼接进预测消息）。"""
        snap = self.get_snapshot()
        title = f"🐋 {self.label}动向（Hyperliquid）" if zh else f"🐋 {self.label} Tracker (Hyperliquid)"
        if not snap.get("ok") or not snap.get("positions"):
            return (title + "\n• 暂无持仓数据" if zh else title + "\n• No position data")
        lines = [title]
        for p in snap["positions"]:
            val = p["notional"]
            open_s = time.strftime("%m-%d %H:%M", time.localtime(p.get("open_ms", 0) / 1000)) if p.get("open_ms") else ("未知" if zh else "unknown")
            px = p.get("open_avg_px") or p["entry_px"]
            side = p["side"] if zh else ("Long" if p["side"] == "多" else "Short")
            if zh:
                lines.append(
                    f"• {p['coin']} {side}｜仓位 {abs(p['szi']):,.4f}（≈${val:,.0f}）"
                    f"｜杠杆 {p.get('leverage') or '-'}x"
                    f"｜开/加仓 {px:,.2f} @ {open_s}"
                    f"｜浮盈 {p['upnl']:+,.0f}")
            else:
                lines.append(
                    f"• {p['coin']} {side} | size {abs(p['szi']):,.4f} (≈${val:,.0f})"
                    f" | {p.get('leverage') or '-'}x"
                    f" | entry {px:,.2f} @ {open_s}"
                    f" | uPnL {p['upnl']:+,.0f}")
        return "\n".join(lines)


def format_event(event: dict) -> str:
    """异动事件 → 电报文本。"""
    open_s = time.strftime("%m-%d %H:%M:%S", time.localtime(event["ts"]))
    label = event.get("label", "巨鲸")
    lev = event.get("leverage")
    lev_s = f"{lev}x" if lev else "—"
    upnl = event.get("upnl")
    upnl_s = f"{upnl:+,.0f}" if upnl is not None else "—"
    liq = event.get("liq_px")
    liq_s = f"｜强平 {liq:,.0f}" if liq else ""
    return (f"🐋 {label}异动：{event['kind']}\n"
            f"• {event['coin']} {event['side']}｜持仓 {event['prev_szi']:,.4f} → {event['szi']:,.4f}"
            f"（变动 ${event['delta_usd']:,.0f}）\n"
            f"• 成交价 {event['entry_px']:,.2f}｜杠杆 {lev_s}｜浮动盈亏 {upnl_s} USDT{liq_s}\n"
            f"• 成交时间 {open_s}")
