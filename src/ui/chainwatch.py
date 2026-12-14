"""链上地址监控（以太坊 + 比特币）：采集 / 变动检测 / 历史记录 / 盈亏估算。

用途：追踪指定的链上地址（噪音1/噪音2 分类），
每次发生链上变动（ETH/ERC-20 转账、BTC 转入转出）即通知（邮件+电报），
并落地历史记录、按发生时币安价格估算成本与盈亏。

数据源（免费、无需 key 或已配 key）：
- 以太坊：Etherscan V2 API（ETHERSCAN_API_KEY，存 ~/.forest-clock/scan.env）
- 比特币：mempool.space 公开 API（无需 key）

设计：只负责采集与判定，不直接发消息；由调用方（Engine）决定如何推送/存库。
与 Hyperliquid 监控（whale.py）相互独立，不共享状态。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

MEMPOOL_API = "https://mempool.space/api"
POLL_SEC = 60                 # 链上轮询间隔（比 Hyperliquid 慢，链上出块本身有间隔）


def _get_json(url: str, timeout: int = 15) -> object:
    req = urllib.request.Request(url, headers={"User-Agent": "ForestClock/chainwatch"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _load_etherscan_key() -> str:
    """从 ~/.forest-clock/scan.env 读 ETHERSCAN_API_KEY（或环境变量）。"""
    k = os.environ.get("ETHERSCAN_API_KEY", "").strip()
    if k:
        return k
    p = Path.home() / ".forest-clock" / "scan.env"
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.startswith("ETHERSCAN_API_KEY="):
                return line.split("=", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return ""


class ChainWatch:
    """多链上地址监控器：ETH 地址（Etherscan）+ BTC 地址（mempool.space）。"""

    def __init__(self, eth_addrs: dict[str, str], btc_addrs: dict[str, str],
                 db_path: str, on_event=None, poll_sec: int = POLL_SEC,
                 price_fn=None, health_cb=None) -> None:
        # eth_addrs/btc_addrs: {label: address}，label 如 "噪音1"
        self.eth_addrs = eth_addrs
        self.btc_addrs = btc_addrs
        self._on_event = on_event
        self.poll_sec = poll_sec
        self._price_fn = price_fn      # price_fn("BTCUSDT"|"ETHUSDT") -> float
        self._health_cb = health_cb
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._es_key = _load_etherscan_key()
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS chain_txs (
                    id TEXT PRIMARY KEY,          -- 去重键：链+地址+txhash(+token)
                    chain TEXT NOT NULL, addr TEXT NOT NULL, label TEXT NOT NULL,
                    ts INTEGER NOT NULL, dir TEXT NOT NULL,        -- in / out
                    asset TEXT NOT NULL, amount REAL NOT NULL,
                    usd_at REAL, txhash TEXT, created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chain_seen (
                    addr TEXT PRIMARY KEY, last_block INTEGER NOT NULL
                );
            """)
            self._db.commit()
        self.snapshot: dict = {"ok": False, "items": [], "ts": 0}

    # ---------- 以太坊 ----------

    def _eth_txs(self, addr: str) -> list[dict]:
        """拉普通交易 + ERC-20 转账，规整为变动列表。"""
        out = []
        q = urllib.parse.urlencode
        base = "https://api.etherscan.io/v2/api"
        try:
            d = _get_json(f"{base}?chainid=1&module=account&action=txlist&address={addr}"
                          f"&page=1&offset=20&sort=desc&apikey={self._es_key}")
            for t in (d.get("result") or []) if isinstance(d.get("result"), list) else []:
                val = int(t.get("value") or 0)
                if val <= 0:
                    continue
                amt = val / 1e18
                direction = "out" if t.get("from", "").lower() == addr.lower() else "in"
                out.append({"chain": "eth", "addr": addr, "ts": int(t["timeStamp"]),
                            "dir": direction, "asset": "ETH", "amount": amt,
                            "txhash": t.get("hash", ""), "key": f"eth:{addr}:{t.get('hash','')}"})
        except Exception:
            pass
        try:
            d = _get_json(f"{base}?chainid=1&module=account&action=tokentx&address={addr}"
                          f"&page=1&offset=20&sort=desc&apikey={self._es_key}")
            for t in (d.get("result") or []) if isinstance(d.get("result"), list) else []:
                dec = int(t.get("tokenDecimal") or 18)
                amt = int(t.get("value") or 0) / (10 ** dec)
                direction = "out" if t.get("from", "").lower() == addr.lower() else "in"
                sym = t.get("tokenSymbol") or "TOKEN"
                out.append({"chain": "eth", "addr": addr, "ts": int(t["timeStamp"]),
                            "dir": direction, "asset": sym, "amount": amt,
                            "txhash": t.get("hash", ""),
                            "key": f"eth:{addr}:{t.get('hash','')}:{sym}"})
        except Exception:
            pass
        return out

    # ---------- 比特币 ----------

    def _btc_txs(self, addr: str) -> list[dict]:
        """mempool.space：地址最近交易，按净额判定转入/转出。"""
        out = []
        try:
            txs = _get_json(f"{MEMPOOL_API}/address/{addr}/txs")
        except Exception:
            return out
        if not isinstance(txs, list):
            return out
        for t in txs[:20]:
            txid = t.get("txid", "")
            # 该地址在输出侧收到的金额 / 输入侧花掉的金额
            recv = sum(o.get("value", 0) for o in t.get("vout", [])
                       if o.get("scriptpubkey_address") == addr)
            sent = sum(i.get("prevout", {}).get("value", 0) for i in t.get("vin", [])
                       if i.get("prevout", {}).get("scriptpubkey_address") == addr)
            net = recv - sent
            if net == 0:
                continue
            out.append({"chain": "btc", "addr": addr, "ts": int(t.get("status", {}).get("block_time") or time.time()),
                        "dir": "in" if net > 0 else "out", "asset": "BTC",
                        "amount": abs(net) / 1e8, "txhash": txid,
                        "key": f"btc:{addr}:{txid}"})
        return out

    # ---------- 处理 ----------

    def _usd_value(self, asset: str, amount: float) -> float | None:
        """按发生时币安价格估算美元价值（ETH/BTC 用现价近似）。"""
        if not self._price_fn:
            return None
        sym = {"ETH": "ETHUSDT", "BTC": "BTCUSDT"}.get(asset)
        try:
            px = self._price_fn(sym) if sym else None
            return round(px * amount, 2) if px else None
        except Exception:
            return None

    def _tick(self) -> None:
        all_txs = []
        _dis = getattr(self, "disabled", set())
        for label, addr in self.eth_addrs.items():
            if addr in _dis:
                continue
            for t in self._eth_txs(addr):
                t["label"] = label
                all_txs.append(t)
        for label, addr in self.btc_addrs.items():
            if addr in _dis:
                continue
            for t in self._btc_txs(addr):
                t["label"] = label
                all_txs.append(t)
        events = []
        with self._lock:
            for t in all_txs:
                row = self._db.execute("SELECT 1 FROM chain_txs WHERE id=?", (t["key"],)).fetchone()
                if row:
                    continue
                usd = self._usd_value(t["asset"], t["amount"])
                self._db.execute(
                    "INSERT OR IGNORE INTO chain_txs (id,chain,addr,label,ts,dir,asset,amount,usd_at,txhash,created_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (t["key"], t["chain"], t["addr"], t["label"], t["ts"], t["dir"],
                     t["asset"], t["amount"], usd, t["txhash"], int(time.time())))
                events.append(t)
            self._db.commit()
            self.snapshot = {"ok": True, "items": all_txs[:40], "ts": time.time()}
        for e in events:
            if self._on_event:
                try:
                    self._on_event(e)
                except Exception:
                    pass

    def run(self) -> None:
        first = True
        while not self._stop.is_set():
            try:
                if first:
                    self._tick()   # 首轮只登记不推（避免历史刷屏）
                    first = False
                else:
                    self._tick()
                if self._health_cb:
                    try:
                        self._health_cb("chainwatch", True, None)
                    except Exception:
                        pass
            except Exception as e:
                if self._health_cb:
                    try:
                        self._health_cb("chainwatch", False, f"{type(e).__name__}: {str(e)[:80]}")
                    except Exception:
                        pass
            self._stop.wait(self.poll_sec)

    def start(self) -> threading.Thread:
        self._thread = threading.Thread(target=self.run, daemon=True, name="chainwatch")
        self._thread.start()
        return self._thread

    def stop(self, join_timeout: float = 2.0) -> None:
        """请求停止并（可选）等待线程退出；随后关闭 SQLite 连接。幂等。"""
        self._stop.set()
        t = getattr(self, "_thread", None)
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=join_timeout)
        try:
            self._db.close()
        except Exception:
            pass

    @property
    def thread_alive(self) -> bool:
        t = getattr(self, "_thread", None)
        return bool(t and t.is_alive())

    def get_snapshot(self) -> dict:
        with self._lock:
            return dict(self.snapshot)

    def recent(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM chain_txs ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def pnl_summary(self) -> list[dict]:
        """按地址估算：净额（进-出）与按成本价的浮动盈亏（粗估）。"""
        with self._lock:
            rows = self._db.execute(
                "SELECT label, addr, chain, asset,"
                " SUM(CASE WHEN dir='in' THEN amount ELSE -amount END) AS net,"
                " SUM(CASE WHEN dir='in' THEN usd_at ELSE -usd_at END) AS net_usd"
                " FROM chain_txs GROUP BY addr, asset").fetchall()
        out = []
        for r in rows:
            net, net_usd = r["net"] or 0, r["net_usd"] or 0
            cur_usd = self._usd_value(r["asset"], net) if net else 0
            out.append({"label": r["label"], "addr": r["addr"], "chain": r["chain"],
                        "asset": r["asset"], "net": round(net, 6),
                        "cost_usd": round(net_usd, 2),
                        "value_usd": cur_usd,
                        "pnl_usd": round((cur_usd or 0) - net_usd, 2) if net_usd else None})
        return out


def format_chain_event(e: dict, zh: bool = True) -> str:
    """链上变动事件 → 通知文本（标注 噪音1/噪音2）。"""
    t = time.strftime("%m-%d %H:%M:%S", time.localtime(e["ts"]))
    arrow = ("转入" if e["dir"] == "in" else "转出") if zh else ("IN" if e["dir"] == "in" else "OUT")
    chain = "以太坊" if e["chain"] == "eth" else "比特币"
    usd = f"（≈${e['usd_at']:,.0f}）" if e.get("usd_at") else ""
    return (f"🔗 链上变动 · {e['label']}\n"
            f"• {chain} {e['asset']} {arrow} {e['amount']:,.6f}{usd}\n"
            f"• 地址 {e['addr'][:10]}…{e['addr'][-6:]}\n"
            f"• 时间 {t}｜tx {e.get('txhash', '')[:16]}…")
