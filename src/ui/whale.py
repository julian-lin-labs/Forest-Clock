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
import re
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
WATCHLIST_PATH = os.environ.get("TB_WHALE_WATCHLIST", "")  # 关注地址配置文件路径（JSON）


def _post(body: dict, timeout: int = 15) -> object:
    req = urllib.request.Request(
        HL_INFO_URL, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "ForestClock/whale"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _normalize_whale_label(label) -> str:
    """标签统一编号：去掉尾部括号后缀（如「巨鲸3号(NMTD)」→「巨鲸3号」），推送与看板一致。"""
    s = str(label or "").strip()
    cleaned = re.sub(r"\s*\([^)]*\)\s*$", "", s).strip()
    return cleaned or s


class HyperliquidWhale:
    """单个 Hyperliquid 地址的持仓监控器（线程安全，缓存最新快照）。"""

    def __init__(self, address: str = DEFAULT_ADDRESS, poll_sec: int = POLL_SEC,
                 on_event=None, label: str = "巨鲸",
                 move_threshold_usd: float = MOVE_THRESHOLD_USD,
                 notify_tg: bool = True, notify_email: bool = True, digest: bool = True, enabled: bool = True,
                 joined_at: float | None = None, joined_account_value: float | None = None,
                 xyz_baseline_adjusted: bool = False,
                 health_cb=None) -> None:
        self.address = address
        self.label = _normalize_whale_label(label)
        self.poll_sec = poll_sec
        self.move_threshold_usd = float(move_threshold_usd)   # 每实例独立的异动门槛
        self.notify_tg = bool(notify_tg)                      # 是否发电报
        self.notify_email = bool(notify_email)                # 是否发邮件
        self.digest = bool(digest)                            # 是否加入每小时汇报
        self.enabled = bool(enabled)                          # 是否启用该地址监控（侧边栏开关）
        self.joined_at = joined_at                            # 加入关注的时间戳
        self.joined_account_value = joined_account_value      # 加入时的账户总价值（用于计算加入后盈亏）
        self._on_event = on_event          # 回调：on_event(event_dict)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self.snapshot: dict = {"ok": False, "positions": [], "ts": 0}
        self.last_change: dict = {}        # coin -> 最近变动信息
        self._prev_positions: dict[str, object] = {}   # coin -> 上一快照完整信息 dict（或 float szi 兼容旧测试）
        self._primed = False               # 首轮只登记不推送（避免重启后把既有持仓误报为「新开仓」）
        self._absent_streak: dict[str, int] = {}  # 仓位从列表消失的连续轮次（≥2 才确认平仓，防接口抖动误报）
        self._xyz_baseline_adjusted = bool(xyz_baseline_adjusted)
        self._health_cb = health_cb        # 可选健康上报回调 (key, ok, err)

    def to_config(self) -> dict:
        """导出该地址的配置（用于持久化到 watchlist.json）。"""
        return {
            "address": self.address,
            "label": self.label,
            "move_threshold_usd": self.move_threshold_usd,
            "notify_tg": self.notify_tg,
            "notify_email": self.notify_email,
            "enabled": getattr(self, "enabled", True), "digest": self.digest,
            "joined_at": self.joined_at,
            "joined_account_value": self.joined_account_value,
            "xyz_baseline_adjusted": self._xyz_baseline_adjusted,
        }

    @classmethod
    def from_config(cls, cfg: dict, on_event=None, health_cb=None) -> "HyperliquidWhale":
        """从配置字典创建实例。"""
        return cls(
            address=cfg.get("address", ""),
            label=cfg.get("label", "链上地址"),
            poll_sec=POLL_SEC,
            on_event=on_event,
            move_threshold_usd=cfg.get("move_threshold_usd", MOVE_THRESHOLD_USD),
            notify_tg=cfg.get("notify_tg", True),
            notify_email=cfg.get("notify_email", True),
            digest=cfg.get("digest", True),
            enabled=bool(cfg.get("enabled", True)),
            joined_at=cfg.get("joined_at"),
            joined_account_value=cfg.get("joined_account_value"),
            xyz_baseline_adjusted=bool(cfg.get("xyz_baseline_adjusted", False)),
            health_cb=health_cb,
        )

    # ---------- 采集 ----------

    @staticmethod

    def _parse_clearinghouse(d: dict) -> dict:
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
        return {"account_value": float(ms.get("accountValue") or 0),
                "margin_used": float(ms.get("totalMarginUsed") or 0),
                "positions": positions}

    def _fetch_state(self) -> dict:
        # 主 dex + xyz builder dex 合并：xyz:XYZ100 等 builder 仓位不在主接口返回里（按 dex 单独查），
        # xyz 查询失败只降级为缺该 dex 仓位，不拖垮主快照。
        main = self._parse_clearinghouse(_post({"type": "clearinghouseState", "user": self.address}))
        positions = list(main["positions"])
        account_value, margin_used, xyz_account_value = main["account_value"], main["margin_used"], 0.0
        try:
            xd = self._parse_clearinghouse(_post({"type": "clearinghouseState", "user": self.address, "dex": "xyz"}))
            positions += xd["positions"]
            xyz_account_value = xd["account_value"]
            account_value += xd["account_value"]
            margin_used += xd["margin_used"]
            xyz_degraded = False
        except Exception:
            # xyz 查询失败不得把已有 xyz 仓位当成清仓：沿用上一快照的 xyz 仓位占位（标 xyz_degraded），
            # 避免 _detect_change 误报平仓（11:47 XYZ100 误报平仓即此因）。
            carried = [dict(p) for p in (self.snapshot.get("positions") or [])
                       if str(p.get("coin") or "").startswith("xyz:")]
            positions += carried
            xyz_degraded = True
        return {"ok": True, "account_value": account_value,
                "margin_used": margin_used, "xyz_account_value": xyz_account_value,
                "xyz_degraded": xyz_degraded,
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

    def _fetch_marks(self) -> dict:
        """现价表（主 dex + xyz dex 的 allMids），失败返回已得部分/空表，绝不抛错。"""
        marks: dict[str, float] = {}
        for body in ({"type": "allMids"}, {"type": "allMids", "dex": "xyz"}):
            try:
                d = _post(body, timeout=10) or {}
                for k, v in d.items():
                    try:
                        marks[k] = float(v)
                    except (TypeError, ValueError):
                        pass
            except Exception:
                pass
        return marks

    @staticmethod
    def _prev_szi(prev) -> float:
        return float(prev.get("szi") or 0) if isinstance(prev, dict) else float(prev or 0)

    @staticmethod
    def _prev_get(prev, name):
        return prev.get(name) if isinstance(prev, dict) else None

    def _close_price(self, fills: list[dict], coin: str, prev_szi: float, marks, prev):
        """平仓成交价优先级：本仓位平仓成交(Close *)加权均价 → 反向开仓成交(旧口径兜底)
        → 检测时现价(mark) → 上一快照 mark；全无返回 (None, 'unknown')，禁止 0.0 冒充。

        返回 (价格, 依据, 成交时间ms)。成交时间ms 为 0 表示没拿到成交（价格来自本轮现价/上帧 mark），
        调用方不得把它当成交时间用。
        """
        want_dir = "Close Long" if prev_szi > 0 else "Close Short"
        bucket: dict[int, dict] = {}
        for f in fills:
            if f.get("coin") != coin or f.get("dir") != want_dir:
                continue
            sec = int(f.get("time", 0)) // 1000
            px, sz = float(f.get("px") or 0), abs(float(f.get("sz") or 0))
            b = bucket.setdefault(sec, {"ts_ms": int(f.get("time", 0)), "px_sz": 0.0, "sz_sum": 0.0})
            b["px_sz"] += px * sz
            b["sz_sum"] += sz
        if bucket:
            latest = max(bucket.values(), key=lambda b: b["ts_ms"])
            if latest["sz_sum"]:
                return round(latest["px_sz"] / latest["sz_sum"], 6), "fills_close", latest["ts_ms"]
        opp_side = "空" if prev_szi > 0 else "多"
        info = self._open_time_for(fills, coin, opp_side)
        if info and info.get("open_sz", 0) > 0:
            return info["avg_px"], "fills_open_opposite", int(info.get("open_ms") or 0)
        if marks and marks.get(coin):
            return marks[coin], "mark_now", 0
        pm = self._prev_get(prev, "mark_px")
        if pm:
            return pm, "prev_mark", 0
        return None, "unknown", 0

    def _detect_change(self, positions: list[dict], fills: list[dict], marks: dict | None = None) -> list[dict]:
        """对比前后 szi，识别新开仓/平仓/方向反转/增减仓；仅返回超阈值的有效异动。

        平仓/方向反转时，成交价从同币种最近的反向成交（fills）按量加权取均价；
        取不到时再回退到该币种上一快照的开仓价，避免把 0.0 当成成交价推送。
        """
        cur = {p["coin"]: p for p in positions}
        events = []
        for coin, p in cur.items():
            self._absent_streak.pop(coin, None)
            prev_raw = self._prev_positions.get(coin, 0.0)
            prev = self._prev_szi(prev_raw)
            prev_entry = self._prev_get(prev_raw, "open_avg_px") or self._prev_get(prev_raw, "entry_px")
            delta = p["szi"] - prev
            if abs(delta) * p["entry_px"] < self.move_threshold_usd:
                continue  # 低于门槛：碎单/资金费变动，忽略
            if prev == 0:
                kind = "新开仓"
            elif p["szi"] == 0:
                kind = "平仓"
            elif (prev > 0) != (p["szi"] > 0):
                kind = "方向反转"
            else:
                kind = "加仓" if abs(p["szi"]) > abs(prev) else "减仓"
            entry_px = p["entry_px"]
            close_px = None
            pnl_est = None
            pnl_basis = None
            trade_ms = 0
            if kind in ("平仓", "方向反转"):
                close_px, pnl_basis, trade_ms = self._close_price(fills, coin, prev, marks, prev_raw)
                entry_px = close_px
                if close_px is not None and prev_entry:
                    pnl_est = round((close_px - prev_entry) * abs(prev) * (1 if prev > 0 else -1), 2)
            else:
                info = self._open_time_for(fills, coin, p.get("side") or ("多" if p["szi"] > 0 else "空"))
                if info:
                    trade_ms = int(info.get("open_ms") or 0)
            events.append({"kind": kind, "coin": coin, "side": p["side"], "label": self.label, "address": self.address,
                           "szi": p["szi"], "prev_szi": prev, "delta_szi": delta,
                           "entry_px": entry_px, "prev_entry_px": prev_entry, "close_px": close_px, "pnl_est": pnl_est,
                           "pnl_basis": pnl_basis,
                           "notional": p["notional"],
                           "leverage": p.get("leverage"), "upnl": p.get("upnl", 0.0),
                           "liq_px": p.get("liq_px"),
                           # 事件时间 = 真实成交时间；取不到成交时留 0 由上层补采集时刻（去重键另用 trade_ms）
                           "trade_ms": trade_ms,
                           "delta_usd": abs(delta) * entry_px if entry_px else 0.0, "ts": (trade_ms / 1000.0) if trade_ms else time.time()})
        for coin, prev_raw in self._prev_positions.items():
            prev = self._prev_szi(prev_raw)
            if coin not in cur and prev != 0:
                streak = self._absent_streak.get(coin, 0) + 1
                self._absent_streak[coin] = streak
                if streak < 2:
                    # 从列表消失首轮：疑似接口抖动（xyz dex 空返回等），注入上一仓位 stub 保持
                    # _prev 与快照，下一轮仍缺失才确认平仓（延迟一轮 20s，换取不误报）。
                    positions.append({"coin": coin, "szi": prev, "side": "多" if prev > 0 else "空",
                                      "entry_px": self._prev_get(prev_raw, "entry_px") or 0.0,
                                      "open_avg_px": self._prev_get(prev_raw, "open_avg_px"),
                                      "mark_px": self._prev_get(prev_raw, "mark_px"),
                                      "leverage": self._prev_get(prev_raw, "leverage"),
                                      "leverage_type": "", "upnl": 0.0, "liq_px": None,
                                      "notional": abs(prev) * (self._prev_get(prev_raw, "entry_px") or 0.0)})
                    continue
                self._absent_streak.pop(coin, None)
                # 整仓消失路径：成交价 fills 反向成交 → 本轮现价 → 上一快照 mark；禁止 0.00（bug 根因恒 None 分支已改）
                close_px, pnl_basis, trade_ms = self._close_price(fills, coin, prev, marks, prev_raw)
                prev_entry = self._prev_get(prev_raw, "open_avg_px") or self._prev_get(prev_raw, "entry_px")
                pnl_est = (round((close_px - prev_entry) * abs(prev) * (1 if prev > 0 else -1), 2)
                           if close_px is not None and prev_entry else None)
                events.append({"kind": "平仓", "coin": coin, "side": "-", "label": self.label, "address": self.address,
                               "szi": 0.0, "prev_szi": prev, "delta_szi": -prev, "entry_px": close_px, "prev_entry_px": prev_entry,
                               "close_px": close_px, "pnl_est": pnl_est, "pnl_basis": pnl_basis,
                               "trade_ms": trade_ms,
                               "notional": 0.0, "delta_usd": abs(prev) * close_px if close_px else 0.0,
                               "ts": (trade_ms / 1000.0) if trade_ms else time.time()})
        return events

    # ---------- 主循环 ----------

    def _tick(self) -> tuple[bool, str | None]:
        if not getattr(self, "enabled", True):
            return True, None  # 已暂停：不采集、不检测事件（快照保留上次）
        try:
            state = self._fetch_state()
            fills = self._fetch_fills()
            marks = self._fetch_marks()
        except Exception as e:
            return False, f"{type(e).__name__}: {str(e)[:80]}"
        with self._lock:
            for p in state["positions"]:
                if p["coin"] in marks:
                    p["mark_px"] = marks[p["coin"]]
                info = self._open_time_for(fills, p["coin"], p["side"])
                if info:
                    p["open_ms"] = info["open_ms"]
                    p["open_avg_px"] = info["avg_px"]
            first = not self._primed
            events = self._detect_change(state["positions"], fills, marks)
            # 事件时间用真实成交时间（开/加/减/平仓各自的成交时刻），取不到才用采集时刻。
            # 平仓/反转在 _detect_change 里已按 Close 成交时间算好，不能被开仓时间覆盖。
            now_s = time.time()
            open_ms_map = {p["coin"]: p.get("open_ms") for p in state["positions"]}
            for e in events:
                if not e.get("trade_ms"):
                    e["trade_ms"] = int(open_ms_map.get(e["coin"]) or 0)
                e["ts"] = (e["trade_ms"] or int(now_s * 1000)) / 1000.0
                e["trade_s"] = e["ts"]   # 明确：这是成交时间
            _new_prev = {p["coin"]: {
                "szi": p["szi"], "entry_px": p.get("entry_px"),
                "open_avg_px": p.get("open_avg_px"), "upnl": p.get("upnl"),
                "mark_px": p.get("mark_px"), "leverage": p.get("leverage"),
                "side": p.get("side")} for p in state["positions"]}
            # 暂缺保留：本轮缺失但未达确认平仓（缺失计数<2）的仓位保留在 _prev 里，
            # 数据抖动恢复后按原仓位比对，不会误报「新开仓」（xyz:SPCX 误判即此因）。
            for _coin, _praw in self._prev_positions.items():
                if _coin not in _new_prev and self._absent_streak.get(_coin, 0) < 2:
                    _new_prev[_coin] = _praw
            self._prev_positions = _new_prev
            self.snapshot = state
            if self.joined_account_value is None:
                self.joined_account_value = state.get("account_value", 0)
                self._xyz_baseline_adjusted = True  # 首次基线已是合并口径，无需再调整
            elif not self._xyz_baseline_adjusted:
                # 旧基线为主 dex 口径：一次性并入当前 xyz 账户价值，避免合并后加入后盈亏跳变一个 xyz 余额
                self.joined_account_value += state.get("xyz_account_value", 0) or 0
                self._xyz_baseline_adjusted = True
            self._primed = True
        if first:
            return True, None   # 首轮只登记，不推送（重启后不误报既有持仓为新开仓）
        # 只推"最近发生"的异动：成交时间超过 EVENT_MAX_AGE_SEC 的视为历史成交，丢弃（防止重启/补数据把旧成交当新异动）
        now_s = time.time()
        events = [e for e in events if now_s - e.get("ts", now_s) <= EVENT_MAX_AGE_SEC]
        if events and self._on_event:
            for e in events:
                try:
                    self._on_event(e)
                except Exception:
                    pass
        return True, None

    def run(self) -> None:
        while not self._stop.is_set():
            ok, err = self._tick()
            err = None if ok else err
            if self._health_cb:
                try:
                    self._health_cb(f"whale:{self.address}", ok, err)
                except Exception:
                    pass
            self._stop.wait(self.poll_sec)

    def start(self) -> threading.Thread:
        self._thread = threading.Thread(target=self.run, daemon=True, name="whale")
        self._thread.start()
        return self._thread

    def stop(self, join_timeout: float = 2.0) -> None:
        """请求停止并（可选）等待线程退出。幂等。"""
        self._stop.set()
        t = getattr(self, "_thread", None)
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=join_timeout)

    @property
    def thread_alive(self) -> bool:
        t = getattr(self, "_thread", None)
        return bool(t and t.is_alive())

    def get_snapshot(self) -> dict:
        with self._lock:
            return dict(self.snapshot)

    def format_digest(self, zh: bool = True) -> str:
        """格式化为电报汇报段（拼接进预测消息）。"""
        snap = self.get_snapshot()
        title = f"🐋 巨鲸关注：{self.label}" if zh else f"🐋 Whale Watch: {self.label}"
        if not snap.get("ok"):
            return (title + "\n• 持仓数据获取中" if zh else title + "\n• Fetching positions")
        if not snap.get("positions"):
            return (title + "\n• 暂无持仓" if zh else title + "\n• No positions")
        lines = [title]
        # 每地址最多列 5 条：BTC/ETH 优先，其余按名义价值降序；超出的标注未列示数（整点汇报防刷屏）
        def _prio(p):
            return {"BTC": 0, "ETH": 1}.get(p.get("coin"), 2)
        ordered = sorted(snap["positions"], key=lambda p: (_prio(p), -(p.get("notional") or 0)))
        shown = ordered[:5]
        for p in shown:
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
        if len(ordered) > len(shown):
            extra = len(ordered) - len(shown)
            lines.append(f"• 另有 {extra} 条仓位未列示（仅列前5条，优先 BTC/ETH）" if zh
                         else f"• +{extra} more positions not shown (top 5, BTC/ETH first)")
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
    epx = event.get("entry_px")
    epx_s = f"{epx:,.2f}" if epx else "未知"
    pnl = event.get("pnl_est")
    pnl_s = f"｜平仓估算盈亏 {pnl:+,.0f} USDT（估算）" if pnl is not None else ""
    return (f"🐋 巨鲸关注：{label} · {event['kind']}\n"
            f"• {event['coin']} {event['side']}｜持仓 {event['prev_szi']:,.4f} → {event['szi']:,.4f}"
            f"（变动 ${event['delta_usd']:,.0f}）\n"
            f"• 成交价 {epx_s}｜杠杆 {lev_s}｜浮动盈亏 {upnl_s} USDT{liq_s}{pnl_s}\n"
            f"• 成交时间 {open_s}"
            f"\n• {event['coin']}{'空仓' if event.get('szi', 0) == 0 else '持仓 ' + format(abs(event.get('szi', 0)), ',.4f') + ' ≈$' + format(event.get('notional', 0) or 0, ',.0f')}")


class WhaleWatchlist:
    """多地址监控管理器：动态增删地址、独立配置、持久化到 JSON。

    每个地址对应一个 HyperliquidWhale 实例，共享同一个 on_event 回调。
    配置持久化到 WATCHLIST_PATH（JSON 文件），重启后自动恢复。
    """

    def __init__(self, path: str, on_event=None, health_cb=None) -> None:
        self.path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "watchlist.json")
        self.on_event = on_event
        self._health_cb = health_cb
        self._lock = threading.RLock()
        self.whales: dict[str, HyperliquidWhale] = {}   # address -> HyperliquidWhale
        self._load()

    # ---------- 持久化 ----------

    def _load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            items = cfg.get("items", []) if isinstance(cfg, dict) else cfg
            for item in items:
                addr = item.get("address")
                if not addr:
                    continue
                with self._lock:
                    w = HyperliquidWhale.from_config(item, self.on_event, self._health_cb)
                    self.whales[addr] = w
                    try:
                        w.start()  # 启动后台采集线程（否则重启后无数据）
                    except Exception:
                        pass
        except Exception:
            pass  # 首次运行或文件损坏，从空开始

    def _save(self) -> None:
        try:
            items = []
            with self._lock:
                for w in self.whales.values():
                    items.append(w.to_config())
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"items": items}, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except Exception:
            pass

    # ---------- 增删改查 ----------

    def list(self) -> list[dict]:
        """返回所有地址的配置列表（供前端展示）。固定顺序：1号→2号→3号在前，其余按加入顺序。

        每条带上当前持仓明细（positions），每条含：
        qty(仓位数量)、value(名义价值)、entry(开仓价)、upnl(浮动盈亏)、open_ms(开仓时间ms)。
        """
        with self._lock:
            items = []
            for w in self.whales.values():
                item = dict(w.to_config())
                snap = w.get_snapshot() or {}
                item["positions"] = [
                    {
                        "coin": p.get("coin"),
                        "side": p.get("side"),
                        "qty": abs(float(p.get("szi") or 0)),
                        "value": float(p.get("notional") or 0),
                        "entry": float(p.get("entry_px") or 0),
                        "upnl": float(p.get("upnl") or 0),
                        "open_ms": p.get("open_ms") or 0,
                    }
                    for p in (snap.get("positions") or [])
                ]
                items.append(item)
        return sorted(items, key=lambda w: next((v for k, v in {'1号': 0, '2号': 1, '3号': 2}.items() if k in (w.get('label') or '')), 99))

    def add(self, address: str, label: str = "", threshold: float = MOVE_THRESHOLD_USD,
            notify_tg: bool = True, notify_email: bool = True, digest: bool = True) -> dict:
        """添加或更新一个地址。返回该地址的完整配置。"""
        address = address.strip()
        if not address:
            return {"error": "地址不能为空"}
        with self._lock:
            if address in self.whales:
                w = self.whales[address]
                if label:
                    w.label = _normalize_whale_label(label)
                w.move_threshold_usd = float(threshold)
                w.notify_tg = bool(notify_tg)
                w.notify_email = bool(notify_email)
                w.digest = bool(digest)
            else:
                w = HyperliquidWhale(
                    address=address,
                    label=label or address,
                    on_event=self.on_event,
                    move_threshold_usd=float(threshold),
                    notify_tg=notify_tg,
                    notify_email=notify_email,
                    digest=digest,
                    joined_at=time.time(),
                )
                self.whales[address] = w
                try:
                    w.start()  # 启动后台采集线程
                except Exception:
                    pass
            self._save()
            return w.to_config()

    def remove(self, address: str) -> bool:
        """移除一个地址（停止其后台线程）。"""
        with self._lock:
            w = self.whales.pop(address, None)
            if w:
                try:
                    w.stop()
                except Exception:
                    pass
                self._save()
                return True
            return False

    def config(self, address: str, **kwargs) -> dict | None:
        """更新某个地址的配置。未提供的字段保持不变。"""
        with self._lock:
            w = self.whales.get(address)
            if not w:
                return None
            if "label" in kwargs and kwargs["label"] is not None:
                w.label = _normalize_whale_label(kwargs["label"])
            if "move_threshold_usd" in kwargs and kwargs["move_threshold_usd"] is not None:
                w.move_threshold_usd = float(kwargs["move_threshold_usd"])
            if "notify_tg" in kwargs and kwargs["notify_tg"] is not None:
                w.notify_tg = bool(kwargs["notify_tg"])
            if "notify_email" in kwargs and kwargs["notify_email"] is not None:
                w.notify_email = bool(kwargs["notify_email"])
            if "digest" in kwargs and kwargs["digest"] is not None:
                w.digest = bool(kwargs["digest"])
            if "enabled" in kwargs and kwargs["enabled"] is not None:
                w.enabled = bool(kwargs["enabled"])
            self._save()
            return w.to_config()

    def get(self, address: str) -> HyperliquidWhale | None:
        with self._lock:
            return self.whales.get(address)

    def all_snapshots(self) -> dict[str, dict]:
        """返回所有地址的快照（address -> snapshot）。"""
        with self._lock:
            return {addr: w.get_snapshot() for addr, w in self.whales.items()}

    def pnl(self) -> dict[str, dict]:
        """返回每个地址加入关注后的盈亏（当前账户价值 - 加入时账户价值）。"""
        out = {}
        with self._lock:
            for addr, w in self.whales.items():
                snap = w.get_snapshot()
                cur = snap.get("account_value", 0) or 0
                base = w.joined_account_value if w.joined_account_value is not None else cur
                out[addr] = {
                    "joined_at": w.joined_at,
                    "joined_account_value": base,
                    "current_account_value": cur,
                    "pnl_usd": round(cur - base, 2),
                    "pnl_pct": round((cur - base) / base * 100, 2) if base else None,
                }
        return out

    def tick_all(self) -> None:
        """对所有地址执行一次 tick（用于手动刷新）。"""
        with self._lock:
            for w in self.whales.values():
                try:
                    w._tick()
                except Exception:
                    pass

    def stop_all(self) -> None:
        with self._lock:
            for w in self.whales.values():
                try:
                    w.stop()
                except Exception:
                    pass
            self.whales.clear()
