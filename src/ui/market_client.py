"""行情客户端（阶段 1 拆分 1.1：从 dashboard_server.py 原样抽取，行为不变）。

Binance: 币安公开行情（缓存、429/418 冷却）；Yahoo: 雅虎股票 K 线（缓存、冷却）。
仅依赖标准库；HOSTS/YRANGES/clip/log 随类一并迁入，dashboard_server 改为导入。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime


HOSTS = ["https://data-api.binance.vision"] + (
    [] if os.environ.get("TRADINGBOX_DISABLE_BINANCE_FALLBACK") else ["https://api.binance.com"]
)
YRANGES = {"1d": ("5m", "1d", 300_000), "5d": ("15m", "5d", 900_000), "1mo": ("60m", "1mo", 3_600_000),
           "3mo": ("1d", "3mo", 86_400_000), "1y": ("1d", "1y", 86_400_000), "5y": ("1wk", "5y", 604_800_000)}
def clip(x: float, a: float, b: float) -> float:
    return max(a, min(b, x))


def log(msg: str) -> None:
    print(datetime.now().strftime("%H:%M:%S"), msg, flush=True)



# ------------------------------ 币安公开行情 ------------------------------
class Binance:
    """只读公开接口；带缓存、限频冷却（429/418 时停止请求，避免连累同 IP 的其他任务）。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.cache: dict[str, tuple[float, object]] = {}
        self.ban_until = 0.0
        self.last_error = ""

    def _get(self, path: str, params: dict, ttl: float):
        key = path + "?" + urllib.parse.urlencode(sorted(params.items()))
        now = time.time()
        with self.lock:
            hit = self.cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
        if now < self.ban_until:
            if hit:
                return hit[1]
            raise RuntimeError(self.last_error or "币安接口冷却中")
        err: Exception | None = None
        for host in HOSTS:
            url = host + path + "?" + urllib.parse.urlencode(params)
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "ForestClock/2.1"})
                with urllib.request.urlopen(req, timeout=6) as r:
                    data = json.loads(r.read(6_000_000))
                with self.lock:
                    if len(self.cache) > 300:
                        for k in sorted(self.cache, key=lambda z: self.cache[z][0])[:150]:
                            del self.cache[k]
                    self.cache[key] = (time.time(), data)
                self.last_error = ""
                return data
            except urllib.error.HTTPError as e:
                if e.code in (418, 429):
                    try:
                        wait = float(e.headers.get("Retry-After") or 0)
                    except ValueError:
                        wait = 0.0
                    wait = clip(max(wait, 120.0 if e.code == 418 else 60.0), 30.0, 3600.0)
                    self.ban_until = time.time() + wait
                    self.last_error = f"HTTP {e.code} 限频，冷却 {int(wait)} 秒"
                    log("币安 " + self.last_error)
                    if hit:
                        return hit[1]
                    raise RuntimeError(self.last_error)
                err = e
            except Exception as e:  # 网络/解析错误：换下一个域名
                err = e
        self.last_error = f"币安请求失败：{type(err).__name__}"
        if hit:
            return hit[1]
        raise RuntimeError(self.last_error)

    def klines(self, sym: str, interval: str, limit: int = 500, end: int | None = None,
               start: int | None = None, ttl: float = 2.0) -> list[tuple]:
        p: dict = {"symbol": sym, "interval": interval, "limit": limit}
        if end is not None:
            p["endTime"] = end
        if start is not None:
            p["startTime"] = start
        raw = self._get("/api/v3/klines", p, ttl)
        # (开盘时间, 开, 高, 低, 收, 量, 收盘时间, 主动买入量)
        return [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5]), int(k[6]), float(k[9]))
                for k in raw]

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
        d = self._get("/api/v3/ticker/24hr", {"symbol": sym}, ttl)
        return {"price": float(d["lastPrice"]), "open24": float(d["openPrice"]),
                "chg": float(d["priceChange"]), "chg_pct": float(d["priceChangePercent"])}


# ------------------------------ 雅虎财经（股票 K 线，非官方公开接口） ------------------------------
class Yahoo:
    def __init__(self) -> None:
        self.lock = threading.Lock()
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
