"""行情客户端（阶段 2 子项 3：共享行情客户端）。

所有币安公开行情的 HTTP/回退/限频逻辑统一由
`ingest.binance_client.BinancePublicClient` 负责（data-api.binance.vision 主站 +
api.binance.com 回退，TRADINGBOX_DISABLE_BINANCE_FALLBACK 控制是否回退，
带 429/5xx 退避重试与 418 IpBannedError）。

本模块不再另起一套与 ingest/research 重复的 Binance HTTP 实现：
- `BinanceClient`：对 ui/dashboard_server.py 暴露 klines / history / ticker
  旧口径，内部委托 BinancePublicClient。
- `Yahoo`：雅虎股票搜索/K 线，保留（非 Binance，不在本子项消除范围）。

HOSTS/YRANGES/clip/log 保留供向后兼容引用。
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

from ingest.binance_client import BinancePublicClient

HOSTS = [  # 由 BinancePublicClient 统一管理，此处仅供向后兼容引用
    "https://data-api.binance.vision"
] + (
    [] if os.environ.get("TRADINGBOX_DISABLE_BINANCE_FALLBACK") else ["https://api.binance.com"]
)
YRANGES = {"1d": ("5m", "1d", 300_000), "5d": ("15m", "5d", 900_000), "1mo": ("60m", "1mo", 3_600_000),
           "3mo": ("1d", "3mo", 86_400_000), "1y": ("1d", "1y", 86_400_000), "5y": ("1wk", "5y", 604_800_000)}


def clip(x: float, a: float, b: float) -> float:
    return max(a, min(b, x))


def log(msg: str) -> None:
    print(datetime.now().strftime("%H:%M:%S"), msg, flush=True)


# ------------------------------ 币安公开行情（共享客户端薄层）------------------------------
class BinanceClient:
    """币安公开行情的薄层封装，所有 HTTP/回退/限频逻辑统一由
    ingest.binance_client.BinancePublicClient 负责。

    对外保留 klines / history / ticker 三方法，供 ui/dashboard_server.py 调用；
    不再另起一套与 ingest/research 重复的 Binance HTTP 实现。
    """

    def __init__(self) -> None:
        self._client = BinancePublicClient()
        self.cache: dict[str, tuple[float, object]] = {}
        self.last_error = ""

    def klines(self, sym: str, interval: str, limit: int = 500, end: int | None = None,
               start: int | None = None, ttl: float = 2.0) -> list[tuple]:
        """返回 (开盘时间, 开, 高, 低, 收, 量, 收盘时间, 主动买入金额) 元组列表（与旧 Binance.klines 口径一致）。"""
        p: dict = {"symbol": sym, "interval": interval, "limit": limit}
        if end is not None:
            p["endTime"] = end
        if start is not None:
            p["startTime"] = start
        raw = self._client.get("/api/v3/klines", p)
        self.last_error = ""
        return [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5]),
                 int(k[6]), float(k[9])) for k in raw]

    def history(self, sym: str, interval: str, n: int, ttl: float = 30.0) -> list[tuple]:
        out: list[tuple] = []
        end = None
        while len(out) < n:
            want = min(1000, n - len(out))
            ch = self.klines(sym, interval, want, end=end, ttl=ttl)
            if not ch:
                break
            out = ch + out
            end = ch[0][0] - 1
            if len(ch) < want:
                break
        return out[-n:]

    def ticker(self, sym: str, ttl: float = 30.0) -> dict:
        d = self._client.get("/api/v3/ticker/24hr", {"symbol": sym})
        self.last_error = ""
        return {"price": float(d["lastPrice"]), "open24": float(d["openPrice"]),
                "chg": float(d["priceChange"]), "chg_pct": float(d["priceChangePercent"])}


# ------------------------------ 雅虎财经（股票 K 线，非官方公开接口） ------------------------------
class Yahoo:
    def __init__(self) -> None:
        self.lock = __import__("threading").Lock()
        self.cache: dict = {}
        self.cool_until = 0.0
        self.last_error = ""

    def search(self, q: str, limit: int = 8) -> list[dict]:
        """雅虎公开搜索接口：按关键词返回股票候选（代码/名称/交易所）。"""
        q = (q or "").strip()
        if not q or len(q) > 40:
            return []
        url = ("https://query1.finance.yahoo.com/v1/finance/search?"
               + urllib.parse.urlencode({"q": q, "quotesCount": limit, "newsCount": 0, "listsCount": 0}))
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) ForestClock"})
            with urllib.request.urlopen(req, timeout=8) as r:
                d = json.loads(r.read(2_000_000))
        except Exception:
            return []
        out = []
        for it in (d.get("quotes") or []):
            sym = it.get("symbol") or ""
            if not re.fullmatch(r"[A-Z0-9.\-]{1,10}", sym):
                continue
            if it.get("quoteType") not in (None, "EQUITY", "ETF"):
                continue
            out.append({"symbol": sym, "name": it.get("shortname") or it.get("longname") or sym,
                        "exch": it.get("exchDisp") or it.get("exchange") or "", "type": it.get("quoteType") or ""})
        return out

    def chart(self, sym: str, rng: str, ttl: float = 30.0) -> dict:
        if rng not in YRANGES or not re.fullmatch(r"[A-Z0-9.\-]{1,10}", sym):
            raise ValueError("参数错误")
        key = (sym, rng)
        with self.lock:
            hit = self.cache.get(key)
        now = time.time()
        if hit and now - hit[0] < ttl:
            return hit[1]
        if now < self.cool_until:
            if hit:
                return hit[1]
            raise RuntimeError(self.last_error or "雅虎接口冷却中")
        interval, yr, ims = YRANGES[rng]
        url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}"
               f"?range={yr}&interval={interval}&includePrePost=false")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) ForestClock"})
            with urllib.request.urlopen(req, timeout=8) as r:
                d = json.loads(r.read(4_000_000))
            res = d["chart"]["result"][0]
            q, meta = res["indicators"]["quote"][0], res["meta"]
            bars = []
            for i, t in enumerate(res.get("timestamp") or []):
                o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
                if None in (o, h, l, c):
                    continue
                bars.append((t * 1000, o, h, l, c, q["volume"][i] or 0, t * 1000 + ims - 1))
            reg = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
            out = {"bars": bars, "price": meta.get("regularMarketPrice") or (bars[-1][4] if bars else None),
                   "prev": meta.get("chartPreviousClose") or meta.get("previousClose"), "ims": ims,
                   "open_now": bool(reg and reg.get("start", 0) <= now <= reg.get("end", 0))}
            self.last_error = ""
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 429):
                self.cool_until = now + 300
            self.last_error = f"雅虎接口 HTTP {e.code}"
            if hit:
                return hit[1]
            raise RuntimeError(self.last_error)
        except Exception as e:
            self.last_error = f"雅虎接口失败：{type(e).__name__}"
            if hit:
                return hit[1]
            raise RuntimeError(self.last_error)
        with self.lock:
            self.cache[key] = (time.time(), out)
        return out
