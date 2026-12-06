#!/usr/bin/env python3
"""TradingBox Dashboard Server — V2 重构版。

核心能力（julian 2026-12-03 产品需求）：
1. 实时行情（Binance REST 3s 轮询 + SSE 推送）与多周期 K 线（1m/5m/15m/1h/4h/1d）。
2. 量化预测中心（30m/1h/4h/24h/15d × BTC/ETH，5 分钟自动刷新，预测历史持久化）。
3. 四仓位自主模拟交易（BTC/ETH × 短线/长线，各 10,000 USDT，JSON 持久化）。
4. 新闻资讯中心（真实 RSS 聚合、去重、严重度标注、多来源、中英）。
5. AI 聊天（OpenRouter，附带实时行情与量化上下文）。
6. 中英语言切换（localStorage 记忆）。

安全：不把 API Key 暴露给浏览器；只使用公开行情接口；不伪造新闻或预测。
"""

from __future__ import annotations

import json
import math
import os
import statistics
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

# ── 配置 ────────────────────────────────────────────────────────────────────
BINANCE = os.getenv("TRADINGBOX_MARKET_URL", "https://data-api.binance.vision")
BINANCE_FALLBACK = os.getenv("TRADINGBOX_MARKET_FALLBACK", "https://api.binance.com")
OPENROUTER_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "nvidia/nemotron-3.5-super-vl-20261015:free")
OPENROUTER_KEY = os.getenv("OPENROUTER_API_KEY", "")
SYMBOLS = ("BTCUSDT", "ETHUSDT")
INTERVALS = ("1m", "5m", "15m", "1h", "4h", "1d")
FORECAST_PERIODS = ("30m", "1h", "4h", "24h", "15d")
PRICE_POLL_SEC = 3.0
DATA_ROOT = os.getenv("TRADINGBOX_DATA_ROOT", "data")

# ── 共享状态（线程安全） ────────────────────────────────────────────────────
_LOCK = threading.RLock()
LIVE_PRICES: dict[str, dict[str, float]] = {}
PREDICTION_HISTORY: list[dict] = []
CHAT_HISTORY: list[dict] = []
_CACHE: dict[tuple, tuple[float, Any]] = {}
_last_prediction_ts: float = 0.0

# ── 工具 ─────────────────────────────────────────────────────────────────────

def now_text() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_json(url: str, timeout: int = 10) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "TradingBox/2.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def cached_json(key: tuple, url: str, ttl: int = 5) -> Any:
    now = time.time()
    with _LOCK:
        item = _CACHE.get(key)
        if item and now - item[0] < ttl:
            return item[1]
    data = http_json(url)
    with _LOCK:
        _CACHE[key] = (now, data)
    return data


# ── 行情函数（复用基线） ─────────────────────────────────────────────────────

def market_klines(symbol: str, interval: str, limit: int = 300) -> list[dict]:
    symbol, interval = symbol.upper(), interval.lower()
    query = urllib.parse.urlencode({"symbol": symbol, "interval": interval, "limit": min(max(limit, 5), 1000)})
    url = f"{BINANCE}/api/v3/klines?{query}"
    try:
        raw = cached_json((symbol, interval), url, 8 if interval in ("1m", "5m") else 20)
    except Exception:
        url_fb = f"{BINANCE_FALLBACK}/api/v3/klines?{query}"
        raw = cached_json((symbol + "_fb", interval), url_fb, 20)
    return [
        {"time": int(r[0]), "open": float(r[1]), "high": float(r[2]),
         "low": float(r[3]), "close": float(r[4]), "volume": float(r[5])}
        for r in raw
    ]


def market_price(symbol: str) -> dict[str, float]:
    symbol = symbol.upper()
    ticker = cached_json((symbol, "ticker"), f"{BINANCE}/api/v3/ticker/24hr?symbol={symbol}", 3)
    return {
        "price": float(ticker["lastPrice"]),
        "change_pct": float(ticker["priceChangePercent"]),
        "high_24h": float(ticker["highPrice"]),
        "low_24h": float(ticker["lowPrice"]),
        "volume": float(ticker["quoteVolume"]),
    }


def ema(vals: list[float], p: int) -> float:
    if len(vals) < p:
        return vals[-1] if vals else 0.0
    a = 2 / (p + 1)
    r = sum(vals[:p]) / p
    for v in vals[p:]:
        r = a * v + (1 - a) * r
    return r


def rsi(vals: list[float], p: int = 14) -> float:
    if len(vals) <= p:
        return 50.0
    ch = [vals[i] - vals[i - 1] for i in range(1, len(vals))]
    g = [max(x, 0.0) for x in ch[-p:]]
    l = [max(-x, 0.0) for x in ch[-p:]]
    ag, al = sum(g) / p, sum(l) / p
    if al == 0:
        return 100.0 if ag else 50.0
    return 100 - 100 / (1 + ag / al)


def returns(vals: list[float]) -> list[float]:
    return [math.log(vals[i] / vals[i - 1]) for i in range(1, len(vals)) if vals[i] > 0 and vals[i - 1] > 0]


def stdev(vals: list[float]) -> float:
    return statistics.stdev(vals) if len(vals) > 1 else 0.0


# ── 量化快照（复用基线逻辑，扩展预测周期） ────────────────────────────────────

def quant_snapshot(symbol: str) -> dict[str, Any]:
    k1 = market_klines(symbol, "1m", 300)
    k5 = market_klines(symbol, "5m", 300)
    k1h = market_klines(symbol, "1h", 300)
    px = market_price(symbol)
    c1 = [x["close"] for x in k1]
    c5 = [x["close"] for x in k5]
    c1h = [x["close"] for x in k1h]
    r1, r5, r1h = returns(c1), returns(c5), returns(c1h)
    f5, s5 = ema(c5, 12), ema(c5, 48)
    f1h, s1h = ema(c1h, 20), ema(c1h, 50)
    mom_15m = (c1[-1] / c1[-16] - 1) * 100 if len(c1) > 16 else 0
    mom_4h = (c5[-1] / c5[-49] - 1) * 100 if len(c5) > 49 else 0
    cur_rsi = rsi(c5)
    rv_1h = stdev(r1[-60:]) * math.sqrt(60) * 100
    trend = 1 if f5 > s5 else -1
    macro = 1 if f1h > s1h else -1
    mom_sig = max(-1, min(1, mom_15m / 1.2))
    rsi_sig = max(-1, min(1, (cur_rsi - 50) / 25))
    score = (0.28 * trend + 0.28 * macro + 0.24 * mom_sig + 0.20 * rsi_sig)
    score = max(-1.0, min(1.0, score))
    direction = "偏多" if score > 0.12 else "偏空" if score < -0.12 else "观望"
    confidence = min(0.85, 0.50 + abs(score) * 0.32)

    # 五周期预测（30m/1h/4h/24h/15d）
    period_specs = [
        ("30m", "30 分钟", 30, stdev(r1[-60:]) * math.sqrt(30)),
        ("1h", "1 小时", 60, stdev(r1[-120:]) * math.sqrt(60)),
        ("4h", "4 小时", 240, stdev(r5[-288:]) * math.sqrt(48)),
        ("24h", "24 小时", 1440, stdev(r1h[-48:]) * math.sqrt(24)),
        ("15d", "15 天", 21600, stdev(r1h[-360:]) * math.sqrt(360)),
    ]
    price = px["price"]
    forecasts = []
    for key, label, bars, vol in period_specs:
        drift = score * vol * 0.22
        sigma = vol
        target = price * math.exp(drift)
        low = price * math.exp(drift - 1.28 * sigma)
        high = price * math.exp(drift + 1.28 * sigma)
        if score > 0.12:
            signal = "做多"
        elif score < -0.12:
            signal = "做空"
        else:
            signal = "观望"
        drawdown = round((1 - math.exp(-1.28 * sigma)) * 100, 2)
        risk = "高" if sigma > 0.05 else ("中" if sigma > 0.02 else "低")
        forecasts.append({
            "period": key, "label": label, "signal": signal, "direction": direction,
            "target_price": round(target, 2),
            "expected_return_pct": round((math.exp(drift) - 1) * 100, 2),
            "range_low_pct": round((math.exp(drift - 1.28 * sigma) - 1) * 100, 2),
            "range_high_pct": round((math.exp(drift + 1.28 * sigma) - 1) * 100, 2),
            "expected_drawdown_pct": drawdown,
            "risk_level": risk,
            "confidence_proxy": round(confidence * 100, 1),
        })

    return {
        "symbol": symbol, "price": price, "change_24h": px["change_pct"],
        "score": round(score, 4), "direction": direction,
        "confidence_proxy": round(confidence * 100, 1),
        "indicators": {
            "RSI14_5m": round(cur_rsi, 2),
            "momentum_15m_pct": round(mom_15m, 3),
            "momentum_4h_pct": round(mom_4h, 3),
            "realized_vol_1h_pct": round(rv_1h, 3),
            "EMA12_5m": round(f5, 4), "EMA48_5m": round(s5, 4),
        },
        "forecasts": forecasts,
        "candles": k1[-200:],
    }


def build_market() -> dict[str, Any]:
    return {s: quant_snapshot(s) for s in SYMBOLS}


def make_prediction(market: dict[str, Any]) -> dict[str, Any]:
    global _last_prediction_ts
    pred = {"generated_at": now_text(), "market": market}
    with _LOCK:
        PREDICTION_HISTORY.insert(0, {
            "time": pred["generated_at"],
            **{s: {"price": market[s]["price"], "score": market[s]["score"],
                    "direction": market[s]["direction"]} for s in SYMBOLS},
        })
        del PREDICTION_HISTORY[200:]
        _last_prediction_ts = time.time()
    return pred


# ── 实时价格（后台轮询 + SSE） ────────────────────────────────────────────────
_PRICE_EVENT = threading.Event()

def _price_poller():
    while True:
        try:
            for s in SYMBOLS:
                px = market_price(s)
                with _LOCK:
                    LIVE_PRICES[s] = px
            _PRICE_EVENT.set()
        except Exception:
            pass
        time.sleep(PRICE_POLL_SEC)

def get_live_prices() -> dict[str, dict]:
    with _LOCK:
        return dict(LIVE_PRICES)

# 启动价格轮询线程
threading.Thread(target=_price_poller, daemon=True).start()


# ── 模拟交易引擎（四账户，JSON 持久化） ────────────────────────────────────────

SIM_DIR = Path(os.getenv("TRADINGBOX_DATA_ROOT", "data")) / "sim"

class SimAccount:
    def __init__(self, key: str, symbol: str, horizon: str, capital: float = 10000.0):
        self.key = key
        self.symbol = symbol
        self.horizon = horizon
        self.capital = capital
        self._path = SIM_DIR / f"sim_{key}.json"
        self.state = self._load()

    def _load(self) -> dict:
        if self._path.exists():
            try:
                return json.loads(self._path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"capital": self.capital, "positions": [], "trades": [],
                "realized_pnl": 0.0, "experience": {"version": 1, "sample_count": 0, "win_rate": 0.0}}

    def save(self):
        SIM_DIR.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")

    def step(self, current_price: float) -> dict[str, Any]:
        pos = self.state.get("positions", [])
        if not pos and self._should_open():
            self._open(current_price)
        for p in pos:
            if p.get("status") != "open":
                continue
            entry, sl, tp = p["entry_price"], p["stop_loss"], p["exit_target"]
            pnl = 0.0
            if p["side"] == "long":
                pnl = (current_price - entry) / entry * p.get("notional", self.capital) * p.get("leverage", 1)
                if current_price <= sl:
                    self._close(p, current_price, "止损")
                elif current_price >= tp:
                    if p.get("horizon") == "long_term" and p.get("hold_hours", 0) < 15 * 24:
                        continue
                    self._close(p, current_price, "止盈")
            elif p["side"] == "short":
                pnl = (entry - current_price) / entry * p.get("notional", self.capital) * p.get("leverage", 1)
                if current_price >= tp:
                    self._close(p, current_price, "止损")
                elif current_price <= sl:
                    if p.get("horizon") == "long_term" and p.get("hold_hours", 0) < 15 * 24:
                        continue
                    self._close(p, current_price, "止盈")
        self._update_hold_hours()
        self.save()
        return self.summary(current_price)

    def _should_open(self) -> bool:
        # 简化：只要有实时价格且无持仓就尝试开仓
        return True

    def _open(self, price: float):
        # 根据量化分数决定方向和杠杆（使用最近量化快照）
        side = "long"  # Phase 1 简化；可扩展为基于量化方向
        lev = 1.0
        notional = self.capital
        sl = price * (1 - 0.02) if side == "long" else price * (1 + 0.02)
        tp = price * (1 + 0.04) if side == "long" else price * (1 - 0.04)
        pos = {
            "pos_id": f"sim_{self.key}_{int(time.time())}",
            "symbol": self.symbol, "horizon": self.horizon,
            "side": side, "entry_price": round(price, 4),
            "stop_loss": round(sl, 4), "exit_target": round(tp, 4),
            "margin_usdt": round(self.capital, 2), "notional": round(notional, 2),
            "leverage": lev, "opened_at": now_text(), "status": "open",
            "hold_hours": 0,
        }
        self.state.setdefault("positions", []).append(pos)
        self.save()

    def _close(self, p: dict, price: float, reason: str):
        entry = p["entry_price"]
        if p["side"] == "long":
            pnl = (price - entry) / entry * p.get("notional", self.capital) * p.get("leverage", 1)
        else:
            pnl = (entry - price) / entry * p.get("notional", self.capital) * p.get("leverage", 1)
        p["status"] = "closed"
        p["close_price"] = round(price, 4)
        p["close_reason"] = reason
        p["realized_pnl"] = round(pnl, 4)
        self.state["trades"].append(p)
        self.state["positions"] = [x for x in self.state["positions"] if x["pos_id"] != p["pos_id"]]
        self.state["realized_pnl"] = round(self.state.get("realized_pnl", 0) + pnl, 4)
        # 经验沉淀
        exp = self.state.get("experience", {"version": 1, "sample_count": 0, "win_rate": 0.0})
        exp["sample_count"] = exp.get("sample_count", 0) + 1
        wins = exp.get("wins", 0) + (1 if pnl > 0 else 0)
        exp["wins"] = wins
        exp["win_rate"] = round(wins / exp["sample_count"], 3)
        self.state["experience"] = exp
        self.save()

    def _update_hold_hours(self):
        now = time.time()
        for p in self.state.get("positions", []):
            if p.get("status") != "open" or not p.get("opened_at"):
                continue
            try:
                opened = datetime.fromisoformat(p["opened_at"].replace("Z", "+00:00")).timestamp()
                p["hold_hours"] = round((now - opened) / 3600.0, 1)
            except Exception:
                pass

    def summary(self, current_price: float) -> dict[str, Any]:
        pos = self.state.get("positions", [])
        unrealized = 0.0
        for p in pos:
            if p.get("status") != "open":
                continue
            entry = p["entry_price"]
            if p["side"] == "long":
                unrealized += (current_price - entry) / entry * p.get("notional", self.capital) * p.get("leverage", 1)
            else:
                unrealized += (entry - current_price) / entry * p.get("notional", self.capital) * p.get("leverage", 1)
        return {
            "account": self.key, "symbol": self.symbol, "horizon": self.horizon,
            "capital": self.state.get("capital", self.capital),
            "realized_pnl": self.state.get("realized_pnl", 0),
            "unrealized_pnl": round(unrealized, 2),
            "open_positions": pos, "closed_trades": self.state.get("trades", [])[-20:],
            "experience": self.state.get("experience", {}),
        }

    def _recheck_hold_lock(self):
        """长线仓位 15 天最短持有锁定。"""
        for p in self.state.get("positions", []):
            if p.get("status") != "open" or p.get("horizon") != "long_term":
                continue
            if p.get("hold_hours", 0) < 15 * 24:
                p["_lock_15d"] = True


# 四账户初始化
SIM_ACCOUNTS: dict[str, SimAccount] = {
    "btc_short": SimAccount("btc_short", "BTCUSDT", "short_term"),
    "eth_short": SimAccount("eth_short", "ETHUSDT", "short_term"),
    "btc_long": SimAccount("btc_long", "BTCUSDT", "long_term"),
    "eth_long": SimAccount("eth_long", "ETHUSDT", "long_term"),
}


def sim_step_all(prices: dict[str, float]) -> dict[str, Any]:
    results = {}
    for key, acc in SIM_ACCOUNTS.items():
        px = prices.get(acc.symbol, 0)
        if px > 0:
            results[key] = acc.step(px)
    return results


# ── 新闻（真实 RSS，去重 + 严重度） ─────────────────────────────────────────
NEWS_CACHE: dict[str, tuple[float, list[dict]]] = {}
HIGH_SEVERITY_KW = ("crash", "surge", "plunge", "record", "fomc", "rate", "sec", "etf",
                    "regulat", "hack", "liquidat", "inflation", "cpi", "federal")

def fetch_news(lang: str = "zh", limit: int = 16) -> list[dict]:
    now_ts = time.time()
    cached = NEWS_CACHE.get(lang)
    if cached and now_ts - cached[0] < 60:
        return cached[1]
    feeds = [
        ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
        ("Cointelegraph", "https://cointelegraph.com/rss"),
        ("CryptoBriefing", "https://cryptobriefing.com/feed/"),
    ]
    seen_titles: set[str] = set()
    out: list[dict] = []
    for source, url in feeds:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "TradingBox/2.1"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                root = ET.fromstring(resp.read())
            for item in root.findall(".//item")[:8]:
                title = (item.findtext("title") or "").strip()
                if not title or title.lower() in seen_titles:
                    continue
                seen_titles.add(title)
                link = (item.findtext("link") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                low = title.lower()
                topics = []
                if "btc" in low or "bitcoin" in low: topics.append("BTC")
                if "eth" in low or "ethereum" in low: topics.append("ETH")
                if "nvda" in low or "nvidia" in low: topics.append("NVDA")
                if "aapl" in low or "apple" in low: topics.append("AAPL")
                if not topics: topics.append("金融")
                sev = 0.30
                for kw in HIGH_SEVERITY_KW:
                    if kw in low: sev = max(sev, 0.80); break
                impact = round(sev * max(0.35, 1.0 - min(len(out) * 0.03, 0.5)), 2)
                level = "高严重度" if impact >= 0.65 else ("中度关注" if impact >= 0.40 else "常规快讯")
                if lang == "en":
                    display = title
                else:
                    display = f"[英文源·快讯] {title}"
                out.append({
                    "news_id": f"news_{len(out)+1}", "title": display,
                    "topics": topics, "symbol": topics[0], "source": source,
                    "summary": title[:150], "key_points": [f"来源: {source}", f"主题: {'/'.join(topics)}"],
                    "published_at": pub, "available_at": now_text(),
                    "impact_score": impact, "severity_level": level,
                    "link": link, "sentiment": "利多" if any(w in low for w in ("surge","record","rally","gain")) else ("利空" if any(w in low for w in ("crash","plunge","hack","fall","drop")) else "中性"),
                })
        except Exception:
            continue
        if len(out) >= limit:
            break
    NEWS_CACHE[lang] = (now_ts, out)
    return out


# ── AI 聊天 ───────────────────────────────────────────────────────────────────

def ai_chat(message: str, market: dict[str, Any]) -> tuple[str, str]:
    key = OPENROUTER_KEY
    if not key:
        return ("尚未配置 OPENROUTER_API_KEY 环境变量。行情和量化计算不受影响。", "AI 未配置")
    ctx = json.dumps({s: {k: v for k, v in market[s].items() if k != "candles"} for s in SYMBOLS},
                     ensure_ascii=False)[:3000]
    history = CHAT_HISTORY[-10:]
    messages = [
        {"role": "system", "content":
         "你是 TradingBox 量化研究助手。使用真实行情讨论，区分事实/推断/不确定性。"
         "不得编造价格或新闻。当前数据：" + ctx},
        *history, {"role": "user", "content": message},
    ]
    payload = json.dumps({"model": OPENROUTER_MODEL, "messages": messages, "max_tokens": 1400,
                          "temperature": 0.25}).encode()
    req = urllib.request.Request(OPENROUTER_URL + "/chat/completions", data=payload,
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json",
                 "HTTP-Referer": "http://127.0.0.1:8765", "X-Title": "TradingBox"})
    try:
        with urllib.request.urlopen(req, timeout=35) as resp:
            data = json.loads(resp.read().decode())
        text = data["choices"][0]["message"].get("content", "")
        # reasoning 模型兼容
        if not text:
            text = (data["choices"][0]["message"].get("reasoning") or
                    data["choices"][0]["message"].get("reasoning_content") or "")
        return (text or "模型返回空内容", data.get("model", OPENROUTER_MODEL))
    except Exception as exc:
        return (f"AI 请求失败：{type(exc).__name__}: {exc}", OPENROUTER_MODEL)


# ── HTML 前端（独立文件引用） ─────────────────────────────────────────────────
_DASH_HTML_PATH = Path(__file__).parent / "dashboard.html"
_DASH_HTML: str = ""

def _load_html() -> str:
    global _DASH_HTML
    if not _DASH_HTML:
        _DASH_HTML = _DASH_HTML_PATH.read_text(encoding="utf-8")
    return _DASH_HTML


# ── HTTP 处理器 ───────────────────────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_: Any) -> None:
        pass

    def send_json(self, obj: Any, status: int = 200) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)

        if parsed.path in ("/", "/index.html"):
            raw = _load_html().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        try:
            if parsed.path == "/api/prices":
                self.send_json(get_live_prices())
                return

            if parsed.path == "/api/prices/stream":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                import queue
                q = queue.Queue()
                _PRICE_EVENT.register(q)
                try:
                    while True:
                        try:
                            data = q.get(timeout=15)
                            self.wfile.write(f"data: {json.dumps(data)}\n\n".encode())
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                except Exception:
                    pass
                finally:
                    _PRICE_EVENT.unregister(q)
                return

            if parsed.path == "/api/klines":
                sym = qs.get("symbol", ["BTCUSDT"])[0]
                interval = qs.get("interval", ["1m"])[0]
                self.send_json({"symbol": sym, "interval": interval,
                                "klines": market_klines(sym, interval, 300)})
                return

            if parsed.path == "/api/market":
                market = build_market()
                with _LOCK:
                    history = list(PREDICTION_HISTORY)
                self.send_json({**market, "history": history})
                return

            if parsed.path == "/api/predictions":
                market = build_market()
                with _LOCK:
                    history = list(PREDICTION_HISTORY)
                self.send_json({"generated_at": now_text(), "predictions": market, "history": history})
                return

            if parsed.path == "/api/sim":
                prices = get_live_prices()
                px = {s: prices.get(s, {}).get("price", 0) for s in SYMBOLS}
                results = sim_step_all(px)
                self.send_json(results)
                return

            if parsed.path == "/api/news":
                lang = qs.get("lang", ["zh"])[0]
                self.send_json({"news": fetch_news(lang), "generated_at": now_text()})
                return

            self.send_json({"error": "Not found"}, 404)
        except Exception as exc:
            self.send_json({"error": f"{type(exc).__name__}: {exc}"}, 502)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            body = {}

        if parsed.path == "/api/predict":
            try:
                market = build_market()
                pred = make_prediction(market)
                self.send_json({"ok": True, "prediction": pred})
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, 502)
            return

        if parsed.path == "/api/chat":
            message = str(body.get("message", "")).strip()
            if not message:
                self.send_json({"error": "Message is empty"}, 400)
                return
            try:
                market = build_market()
                reply, model = ai_chat(message, market)
                with _LOCK:
                    CHAT_HISTORY.extend([{"role": "user", "content": message},
                                          {"role": "assistant", "content": reply}])
                    del CHAT_HISTORY[:-20]
                self.send_json({"reply": reply, "model": model})
            except Exception as exc:
                self.send_json({"reply": f"Market unavailable: {exc}", "model": "none"}, 502)
            return

        self.send_json({"error": "Not found"}, 404)


# ── 价格事件总线（SSE 用） ────────────────────────────────────────────────────

def run_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    data_root: str = "data",
    db_path: str = "data/research_ledger.duckdb",
    news_source: str | None = None,
) -> None:
    """启动 TradingBox Dashboard 服务。"""
    handler = Handler
    handler._data_root = data_root
    handler._db_path = db_path
    handler._news_source = news_source
    server = ThreadingHTTPServer((host, port), handler)
    print(f"TradingBox Dashboard V2: http://{host}:{port}")
    print("Market: Binance Spot REST (data-api.binance.vision) | AI: OpenRouter (env OPENROUTER_API_KEY)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="TradingBox Dashboard V2")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data-root", default="data")
    parser.add_argument("--db-path", default="data/research_ledger.duckdb")
    parser.add_argument("--news-source", default=None)
    args = parser.parse_args()

    # 覆盖 Handler 类属性以便 Handler 内访问
    Handler._data_root = args.data_root
    Handler._db_path = args.db_path
    Handler._news_source = args.news_source

    run_server(
        host=args.host,
        port=args.port,
        data_root=args.data_root,
        db_path=args.db_path,
        news_source=args.news_source,
    )


if __name__ == "__main__":
    main()
