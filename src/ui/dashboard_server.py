#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Forest Clock 模拟盘仪表盘 v2（单文件，仅标准库，只监听本机 127.0.0.1）。

只做模拟：不使用任何交易所密钥，不下真实订单。行情用币安公开接口（加密货币）和雅虎财经公开接口（股票 K 线）。
预测完全由数学模型给出（在线学习的逻辑回归集成 + HAR 波动率 + 时间序列动量），没有 AI 参与。
数据与历史存放在独立目录（默认 <仓库>/data/dashboard），不读写 24 小时采集的数据目录。

常用命令：
  python3 dashboard_server.py                      启动（默认 127.0.0.1:8765）
  python3 dashboard_server.py --setup-telegram     引导配置电报机器人（隐藏输入 token，自动获取聊天 ID）
  python3 dashboard_server.py --install-service    安装为开机自启动的 systemd 用户服务
  python3 dashboard_server.py --uninstall-service  卸载该服务
  python3 dashboard_server.py --selftest           离线自测（访问控制/Host/Origin/转发头/POST/静态资源，不联网）
  python3 dashboard_server.py --selftest-tailscale 对「真实运行的仪表盘 + 真实 Tailscale Serve」做验收测试

访问方式：本机 http://127.0.0.1:8765；iPhone 经 Tailscale Serve 的 https://<本机>.ts.net（后端仍只监听 127.0.0.1）。
只放行：本机域名 + 指定 Tailscale 域名（默认自动探测，也可用 TB_TAILSCALE_HOSTS 指定）；拒绝其他域名、Funnel 公网请求、跨站请求。
"""
from __future__ import annotations

import argparse
import collections
import csv
import getpass
import hashlib
import io
import json
import math
import os
import queue
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import smtplib
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.mime.text import MIMEText
from email.utils import formataddr, parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# 同目录导入巨鲸监控模块（dashboard_server.py 由 systemd 直接执行，无 PYTHONPATH）
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from whale import HyperliquidWhale, WhaleWatchlist, MOVE_THRESHOLD_USD, format_event  # noqa: E402
from chainwatch import ChainWatch, format_chain_event  # noqa: E402

# 链上地址配置（噪音分类）。默认留空——公开版不含任何真实地址。
# 本地运行经环境变量注入（systemd 服务）：
#   TB_CHAIN_ETH_ADDRS='{"噪音1":"0x...","噪音1·E":"0x..."}'
#   TB_CHAIN_BTC_ADDRS='{"噪音1":"bc1q..."}'
def _env_addrs(name: str) -> dict[str, str]:
    try:
        d = json.loads(os.environ.get(name, "") or "{}")
        return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}
    except (ValueError, TypeError):
        return {}


CHAIN_ETH_ADDRS: dict[str, str] = _env_addrs("TB_CHAIN_ETH_ADDRS")
CHAIN_BTC_ADDRS: dict[str, str] = _env_addrs("TB_CHAIN_BTC_ADDRS")
CHAIN_POLL_SEC = int(os.environ.get("TB_CHAIN_POLL_SEC", "60"))

# 巨鲸2号：第二个 Hyperliquid 监控地址（与巨鲸1号/TB_WHALE_ADDRESS 独立）
# 默认留空；本地运行经 TB_WHALE2_ADDRESS 注入，公开版不泄漏。
WHALE2_ADDRESS = os.environ.get("TB_WHALE2_ADDRESS", "")

# 巨鲸3号（NMTD）：多资产高频交易者，独立实例 + 更高异动门槛 + 摘要只列前五大仓位，
# 避免 13 个仓位和碎单成交把整点报告与通知刷屏。默认留空，本地经 TB_WHALE3_ADDRESS 注入。
WHALE3_ADDRESS = os.environ.get("TB_WHALE3_ADDRESS", "")
WHALE3_MOVE_THRESHOLD_USD = float(os.environ.get("TB_WHALE3_MOVE_THRESHOLD_USD", "250000"))

# ------------------------------ 配置 ------------------------------
HOSTS = ["https://data-api.binance.vision"] + (
    [] if os.environ.get("TRADINGBOX_DISABLE_BINANCE_FALLBACK") else ["https://api.binance.com"]
)
SYMBOLS = ("BTCUSDT", "ETHUSDT")
NAMES = {"BTCUSDT": "BTC", "ETHUSDT": "ETH"}
KEYS = ("BTC_short", "ETH_short", "BTC_long", "ETH_long")
STOCKS = [s.strip().upper() for s in os.environ.get("TB_STOCKS", "NVDA,ANT,AAPL,AMZN,SPCX,GOOG,META,TSLA,AMD").split(",") if s.strip()]
STOCKS_SEED = list(STOCKS)   # 默认关注列表（用户可增删，存 watch_stocks.json）
CAPITAL = 10_000.0                     # 每个仓位的本金（USDT）
FEE, SLIP = 0.0005, 0.0001             # 单边手续费、滑点（模拟成本，已计入盈亏）
COST_RT = 2 * (FEE + SLIP)             # 往返成本
SHORT_BARS, LONG_DAYS = 12, 15         # 短线 12×5m=1 小时；长线 15 天（最短持有）
BAR_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
EDGE_MIN = {"short": 0.03, "long": 0.04}       # |p-0.5| 低于此值不开仓
TARGET_VOL = {"short": 0.006, "long": 0.08}    # 波动率目标（单个持有期）
STRICT = os.environ.get("TB_SIM_STRICT") == "1"  # 1=预期收益不超过成本就不开仓
CYCLE_SEC = 600                                  # 预测刷新周期：10 分钟
NEWS_SEC = 600
DIGEST_INTERVAL_SEC = 3600                       # 电报摘要推送间隔：每小时整点一次（预测刷新仍为 CYCLE_SEC）
DIGEST_EMAIL_EVERY_H = int(os.environ.get("TB_DIGEST_EMAIL_EVERY_H", "4"))  # 整点摘要邮件每 N 小时发一次（电报仍每小时）
# 免打扰时段（DND）：此期间整点摘要完全停发（电报+邮件），且所有邮件全静默。
# 窗口 = [DND_START_HH:MM, DND_END_HH:MM)，跨零点。默认 20:05 – 07:55，08:00 起恢复。
DND_START_H, DND_START_M = 20, 5
DND_END_H, DND_END_M = 7, 55
ALERT_MOVE_PCT = float(os.environ.get("TB_ALERT_MOVE_PCT", "1.5"))   # 推送模板：15m 急涨急跌阈值(%)
POS_STOP_LOSS_U = float(os.environ.get("TB_POS_STOP_LOSS_U", "-30"))   # 推送模板：单仓浮亏预警阈值(U)
POS_TAKE_PROFIT_U = float(os.environ.get("TB_POS_TAKE_PROFIT_U", "200"))  # 推送模板：单仓浮盈止盈阈值(U)
DIGEST_LANG = os.environ.get("TB_DIGEST_LANG", "zh").lower()   # 推送语言：zh / en
# 微信推送目标（Hermes 通道，形如 weixin:<chat_id>）。空 = 不发微信。
# 通过本机 `hermes send --to <target>` 外发，复用 Hermes gateway 凭据，不在此进程直连 iLink。
WEIXIN_TARGET = os.environ.get("TB_WEIXIN_TARGET", "").strip()
# 邮件推送：发件凭据走环境变量（不入库、不硬编码）。收件人 TB_EMAIL_TO，空 = 不发邮件。
EMAIL_HOST = os.environ.get("TB_EMAIL_SMTP_HOST", "smtp.qq.com").strip()
EMAIL_PORT = int(os.environ.get("TB_EMAIL_SMTP_PORT", "465"))
EMAIL_USER = os.environ.get("TB_EMAIL_USER", "").strip()
EMAIL_PASS = os.environ.get("TB_EMAIL_PASS", "").strip()
EMAIL_TO = os.environ.get("TB_EMAIL_TO", "").strip()
EMAIL_FROM_NAME = os.environ.get("TB_EMAIL_FROM_NAME", "Forest-Clock").strip()  # 发件人显示名
ENS_ETA = 40.0                                   # 集成权重：exp(-ETA × 近期 Brier)
ALERT_PCT = {"BTCUSDT": float(os.environ.get("TB_ALERT_BTC", "1.0")), "ETHUSDT": float(os.environ.get("TB_ALERT_ETH", "1.5"))}
ALERT_WINDOW, ALERT_COOLDOWN = 600, 3600         # 急涨急跌：10 分钟窗口；同方向 1 小时内不重复
STOCK_ALERT_PCT = float(os.environ.get("TB_ALERT_STOCK", "1.5"))   # 关注股票急涨急跌阈值（%），默认沿用 BTC 同级 1.5
STOCK_DIGEST_PCT = 1.0                            # 整点报告只列 |24h涨跌| 超过此值的股票（%）
# 累计下跌告警：从近 N 小时高点回撤超过 X% 触发；同品种冷却 1 小时
DIP_LOOKBACK_H = float(os.environ.get("TB_DIP_LOOKBACK_H", "4"))     # 回看窗口（小时）
DIP_PCT = float(os.environ.get("TB_DIP_PCT", "3.0"))                 # 回撤阈值(%)
DIP_COOLDOWN = 3600                                                   # 回撤告警冷却 1 小时
# 整关口穿越告警：BTC 每 1000、ETH 每 100 美元一档；跨界即推，同档冷却 1 小时
ROUND_STEP = {"BTCUSDT": 1000.0, "ETHUSDT": 100.0}
ROUND_COOLDOWN = 3600                                                 # 同档 1 小时内不重复
FEEDS = {
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Cointelegraph": "https://cointelegraph.com/rss",
    "Decrypt": "https://decrypt.co/feed",
    "TheBlock": "https://www.theblock.co/rss.xml",
}
RANGES = {"1h": ("1m", 60), "24h": ("5m", 288), "1w": ("1h", 168), "1m": ("4h", 180), "3m": ("1d", 90), "1y": ("1d", 365)}
YRANGES = {"1d": ("5m", "1d", 300_000), "5d": ("15m", "5d", 900_000), "1mo": ("60m", "1mo", 3_600_000),
           "3mo": ("1d", "3mo", 86_400_000), "1y": ("1d", "1y", 86_400_000), "5y": ("1wk", "5y", 604_800_000)}
DEFAULT_TS_HOSTS = []   # 你的 Tailscale 域名（启动时自动探测，或用 TB_TAILSCALE_HOSTS 指定）
VERSION = "2.1"
TG_FILE = Path(os.environ.get("TB_TELEGRAM_FILE") or Path.home() / ".forest-clock" / "telegram.json")


def now_ms() -> int:
    return int(time.time() * 1000)


def clip(x: float, a: float, b: float) -> float:
    return max(a, min(b, x))


def log(msg: str) -> None:
    print(datetime.now().strftime("%H:%M:%S"), msg, flush=True)


def write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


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
class JsonStore:
    """极简 JSON 文件存储（线程安全，原子写）。用于「我的持仓」与「关注股票」列表。"""

    def __init__(self, path: Path, default):
        self.path = path
        self._default = default
        self._lock = threading.RLock()
        self.data = self._read()

    def _read(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return json.loads(json.dumps(self._default))  # 深拷贝默认值

    def get(self):
        with self._lock:
            return json.loads(json.dumps(self.data))

    def set(self, data) -> None:
        with self._lock:
            self.data = data
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                write_atomic(self.path, json.dumps(data, ensure_ascii=False, indent=2))
            except Exception:
                pass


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


# ------------------------------ 特征 ------------------------------
def ewma_vol(rets: list[float], lam: float = 0.94) -> list[float]:
    out, v = [], None
    for r in rets:
        v = r * r if v is None else lam * v + (1 - lam) * r * r
        out.append(max(math.sqrt(v), 1e-6))
    return out


def _prefix(a: list[float]) -> list[float]:
    p = [0.0]
    for v in a:
        p.append(p[-1] + v)
    return p


def _returns(c: list[float]) -> list[float]:
    return [0.0] + [math.log(c[i] / c[i - 1]) for i in range(1, len(c))]


def short_series(bars: list[tuple]):
    """5 分钟特征 x=[动量30分钟, 动量2小时, 偏离EMA48(均值回归), 主动买入占比(订单流)]，均已按波动率标准化。"""
    c = [b[4] for b in bars]
    r = _returns(c)
    P, vol = _prefix(r), ewma_vol(r)
    tb = [(b[7] / b[5]) if b[5] > 0 else 0.5 for b in bars]
    T, T2 = _prefix(tb), _prefix([v * v for v in tb])
    ema, a, e = [], 2 / 49, c[0]
    for v in c:
        e = a * v + (1 - a) * e
        ema.append(e)

    def x(i: int):
        if i < 300 or i >= len(c):
            return None
        mom = lambda k: clip((P[i + 1] - P[i + 1 - k]) / (vol[i] * math.sqrt(k)), -4, 4)
        rev = clip((c[i] - ema[i]) / c[i] / (vol[i] * math.sqrt(24)), -4, 4)
        m6, m288 = (T[i + 1] - T[i - 5]) / 6, (T[i + 1] - T[i - 287]) / 288
        sd = math.sqrt(max((T2[i + 1] - T2[i - 287]) / 288 - m288 * m288, 1e-8))
        flow = clip((m6 - m288) / (sd / math.sqrt(6)), -4, 4)
        return [mom(6), mom(24), rev, flow]

    return c, vol, x


def long_series(bars: list[tuple], price_now: float | None = None):
    """日线特征 x=[TSMOM 1/3/6/12个月(波动率标准化), 偏离200日均线, 距1年高点回撤, 波动状态]。price_now 作为当日进行中的一点。"""
    c = [b[4] for b in bars] + ([price_now] if price_now else [])
    r = _returns(c)
    P, vol, S = _prefix(r), ewma_vol(r), _prefix(c)
    slow = ewma_vol(r, 0.99)

    def x(i: int):
        if i < 252 or i >= len(c):
            return None
        z = lambda k: clip((P[i + 1] - P[i + 1 - k]) / (vol[i] * math.sqrt(k)), -4, 4)
        sma = (S[i + 1] - S[i - 199]) / 200
        dist = clip((c[i] - sma) / c[i] / (vol[i] * math.sqrt(20)), -4, 4)
        mx = max(c[max(0, i - 364): i + 1])
        dd = clip((c[i] / mx - 1) / (vol[i] * math.sqrt(20)), -4, 4)
        vreg = clip(math.log(vol[i] / slow[i]), -2, 2)
        return [z(21), z(63), z(126), z(252), dist, dd, vreg]

    return c, vol, x


# ------------------------------ 在线学习的逻辑回归集成 ------------------------------
class LogReg:
    def __init__(self, w0: list[float], lr: float, l2: float = 1e-3) -> None:
        self.w, self.b, self.lr, self.l2 = list(w0), 0.0, lr, l2

    def predict(self, x: list[float]) -> float:
        z = self.b + sum(w * v for w, v in zip(self.w, x))
        return clip(1 / (1 + math.exp(-clip(z, -30, 30))), 0.05, 0.95)

    def update(self, x: list[float], y: int) -> None:
        g = self.predict(x) - y
        self.w = [w - self.lr * (g * v + self.l2 * w) for w, v in zip(self.w, x)]
        self.b -= self.lr * g


class Ensemble:
    """几个子模型各自在线学习；集成权重 ∝ exp(-ETA × 近期 Brier)。样本只在标签成熟后才用于更新（无未来泄漏）。"""

    def __init__(self, specs: list[tuple], lr: float) -> None:
        self.names = [s[0] for s in specs]
        self.idx = [s[1] for s in specs]
        self.m = [LogReg(s[2], lr) for s in specs]
        self.bd = [collections.deque(maxlen=300) for _ in specs]
        self.wf: collections.deque = collections.deque(maxlen=3000)     # 历史滚动(样本外)
        self.live: collections.deque = collections.deque(maxlen=3000)   # 实时核对
        self.ov_wf, self.ov_live = 1.0, 1.0

    def weights(self) -> list[float]:
        n = len(self.m)
        if min(len(d) for d in self.bd) < 30:
            return [1.0 / n] * n
        w = [math.exp(-ENS_ETA * sum(d) / len(d)) for d in self.bd]
        s = sum(w)
        return [v / s for v in w]

    def predict(self, x: list[float]) -> tuple[float, list[float]]:
        ps = [m.predict([x[i] for i in ix]) for m, ix in zip(self.m, self.idx)]
        return clip(sum(w * p for w, p in zip(self.weights(), ps)), 0.05, 0.95), ps

    def update(self, x: list[float], y: int, ps: list[float]) -> None:
        for m, ix, d, p in zip(self.m, self.idx, self.bd, ps):
            d.append((p - y) ** 2)
            m.update([x[i] for i in ix], y)

    @staticmethod
    def stats(dq, overlap: float = 1.0) -> dict:
        """overlap：相邻样本的标签重叠倍数（如 1 小时标签每 5 分钟取一个样本=12）。置信区间按「有效独立样本数 n/overlap」计算。"""
        n = len(dq)
        if n == 0:
            return {"n": 0, "neff": 0.0}
        ne = max(1.0, n / overlap)
        hit = sum(1 for p, y in dq if (p > 0.5) == (y == 1)) / n
        brier = sum((p - y) ** 2 for p, y in dq) / n
        yb = sum(y for _, y in dq) / n
        ref = yb * (1 - yb)
        bss = 1 - brier / ref if n >= 30 and ref >= 0.05 else None    # 样本太少或结果几乎同向时，技能分没有意义
        z = 1.96
        c = (hit + z * z / (2 * ne)) / (1 + z * z / ne)
        h = z * math.sqrt(hit * (1 - hit) / ne + z * z / (4 * ne * ne)) / (1 + z * z / ne)
        return {"n": n, "neff": ne, "hit": hit, "brier": brier, "bss": bss, "lo": c - h, "hi": c + h}

    def st_wf(self) -> dict:
        return self.stats(self.wf, self.ov_wf)

    def st_live(self) -> dict:
        return self.stats(self.live, self.ov_live)


def make_ensemble(hz: str) -> Ensemble:
    if hz == "short":
        e = Ensemble([("动量", [0, 1], [0.05, 0.05]), ("回归+订单流", [2, 3], [-0.03, 0.10]),
                      ("综合", [0, 1, 2, 3], [0.05, 0.05, -0.03, 0.10])], 0.02)
        e.ov_wf, e.ov_live = SHORT_BARS, SHORT_BARS * 5 / (CYCLE_SEC / 60)     # 5 分钟取样 / 10 分钟取样，标签 1 小时
    else:
        e = Ensemble([("趋势 TSMOM", [0, 1, 2, 3], [0.08] * 4), ("均线与回撤", [4, 5], [0.05, -0.03]),
                      ("综合", [0, 1, 2, 3, 4, 5, 6], [0.05, 0.05, 0.05, 0.05, 0.03, -0.02, 0.0])], 0.01)
        e.ov_wf, e.ov_live = LONG_DAYS, LONG_DAYS * 24                          # 日线取样 / 每小时取样，标签 15 天
    return e


def credibility(st: dict) -> dict:
    """按样本外命中率的 95% 区间判断可信度。"""
    ne = st.get("neff", 0)
    if ne < 40:
        return {"level": "none", "text": f"暂无法评估：有效独立样本仅约 {ne:.0f} 个（重叠标签已折算）"}
    if st["lo"] > 0.5:
        return {"level": "high", "text": f"较高：样本外命中 {st['hit'] * 100:.0f}%（显著优于抛硬币）"}
    if st["hi"] < 0.5:
        return {"level": "low", "text": f"很低：样本外命中 {st['hit'] * 100:.0f}%（低于抛硬币）"}
    return {"level": "low", "text": f"低：样本外命中 {st['hit'] * 100:.0f}%（统计上无法区分于抛硬币）"}


def walk_forward(ens: Ensemble, xf, c: list[float], H: int, start: int) -> dict:
    """按时间顺序：先用已成熟标签更新，再预测当前点；返回尚未成熟的预测。"""
    preds: dict[int, tuple] = {}
    u = start
    for i in range(start, len(c)):
        while u + H <= i and u in preds:
            x, p, ps = preds.pop(u)
            y = 1 if c[u + H] > c[u] else 0
            ens.wf.append((p, y))
            ens.update(x, y, ps)
            u += 1
        x = xf(i)
        if x is not None:
            p, ps = ens.predict(x)
            preds[i] = (x, p, ps)
    return preds


# ------------------------------ HAR 波动率 ------------------------------
def _solve(A: list[list[float]], b: list[float]) -> list[float] | None:
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(M[r][i]))
        if abs(M[p][i]) < 1e-12:
            return None
        M[i], M[p] = M[p], M[i]
        for r in range(i + 1, n):
            f = M[r][i] / M[i][i]
            for c in range(i, n + 1):
                M[r][c] -= f * M[i][c]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        x[i] = (M[i][n] - sum(M[i][j] * x[j] for j in range(i + 1, n))) / M[i][i]
    return x


def _har_fit(X: list[list[float]], Y: list[float], xnow: list[float]) -> float | None:
    """OLS：未来方差 ~ 1 + 日/周/月（多尺度）已实现方差。数值先按均值缩放。"""
    if len(X) < 150:
        return None
    sc = sum(Y) / len(Y)
    if sc <= 0:
        return None
    k = len(X[0])
    A = [[0.0] * k for _ in range(k)]
    b = [0.0] * k
    for row, t in zip(X, Y):
        r = [row[0]] + [v / sc for v in row[1:]]
        for i in range(k):
            b[i] += r[i] * t / sc
            for j in range(k):
                A[i][j] += r[i] * r[j]
    for i in range(k):
        A[i][i] += 1e-6 * max(1.0, A[i][i])
    beta = _solve(A, b)
    if beta is None:
        return None
    pred = sc * (beta[0] + sum(bj * v / sc for bj, v in zip(beta[1:], xnow[1:])))
    return max(pred, 0.25 * sc)


def har_var_short(c: list[float]) -> float | None:
    """未来 1 小时方差：用 1小时/4小时/24小时已实现方差（5 分钟收益平方和）回归。"""
    r = _returns(c)
    S = _prefix([v * v for v in r])
    rv = lambda i, k: S[i + 1] - S[i + 1 - k]
    n = len(r)
    X, Y = [], []
    for i in range(max(288, n - 1600), n - SHORT_BARS):
        X.append([1.0, rv(i, 12), rv(i, 48) / 4, rv(i, 288) / 24])
        Y.append(rv(i + SHORT_BARS, 12))
    i = n - 1
    return _har_fit(X, Y, [1.0, rv(i, 12), rv(i, 48) / 4, rv(i, 288) / 24])


def har_var_long(c: list[float]) -> float | None:
    """未来 15 天方差：用日/周/月/季已实现方差（日收益平方）回归，返回 15 天总方差。"""
    r = _returns(c)
    sq = [v * v for v in r]
    S = _prefix(sq)
    m = lambda i, k: (S[i + 1] - S[i + 1 - k]) / k
    n = len(r)
    X, Y = [], []
    for i in range(66, n - LONG_DAYS):
        X.append([1.0, sq[i], m(i, 5), m(i, 22), m(i, 66)])
        Y.append((S[i + 1 + LONG_DAYS] - S[i + 1]) / LONG_DAYS)
    i = n - 1
    v = _har_fit(X, Y, [1.0, sq[i], m(i, 5), m(i, 22), m(i, 66)])
    return None if v is None else v * LONG_DAYS


# ------------------------------ 资讯（RSS，多源聚合） ------------------------------
BULL = ("surge", "rally", "record", "soar", "jump", "approv", "inflow", "adopt", "upgrade", "accumulat",
        "bull", "breakout", "gain", "rise", "institution", "launch")
BEAR = ("hack", "exploit", "ban", "lawsuit", "sues", "outflow", "crash", "plunge", "liquidat", "sell-off",
        "selloff", "bankrupt", "fraud", "delist", "scam", "tumble", "drop", "fall", "slump", "probe",
        "investigation", "reject", "fear")
HIGH = ("hack", "exploit", "ban", "bankrupt", "etf", "sec ", "fed ", "rate cut", "rate hike", "liquidat",
        "crash", "war", "tariff", "sanction")
MID = ("regulat", "lawsuit", "whale", "outflow", "inflow", "halving", "upgrade", "probe", "stablecoin", "treasury")
STOP = {"the", "and", "for", "with", "from", "that", "this", "after", "over", "into", "amid", "says", "will", "its"}


def parse_feed(data: bytes) -> list[dict]:
    head = data[:4000].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in data.upper():
        raise ValueError("拒绝带 DTD/实体的 XML")
    out = []
    for it in ET.fromstring(data).iter("item"):
        title = re.sub(r"<[^>]+>", "", it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        try:
            ts = parsedate_to_datetime(it.findtext("pubDate") or "").timestamp()
        except Exception:
            continue
        if title and link.startswith(("http://", "https://")):
            out.append({"title": title[:220], "link": link[:500], "ts": ts})
        if len(out) >= 30:
            break
    return out


def _tokens(t: str) -> set:
    return {w for w in re.findall(r"[a-z0-9$]+", t.lower()) if len(w) > 2 and w not in STOP}


class News:
    def __init__(self) -> None:
        self.items: list[dict] = []
        self.stock_items: list[dict] = []   # 关注股相关新闻（雅虎）
        self.status: dict = {}

    def refresh_stocks(self, symbols: list[str]) -> None:
        """拉取关注股相关新闻（雅虎搜索接口的 newsCount）。"""
        if not symbols:
            self.stock_items = []
            return
        seen, out = set(), []
        for sym in symbols[:12]:
            try:
                url = ("https://query1.finance.yahoo.com/v1/finance/search?"
                       + urllib.parse.urlencode({"q": sym, "quotesCount": 0, "newsCount": 8, "listsCount": 0}))
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) ForestClock"})
                with urllib.request.urlopen(req, timeout=8) as r:
                    d = json.loads(r.read(2_000_000))
            except Exception:
                continue
            for it in (d.get("news") or []):
                title = (it.get("title") or "").strip()
                link = it.get("link") or ""
                if not title or not link.startswith("http"):
                    continue
                key = title[:80]
                if key in seen:
                    continue
                seen.add(key)
                out.append({"title": title[:220], "link": link[:500], "ts": float(it.get("providerPublishTime") or 0),
                            "publisher": it.get("publisher") or "", "sym": sym, "tags": ["关注股"]})
        out.sort(key=lambda z: -z["ts"])
        self.stock_items = out[:40]

    def refresh(self) -> None:
        raw = []
        for name, url in FEEDS.items():
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 ForestClock"})
                with urllib.request.urlopen(req, timeout=8) as r:
                    its = parse_feed(r.read(2_000_000))
                for i in its:
                    i["src"] = name
                raw += its
                self.status[name] = {"ok": True, "n": len(its)}
            except Exception as e:
                self.status[name] = {"ok": False, "err": type(e).__name__}
        now, clusters = time.time(), []
        for it in sorted((i for i in raw if now - i["ts"] < 48 * 3600), key=lambda z: -z["ts"]):
            tk = _tokens(it["title"])
            for c in clusters:
                if tk and len(tk & c["tk"]) / max(1, len(tk | c["tk"])) >= 0.5:
                    c["items"].append(it)
                    break
            else:
                clusters.append({"tk": tk, "items": [it]})
        out = []
        for c in clusters:
            head = c["items"][0]
            text = " ".join(i["title"] for i in c["items"]).lower() + " "
            nb, nr = sum(k in text for k in BULL), sum(k in text for k in BEAR)
            sev = 1.0 if any(k in text for k in HIGH) else 0.65 if any(k in text for k in MID) else 0.35
            n = len({i["src"] for i in c["items"]})
            rec = 0.5 ** ((now - head["ts"]) / 3600 / 12)
            imp = int(clip(round(100 * (nb - nr) / (nb + nr + 1) * sev * rec * min(2.0, 1 + 0.25 * (n - 1))), -100, 100))
            tags = [t for t, ks in (("BTC", ("bitcoin", "btc")), ("ETH", ("ethereum", "ether ", " eth"))) if any(k in text for k in ks)]
            out.append({"title": head["title"], "link": head["link"], "ts": head["ts"],
                        "src": sorted({i["src"] for i in c["items"]}), "n": n,
                        "sev": "高" if sev == 1.0 else "中" if sev == 0.65 else "低", "impact": imp, "tags": tags})
        self.items = out[:40]

    def highlights(self) -> list[dict]:
        return sorted(self.items, key=lambda z: -abs(z["impact"]) * (1 + z["n"] * 0.1))[:3]


# ------------------------------ 电报推送（token 只在本机文件/环境变量中） ------------------------------
def tg_call(token: str, method: str, data: dict, timeout: int = 20) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode())
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(1_000_000))


class Notifier:
    def __init__(self) -> None:
        self.token, self.chat = self._load()
        self.q: queue.Queue = queue.Queue(maxsize=200)
        self.wq: queue.Queue = queue.Queue(maxsize=200)   # 微信发送队列
        self.eq: queue.Queue = queue.Queue(maxsize=200)   # 邮件发送队列
        self.weixin_target = WEIXIN_TARGET
        # 邮件通道走 Resend（本机 SMTP 出站被阻断）：以 ~/.forest-clock/resend.env 是否有 key 判定
        _resend_key = ""
        try:
            for line in (Path.home() / ".forest-clock" / "resend.env").read_text(encoding="utf-8").splitlines():
                if line.startswith("RESEND_API_KEY="):
                    _resend_key = line.split("=", 1)[1].strip()
        except OSError:
            _resend_key = ""
        self.email_ok = bool(_resend_key)
        self.email_to = EMAIL_TO
        self.last_ok, self.last_err = 0.0, "" if self.enabled else "未配置（运行 --setup-telegram）"
        self.wx_last_ok, self.wx_last_err = 0.0, "" if self.weixin_target else "未配置（TB_WEIXIN_TARGET 为空）"
        self.em_last_ok, self.em_last_err = 0.0, "" if self.email_ok else "未配置（缺 ~/.forest-clock/resend.env RESEND_API_KEY）"
        if self.enabled:
            threading.Thread(target=self._worker, daemon=True, name="telegram").start()
        if self.weixin_target:
            threading.Thread(target=self._weixin_worker, daemon=True, name="weixin").start()
        if self.email_ok:
            threading.Thread(target=self._email_worker, daemon=True, name="email").start()

    @staticmethod
    def _load() -> tuple[str, str]:
        t, c = os.environ.get("TB_TELEGRAM_TOKEN", "").strip(), os.environ.get("TB_TELEGRAM_CHAT", "").strip()
        if not (t and c):
            try:
                d = json.loads(TG_FILE.read_text(encoding="utf-8"))
                t, c = str(d.get("token", "")).strip(), str(d.get("chat_id", "")).strip()
            except (OSError, ValueError):
                t = c = ""
        return t, c

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat)

    @staticmethod
    def _in_quiet_hours(now: datetime | None = None) -> bool:
        """当前是否处于免打扰（DND）时段 [DND_START, DND_END)（分钟精度，可跨零点）。

        默认 [20:05, 07:55)。此期间所有邮件静默；整点摘要也完全停发。
        """
        now = now or datetime.now()
        m = now.hour * 60 + now.minute
        start = DND_START_H * 60 + DND_START_M
        end = DND_END_H * 60 + DND_END_M
        if start == end:
            return False
        if start < end:
            return start <= m < end
        return m >= start or m < end   # 跨零点，如 20:05..07:55

    def _email_allowed_now(self, email_priority: bool = False) -> bool:
        """免打扰时段所有邮件全静默（不再有白名单）；其余时段放行。"""
        return not self._in_quiet_hours()

    def send(self, text: str, email_priority: bool = False, email: bool = True) -> None:
        """推送一条消息。

        - 电报/微信：始终发送（除整点摘要在 DND 时段由 _digest_loop 整体跳过）。
        - 邮件：email=False 时完全不发（整数关口用）；否则 DND 时段全静默、其余时段发。
          （email_priority 保留参数位，当前 DND 无白名单。）
        """
        if self.enabled:
            try:
                self.q.put_nowait(text[:3500])
            except queue.Full:
                pass
        if self.weixin_target:
            try:
                self.wq.put_nowait(text[:3500])
            except queue.Full:
                pass
        if email and self.email_ok and self._email_allowed_now(email_priority):
            try:
                self.eq.put_nowait(text[:50000])
            except queue.Full:
                pass

    def _email_worker(self) -> None:
        """邮件通道：经 Resend HTTPS API 发送（本机 SMTP 出站被阻断，不能用）。

        凭据读 ~/.forest-clock/resend.env（RESEND_API_KEY/FROM/TO），绝不进仓库。
        """
        import urllib.request as _ur
        while True:
            text = self.eq.get()
            cfg = {}
            try:
                for line in (Path.home() / ".forest-clock" / "resend.env").read_text(encoding="utf-8").splitlines():
                    if "=" in line and not line.startswith("#"):
                        k, v = line.split("=", 1)
                        cfg[k.strip()] = v.strip()
            except OSError:
                cfg = {}
            key = cfg.get("RESEND_API_KEY", "")
            to = cfg.get("RESEND_TO", "") or self.email_to
            if not key:
                self.em_last_err = "未配置（缺 ~/.forest-clock/resend.env RESEND_API_KEY）"
                time.sleep(1.1)
                continue
            body = json.dumps({
                "from": cfg.get("RESEND_FROM", "onboarding@resend.dev"), "to": [to],
                "subject": self._email_subject(text), "text": text[:5000],
            }).encode()
            req = _ur.Request("https://api.resend.com/emails", data=body, method="POST",
                              headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                       "User-Agent": "ForestClock/1.0 (+dashboard)"})
            for _ in range(3):
                try:
                    with _ur.urlopen(req, timeout=25) as r:
                        r.read()
                    self.em_last_ok, self.em_last_err = time.time(), ""
                    break
                except Exception as e:
                    self.em_last_err = f"Resend 发送失败（{type(e).__name__}: {str(e)[:150]}）"
                    time.sleep(5)
            time.sleep(1.1)

    @staticmethod
    def _email_subject(text: str) -> str:
        """从推送文本首行生成邮件主题（截断到 78 字符）。"""
        head = next((ln.strip() for ln in text.splitlines() if ln.strip()), "Forest Clock")
        head = head[:78]
        return f"[Forest Clock] {head}"

    def _weixin_worker(self) -> None:
        """微信通道：走本机 `hermes send --to <target>`（Hermes gateway 凭据），不直连 iLink。"""
        hermes = os.environ.get("HERMES_BIN") or "hermes"
        while True:
            text = self.wq.get()
            for _ in range(3):
                try:
                    r = subprocess.run([hermes, "send", "--to", self.weixin_target, text],
                                       capture_output=True, text=True, timeout=60)
                    if r.returncode == 0:
                        self.wx_last_ok, self.wx_last_err = time.time(), ""
                    else:
                        self.wx_last_err = f"hermes send 退出码 {r.returncode}: {(r.stderr or r.stdout or '')[:200]}"
                        time.sleep(3)
                    break
                except subprocess.TimeoutExpired:
                    self.wx_last_err = "hermes send 超时"
                    time.sleep(3)
                except Exception as e:
                    self.wx_last_err = f"微信发送失败（{type(e).__name__}）"
                    time.sleep(3)
            time.sleep(1.1)

    def _worker(self) -> None:
        while True:
            text = self.q.get()
            for _ in range(3):
                try:
                    tg_call(self.token, "sendMessage", {"chat_id": self.chat, "text": text, "disable_web_page_preview": "true"})
                    self.last_ok, self.last_err = time.time(), ""
                    break
                except urllib.error.HTTPError as e:
                    self.last_err = f"Telegram HTTP {e.code}"
                    if e.code == 429:
                        try:
                            time.sleep(clip(float(json.loads(e.read()).get("parameters", {}).get("retry_after", 5)), 1, 60))
                        except Exception:
                            time.sleep(5)
                    elif e.code in (400, 401, 403, 404):
                        break
                    else:
                        time.sleep(3)
                except Exception as e:
                    self.last_err = f"Telegram 发送失败（{type(e).__name__}）"
                    time.sleep(3)
            time.sleep(1.1)

    def status(self) -> dict:
        return {"enabled": self.enabled, "last_ok": self.last_ok, "err": self.last_err,
                "weixin_enabled": bool(self.weixin_target), "weixin_target": self.weixin_target,
                "weixin_last_ok": self.wx_last_ok, "weixin_err": self.wx_last_err,
                "email_enabled": self.email_ok, "email_to": self.email_to,
                "email_last_ok": self.em_last_ok, "email_err": self.em_last_err}


def setup_telegram() -> int:
    token = getpass.getpass("粘贴机器人 token（输入时不会显示）：").strip()
    if not re.fullmatch(r"\d{6,12}:[A-Za-z0-9_\-]{30,50}", token):
        print("token 格式不对，应类似 123456789:AAxxxxxxxx…（请从 @BotFather 复制）")
        return 1
    try:
        me = tg_call(token, "getMe", {})["result"]
    except Exception as e:
        print(f"无法连接 Telegram 或 token 无效（{type(e).__name__}）。请检查 token 和网络。")
        return 1
    print(f"机器人：@{me.get('username')}。请现在打开它，点 Start 并随便发一句话（例如 hi），最多等 5 分钟…")
    chat, offset, end = None, 0, time.time() + 300
    while time.time() < end and chat is None:
        try:
            for u in tg_call(token, "getUpdates", {"timeout": 25, "offset": offset}, timeout=40).get("result", []):
                offset = u["update_id"] + 1
                m = u.get("message") or {}
                if (m.get("chat") or {}).get("type") == "private":
                    chat = m["chat"]["id"]
        except Exception:
            time.sleep(2)
    if chat is None:
        print("没有收到消息，已取消。请再运行一次，并确认是在机器人的私聊里发的消息。")
        return 1
    TG_FILE.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(TG_FILE.parent, 0o700)
    fd = os.open(TG_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"token": token, "chat_id": str(chat)}, f)
    try:
        tg_call(token, "sendMessage", {"chat_id": str(chat), "text": "✅ Forest Clock 已连接电报。之后每个整点推送一次行情与预测，急涨急跌和重要新闻会单独提醒。"})
        print(f"完成：已保存到 {TG_FILE}（权限 600），测试消息已发送。重启仪表盘后生效。")
    except Exception as e:
        print(f"已保存配置，但测试消息发送失败（{type(e).__name__}）。")
    return 0


# ------------------------------ SQLite 历史库 ------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS predictions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, k TEXT, hz TEXT, horizon_ms INTEGER, t_pred INTEGER, matures INTEGER,
  price0 REAL, p REAL, direction INTEGER, mu REAL, sig REAL, q10 REAL, q90 REAL, comps TEXT, x TEXT, learn INTEGER, src TEXT,
  resolved INTEGER DEFAULT 0, price1 REAL, ret REAL, y INTEGER, hit INTEGER, cover INTEGER, resolved_ts INTEGER,
  UNIQUE(k, t_pred));
CREATE INDEX IF NOT EXISTS ix_pred_res ON predictions(resolved, matures);
CREATE TABLE IF NOT EXISTS trades(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, k TEXT, side INTEGER, entry REAL, exit REAL, qty REAL, notional REAL,
  pnl REAL, pnl_pct REAL, reason TEXT, held_h REAL, p REAL, mu REAL, sig REAL, entry_ts INTEGER);
CREATE TABLE IF NOT EXISTS equity(ts INTEGER, k TEXT, equity REAL, price REAL, PRIMARY KEY(ts, k));
CREATE TABLE IF NOT EXISTS alerts(key TEXT PRIMARY KEY, ts INTEGER);
"""
EXPORT_TABLES = {"predictions", "trades", "equity"}


class DB:
    def __init__(self, path: Path) -> None:
        self.lock = threading.Lock()
        self.c = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.c.execute("PRAGMA journal_mode=WAL")
        self.c.execute("PRAGMA synchronous=NORMAL")
        self.c.executescript(SCHEMA)

    def run(self, sql: str, args: tuple = ()) -> int:
        with self.lock:
            return self.c.execute(sql, args).rowcount

    def all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            cur = self.c.execute(sql, args)
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]


# ------------------------------ 模拟引擎 ------------------------------
SYM = {"BTC": "BTCUSDT", "ETH": "ETHUSDT"}
HZ_LABEL = {"short": "未来1小时", "long": "未来15天"}


def new_pos(key: str) -> dict:
    name, hz = key.split("_")
    return {"key": key, "sym": SYM[name], "hz": hz, "side": 0, "qty": 0.0, "entry": 0.0, "entry_ms": 0,
            "exit_ms": 0, "stop": 0.0, "entry_cost": 0.0, "realized": 0.0, "p_entry": None, "mu": None,
            "sig": None, "trades": [], "flat_reason": "等待首个预测"}


def clean(o):
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    return o


def dir_label(d: int) -> str:
    return "看多 ▲" if d > 0 else "看空 ▼" if d < 0 else "观望"


class Engine:
    def __init__(self, dirp: Path, bn: Binance, yh: Yahoo, news: News, notify: Notifier) -> None:
        self.dir, self.bn, self.yh, self.news, self.notify = dirp, bn, yh, news, notify
        self.last_digest_hour = -1   # 上次推送所在小时桶（每整点推一次）
        dirp.mkdir(parents=True, exist_ok=True)
        # Hyperliquid 链上地址监控（动态关注地址，每个地址独立配置门槛/电报/邮件/汇报）
        # 配置持久化到 data/whale_watchlist.json（或环境变量 TB_WHALE_WATCHLIST 指定路径）
        _wl_path = os.environ.get("TB_WHALE_WATCHLIST", str(dirp / "whale_watchlist.json"))
        self.watchlist = WhaleWatchlist(
            _wl_path,
            on_event=self._on_whale_event,
        )
        # 链上地址监控（噪音1/噪音2，ETH + BTC），每次变动多渠道推送
        self.chain = ChainWatch(
            eth_addrs=CHAIN_ETH_ADDRS, btc_addrs=CHAIN_BTC_ADDRS,
            db_path=str(dirp / "chain_txs.db"), on_event=self._on_chain_event,
            poll_sec=CHAIN_POLL_SEC, price_fn=lambda s: float(self.bn.ticker(s)["price"]))
        self.db = DB(dirp / "history.db")
        # 用户自定义：我的模拟持仓（手动登记）+ 关注的股票列表（可增删）
        self.mypos = JsonStore(dirp / "my_positions.json", {"rows": []})
        self.watch = JsonStore(dirp / "watch_stocks.json", {"list": STOCKS_SEED})
        self.lock = threading.RLock()
        self.models = {k: make_ensemble(k.split("_")[1]) for k in KEYS}
        self.pos = {k: new_pos(k) for k in KEYS}
        self.pred: dict = {}
        self.prices: dict = {}
        self.hist5: dict = {}
        self.histd: dict = {}
        self.stock_q: dict = {}
        self.pbuf: dict = {}
        self.last_alert: dict = {}
        self.last_dip: dict = {}       # sym -> 上次回撤告警时间
        self.last_round: dict = {}     # (sym, level) -> 上次关口告警时间
        self.prev_price: dict = {}     # sym -> 上一 tick 价格（判断跨越）
        self.status = {"phase": "启动中", "last_cycle": 0, "errors": {}}
        self.long_hour: dict = {}
        self.stats_cache: dict = {}
        self.stop_flag = False
        self._load()

    def seterr(self, k: str, v: str | None = None) -> None:
        with self.lock:
            if v is None:
                self.status["errors"].pop(k, None)
            else:
                self.status["errors"][k] = v

    # ---------- 持久化（仓位状态；历史在 SQLite） ----------
    def _load(self) -> None:
        try:
            s = json.loads((self.dir / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for k, p in (s.get("pos") or {}).items():
            if k in self.pos:
                self.pos[k].update(p)

    def save(self) -> None:
        with self.lock:
            try:
                write_atomic(self.dir / "state.json", json.dumps({"pos": self.pos}, ensure_ascii=False))
            except OSError as e:
                log(f"保存状态失败：{type(e).__name__}")

    # ---------- 数据 ----------
    def refresh_hist(self) -> None:
        now = now_ms()
        for sym in SYMBOLS:
            h5 = self.bn.history(sym, "5m", 2300, ttl=20)
            hd = self.bn.history(sym, "1d", 1000, ttl=600)
            with self.lock:
                self.hist5[sym] = [b for b in h5 if b[6] < now]
                self.histd[sym] = [b for b in hd if b[6] < now]

    def tick(self) -> None:
        """每 5 秒：更新价格；急涨急跌提醒；检查止损与到期。"""
        for sym in SYMBOLS:
            try:
                k = self.bn.klines(sym, "1m", 3, ttl=2)
                tk = self.bn.ticker(sym)
            except Exception as e:
                self.seterr(sym, str(e)[:80])
                continue
            self.seterr(sym)
            with self.lock:
                self.prices[sym] = {"price": k[-1][4], "ts": now_ms(), "open24": tk["open24"],
                                    "chg": k[-1][4] - tk["open24"],
                                    "chg_pct": (k[-1][4] / tk["open24"] - 1) * 100 if tk["open24"] else 0.0,
                                    "bars": [(b[0], b[2], b[3], b[6]) for b in k]}
            self._fast_alert(sym, k[-1][4])
            self._dip_alert(sym, k[-1][4])
            self._round_alert(sym, k[-1][4])
        changed = False
        with self.lock:
            for pos in self.pos.values():
                pr = self.prices.get(pos["sym"])
                if pos["side"] == 0 or not pr:
                    continue
                t = now_ms()
                hit = None
                if pos["stop"] > 0:
                    rel = [b for b in pr["bars"] if b[0] > pos["entry_ms"]]   # 开仓所在分钟之后的 1m K 线（含当前未收盘）
                    lows = [b[2] for b in rel] + [pr["price"]]
                    highs = [b[1] for b in rel] + [pr["price"]]
                    if (pos["side"] > 0 and min(lows) <= pos["stop"]) or (pos["side"] < 0 and max(highs) >= pos["stop"]):
                        hit = ("止损", pos["stop"])
                if hit is None and t >= pos["exit_ms"]:
                    hit = ("到期结算", pr["price"])
                if hit:
                    self._close(pos, hit[1], hit[0])
                    changed = True
        if changed:
            self.save()

    def _fast_alert(self, sym: str, price: float, display: str | None = None,
                    threshold: float | None = None, unit: str = "USDT") -> None:
        """10 分钟窗口急涨急跌检测（BTC/ETH 与股票共用同一窗口/冷却/通知机制）。

        sym 同时充当 buffer 与冷却 key（BTC/ETH 用 symbol，股票用代码）。
        display/threshold 默认走 crypto 分支，BTC/ETH 调用方式与结果完全不变。
        """
        buf = self.pbuf.setdefault(sym, collections.deque())
        t = time.time()
        buf.append((t, price))
        while buf and t - buf[0][0] > ALERT_WINDOW + 30:
            buf.popleft()
        if t - buf[0][0] < ALERT_WINDOW * 0.9:
            return
        ret = (price / buf[0][1] - 1) * 100
        thr = ALERT_PCT[sym] if threshold is None else threshold
        name = NAMES[sym] if display is None else display
        if abs(ret) >= thr:
            d = 1 if ret > 0 else -1
            if t - self.last_alert.get((sym, d), 0) > ALERT_COOLDOWN:
                self.last_alert[(sym, d)] = t
                self.notify.send(f"⚠️ {name} 10 分钟内{'上涨' if d > 0 else '下跌'} {abs(ret):.2f}%\n"
                                 f"{buf[0][1]:,.2f} → {price:,.2f} {unit}")

    def _stock_fast_alert(self, code: str, price: float) -> None:
        """关注股票急涨急跌：复用 _fast_alert 的窗口/冷却/通知机制（阈值 STOCK_ALERT_PCT）。"""
        self._fast_alert(f"STOCK:{code}", price, display=code,
                         threshold=STOCK_ALERT_PCT, unit="USD")

    def _dip_alert(self, sym: str, price: float) -> None:
        """从近 N 小时高点回撤 ≥ DIP_PCT% 时告警（抓住持续阴跌）。同品种冷却 DIP_COOLDOWN。"""
        try:
            hours = int(max(1, round(DIP_LOOKBACK_H)))
            bars = self.bn.klines(sym, "1h", hours + 1, ttl=120)
        except Exception:
            return
        if not bars:
            return
        hi = max(b[2] for b in bars)            # 近 N 小时最高价
        if hi <= 0:
            return
        drawdown = (price / hi - 1) * 100
        if drawdown <= -DIP_PCT:
            t = time.time()
            if t - self.last_dip.get(sym, 0) > DIP_COOLDOWN:
                self.last_dip[sym] = t
                self.notify.send(f"🔻 {NAMES[sym]} 从近 {hours} 小时高点回撤 {drawdown:.1f}%\n"
                                 f"高点 {hi:,.2f} → 现价 {price:,.2f} USDT")

    def _round_alert(self, sym: str, price: float) -> None:
        """整数关口穿越告警：BTC 每 1000、ETH 每 100 美元一档。跨界那刻推一次，同档冷却。"""
        step = ROUND_STEP.get(sym)
        if not step:
            return
        prev = self.prev_price.get(sym)
        self.prev_price[sym] = price
        if prev is None or prev == price:
            return
        # 找出 prev→price 之间跨越的所有 step 倍数关口
        lo, hi = (prev, price) if prev < price else (price, prev)
        first = math.floor(lo / step) * step
        levels = []
        lv = first
        while lv <= hi:
            if lo < lv <= hi and lv > 0:
                levels.append(lv)
            lv += step
        if not levels:
            return
        t = time.time()
        up = price > prev
        for lv in levels:
            if t - self.last_round.get((sym, lv), 0) > ROUND_COOLDOWN:
                self.last_round[(sym, lv)] = t
                arrow = "⬆️ 涨破" if up else "⬇️ 跌破"
                self.notify.send(f"{arrow} {NAMES[sym]} {'上方' if up else '下方'}整数关口 {lv:,.0f}\n"
                                 f"现价 {price:,.2f} USDT（{prev:,.2f} → {price:,.2f}）", email=False)   # 关口只发电报

    # ---------- 仓位 ----------
    @staticmethod
    def equity(pos: dict, price: float) -> float:
        return CAPITAL + pos["realized"] + (pos["side"] * pos["qty"] * (price - pos["entry"]) if pos["side"] else 0.0)

    def _open(self, pos: dict, side: int, price: float, frac: float, pr: dict) -> None:
        eq = self.equity(pos, price)
        notional = min(eq * frac, eq)
        pos["qty"], pos["side"], pos["entry"] = notional / price, side, price
        pos["entry_cost"] = notional * (FEE + SLIP)
        pos["realized"] -= pos["entry_cost"]
        pos["entry_ms"] = now_ms()
        hold = SHORT_BARS * BAR_MS["5m"] if pos["hz"] == "short" else LONG_DAYS * BAR_MS["1d"]
        pos["exit_ms"] = pos["entry_ms"] + hold
        pos["stop"] = price * (1 - side * 2 * pr["sig"]) if pos["hz"] == "short" else 0.0
        pos["p_entry"], pos["mu"], pos["sig"] = pr["p"], pr["mu"], pr["sig"]
        pos["flat_reason"] = ""
        log(f"[{pos['key']}] 开{'多' if side > 0 else '空'} {notional:,.0f}U @ {price:,.2f}（p={pr['p']:.3f}）")

    def _close(self, pos: dict, price: float, reason: str) -> None:
        gross = pos["side"] * pos["qty"] * (price - pos["entry"])
        exit_cost = pos["qty"] * price * (FEE + SLIP)
        net = gross - exit_cost - pos["entry_cost"]
        pos["realized"] += gross - exit_cost
        held_h = (now_ms() - pos["entry_ms"]) / 3.6e6
        notional = pos["qty"] * pos["entry"]
        trade = {"ts": now_ms(), "side": pos["side"], "entry": pos["entry"], "exit": price, "pnl": net,
                 "pnl_pct": net / notional * 100 if notional else 0.0, "reason": reason,
                 "held_h": held_h, "p": pos["p_entry"], "mu": pos["mu"], "sig": pos["sig"]}
        pos["trades"] = (pos["trades"] + [trade])[-100:]
        try:
            self.db.run("INSERT INTO trades(ts,k,side,entry,exit,qty,notional,pnl,pnl_pct,reason,held_h,p,mu,sig,entry_ts)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (trade["ts"], pos["key"], trade["side"], trade["entry"], price, pos["qty"], notional, net,
                         trade["pnl_pct"], reason, held_h, trade["p"], trade["mu"], trade["sig"], pos["entry_ms"]))
        except sqlite3.Error as e:
            log(f"写入交易历史失败：{type(e).__name__}")
        log(f"[{pos['key']}] 平仓({reason}) 净盈亏 {net:+,.2f}U（{held_h:.1f}h）")
        pos.update(side=0, qty=0.0, entry=0.0, entry_ms=0, exit_ms=0, stop=0.0, entry_cost=0.0,
                   flat_reason="已结算，等待下一次预测")

    # ---------- 预测 ----------
    def _mk_pred(self, key: str, p: float, ps: list[float], x: list[float], sig: float, price0: float, t: int, H_ms: int) -> dict:
        hz = key.split("_")[1]
        mu = (2 * p - 1) * 0.8 * sig
        edge = p - 0.5
        return {"k": key, "hz": hz, "p": p, "ps": ps, "x": x, "sig": sig, "mu": mu, "q10": mu - 1.2816 * sig,
                "q90": mu + 1.2816 * sig, "price": price0, "t": t, "m": t + H_ms, "H": H_ms, "ts": now_ms(),
                "dir": 0 if abs(edge) < EDGE_MIN[hz] else (1 if edge > 0 else -1)}

    def predict(self, key: str) -> dict:
        name, hz = key.split("_")
        sym = SYM[name]
        ens = self.models[key]
        if hz == "short":
            bars = self.hist5[sym]
            c, vol, xf = short_series(bars)
            i, H, hms = len(c) - 1, SHORT_BARS, SHORT_BARS * BAR_MS["5m"]
            t_pred, price0 = bars[i][6] + 1, c[i]
            har = har_var_short(c)
        else:
            bars = self.histd[sym]
            price0 = self.prices[sym]["price"]
            c, vol, xf = long_series(bars, price0)
            i, H, hms = len(c) - 1, LONG_DAYS, LONG_DAYS * BAR_MS["1d"]
            t_pred = now_ms()
            har = har_var_long([b[4] for b in bars])
        x = xf(i)
        if x is None:
            raise ValueError("历史数据不足")
        p, ps = ens.predict(x)
        ewma = (vol[i] * math.sqrt(H)) ** 2
        sig = math.sqrt(ewma if har is None else 0.5 * har + 0.5 * ewma)   # HAR 与 EWMA 各占一半
        pr = self._mk_pred(key, p, ps, x, sig, price0, t_pred, hms)
        pr["w"] = ens.weights()
        pr["har"] = None if har is None else math.sqrt(har)
        return pr

    def _insert_pred(self, pr: dict, learn: int, src: str) -> None:
        up = (" ON CONFLICT(k,t_pred) DO UPDATE SET ts=excluded.ts, price0=excluded.price0, p=excluded.p, direction=excluded.direction,"
              " mu=excluded.mu, sig=excluded.sig, q10=excluded.q10, q90=excluded.q90, comps=excluded.comps, x=excluded.x, learn=excluded.learn,"
              " src='live' WHERE predictions.src='warm' AND predictions.resolved=0") if src == "live" else " ON CONFLICT(k,t_pred) DO NOTHING"
        try:
            self.db.run("INSERT INTO predictions(ts,k,hz,horizon_ms,t_pred,matures,price0,p,direction,mu,sig,q10,q90,"
                        "comps,x,learn,src) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)" + up,
                        (pr["ts"], pr["k"], pr["hz"], pr["H"], pr["t"], pr["m"], pr["price"], pr["p"], pr["dir"], pr["mu"],
                         pr["sig"], pr["q10"], pr["q90"], json.dumps(pr["ps"]), json.dumps(pr["x"]), learn, src))
        except sqlite3.Error as e:
            log(f"写入预测历史失败：{type(e).__name__}")

    def warm_up(self) -> None:
        self.status["phase"] = "加载历史并做滚动回测"
        self.refresh_hist()
        for key in KEYS:
            name, hz = key.split("_")
            sym, ens = SYM[name], self.models[key]
            if hz == "short":
                bars = self.hist5[sym]
                c, vol, xf = short_series(bars)
                left = walk_forward(ens, xf, c, SHORT_BARS, 300)
                H, hms = SHORT_BARS, SHORT_BARS * BAR_MS["5m"]
            else:
                bars = self.histd[sym]
                c, vol, xf = long_series(bars)
                left = walk_forward(ens, xf, c, LONG_DAYS, 252)
                H, hms = LONG_DAYS, LONG_DAYS * BAR_MS["1d"]
            for i, (x, p, ps) in left.items():     # 还没成熟的历史预测，登记为待核对（唯一约束避免重复）
                sig = vol[i] * math.sqrt(H)
                pr = self._mk_pred(key, p, ps, x, sig, c[i], bars[i][6] + 1, hms)
                self._insert_pred(pr, 1, "warm")
            for r in self.db.all("SELECT p,y FROM predictions WHERE k=? AND resolved=1 AND learn=1 ORDER BY matures", (key,)):
                ens.live.append((r["p"], r["y"]))
        log("历史滚动回测完成：" + "；".join(
            f"{k} 样本外命中率 {self.models[k].st_wf().get('hit', 0):.3f}(n={len(self.models[k].wf)})" for k in KEYS))

    def resolve(self, limit: int = 80) -> None:
        t = now_ms()
        rows = self.db.all("SELECT * FROM predictions WHERE resolved=0 AND matures<=? ORDER BY matures LIMIT ?", (t - 90_000, limit))
        for r in rows:
            if time.time() < self.bn.ban_until:
                break
            sym = SYM[r["k"].split("_")[0]]
            try:
                k = self.bn.klines(sym, "1m", 1, start=r["matures"], ttl=3600)
            except Exception:
                continue
            if not k:
                continue
            p1 = k[0][1]
            ret = p1 / r["price0"] - 1
            y = 1 if ret > 0 else 0
            hit = 1 if (r["p"] > 0.5) == (y == 1) else 0
            cover = 1 if r["q10"] <= ret <= r["q90"] else 0
            self.db.run("UPDATE predictions SET resolved=1, price1=?, ret=?, y=?, hit=?, cover=?, resolved_ts=? WHERE id=?",
                        (p1, ret, y, hit, cover, t, r["id"]))
            if r["learn"]:
                ens = self.models[r["k"]]
                ens.live.append((r["p"], y))
                ens.update(json.loads(r["x"]), y, json.loads(r["comps"]))

    # ---------- 决策 ----------
    def decide(self, key: str, pr: dict | None) -> None:
        pos = self.pos[key]
        if pos["side"] != 0:
            return
        if pr is None:
            pos["flat_reason"] = "预测失败或数据不足"
            return
        hz, edge = pos["hz"], pr["p"] - 0.5
        price = (self.prices.get(pos["sym"]) or {}).get("price")
        if not price:
            pos["flat_reason"] = "暂无实时价格"
        elif abs(edge) < EDGE_MIN[hz]:
            pos["flat_reason"] = f"信号不足：|p−0.5|={abs(edge):.3f} < {EDGE_MIN[hz]}"
        elif STRICT and abs(pr["mu"]) < COST_RT:
            pos["flat_reason"] = f"预期收益 {pr['mu'] * 100:+.3f}% 低于往返成本 {COST_RT * 100:.2f}%（严格模式）"
        else:
            frac = clip(TARGET_VOL[hz] / pr["sig"], 0.2, 1.0) * clip(2 * abs(edge) / 0.2, 0.3, 1.0)
            self._open(pos, 1 if edge > 0 else -1, price, frac, pr)

    # ---------- 10 分钟周期 ----------
    def cycle(self) -> None:
        self.status["phase"] = "运行中"
        try:
            self.refresh_hist()
        except Exception as e:
            self.seterr("data", str(e)[:80])
            return
        self.seterr("data")
        preds = {}
        for key in KEYS:
            try:
                preds[key] = self.predict(key)
            except Exception as e:
                preds[key] = None
                self.seterr(key, f"{type(e).__name__}: {str(e)[:60]}")
        hour = int(time.time() // 3600)
        with self.lock:
            for key, pr in preds.items():
                if not pr:
                    continue
                self.seterr(key)
                self.pred[key] = pr
                learn = 1 if key.endswith("short") or self.long_hour.get(key) != hour else 0   # 长线每小时一条用于学习，避免重叠过密
                self.long_hour[key] = hour if learn else self.long_hour.get(key)
                self._insert_pred(pr, learn, "live")
        self.resolve()
        with self.lock:
            for key in KEYS:
                self.decide(key, preds.get(key))
            ts = now_ms()
            for k, p in self.pos.items():
                price = (self.prices.get(p["sym"]) or {}).get("price", p["entry"] or 0.0)
                try:
                    self.db.run("INSERT OR REPLACE INTO equity(ts,k,equity,price) VALUES(?,?,?,?)", (ts, k, self.equity(p, price), price))
                except sqlite3.Error:
                    pass
            self.status["last_cycle"] = time.time()
        self.save()

    def _digest_loop(self) -> None:
        """独立整点推送线程。

        - 整点后 5~90 秒窗口内、且本小时未发，则推送一次 digest。
        - 免打扰时段（DND，默认 20:05–07:55）：整点摘要**完全停发**（电报也不发）。
        - 整点摘要**电报每小时**发；**邮件每 DIGEST_EMAIL_EVERY_H 小时**发一次。
        与 cycle 解耦，避免 warm_up/cycle 时机漂移导致推送落在非整点（如 11:07）。
        """
        while not self.stop_flag:
            try:
                now = time.time()
                lt = time.localtime(now)
                hour_bucket = int(now // 3600)
                in_dnd = Notifier._in_quiet_hours(datetime.now())
                # 整点后 5 秒起、90 秒内，且本小时尚未推送；DND 时段整体跳过
                if (not in_dnd and lt.tm_min == 0 and 5 <= lt.tm_sec <= 90
                        and hour_bucket != self.last_digest_hour):
                    self.last_digest_hour = hour_bucket
                    # 邮件按 DIGEST_EMAIL_EVERY_H 小时节流；电报每小时
                    send_email = (DIGEST_EMAIL_EVERY_H <= 1
                                  or lt.tm_hour % DIGEST_EMAIL_EVERY_H == 0)
                    self.notify.send(self.digest(), email=send_email)
            except Exception as e:
                log(f"整点推送异常：{type(e).__name__}: {str(e)[:80]}")
            time.sleep(15)

    def digest(self) -> str:
        zh = DIGEST_LANG != "en"
        T = {
            "price": "💰 现价" if zh else "💰 Price",
            "alert_hdr": "🚨 异动与突发新闻" if zh else "🚨 Alerts & Breaking News",
            "calm": "• 🟢 盘面平稳，暂无急涨急跌及重大新闻" if zh else "• 🟢 Market calm, no sharp moves or major news",
            "spike": ("• 急涨急跌：{} 15m 急{} {:+.1f}%" if zh else "• Spike: {} 15m {} {:+.1f}%"),
            "news": "• 突发新闻：{}" if zh else "• Breaking: {}",
            "h1": "⏱ 未来 1 小时" if zh else "⏱ Next 1 Hour",
            "h15": "📅 未来 15 天" if zh else "📅 Next 15 Days",
            "risk": "💡 风控提示：{}" if zh else "💡 Risk Note: {}",
            "pos": "📦 当前仓位（总{} {:+,.1f}U）" if zh else "📦 Positions (total {} {:+,.1f}U)",
            "profit": "浮盈" if zh else "P/L",
            "up": "涨" if zh else "up", "down": "跌" if zh else "down",
        }
        dirs = {1: ("🟢 看多" if zh else "🟢 Long"), -1: ("🔴 看空" if zh else "🔴 Short"),
                0: ("⚪ 观望" if zh else "⚪ Neutral")}
        confs = {"high": ("🔥 高信度" if zh else "🔥 High"), "normal": ("✅ 中信度" if zh else "✅ Med")}
        with self.lock:
            lines = [f"🌲 Forest Clock | {datetime.now().strftime('%m-%d %H:%M')}"]
            # 💰 现价
            lines.append("")
            lines.append(T["price"])
            for s in SYMBOLS:
                p = self.prices.get(s)
                if p:
                    lines.append(f"• {NAMES[s]}: ${p['price']:,.2f}（24h {p['chg_pct']:+.2f}%）")
            # 整数关口位置（原独立告警已并入整点摘要，不再单独发邮件）
            for s in SYMBOLS:
                p = self.prices.get(s)
                step = ROUND_STEP.get(s)
                if not p or not step:
                    continue
                price = p["price"]
                below = (price // step) * step
                above = below + step
                gap_up = (above - price) / price * 100
                gap_dn = (price - below) / price * 100
                if zh:
                    lines.append(f"  ↕ {NAMES[s]} 关口：{below:,.0f}（距-{gap_dn:.2f}%）/ {above:,.0f}（距+{gap_up:.2f}%）")
                else:
                    lines.append(f"  ↕ {NAMES[s]} levels: {below:,.0f} (-{gap_dn:.2f}%) / {above:,.0f} (+{gap_up:.2f}%)")

            # 🚨 异动与突发新闻（15m 涨跌幅 > ±ALERT_MOVE_PCT 或近期高严重度新闻）
            alerts = []
            for s in SYMBOLS:
                p = self.prices.get(s)
                if not p or not p.get("bars") or len(p["bars"]) < 16:
                    continue
                move = (p["bars"][-1][3] / p["bars"][-16][3] - 1) * 100 if p["bars"][-16][3] else 0.0
                if abs(move) >= ALERT_MOVE_PCT:
                    alerts.append(T["spike"].format(NAMES[s], T["up"] if move > 0 else T["down"], move))
            for n in sorted(self.news.items, key=lambda z: -z["ts"]):
                if time.time() - n["ts"] > 6 * 3600:
                    continue
                if n["sev"] == "高" and set(n["tags"]) & {"BTC", "ETH"}:
                    alerts.append(T["news"].format(n["title"]))
                    break
            lines.append("")
            lines.append(T["alert_hdr"])
            if alerts:
                lines.extend(alerts)
            else:
                lines.append(T["calm"])

            # ⏱ 未来 1 小时 & 📅 未来 15 天
            for hz, header in (("short", T["h1"]), ("long", T["h15"])):
                lines.append("")
                lines.append(header)
                for n in ("BTC", "ETH"):
                    v = self.pred.get(f"{n}_{hz}")
                    if v:
                        cr = credibility(self.models[v["k"]].st_wf())
                        conf = confs.get(cr["level"], ("⚠️ 低信度" if zh else "⚠️ Low"))
                        lines.append(
                            f"• {n}：{dirs[v['dir']]} ({max(v['p'], 1 - v['p']) * 100:.0f}%)"
                            f"｜{'预期' if zh else 'exp'} {v['mu'] * 100:+.2f}%"
                            f"｜{'区间' if zh else 'range'} [{v['q10'] * 100:+.1f}%, {v['q90'] * 100:+.1f}%]"
                            f"｜{conf}")

            # 💡 风控提示
            risk = self._risk_note(zh)
            if risk:
                lines.append(T["risk"].format(risk))

            # 📦 当前仓位
            lines.append("")
            pos_lines, total = self._position_lines(zh)
            lines.append(T["pos"].format(T["profit"], total))
            lines.extend(pos_lines)
            # 🐋 关注地址动向（仅列出开启 digest 的地址）
            lines.append("")
            for w in self.watchlist.list():
                if not w.get("digest", True):
                    continue
                whale = self.watchlist.get(w["address"])
                if whale:
                    lines.append(whale.format_digest(zh))
            # 📈 关注股票 24 小时涨跌（仅列出 |涨跌| > STOCK_DIGEST_PCT，否则整段不出现）
            stock_hits = []
            for s in self.stock_list():
                q = self.stock_q.get(s) or {}
                chg = q.get("chg_pct")
                if chg is None or q.get("price") is None or abs(chg) <= STOCK_DIGEST_PCT:
                    continue
                stock_hits.append((s, q["price"], chg))
            if stock_hits:
                lines.append("")
                title = "📈 关注股票 24 小时涨跌" if zh else "📈 Watchlist 24h"
                lines.append(title)
                stock_hits.sort(key=lambda x: -x[2])
                for code, price, chg in stock_hits:
                    lines.append(f"• {code}: ${price:,.2f}（24h {chg:+.2f}%）")
            return "\n".join(lines)

    def _on_whale_event(self, event: dict) -> None:
        """巨鲸异动：根据地址配置决定是否发电报/邮件；邮件在免打扰时段全静默。"""
        text = format_event(event)
        addr = event.get("address", "")
        w = self.watchlist.get(addr) if hasattr(self, "watchlist") else None
        send_tg = w.notify_tg if w else True
        send_email = w.notify_email if w else True
        try:
            if send_tg:
                self.notify.send(text)
        except Exception:
            pass
        # _send_email 是直发 Resend（不走 notify 队列），需单独做静默判断
        if send_email and self.notify._email_allowed_now():
            self._send_email(text, subject=f"🐋 {event.get('label','巨鲸')}异动 · {event.get('kind','')}")

    def _on_chain_event(self, event: dict) -> None:
        """链上变动（噪音1）：营业时段发邮件 + 电报；夜间邮件静默。"""
        text = format_chain_event(event, DIGEST_LANG != "en")
        try:
            self.notify.send(text)   # 电报全天；邮件由 send 内部按静默规则拦截
        except Exception:
            pass
        if self.notify._email_allowed_now(False):
            self._send_email(text, subject=f"🔗 链上变动 · {event.get('label','')}")

    def _send_email(self, text: str, subject: str = "Forest Clock 通知") -> None:
        """经 Resend HTTPS API 发邮件（配置在 ~/.forest-clock/resend.env，不进仓库）。"""
        import json as _json
        import urllib.request as _ur
        cfg = {}
        try:
            for line in (Path.home() / ".forest-clock" / "resend.env").read_text(encoding="utf-8").splitlines():
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    cfg[k.strip()] = v.strip()
        except OSError:
            return
        key = cfg.get("RESEND_API_KEY", "")
        if not key:
            return
        body = _json.dumps({
            "from": cfg.get("RESEND_FROM", "onboarding@resend.dev"),
            "to": [cfg.get("RESEND_TO", "")], "subject": subject, "text": text[:5000],
        }).encode()
        req = _ur.Request("https://api.resend.com/emails", data=body, method="POST",
                          headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                   "User-Agent": "ForestClock/1.0 (+dashboard)"})
        try:
            _ur.urlopen(req, timeout=20).read()
        except Exception:
            pass

    def _risk_note(self, zh: bool = True) -> str | None:
        """全线低信度 或 短长线方向冲突时，返回一行风控建议；否则 None。"""
        levels, dirs = [], {}
        for hz in ("short", "long"):
            for n in ("BTC", "ETH"):
                v = self.pred.get(f"{n}_{hz}")
                if not v:
                    continue
                levels.append(credibility(self.models[v["k"]].st_wf())["level"])
                dirs.setdefault(hz, {})[n] = v["dir"]
        if levels and all(l == "low" for l in levels):
            return ("当前全线低信度，建议轻仓观望，避免重仓追单。"
                    if zh else "All horizons low-confidence; consider light positions, avoid heavy chasing.")
        for n in ("BTC", "ETH"):
            s, l = dirs.get("short", {}).get(n), dirs.get("long", {}).get(n)
            if s is not None and l is not None and s != 0 and l != 0 and s != l:
                return (f"{n} 短线与长线方向冲突，建议降低该标的仓位、等待信号一致。"
                        if zh else f"{n} short/long signals conflict; reduce exposure and wait for alignment.")
        return None

    def _position_lines(self, zh: bool = True) -> tuple[list[str], float]:
        """按短线/长线分行汇总各币种仓位方向与盈亏，附阈值标签；返回(行列表, 总盈亏)。"""
        total = 0.0
        out = []
        for hz, label in (("short", "短线" if zh else "Short"), ("long", "长线" if zh else "Long")):
            segs = []
            for n in ("BTC", "ETH"):
                pos = self.pos.get(f"{n}_{hz}")
                if not pos or not pos["side"]:
                    segs.append(f"{n} {'空仓' if zh else 'flat'}")
                    continue
                pr = (self.prices.get(pos["sym"]) or {}).get("price", pos["entry"])
                pnl = pos["side"] * pos["qty"] * (pr - pos["entry"])
                total += pnl
                tag = ""
                if pnl <= POS_STOP_LOSS_U:
                    tag = " ❗触及止损预警" if zh else " ❗stop-loss alert"
                elif pnl >= POS_TAKE_PROFIT_U:
                    tag = " 🎯达止盈提醒" if zh else " 🎯take-profit alert"
                side = ("多" if zh else "L") if pos["side"] > 0 else ("空" if zh else "S")
                segs.append(f"{n} {side} ({pnl:+.1f}U{tag})")
            sep = " ｜ " if zh else " | "
            out.append((f"• {label}：" if zh else f"• {label}: ") + sep.join(segs))
        return out, total

    def news_alerts(self) -> None:
        """BTC/ETH 相关且严重度高或影响分≥30 的新资讯推送；首次运行只登记不推送。"""
        first = not self.db.all("SELECT 1 FROM alerts LIMIT 1")
        sent = 0
        for n in sorted(self.news.items, key=lambda z: -z["ts"]):
            key = hashlib.sha1(n["title"].encode()).hexdigest()[:16]
            if self.db.all("SELECT 1 FROM alerts WHERE key=?", (key,)):
                continue
            self.db.run("INSERT OR IGNORE INTO alerts(key,ts) VALUES(?,?)", (key, now_ms()))
            if first or not n["tags"] or time.time() - n["ts"] > 6 * 3600:
                continue
            if n["sev"] == "高" or abs(n["impact"]) >= 30:
                if sent < 5:
                    sent += 1
                    self.notify.send(f"📰 [{'/'.join(n['tags'])}] 严重度{n['sev']} 影响分{n['impact']:+d}\n{n['title']}\n"
                                     f"来源：{'、'.join(n['src'])}\n{n['link']}")

    # ---------- 后台线程 ----------
    def _news_loop(self) -> None:
        while not self.stop_flag:
            try:
                self.news.refresh()
                try:
                    self.news.refresh_stocks(self.stock_list())
                except Exception:
                    pass
                self.news_alerts()
            except Exception as e:
                log(f"资讯刷新异常：{type(e).__name__}")
            time.sleep(NEWS_SEC)

    def stock_list(self) -> list[str]:
        """当前关注股票列表（用户可增删；空则回退默认种子）。"""
        lst = (self.watch.get() or {}).get("list") or []
        return [s for s in (x.strip().upper() for x in lst) if s] or list(STOCKS_SEED)

    # ---------- 我的模拟账户（现货 + 合约，独立账户 / 逐仓 / 统一总资产） ----------

    def _px(self, sym: str):
        try:
            return float(self.bn.ticker(SYM[sym])["price"])
        except Exception:
            return None

    def my_accounts(self) -> dict:
        """我的模拟账户：现货（只做多）+ 合约（多空 / 逐仓）。

        存储结构（my_positions.json）：
          {spot:{principal,cash,fee,positions:[]}, futures:{...}, equity_history:[...]}
        现货：cash↔币；权益 = cash + Σ qty*price。
        合约（逐仓）：开仓冻结保证金(=名义/杠杆)+手续费；权益 = cash + Σ(保证金 + 未实现盈亏)。
        总资产 = 现货权益 + 合约权益（统一钱包）。
        返回：{spot:{...}, futures:{...}, wallet:{spot_eq,fut_eq,total,principal,...}, history:[...]}
        """
        data = self.mypos.get() or {}
        hist = data.get("equity_history") or []
        out = {"history": hist[-720:]}
        wallet = {"principal": 0.0, "equity": 0.0, "pnl": 0.0, "pnl_pct": None}
        for acct in ("spot", "futures"):
            a = data.get(acct) or {}
            principal = float(a.get("principal") or 0)
            cash = float(a.get("cash") or 0)
            fee = float(a.get("fee") if a.get("fee") is not None else 0.0005)
            positions, pos_val, upnl, tot_margin = [], 0.0, 0.0, 0.0
            for p in (a.get("positions") or []):
                try:
                    sym = str(p.get("sym", "")).upper()
                    if sym not in ("BTC", "ETH"):
                        continue
                    side = 1 if int(p.get("side", 1)) >= 0 else -1
                    qty = float(p.get("qty") or 0)
                    entry = float(p.get("entry") or 0)
                    lev = float(p.get("leverage") or 1)
                    margin = float(p.get("margin") or 0)
                    if qty <= 0 or entry <= 0:
                        continue
                except (TypeError, ValueError):
                    continue
                price = self._px(sym)
                if acct == "spot":
                    value = qty * price if price else qty * entry
                    u = (price - entry) * qty if price else 0.0
                    pos_val += value
                    upnl += u
                    positions.append({"id": p.get("id"), "sym": sym, "side": 1, "qty": qty, "entry": entry,
                                      "price": price, "leverage": 1, "margin": value, "value": value,
                                      "pnl": u, "pnl_pct": ((price / entry - 1) * 100 if price and entry else None),
                                      "liq": None, "ts": p.get("ts", 0)})
                else:
                    margin = margin or (qty * entry / max(lev, 1))
                    u = (price - entry) * qty * side if price else 0.0
                    upnl += u
                    tot_margin += margin
                    liq = None
                    if price and lev > 1:
                        liq = entry * (1 - 1 / lev) if side > 0 else entry * (1 + 1 / lev)
                    positions.append({"id": p.get("id"), "sym": sym, "side": side, "qty": qty, "entry": entry,
                                      "price": price, "leverage": lev, "margin": margin, "value": qty * (price or entry),
                                      "pnl": u, "pnl_pct": (u / margin * 100 if margin else None),
                                      "liq": liq, "ts": p.get("ts", 0)})
            if acct == "spot":
                equity = cash + pos_val
            else:
                equity = cash + tot_margin + upnl
            pnl = equity - principal
            out[acct] = {"principal": principal, "cash": cash, "fee": fee, "equity": equity,
                         "pnl": pnl, "pnl_pct": (pnl / principal * 100 if principal else None),
                         "positions": positions, "upnl": upnl, "margin": tot_margin, "pos_value": pos_val}
            wallet["principal"] += principal
            wallet["equity"] += equity
        wallet["pnl"] = wallet["equity"] - wallet["principal"]
        wallet["pnl_pct"] = (wallet["pnl"] / wallet["principal"] * 100) if wallet["principal"] else None
        out["wallet"] = wallet
        return out

    def account_trade(self, body: dict) -> dict:
        """现货/合约的买入卖出/开平仓。见 _account_apply 的口径说明。"""
        acct = body.get("account")
        action = body.get("op") or body.get("action")
        if acct not in ("spot", "futures"):
            return {"error": "账户类型须为 spot / futures"}
        data = self.mypos.get() or {}
        data.setdefault("spot", {"principal": 0.0, "cash": 0.0, "fee": 0.0005, "positions": []})
        data.setdefault("futures", {"principal": 0.0, "cash": 0.0, "fee": 0.0005, "positions": []})
        data.setdefault("equity_history", [])
        a = data[acct]
        # 参数
        try:
            sym = str(body.get("sym", "")).upper()
            if sym not in ("BTC", "ETH"):
                return {"error": "仅支持 BTC / ETH"}
            qty = float(body.get("qty") or 0)
            price = float(body.get("price") or 0) or (self._px(sym) or 0)
            side = 1 if int(body.get("side", 1)) >= 0 else -1
            lev = float(body.get("leverage") or 1)
            fee_rate = float(body.get("fee") if body.get("fee") is not None else a.get("fee", 0.0005))
        except (TypeError, ValueError):
            return {"error": "参数格式错误"}
        if qty <= 0 or price <= 0:
            return {"error": "数量与价格必须为正"}
        if acct == "spot":
            side = 1                      # 现货只做多
            lev = 1
        lev = max(1.0, min(lev, 125.0))
        notional = qty * price
        fee = notional * max(0.0, fee_rate)

        if action == "buy" or (acct == "futures" and action == "open"):
            need = notional if acct == "spot" else (notional / lev)
            if need + fee > a["cash"] + 1e-9:
                return {"error": f"可用资金不足（需 {need + fee:,.2f}，可用 {a.get('cash', 0):,.2f}）"}
            a["cash"] -= (need + fee)
            a["positions"].append({"id": os.urandom(6).hex(), "sym": sym,
                                   "side": (1 if acct == "spot" else side), "qty": qty, "entry": price,
                                   "leverage": lev, "margin": (qty * price if acct == "spot" else notional / lev),
                                   "ts": time.time()})
        elif action == "sell" or (acct == "futures" and action == "close"):
            pid = body.get("id")
            pos = next((p for p in a["positions"] if p.get("id") == pid), None)
            if pos is None:
                return {"error": "找不到该持仓"}
            entry = float(pos.get("entry") or 0)
            p_side = 1 if acct == "spot" else (1 if int(pos.get("side", 1)) >= 0 else -1)
            close_qty = min(qty, float(pos.get("qty") or 0))
            fee_close = close_qty * price * max(0.0, fee_rate)
            if acct == "spot":
                a["cash"] += close_qty * price - fee_close
            else:
                margin = float(pos.get("margin") or 0)
                pnl = (price - entry) * close_qty * p_side - fee_close
                ret_margin = margin * (close_qty / float(pos.get("qty") or 1))
                a["cash"] += ret_margin + pnl
            pos["qty"] = float(pos.get("qty") or 0) - close_qty
            if pos["qty"] <= 1e-12:
                a["positions"] = [p for p in a["positions"] if p.get("id") != pid]
        else:
            return {"error": "action 须为 buy/sell（现货）或 open/close（合约）"}
        a["fee"] = fee_rate
        self.mypos.set(data)
        return {"ok": True}

    def account_reset(self, body: dict) -> dict:
        """重置某账户的本金与持仓（本金填 0 则清空该账户）。"""
        acct = body.get("account")
        if acct not in ("spot", "futures"):
            return {"error": "账户类型须为 spot / futures"}
        try:
            principal = float(body.get("principal") or 0)
        except (TypeError, ValueError):
            return {"error": "本金格式错误"}
        data = self.mypos.get() or {}
        data.setdefault("equity_history", [])
        data[acct] = {"principal": max(0.0, principal), "cash": max(0.0, principal),
                      "fee": float(body.get("fee") if body.get("fee") is not None else 0.0005),
                      "positions": []}
        self.mypos.set(data)
        return {"ok": True}

    def _equity_loop(self) -> None:
        """后台每 60s 记录一次总资产快照（供总资产曲线）。"""
        while not self.stop_flag:
            try:
                self.snapshot_equity()
            except Exception:
                pass
            time.sleep(60)

    def snapshot_equity(self) -> None:
        """后台定时记录总资产快照（供总资产曲线）。仅在账户有本金时记录。"""
        acc = self.my_accounts()
        w = acc["wallet"]
        if not (w["principal"] > 0):
            return
        data = self.mypos.get() or {}
        hist = data.get("equity_history") or []
        now = time.time()
        if hist and now - hist[-1].get("ts", 0) < 55:
            return
        hist.append({"ts": now, "spot": acc["spot"]["equity"], "futures": acc["futures"]["equity"], "total": w["equity"]})
        data["equity_history"] = hist[-2000:]
        self.mypos.set(data)

    def _stock_loop(self) -> None:
        while not self.stop_flag:
            for s in self.stock_list():
                try:
                    d = self.yh.chart(s, "1d", ttl=45)
                    price, prev = d["price"], d["prev"]
                    with self.lock:
                        self.stock_q[s] = {"price": price, "prev": prev, "open_now": d["open_now"],
                                           "chg_pct": (price / prev - 1) * 100 if price and prev else None,
                                           "spark": [b[4] for b in d["bars"]][-80:], "ts": time.time(), "err": ""}
                    if price:
                        self._stock_fast_alert(s, price)   # 关注股票急涨急跌（复用同一窗口/冷却/通知）
                except Exception as e:
                    with self.lock:
                        self.stock_q.setdefault(s, {"price": None, "prev": None, "chg_pct": None, "spark": [], "open_now": False})
                        self.stock_q[s]["err"] = str(e)[:60]
                time.sleep(0.6)
            time.sleep(45)

    def _cycle_loop(self) -> None:
        while not self.stop_flag:
            try:
                if not self.hist5:
                    self.warm_up()
                if self.hist5:
                    self.cycle()
            except Exception as e:
                log(f"预测周期异常：{type(e).__name__}: {str(e)[:100]}")
            t = time.time()
            time.sleep(max(5.0, (t // CYCLE_SEC + 1) * CYCLE_SEC + 8 - t))

    def run(self) -> None:
        try:
            self.warm_up()
        except Exception as e:
            self.seterr("warmup", str(e)[:80])
            log(f"预热失败：{e}")
        self.tick()
        for fn, name in ((self._news_loop, "news"), (self._cycle_loop, "cycle"), (self._stock_loop, "stocks"), (self._digest_loop, "digest")):
            threading.Thread(target=fn, daemon=True, name=name).start()
        threading.Thread(target=self._equity_loop, daemon=True, name="equity").start()
        # watchlist 在构造时已启动所有已关注地址的后台采集线程
        self.chain.start()   # 链上地址监控后台线程
        while not self.stop_flag:
            try:
                self.tick()
            except Exception as e:
                log(f"行情循环异常：{type(e).__name__}: {str(e)[:100]}")
            time.sleep(5)

    # ---------- 对外数据 ----------
    def stats(self, sym: str) -> list:
        ent = self.stats_cache.get(sym)
        if ent and time.time() - ent[0] < 300:
            return ent[1]
        daily = self.bn.history(sym, "1d", 400, ttl=300)
        monthly = self.bn.klines(sym, "1M", 1000, ttl=3600)
        tk = self.bn.ticker(sym)
        price = tk["price"]
        pc = lambda base: (price / base - 1) * 100 if base else None
        jan1 = int(datetime(datetime.now(timezone.utc).year, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
        ytd = next((b[1] for b in daily if b[0] == jan1), None)
        rows = [("24 hours", tk["chg_pct"])]
        for lab, n in (("1 week", 7), ("1 month", 30), ("3 months", 90), ("6 months", 180)):
            rows.append((lab, pc(daily[-1 - n][1]) if len(daily) > n else None))
        rows.append(("Year to date", pc(ytd)))
        rows.append(("1 year", pc(daily[-366][1]) if len(daily) > 365 else None))
        rows.append(("5 years", pc(monthly[-61][1]) if len(monthly) > 60 else None))
        rows.append(("10 years", pc(monthly[-121][1]) if len(monthly) > 120 else None))
        rows.append(("All time", pc(monthly[0][1]) if monthly else None))
        out = [{"label": a, "pct": b} for a, b in rows]
        self.stats_cache[sym] = (time.time(), out)
        return out

    def snapshot(self) -> dict:
        with self.lock:
            prices = {s: {k: v for k, v in p.items() if k != "bars"} for s, p in self.prices.items()}
            positions = []
            for k in KEYS:
                p, pr = self.pos[k], self.prices.get(self.pos[k]["sym"])
                price = pr["price"] if pr else p["entry"]
                trades = p["trades"]
                positions.append({
                    "key": k, "sym": p["sym"], "hz": p["hz"], "side": p["side"], "entry": p["entry"], "price": price,
                    "notional": p["qty"] * p["entry"], "stop": p["stop"], "exit_ms": p["exit_ms"],
                    "entry_ms": p["entry_ms"], "equity": self.equity(p, price), "realized": p["realized"],
                    "upnl": p["side"] * p["qty"] * (price - p["entry"]) if p["side"] else 0.0,
                    "reason": p["flat_reason"], "n": len(trades),
                    "win": (sum(1 for t in trades if t["pnl"] > 0) / len(trades)) if trades else None,
                    "last": trades[-1] if trades else None})
            preds = {}
            for k in KEYS:
                v, m = self.pred.get(k), self.models[k]
                oos = m.st_wf()
                base = {"oos": oos, "live": m.st_live(), "cred": credibility(oos), "label": HZ_LABEL[k.split("_")[1]]}
                if v:
                    base.update({"p": v["p"], "dir": v["dir"], "sig": v["sig"], "mu": v["mu"], "q10": v["q10"], "q90": v["q90"],
                                 "price0": v["price"], "t": v["t"], "m": v["m"], "H": v["H"], "ts": v["ts"],
                                 "members": [{"name": n, "p": pp, "w": w} for n, pp, w in zip(m.names, v["ps"], v["w"])]})
                preds[k] = base
            return clean({
                "ts": time.time(), "status": self.status, "prices": prices, "positions": positions, "preds": preds,
                "news": {"items": self.news.items[:30], "stock_items": self.news.stock_items[:30],
                         "highlights": self.news.highlights(), "sources": self.news.status},
                "stocks": {"list": self.stock_list(), "q": self.stock_q}, "telegram": self.notify.status(),
                "myacct": self.my_accounts(),
                "whale": {"addrs": self.watchlist.list(),
                          "snaps": self.watchlist.all_snapshots(),
                          "pnl": self.watchlist.pnl()},
                "chain": {"recent": self.chain.recent(30), "pnl": self.chain.pnl_summary()},
                "config": {"strict": STRICT, "cost_rt": COST_RT, "capital": CAPITAL, "edge_min": EDGE_MIN,
                           "cycle": CYCLE_SEC, "next_cycle": self.status.get("last_cycle", 0) + CYCLE_SEC}})

    # ---------- 历史查询 ----------
    def hist_summary(self) -> dict:
        rows = self.db.all("SELECT k, COUNT(*) n, AVG(hit) hit, AVG((p-y)*(p-y)) brier, AVG(y) yb, AVG(cover) cover, AVG(ret) avg_ret,"
                           " SUM(learn) nl FROM predictions WHERE resolved=1 GROUP BY k")
        openn = {r["k"]: r["c"] for r in self.db.all("SELECT k, COUNT(*) c FROM predictions WHERE resolved=0 GROUP BY k")}
        out = {}
        for r in rows:
            ref = r["yb"] * (1 - r["yb"])
            bss = 1 - r["brier"] / ref if r["n"] >= 30 and ref >= 0.05 else None
            out[r["k"]] = {"n": r["n"], "hit": r["hit"], "brier": r["brier"], "bss": bss, "cover": r["cover"],
                           "avg_ret": r["avg_ret"], "open": openn.get(r["k"], 0)}
        for k in KEYS:
            out.setdefault(k, {"n": 0, "open": openn.get(k, 0)})
            out[k]["trades"] = self.db.all("SELECT COUNT(*) c, COALESCE(SUM(pnl),0) pnl, AVG(pnl>0) win FROM trades WHERE k=?", (k,))[0]
        cal = self.db.all("SELECT k, MIN(CAST(p*10 AS INTEGER), 9) b, COUNT(*) n, AVG(y) up FROM predictions WHERE resolved=1 GROUP BY k, b ORDER BY k, b")
        return {"keys": out, "calibration": cal,
                "wf": {k: {"stats": self.models[k].st_wf()} for k in KEYS}}

    def hist_preds(self, k: str | None, status: str, hit: str, limit: int, offset: int) -> list[dict]:
        w, a = [], []
        if k in KEYS:
            w.append("k=?"); a.append(k)
        if status == "resolved":
            w.append("resolved=1")
        elif status == "open":
            w.append("resolved=0")
        if hit in ("0", "1"):
            w.append("hit=?"); a.append(int(hit))
        sql = ("SELECT id,ts,k,hz,t_pred,matures,price0,p,direction,mu,sig,q10,q90,resolved,price1,ret,hit,cover,src FROM predictions"
               + (" WHERE " + " AND ".join(w) if w else "") + " ORDER BY t_pred DESC LIMIT ? OFFSET ?")
        return self.db.all(sql, tuple(a) + (clip(limit, 1, 200), max(0, offset)))

    def hist_series(self, k: str) -> dict:
        def down(rows, n=400):
            step = max(1, len(rows) // n)
            return rows[::step] + ([rows[-1]] if rows and (len(rows) - 1) % step else [])
        eq = self.db.all("SELECT ts, equity FROM equity WHERE k=? ORDER BY ts", (k,))
        hits = [r["hit"] for r in self.db.all("SELECT hit FROM predictions WHERE k=? AND resolved=1 AND learn=1 ORDER BY matures", (k,))]
        roll, w = [], 100
        for i in range(w, len(hits) + 1):
            roll.append({"i": i, "v": sum(hits[i - w:i]) / w})
        return {"equity": down(eq), "rolling": down(roll)}

    def hist_trades(self, limit: int) -> list[dict]:
        return self.db.all("SELECT ts,k,side,entry,exit,pnl,pnl_pct,reason,held_h FROM trades ORDER BY ts DESC LIMIT ?", (clip(limit, 1, 200),))

    def hist_marks(self, k: str, since: int) -> list[dict]:
        return self.db.all("SELECT t_pred t, price0 price, direction d, hit, resolved FROM predictions WHERE k=? AND t_pred>=? AND learn=1 "
                           "AND direction!=0 ORDER BY t_pred LIMIT 400", (k, since))

    def export_csv(self, table: str) -> bytes:
        if table not in EXPORT_TABLES:
            raise ValueError("不支持的表")
        rows = self.db.all(f"SELECT * FROM {table} ORDER BY rowid DESC LIMIT 200000")   # table 来自白名单
        buf = io.StringIO()
        if rows:
            wr = csv.DictWriter(buf, fieldnames=list(rows[0]))
            wr.writeheader()
            wr.writerows(rows)
        return ("\ufeff" + buf.getvalue()).encode("utf-8")


# ------------------------------ 访问控制：本机 + Tailscale Serve ------------------------------
PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>森林时钟 模拟盘</title>
<meta name="theme-color" content="#0b0e13"><meta name="apple-mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-title" content="Forest Clock">
<meta name="apple-mobile-web-app-status-bar-style" content="default"><link rel="manifest" href="/manifest.webmanifest"><link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='7' fill='%230f172a'/%3E%3Cpath d='M8 22V16M16 22V10M24 22V6' stroke='%232bc48f' stroke-width='4' stroke-linecap='round'/%3E%3C/svg%3E">
<style>
:root{--bg:#f6f8fb;--card:#fff;--fg:#0f1419;--mu:#667085;--bd:#e4e8ee;--up:#0a8f6a;--dn:#d6334a;--ac:#2962ff;--tag:#eef2f7;--sh:0 1px 2px rgba(16,24,40,.06)}
@media(prefers-color-scheme:dark){:root{--bg:#0b0e13;--card:#131820;--fg:#e6e8eb;--mu:#8b95a3;--bd:#242b36;--up:#2bc48f;--dn:#f0586e;--ac:#5b8cff;--tag:#1c2330;--sh:none}}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,"Segoe UI","PingFang SC","Noto Sans CJK SC",sans-serif;padding-bottom:70px}
.up{color:var(--up)}.dn{color:var(--dn)}.mu{color:var(--mu)}b{font-weight:600}
.hdr{position:sticky;top:0;z-index:5;background:var(--card);border-bottom:1px solid var(--bd);padding:8px 14px;display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.brand{font-weight:700;font-size:16px}.nav{display:flex;gap:4px}.nav a{padding:6px 12px;border-radius:8px;color:var(--mu);text-decoration:none;font-weight:600}.nav a.on{background:var(--tag);color:var(--fg)}
.chips{margin-left:auto;display:flex;gap:6px;flex-wrap:wrap}
.chip{font-size:12px;padding:2px 9px;border-radius:12px;background:var(--tag);color:var(--mu);white-space:nowrap}.chip.ok{color:var(--up)}.chip.bad{color:var(--dn)}
.wrap{max-width:1180px;margin:0 auto;padding:14px}
.card{background:var(--card);border:1px solid var(--bd);border-radius:14px;padding:14px;margin-bottom:14px;box-shadow:var(--sh)}
.card h2{font-size:15px;margin:0 0 10px;display:flex;align-items:center;gap:8px}
.seg{display:inline-flex;gap:6px;flex-wrap:wrap}.seg button{border:1px solid var(--bd);background:var(--card);color:var(--fg);border-radius:16px;padding:5px 13px;cursor:pointer;font-size:13px}.seg button.on{background:var(--fg);color:var(--bg);border-color:var(--fg)}
.price{font-size:40px;font-weight:700;letter-spacing:-.5px;line-height:1.1}.sub{font-size:12.5px;color:var(--mu)}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:10px 0}.sp{flex:1}
canvas{width:100%;height:380px;display:block;touch-action:pan-y}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(92px,1fr));gap:2px;margin-top:6px}.stats div{padding:7px 4px;text-align:center}.stats b{display:block}
.two{display:grid;grid-template-columns:1fr 1fr;gap:14px}.three{display:grid;grid-template-columns:1.2fr 1fr;gap:14px}
.pc .bd{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}.pc .big{font-size:26px;font-weight:800}.pc .lab{font-size:13px;color:var(--mu)}
.bar{height:8px;background:var(--tag);border-radius:4px;position:relative;margin:8px 0}.bar i{position:absolute;top:0;bottom:0;border-radius:4px}.bar u{position:absolute;left:50%;top:-3px;bottom:-3px;border-left:1px dashed var(--mu)}
.kv{display:grid;grid-template-columns:auto 1fr;gap:3px 12px;font-size:13px}.kv span:nth-child(odd){color:var(--mu)}
.pos{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}.p{border:1px solid var(--bd);border-radius:12px;padding:12px}
.p h3{margin:0 0 6px;font-size:14px;display:flex;justify-content:space-between;align-items:center}
.t{font-size:11px;padding:0 7px;border-radius:9px;background:var(--tag);margin-right:4px;white-space:nowrap}
.news .it{padding:9px 0;border-top:1px solid var(--bd)}.news .it:first-child{border-top:0}.news a{color:var(--fg);text-decoration:none;font-weight:600}.news a:hover{text-decoration:underline}
table{width:100%;border-collapse:collapse;font-size:12.5px}th,td{padding:5px 6px;text-align:right;border-top:1px solid var(--bd);white-space:nowrap}th:first-child,td:first-child{text-align:left}th{color:var(--mu);font-weight:600}
.scroll{overflow-x:auto}
.warn{background:#fff7e0;color:#7a5b00;border:1px solid #f1d98a;padding:7px 11px;border-radius:10px;margin:8px 0;font-size:13px}
@media(prefers-color-scheme:dark){.warn{background:#2a2410;color:#e8cf7a;border-color:#4a3f17}}
select,.btn{border:1px solid var(--bd);background:var(--card);color:var(--fg);border-radius:8px;padding:5px 9px;font:inherit}.btn{cursor:pointer;text-decoration:none;display:inline-block}
.sg{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}.sc{border:1px solid var(--bd);border-radius:12px;padding:10px;cursor:pointer;background:var(--card)}.sc.on{border-color:var(--ac);box-shadow:0 0 0 1px var(--ac)}
.sc b{font-size:15px}.sc svg{width:100%;height:34px;display:block;margin-top:4px}
.bnav{display:none}
.inp{border:1px solid var(--bd);background:var(--card);color:var(--fg);border-radius:8px;padding:6px 9px;font:inherit;min-width:0}
#tSym,#tSide{border:1px solid var(--bd);background:var(--card);color:var(--fg);border-radius:8px;padding:6px 9px;font:inherit}
#tQty{flex:1 1 90px;min-width:80px}
#eqcv{width:100%;display:block}
@media(max-width:820px){
 .pos .kv{grid-template-columns:auto 1fr}.p{padding:10px}
 .card{padding:12px}}
table td,table th{padding:6px 7px}
.sres{margin:8px 0}.sres .r{display:flex;gap:8px;align-items:baseline;padding:5px 0;border-top:1px solid var(--bd);font-size:13px}
.sres .r:first-child{border-top:0}.sres .r b{min-width:56px}.sres .r .sp{flex:1}
.view{display:none}.view.on{display:block}
@media(max-width:820px){.two,.three{grid-template-columns:1fr}.price{font-size:32px}canvas{height:300px}.nav{display:none}.wrap{padding:10px}.hdr{padding:8px 10px}
 .bnav{display:flex;position:fixed;left:0;right:0;bottom:0;z-index:6;background:var(--card);border-top:1px solid var(--bd);padding-bottom:env(safe-area-inset-bottom)}
 .bnav a{flex:1;text-align:center;padding:10px 0 8px;color:var(--mu);text-decoration:none;font-size:12px;font-weight:600}.bnav a.on{color:var(--ac)}.bnav a i{display:block;font-style:normal;font-size:18px;line-height:1.1}}
</style></head><body>
<div class="hdr"><span class="brand">Forest Clock · 森林时钟</span>
 <div class="nav" id="nav"></div>
 <div class="chips"><button class="btn" id="refresh" title="手动拉取最新行情/巨鲸/链上数据">⟳ 刷新</button><span class="chip" id="cPhase">启动中</span><span class="chip" id="cTg"></span><span class="chip" id="cAcc" style="cursor:pointer" title="点击测试连接">连接…</span></div></div>
<div class="wrap">
<div class="warn" id="warn" style="display:none"></div>

<div class="view" id="v-market">
 <div class="card" style="padding-bottom:8px">
  <div class="row" style="margin-top:0"><div class="seg" id="mtop"></div><span class="sp"></span><span class="sub" id="asof"></span></div>
 </div>
 <div id="mkt-coin" style="display:none">
  <div class="card">
   <div class="sub" id="pair"></div>
   <div><span class="price" id="px">—</span> <span class="sub">USDT</span> <b id="chg"></b></div>
   <div class="row"><div class="seg" id="rng"></div><span class="sp"></span><div class="seg" id="sty"></div></div>
   <div class="row" style="margin-top:0"><span class="sub">预测线：</span><div class="seg" id="fcs"></div><span class="sp"></span><div class="seg" id="mks"></div></div>
   <canvas id="cv"></canvas>
   <div class="sub" id="note"></div>
   <div class="stats" id="stats"></div>
  </div>
  <div class="two" id="pcards"></div>
 </div>
 <div id="mkt-stock" style="display:none">
  <div class="card"><h2>股票 <span class="sub">雅虎财经公开行情，仅看 K 线（美股交易时段外图是静止的）</span></h2>
   <div class="row" style="margin-top:0"><input id="sq" class="inp" placeholder="搜索代码或名称，如 NVDA / 特斯拉" autocomplete="off">
    <button class="btn" id="sgo">搜索</button><span class="sp"></span><span class="sub" id="smk"></span></div>
   <div id="sres" class="sres"></div>
   <div class="sg" id="sg"></div></div>
  <div class="card">
   <div><b id="snm" style="font-size:22px">—</b> <span class="price" id="spx" style="font-size:30px">—</span> <b id="schg"></b>
    <button class="btn" id="sdel" style="margin-left:8px">移除关注</button></div>
   <div class="row"><div class="seg" id="srng"></div><span class="sp"></span><div class="seg" id="ssty"></div></div>
   <canvas id="cv2"></canvas>
  </div>
 </div>
 <div class="card"><h2>📡 监控（链上地址 / 巨鲸）<span class="sub" id="monsum"></span></h2>
  <div class="seg" id="montab" style="margin-bottom:8px"></div>

  <!-- 地址搜索 + 关注管理 -->
  <div class="card" style="margin-top:8px">
   <div class="row" style="margin-bottom:6px">
    <input id="waddr" class="inp" placeholder="输入 Hyperliquid 地址（0x 开头）" autocomplete="off">
    <input id="wlabel" class="inp" placeholder="标签（可选）" autocomplete="off">
    <button class="btn" id="wadd">关注</button>
    <span class="sp"></span><span class="sub" id="wmsg" style="color:var(--dn)"></span>
   </div>
   <div class="sub" style="margin-bottom:4px">已关注地址（点地址可查看持仓卡片；门槛/通知/汇报可在右侧操作栏修改）</div>
   <div class="scroll" style="max-height:220px"><table id="wlist"></table></div>
  </div>

  <div id="mon-whale">
   <div class="sub" id="whsum" style="margin-bottom:4px;"></div>
   <div class="scroll"><table id="wpos"></table></div>
   <div class="sub" id="wtl"></div>
  </div>

  <div id="mon-chain" style="display:none">
   <div class="sub" id="chsum" style="margin-bottom:4px;"></div>
   <div class="scroll"><table id="chpnl"></table></div>
   <div class="sub" style="margin:8px 0 4px;">最近变动</div>
   <div class="scroll" style="max-height:260px;"><table id="chtx"></table></div>
   <div class="sub" id="chrl"></div>
  </div>
 </div>
</div>

<div class="view" id="v-pos">
 <div class="card"><h2>💼 我的模拟账户<span class="sub">现货 + 合约（独立账户 / 逐仓），统一总资产</span></h2>
  <div class="kv" id="wallet"></div>
  <div class="seg" id="accttab" style="margin:10px 0"></div>
  <div id="acct-body"></div>
  <div class="sub" style="margin:6px 0 2px">总资产曲线（后台每分钟记录）</div>
  <canvas id="eqcv" style="height:180px"></canvas>
  <div class="sub" id="myerr" style="color:var(--dn)"></div></div>
 <div class="card"><h2>总览</h2><div class="kv" id="psum"></div></div>
 <div class="card"><h2>软件模拟仓（4 笔：BTC/ETH × 短线/长线，各本金 10,000 USDT，仅模拟）</h2>
  <div class="seg" id="ptab" style="margin-bottom:10px"></div>
  <div class="pos" id="pos"></div></div>
 <div class="card"><button class="btn" id="histtoggle">📜 显示预测历史与回测</button>
  <span class="sub">（点开才加载，默认隐藏）</span></div>
 <div id="histwrap" style="display:none">
  <div class="card"><h2>历史判断存档</h2>
   <div class="sub" style="margin-bottom:8px">每次预测、到期后的实际结果、对错都会永久存进本机数据库（history.db），可导出 CSV 做后续分析。</div>
   <div class="row"><select id="hk"></select><select id="hs"><option value="all">全部状态</option><option value="resolved">已核对</option><option value="open">待核对</option></select>
    <select id="hh"><option value="all">对错不限</option><option value="1">只看判断对的</option><option value="0">只看判断错的</option></select>
    <span class="sp"></span><a class="btn" href="/api/export?table=predictions">导出预测 CSV</a><a class="btn" href="/api/export?table=trades">导出交易 CSV</a><a class="btn" href="/api/export?table=equity">导出权益 CSV</a></div>
   <div class="scroll"><table id="hsum"></table></div><div class="sub" id="hwf" style="margin-top:6px"></div>
  </div>
  <div class="two"><div class="card"><h2>滚动命中率（最近 100 条）<span class="sub" id="hrk"></span></h2><canvas id="cvr" style="height:200px"></canvas></div>
   <div class="card"><h2>四个仓位权益曲线</h2><canvas id="cve" style="height:200px"></canvas><div class="sub" id="hleg"></div></div></div>
  <div class="card"><h2>校准：预测概率 vs 实际上涨比例 <span class="sub" id="hck"></span></h2><div class="scroll"><table id="hcal"></table></div></div>
  <div class="card"><h2>判断记录</h2><div class="scroll"><table id="hp"></table></div><div class="row"><button class="btn" id="more">加载更多</button></div></div>
 </div>
 <div class="card"><h2>最近成交<span class="sub" id="trsum"></span></h2><div class="scroll"><table id="trades"></table></div>
  <div class="row" style="margin-bottom:0"><button class="btn" id="trmore">显示全部</button></div></div>
</div>

<div class="view" id="v-news">
 <div class="card news"><h2>金融资讯 <span class="seg" id="nf"></span></h2><div id="hl"></div><div id="news"></div><div class="sub" id="src"></div></div>
</div>
</div>
<div class="bnav" id="bnav"></div>

<script nonce="__NONCE__">
const $=s=>document.querySelector(s);
const h=(t,a={},...c)=>{const e=document.createElement(t);for(const[k,v]of Object.entries(a)){if(k==='class')e.className=v;else if(k==='style')e.style.cssText=v;else if(k.startsWith('on')&&typeof v==='function')e.addEventListener(k.slice(2),v);else e.setAttribute(k,v)}for(const x of c.flat()){if(x==null)continue;e.append(x.nodeType?x:document.createTextNode(String(x)))}return e};
const fmt=(x,d=2)=>x==null||!isFinite(x)?'—':Number(x).toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d});
const sg=(x,d=2)=>{if(x==null||!isFinite(x))return '—';const v=Math.round(x*10**d)/10**d||0;return (v>=0?'+':'')+fmt(v,d)};
const pc=(x,d=2)=>x==null||!isFinite(x)?'—':(Math.abs(x)>=1000?sg(x/1000,2)+'K':sg(x,d))+'%';
const cls=x=>x>=0?'up':'dn';
const tm=(t,withDate)=>{const d=new Date(t),p=n=>String(n).padStart(2,'0');return (withDate?p(d.getMonth()+1)+'-'+p(d.getDate())+' ':'')+p(d.getHours())+':'+p(d.getMinutes())};
const api=async u=>{const r=await fetch(u);const j=await r.json();if(!r.ok)throw new Error(j.error||r.status);return j};
const S={state:null,sym:'BTCUSDT',hist:{k:'all',off:0},sig:{},mtop:'BTCUSDT',mon:'whale',posTab:'all',hist:false,acctAcct:'spot',acctSig:null,whaleExpanded:{},whaleRedraw:{},whaleSel:null,whaleEdit:null,whaleEditLabel:null};
const sig=(k,o)=>{const s=JSON.stringify(o);if(S.sig[k]===s)return false;S.sig[k]=s;return true};
const NAME={BTCUSDT:'Bitcoin',ETHUSDT:'Ethereum'},SHORT={BTCUSDT:'BTC',ETHUSDT:'ETH'};
const HZN={short:'未来1小时',long:'未来15天'},KEYN={BTC_short:'BTC 短线',ETH_short:'ETH 短线',BTC_long:'BTC 长线',ETH_long:'ETH 长线'};
const DIR={1:'看多 ▲',[-1]:'看空 ▼',0:'观望'};const dcol=d=>d>0?'up':d<0?'dn':'mu';
function seg(box,items,cur,fn){box.replaceChildren(...items.map(([k,l])=>{const b=h('button',{class:k===cur?'on':''},l);b.onclick=()=>fn(k);return b}))}

/* ---------- 图表（面积/蜡烛；加密货币按时间轴并画预测扇形；股票按序号轴） ---------- */
class Chart{
 constructor(cv,o){this.cv=cv;this.o=o;Object.assign(this,{bars:[],hover:-1,style:'area',range:o.range,sym:o.sym,prev:null,ims:60000,limit:100,fc:'auto',showMarks:false,marks:[],err:'',d0:0,d1:1,cw:1});
  cv.addEventListener('mousemove',e=>this.setHover(e.clientX));cv.addEventListener('mouseleave',()=>{this.hover=-1;this.draw()});
  cv.addEventListener('touchmove',e=>this.setHover(e.touches[0].clientX),{passive:true})}
 setHover(cx){if(!this.bars.length)return;const r=this.cv.getBoundingClientRect(),f=(cx-r.left)/this.cw;
  if(this.o.mode==='index')this.hover=Math.floor(f*this.bars.length);
  else{const t=this.d0+f*(this.d1-this.d0);let b=-1,bd=1e18;this.bars.forEach((x,i)=>{const d=Math.abs(x[0]+this.ims/2-t);if(d<bd){bd=d;b=i}});this.hover=bd<this.ims*1.5?b:-1}this.draw()}
 async load(){try{const r=await api(this.o.url(this,0));Object.assign(this,{bars:r.bars,ims:r.ims,prev:r.prev_close,limit:r.limit,err:''})}catch(e){this.err='K 线加载失败：'+e.message}this.draw();if(this.showMarks)this.loadMarks()}
 async tail(){if(!this.bars.length)return;try{const r=await api(this.o.url(this,3));for(const b of r.bars){const L=this.bars[this.bars.length-1];if(b[0]===L[0])this.bars[this.bars.length-1]=b;else if(b[0]>L[0])this.bars.push(b);else{const i=this.bars.findIndex(z=>z[0]===b[0]);if(i>=0)this.bars[i]=b}}
  while(this.bars.length>this.limit&&this.o.mode==='time')this.bars.shift();if(r.prev_close)this.prev=r.prev_close;this.draw()}catch(e){}}
 hz(){return this.fc==='auto'?(['1h','24h','1w'].includes(this.range)?'short':'long'):this.fc}
 async loadMarks(){if(this.o.mode!=='time'||!this.showMarks||!this.bars.length)return;try{this.marks=await api(`/api/hist/marks?k=${SHORT[this.sym]}_${this.hz()}&since=${this.bars[0][0]}`)}catch(e){this.marks=[]}this.draw()}
 cone(){const st=S.state;this.note='';if(this.o.mode!=='time'||this.fc==='off'||!st||!this.bars.length)return null;
  const v=st.preds[SHORT[this.sym]+'_'+this.hz()];if(!v||v.p==null)return null;
  if(v.H>(this.bars[this.bars.length-1][6]-this.bars[0][0])*1.2){this.note=(this.hz()==='long'?'15天':'1小时')+'预测在当前区间放不下，请切换区间（15天预测请选 1个月/3个月/1年）';return null}
  const p0=v.price0;return {t:v.t,H:v.H,p0,mu:v.mu,sig:v.sig,dir:v.dir,p:v.p,lo:p0*(1+v.q10),hi:p0*(1+v.q90),lab:HZN[this.hz()],cred:v.cred}}
 draw(){const cv=this.cv,ctx=cv.getContext('2d'),dpr=window.devicePixelRatio||1,W=cv.clientWidth,H=cv.clientHeight;
  cv.width=W*dpr;cv.height=H*dpr;ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,W,H);
  const B=this.bars,st=getComputedStyle(document.documentElement),C=n=>st.getPropertyValue(n).trim(),UP=C('--up'),DN=C('--dn'),MU=C('--mu'),BD=C('--bd'),FG=C('--fg'),CARD=C('--card');
  ctx.font='11px -apple-system,sans-serif';if(!B.length){ctx.fillStyle=MU;ctx.fillText(this.err||'加载中…',16,28);return}
  const cd=this.style==='candle',idx=this.o.mode==='index',pR=62,pB=22,pT=10,vH=cd?40:0,cw=W-pR,ch=H-pB-pT-vH,N=B.length;this.cw=cw;
  const cone=this.cone(),d0=B[0][0];let d1=B[N-1][6]+1;if(cone)d1=Math.max(d1,cone.t+cone.H);this.d0=d0;this.d1=d1;
  const xi=i=>idx?(i+.5)/N*cw:(B[i][0]+this.ims/2-d0)/(d1-d0)*cw,xt=t=>(t-d0)/(d1-d0)*cw;
  let lo=Infinity,hi=-Infinity;for(const b of B){lo=Math.min(lo,cd?b[3]:b[4]);hi=Math.max(hi,cd?b[2]:b[4])}
  if(this.prev){lo=Math.min(lo,this.prev);hi=Math.max(hi,this.prev)}if(cone){lo=Math.min(lo,cone.lo);hi=Math.max(hi,cone.hi)}
  const pad=(hi-lo)*.06||hi*.001;lo-=pad;hi+=pad;const Y=v=>pT+(hi-v)/(hi-lo)*ch;
  ctx.lineWidth=1;ctx.strokeStyle=BD;ctx.fillStyle=MU;const dp=hi<100?3:hi<1000?2:0;
  for(let k=0;k<=5;k++){const v=lo+(hi-lo)*k/5,y=Y(v);ctx.beginPath();ctx.moveTo(0,y);ctx.lineTo(cw,y);ctx.stroke();ctx.fillText(fmt(v,dp),cw+6,y+4)}
  const small=this.ims<86400000,wd=!small||this.ims>=3600000||(idx&&this.range!=='1d');for(let k=0;k<6;k++){const i=Math.min(N-1,Math.floor((k+.5)*N/6));ctx.fillText(tm(B[i][0],wd),Math.max(0,xi(i)-(wd?22:16)),H-6)}
  const last=B[N-1][4],base=this.prev??B[0][1],col=last>=base?UP:DN,bw=Math.max(1,(idx?cw/N:this.ims/(d1-d0)*cw)*.7);
  if(cd){const mv=Math.max(...B.map(b=>b[5]))||1;B.forEach((b,i)=>{const c=b[4]>=b[1]?UP:DN,x=xi(i);ctx.strokeStyle=ctx.fillStyle=c;ctx.beginPath();ctx.moveTo(x,Y(b[2]));ctx.lineTo(x,Y(b[3]));ctx.stroke();
   const y1=Y(b[1]),y2=Y(b[4]);ctx.fillRect(x-bw/2,Math.min(y1,y2),bw,Math.max(1,Math.abs(y2-y1)));ctx.globalAlpha=.3;ctx.fillRect(x-bw/2,H-pB-b[5]/mv*vH,bw,b[5]/mv*vH);ctx.globalAlpha=1})}
  else{const g=ctx.createLinearGradient(0,pT,0,pT+ch);g.addColorStop(0,col+'55');g.addColorStop(1,col+'00');ctx.beginPath();B.forEach((b,i)=>i?ctx.lineTo(xi(i),Y(b[4])):ctx.moveTo(xi(i),Y(b[4])));
   ctx.strokeStyle=col;ctx.lineWidth=1.7;ctx.stroke();ctx.lineTo(xi(N-1),pT+ch);ctx.lineTo(xi(0),pT+ch);ctx.closePath();ctx.fillStyle=g;ctx.fill()}
  if(this.prev){const y=Y(this.prev);ctx.setLineDash([2,3]);ctx.strokeStyle=MU;ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(0,y);ctx.lineTo(cw,y);ctx.stroke();ctx.setLineDash([]);
   ctx.fillStyle=MU;ctx.fillRect(cw+1,y-9,pR-2,18);ctx.fillStyle='#fff';ctx.fillText(fmt(this.prev,dp),cw+5,y+4)}
  if(this.showMarks&&!idx)for(const m of this.marks){const x=xt(m.t),y=Y(m.price);if(x<0||x>cw)continue;ctx.fillStyle=!m.resolved?MU:m.hit?UP:DN;ctx.beginPath();
   if(m.d>0){ctx.moveTo(x,y-7);ctx.lineTo(x-3.5,y-1);ctx.lineTo(x+3.5,y-1)}else{ctx.moveTo(x,y+7);ctx.lineTo(x-3.5,y+1);ctx.lineTo(x+3.5,y+1)}ctx.closePath();ctx.fill()}
  if(cone){const cc=cone.dir>0?UP:cone.dir<0?DN:MU,x0=xt(cone.t),pts=[];for(let u=0;u<=1.001;u+=.05){pts.push([u,cone.p0*(1+cone.mu*u),cone.p0*(1+cone.mu*u+1.2816*cone.sig*Math.sqrt(u)),cone.p0*(1+cone.mu*u-1.2816*cone.sig*Math.sqrt(u))])}
   const X=u=>xt(cone.t+u*cone.H);ctx.beginPath();pts.forEach(q=>ctx.lineTo(X(q[0]),Y(q[2])));[...pts].reverse().forEach(q=>ctx.lineTo(X(q[0]),Y(q[3])));ctx.closePath();ctx.globalAlpha=.2;ctx.fillStyle=cc;ctx.fill();ctx.globalAlpha=1;
   ctx.strokeStyle=cc;ctx.lineWidth=1.5;ctx.setLineDash([5,3]);ctx.beginPath();pts.forEach((q,i)=>i?ctx.lineTo(X(q[0]),Y(q[1])):ctx.moveTo(X(q[0]),Y(q[1])));ctx.stroke();ctx.setLineDash([]);
   ctx.beginPath();ctx.arc(x0,Y(cone.p0),3.5,0,7);ctx.fillStyle=cc;ctx.fill();
   const L=[`${cone.lab}：${DIR[cone.dir]} ${fmt(Math.max(cone.p,1-cone.p)*100,0)}%`,`预期 ${sg(cone.mu*100,2)}%  区间 ${sg((cone.lo/cone.p0-1)*100,1)}~${sg((cone.hi/cone.p0-1)*100,1)}%`],bw2=Math.max(...L.map(s=>ctx.measureText(s).width))+14;
   let bx=Math.min(cw-bw2-4,Math.max(4,xt(cone.t+cone.H)-bw2)),by=Y(cone.hi)-44;if(by<pT+2)by=Y(cone.lo)+8;ctx.fillStyle=CARD;ctx.globalAlpha=.92;ctx.fillRect(bx,by,bw2,38);ctx.globalAlpha=1;ctx.strokeStyle=cc;ctx.lineWidth=1;ctx.strokeRect(bx,by,bw2,38);
   ctx.fillStyle=cc;ctx.font='bold 12px -apple-system,sans-serif';ctx.fillText(L[0],bx+7,by+16);ctx.font='11px -apple-system,sans-serif';ctx.fillStyle=FG;ctx.fillText(L[1],bx+7,by+31)}
  const yl=Y(last);ctx.fillStyle=col;ctx.fillRect(cw+1,yl-9,pR-2,18);ctx.fillStyle='#fff';ctx.fillText(fmt(last,hi<100?3:2),cw+4,yl+4);
  if(this.hover>=0&&this.hover<N){const b=B[this.hover],x=xi(this.hover);ctx.strokeStyle=MU;ctx.setLineDash([3,3]);ctx.beginPath();ctx.moveTo(x,pT);ctx.lineTo(x,pT+ch);ctx.stroke();ctx.setLineDash([]);
   ctx.fillStyle=FG;ctx.fillText(new Date(b[0]).toLocaleString()+'  开 '+fmt(b[1],dp<2?2:dp)+' 高 '+fmt(b[2],dp<2?2:dp)+' 低 '+fmt(b[3],dp<2?2:dp)+' 收 '+fmt(b[4],dp<2?2:dp)+' 量 '+fmt(b[5],1),8,pT+10)}
  $('#note')&&this.o.mode==='time'&&($('#note').textContent=this.note||'')}}
const RNG=[['1h','1小时'],['24h','24小时'],['1w','1周'],['1m','1个月'],['3m','3个月'],['1y','1年']];
const SRNG=[['1d','1天'],['5d','5天'],['1mo','1月'],['3mo','3月'],['1y','1年'],['5y','5年']];
const mc=new Chart($('#cv'),{mode:'time',sym:'BTCUSDT',range:'24h',url:(c,t)=>`/api/klines?symbol=${c.sym}&range=${c.range}${t?'&tail='+t:''}`});
const sc=new Chart($('#cv2'),{mode:'index',sym:'NVDA',range:'1d',url:(c,t)=>`/api/sklines?symbol=${c.sym}&range=${c.range}${t?'&tail='+t:''}`});

/* ---------- 导航 ---------- */
const VIEWS=[['market','行情','📈'],['pos','仓位','💼'],['news','新闻','📰']];
function nav(){const cur=(location.hash||'#market').slice(1);const v=['market','pos','news'].includes(cur)?cur:'market';
 ['market','pos','news'].forEach(x=>$('#v-'+x).classList.toggle('on',x===v));
 $('#nav').replaceChildren(...VIEWS.map(x=>h('a',{href:'#'+x[0],class:x[0]===v?'on':''},x[1])));
 $('#bnav').replaceChildren(...VIEWS.map(x=>h('a',{href:'#'+x[0],class:x[0]===v?'on':''},h('i',{},x[2]),x[1])));
 if(v==='market'){setTimeout(()=>{mc.draw();if(S.mtop==='stock')sc.draw()},0)}}
window.addEventListener('hashchange',nav);

/* ---------- 行情页 ---------- */
function ctlTop(){seg($('#mtop'),[['BTCUSDT','BTC'],['ETHUSDT','ETH'],['stock','股票']],S.mtop,k=>{
 S.mtop=k;
 if(k==='BTCUSDT'||k==='ETHUSDT'){S.sym=k;mc.sym=k;mc.load();loadStats()}
 $('#mkt-coin').style.display=(k==='stock')?'none':'block';
 $('#mkt-stock').style.display=(k==='stock')?'block':'none';
 ctlTop();renderMarket();
 if(k==='stock'){renderStocks(true);setTimeout(()=>sc.draw(),50)}else{setTimeout(()=>mc.draw(),50)}})}
function ctlMon(){seg($('#montab'),[['whale','🐋 巨鲸'],['chain','🔗 链上地址']],S.mon,k=>{S.mon=k;
 $('#mon-whale').style.display=k==='whale'?'block':'none';$('#mon-chain').style.display=k==='chain'?'block':'none';ctlMon()})}
function ctlMarket(){
 seg($('#rng'),RNG,mc.range,k=>{mc.range=k;ctlMarket();mc.load()});seg($('#sty'),[['area','面积'],['candle','K线']],mc.style,k=>{mc.style=k;ctlMarket();mc.draw()});
 seg($('#fcs'),[['auto','自动'],['short','1小时'],['long','15天'],['off','关闭']],mc.fc,k=>{mc.fc=k;ctlMarket();mc.loadMarks();mc.draw()});
 seg($('#mks'),[['on',mc.showMarks?'✓ 显示历史判断':'显示历史判断']],mc.showMarks?'on':'',()=>{mc.showMarks=!mc.showMarks;ctlMarket();mc.loadMarks();mc.draw()})}
async function loadStats(){try{const r=await api('/api/stats?symbol='+S.sym);$('#stats').replaceChildren(...r.rows.map(x=>h('div',{},h('span',{class:'mu'},x.label),h('b',{class:x.pct==null?'mu':cls(x.pct)},pc(x.pct)))))}catch(e){}}
function credChip(c){return h('span',{class:'chip '+(c.level==='high'?'ok':c.level==='low'?'bad':'')},'可信度 '+c.text)}
function renderCards(){const st=S.state;if(!st)return;if(!sig('cards'+S.sym,[st.preds,S.sym]))return;const root=$('#pcards');
 root.replaceChildren(...['short','long'].map(hz=>{const k=SHORT[S.sym]+'_'+hz,v=st.preds[k];
  if(!v||v.p==null)return h('div',{class:'card pc'},h('h2',{},HZN[hz]+' 预测'),h('div',{class:'sub'},'预测暂不可用（等待数据或历史不足）'));
  const pu=v.p,l=Math.min(pu,.5)*100,w=Math.abs(pu-.5)*100,top=v.dir>0||(v.dir===0&&pu>=.5);
  return h('div',{class:'card pc'},h('h2',{},HZN[hz]+' 预测',h('span',{class:'sub'},'截至 '+tm(v.ts)+'，每 '+Math.round(st.config.cycle/60)+' 分钟刷新')),
   h('div',{class:'bd'},h('span',{class:'big '+dcol(v.dir)},DIR[v.dir]),h('span',{class:'lab'},(top?'上涨':'下跌')+'概率 '+fmt(Math.max(pu,1-pu)*100,1)+'%'+(v.dir===0?'（未达开仓阈值，视为观望）':''))),
   h('div',{class:'bar'},h('u'),h('i',{style:`left:${l}%;width:${w}%;background:${pu>=.5?'var(--up)':'var(--dn)'}`})),
   h('div',{class:'kv'},h('span',{},'预期涨跌'),h('b',{class:cls(v.mu)},sg(v.mu*100,3)+'%'),h('span',{},'80%区间'),h('span',{},sg(v.q10*100,2)+'% ~ '+sg(v.q90*100,2)+'%（'+fmt(v.price0*(1+v.q10),v.price0<100?3:0)+' ~ '+fmt(v.price0*(1+v.q90),v.price0<100?3:0)+'）'),
    h('span',{},'预测起点'),h('span',{},fmt(v.price0,v.price0<100?3:2)+' @ '+tm(v.t)),h('span',{},'到期核对'),h('span',{},tm(v.m,true)),
    h('span',{},'波动估计'),h('span',{},'σ '+fmt(v.sig*100,2)+'%（HAR 与 EWMA 各半）')),
   h('div',{style:'margin:8px 0'},credChip(v.cred),' ',h('span',{class:'chip'},'实时核对 '+(v.live.n?fmt(v.live.hit*100,0)+'%（n='+v.live.n+'，有效≈'+fmt(v.live.neff,0)+'）':'暂无'))),
   h('div',{class:'sub'},'子模型：'+v.members.map(m=>`${m.name} ${fmt(m.p*100,0)}%（权重 ${fmt(m.w*100,0)}%）`).join('；')),
   h('div',{class:'sub'},'历史滚动回测（样本外）：'+(v.oos.n?`命中 ${fmt(v.oos.hit*100,1)}%，95%区间 ${fmt(v.oos.lo*100,0)}–${fmt(v.oos.hi*100,0)}%，n=${v.oos.n}（有效独立样本≈${fmt(v.oos.neff,0)}），Brier技能 ${v.oos.bss==null?'—':sg(v.oos.bss,3)}`:'—')))}))}
function renderNews(){const st=S.state;if(!st)return;const f=S.nf||'all';const hasStk=(st.news.stock_items||[]).length>0;
 const opts=[['all','全部'],['BTC','BTC'],['ETH','ETH'],['股票','关注股']];
 if(!sig('news',[st.news.items,f,hasStk]))return;seg($('#nf'),opts,f,k=>{S.nf=k;renderNews()});
 $('#hl').replaceChildren(h('div',{style:'margin-bottom:6px'},h('b',{},'要点 Highlights'),...st.news.highlights.map(i=>h('div',{},'· '+i.title))));
 let items,empty;
 if(f==='股票'){
  items=(st.news.stock_items||[]).map(i=>({ts:i.ts,title:i.title,link:i.link,tags:['关注股'].concat(i.sym?[i.sym]:[]),sub:(i.publisher||'')}));
  empty='暂无关注股新闻（到「行情 → 股票」添加关注后，这里会出现相关新闻）';
 }else{
  items=st.news.items.filter(i=>f==='all'||i.tags.includes(f)).map(i=>({ts:i.ts,title:i.title,link:i.link,tags:i.tags,sev:i.sev,impact:i.impact,src:i.src,n:i.n}));
  empty='暂无新闻';
 }
 if(!items.length){$('#news').replaceChildren(h('div',{class:'sub'},empty))}
 else $('#news').replaceChildren(...items.map(i=>h('div',{class:'it'},h('div',{},
  h('span',{class:'t'},tm(i.ts*1000,true)),
  i.sev?h('span',{class:'t'},'严重度 '+i.sev):null,
  i.impact!=null?h('span',{class:'t '+cls(i.impact)},'影响分 '+sg(i.impact,0)):null,
  ...(i.tags||[]).map(t=>h('span',{class:'t'},t))),
  h('a',{href:i.link,target:'_blank',rel:'noopener noreferrer'},i.title),
  h('div',{class:'sub'},i.src?(i.src.join(' · ')+(i.n>1?'（'+i.n+' 源）':'')):(i.sub||'')))));
 $('#src').textContent='来源：'+Object.entries(st.news.sources).map(([k,v])=>k+(v.ok?'✓':'✗')).join(' ')+'　加密资讯影响分为关键词启发式估计，非投资建议'}
function renderMarket(){const st=S.state;if(!st)return;$('#pair').textContent=NAME[S.sym]+' · '+S.sym+' · Binance 公开行情（仅模拟）';
 const p=st.prices[S.sym];if(p){$('#px').textContent=fmt(p.price,p.price<100?3:2);const c=$('#chg');c.className=cls(p.chg);c.textContent=sg(p.chg)+'  '+sg(p.chg_pct)+'%  24h'}
 const o=-new Date().getTimezoneOffset()/60;$('#asof').textContent='As of today at '+tm(Date.now())+' GMT'+(o>=0?'+':'')+o;renderCards();if(S.mtop!=='stock')mc.draw();if(S.mtop==='stock')renderStocks()}

/* ---------- 仓位页 ---------- */
function countdown(ms){if(!ms)return '—';const s=Math.max(0,(ms-Date.now())/1000),d=Math.floor(s/86400),hh=Math.floor(s%86400/3600),m=Math.floor(s%3600/60);return d?d+'天'+hh+'时':hh?hh+'时'+m+'分':m+'分'}
const WHALE_COLLAPSE = 5;   // 巨鲸持仓表默认显示条数，超出折叠
function renderWhaleBox(w, box, sum, tl, title, expandKey){
 if(!w.ok){sum.textContent=title+'：数据获取中…';box.replaceChildren();tl.textContent='';return}
 if(!(w.positions||[]).length){sum.textContent='🐋 '+title+' · 账户价值 $'+fmt(w.account_value,0)+' · 更新 '+tm((w.ts||0)*1000);box.replaceChildren(h('tr',{},h('td',{class:'sub',colspan:'7'},'该地址当前无持仓')));tl.textContent='';return}
 sum.textContent='🐋 '+title+' · 账户价值 $'+fmt(w.account_value,0)+' · 保证金 $'+fmt(w.margin_used,0)+' · 更新 '+tm((w.ts||0)*1000);
 const all=(w.positions||[]).slice().sort((a,b)=>(b.notional||0)-(a.notional||0));
 const expanded=!!S.whaleExpanded[expandKey];
 const list=expanded?all:all.slice(0,WHALE_COLLAPSE);
 const rows=[h('tr',{},h('th',{},'币种'),h('th',{},'方向'),h('th',{},'杠杆'),h('th',{},'仓位规模'),h('th',{},'开仓/均价'),h('th',{},'开仓时间'),h('th',{},'浮盈'))];
 list.forEach(p=>{const px=p.open_avg_px||p.entry_px;rows.push(h('tr',{},
   h('td',{},h('b',{},p.coin)),h('td',{class:p.side==='多'?'up':'dn'},p.side),h('td',{},(p.leverage||'-')+'x'),
   h('td',{},fmt(Math.abs(p.szi),4)+' ≈$'+fmt(p.notional,0)),h('td',{},fmt(px)),
   h('td',{class:'sub'},p.open_ms?tm(p.open_ms):'—'),h('td',{class:p.upnl>=0?'up':'dn'},sg(p.upnl)+'$')))});
 box.replaceChildren(...rows);
 if(all.length>WHALE_COLLAPSE){
   const tlEl=$('#'+expandKey+'tl'), card=tlEl.closest('.card');
   const kls='.whale-more-'+expandKey;
   card.querySelectorAll(kls).forEach(b=>b.remove());
   const btn=h('button',{class:'btn whale-more-'+expandKey,style:'margin-top:6px',onclick:()=>{S.whaleExpanded[expandKey]=!S.whaleExpanded[expandKey];S.whaleRedraw[expandKey]()}},
     expanded?'收起（仅显示前 '+WHALE_COLLAPSE+' 条）':'显示全部（'+all.length+' 条）');
   tlEl.before(btn);
 }
 tl.textContent='持仓异动（新开/平仓/方向反转/增减仓）实时推送到电报与邮件。';
}
function renderWhaleAddr(addr, expandKey){
 const st=S.state;if(!st)return;
 const wl=(st.whale||{}),addrs=wl.addrs||[],snaps=wl.snaps||{};
 const cfg=addrs.find(a=>a.address===addr);
 if(!cfg){return}
 const snap=snaps[addr]||{ok:false,positions:[],ts:0};
 const box=$('#wpos'),sum=$('#whsum'),tl=$('#wtl');
 if(!snap.ok){sum.textContent=cfg.label+'：数据获取中…';box.replaceChildren();tl.textContent='';return}
 if(!(snap.positions||[]).length){sum.textContent='🐋 '+cfg.label+' · 账户价值 $'+fmt(snap.account_value,0)+' · 更新 '+tm((snap.ts||0)*1000);box.replaceChildren(h('tr',{},h('td',{class:'sub',colspan:'7'},'该地址当前无持仓')));tl.textContent='';return}
 sum.textContent='🐋 '+cfg.label+' · 账户价值 $'+fmt(snap.account_value,0)+' · 保证金 $'+fmt(snap.margin_used,0)+' · 更新 '+tm((snap.ts||0)*1000);
 const all=(snap.positions||[]).slice().sort((a,b)=>(b.notional||0)-(a.notional||0));
 const expanded=!!S.whaleExpanded[expandKey];
 const list=expanded?all:all.slice(0,WHALE_COLLAPSE);
 const rows=[h('tr',{},h('th',{},'币种'),h('th',{},'方向'),h('th',{},'杠杆'),h('th',{},'仓位规模'),h('th',{},'开仓/均价'),h('th',{},'开仓时间'),h('th',{},'浮盈'))];
 list.forEach(p=>{const px=p.open_avg_px||p.entry_px;rows.push(h('tr',{},
   h('td',{},h('b',{},p.coin)),h('td',{class:p.side==='多'?'up':'dn'},p.side),h('td',{},(p.leverage||'-')+'x'),
   h('td',{},fmt(Math.abs(p.szi),4)+' ≈$'+fmt(p.notional,0)),h('td',{},fmt(px)),
   h('td',{class:'sub'},p.open_ms?tm(p.open_ms):'—'),h('td',{class:p.upnl>=0?'up':'dn'},sg(p.upnl)+'$')))});
 box.replaceChildren(...rows);
 if(all.length>WHALE_COLLAPSE){
   const tlEl=$('#'+expandKey+'tl'), card=tlEl.closest('.card');
   const kls='.whale-more-'+expandKey;
   card.querySelectorAll(kls).forEach(b=>b.remove());
   const btn=h('button',{class:'btn whale-more-'+expandKey,style:'margin-top:6px',onclick:()=>{S.whaleExpanded[expandKey]=!S.whaleExpanded[expandKey];renderWhaleAddr(addr,expandKey)}},
     expanded?'收起（仅显示前 '+WHALE_COLLAPSE+' 条）':'显示全部（'+all.length+' 条）');
   tlEl.before(btn);
 }
 tl.textContent='持仓异动（新开/平仓/方向反转/增减仓）实时推送到电报与邮件。';
}

function renderWhaleList(){
 const st=S.state;if(!st)return;
 const wl=(st.whale||{});
 let addrs=(wl.addrs||[]).slice();
 // 强制排序：含"1号/2号/3号"的按顺序在最前，其余按加入顺序
 const rank=label=>{for(const k of ['1号','2号','3号'])if(label.includes(k))return {'1号':0,'2号':1,'3号':2}[k];return 99;};
 addrs.sort((a,b)=>{
   const oa=rank(a.label||''), ob=rank(b.label||'');
   if(oa!==ob)return oa-ob;
   return 0;
 });
 if(!S.whaleSel&&addrs.length)S.whaleSel=addrs[0].address;
 const box=$('#wlist');
 const rows=[h('tr',{},h('th',{},'地址'),h('th',{},'标签'),h('th',{},'门槛(USD)'),h('th',{},'加入后盈亏'),h('th',{},'电报'),h('th',{},'邮件'),h('th',{},'汇报'),h('th',{},'操作'))];
 addrs.forEach(a=>{
   const short=a.address.slice(0,10)+'…'+a.address.slice(-6);
   const sel=S.whaleSel===a.address;
   const toggleBtn=(label,on,fn)=>h('button',{class:'btn'+(on?'':' bad'),style:'font-size:11px;padding:2px 6px;margin-right:2px',onclick:e=>{e.stopPropagation();fn(!on)}},on?'✓':'—');
   const pnl=(wl.pnl||{})[a.address]||{};
   const pnlUsd=pnl.pnl_usd==null?'—':(pnl.pnl_usd>=0?'+':'')+fmt(pnl.pnl_usd,0);
   const pnlCls=pnl.pnl_usd==null?'':cls(pnl.pnl_usd);
   const ed=S.whaleEdit===a.address;
   const thrCell = ed ? h('td',{},
     h('input',{class:'inp',type:'number',value:String(a.move_threshold_usd||10000),style:'width:90px;padding:2px 4px;font-size:11px',
       onchange:e=>{const v=parseFloat(e.target.value);if(!isFinite(v)||v<0)return;watchWhaleCfg(a.address,{move_threshold_usd:v});S.whaleEdit=null;renderWhaleList()}}),
     h('button',{class:'btn',style:'font-size:11px;padding:1px 6px;margin-left:4px',onclick:e=>{e.stopPropagation();S.whaleEdit=null;renderWhaleList()}}, '取消')) : h('td',{},a.move_threshold_usd||10000);
   const op=h('td',{},
     h('button',{class:'btn',style:'font-size:11px;padding:2px 6px;margin-right:4px',onclick:e=>{e.stopPropagation();S.whaleSel=a.address;renderWhaleAddr(a.address,'w'+a.address.slice(-4));renderWhaleList()}},
       sel?'已选':'持仓'),
     h('button',{class:'btn',style:'font-size:11px;padding:2px 6px;margin-right:4px',onclick:e=>{e.stopPropagation();S.whaleEdit=a.address;renderWhaleList()}},
       ed?'确认':'修改门槛'),
     h('button',{class:'btn bad',style:'font-size:11px;padding:2px 6px',onclick:e=>{e.stopPropagation();watchWhaleRemove(a.address)}},
       '移除'));
   rows.push(h('tr',{onclick:()=>{S.whaleSel=a.address;renderWhaleAddr(a.address,'w'+a.address.slice(-4));renderWhaleList()},
      style:sel?'background:var(--hl,rgba(255,255,255,.08))':''},
     h('td',{class:'sub',title:a.address},short),
     h('td',{},
       edLabel===a.address ? h('div',{},
         h('input',{class:'inp',type:'text',value:a.label||'',style:'width:110px;padding:2px 4px;font-size:11px',
           onblur:e=>{watchWhaleCfg(a.address,{label:e.target.value.trim()});S.whaleEditLabel=null;renderWhaleList()}}),
         h('button',{class:'btn',style:'font-size:11px;padding:1px 6px;margin-left:4px',onclick:e=>{e.stopPropagation();S.whaleEditLabel=null;renderWhaleList()}},'取消')) :
         h('div',{style:'display:flex;align-items:center;gap:6px'},
           h('span',{},a.label||a.address),
           h('button',{class:'btn',style:'font-size:10px;padding:1px 6px',onclick:e=>{e.stopPropagation();S.whaleEditLabel=a.address;renderWhaleList()}},'改备注'))),
     thrCell,
     h('td',{class:pnlCls},pnlUsd),
     h('td',{},toggleBtn('电报',a.notify_tg,v=>watchWhaleCfg(a.address,{notify_tg:v}))),
     h('td',{},toggleBtn('邮件',a.notify_email,v=>watchWhaleCfg(a.address,{notify_email:v}))),
     h('td',{},toggleBtn('汇报',a.digest,v=>watchWhaleCfg(a.address,{digest:v}))),
     op));
 });
 box.replaceChildren(...rows);
}

function watchWhaleAdd(){
 const a=$('#waddr').value.trim(),lab=$('#wlabel').value.trim(),msg=$('#wmsg');
 if(!/^0x[a-fA-F0-9]{40}$/.test(a)){msg.textContent='地址格式不正确';return}
 msg.textContent='';
 postJSON('/api/whale/add',{address:a,label:lab}).then(j=>{
   if(j.error){msg.textContent=j.error;return}
   $('#waddr').value='';$('#wlabel').value='';renderWhaleList();poll();
 }).catch(e=>{msg.textContent='添加失败：'+e.message});
}
function watchWhaleRemove(addr){
 if(!confirm('确定取消关注 '+addr.slice(0,10)+'…？'))return;
 postJSON('/api/whale/remove',{address:addr}).then(j=>{
   if(j.error){warn(j.error);return}renderWhaleList();poll();
 }).catch(e=>{warn('移除失败：'+e.message)});
}
function watchWhaleCfg(addr,patch){
 if(!patch)return;
 postJSON('/api/whale/config',Object.assign({address:addr},patch)).then(j=>{
   if(j.error){warn(j.error);return}renderWhaleList();poll();
 }).catch(e=>{warn('配置失败：'+e.message)});
}

$('#wadd').onclick=watchWhaleAdd;
$('#waddr').addEventListener('keydown',e=>{if(e.key==='Enter')watchWhaleAdd()});
function renderChain(){const st=S.state;if(!st)return;const c=st.chain||{},sum=$('#chsum'),pnl=$('#chpnl'),tx=$('#chtx'),rl=$('#chrl');
 const rows=[h('tr',{},h('th',{},'标注'),h('th',{},'链'),h('th',{},'资产'),h('th',{},'净额'),h('th',{},'成本$'),h('th',{},'现值$'),h('th',{},'估算盈亏$'))];
 (c.pnl||[]).forEach(p=>{rows.push(h('tr',{},
   h('td',{},h('b',{},p.label)),h('td',{},p.chain==='eth'?'ETH':'BTC'),h('td',{},p.asset),
   h('td',{},fmt(p.net,6)),h('td',{},fmt(p.cost_usd,0)),h('td',{},fmt(p.value_usd,0)),
   h('td',{class:(p.pnl_usd||0)>=0?'up':'dn'},p.pnl_usd==null?'—':sg(p.pnl_usd)+'$')))});
 pnl.replaceChildren(...rows);
 const trows=[h('tr',{},h('th',{},'时间'),h('th',{},'标注'),h('th',{},'链'),h('th',{},'资产'),h('th',{},'方向'),h('th',{},'数量'),h('th',{},'≈USD'))];
 (c.recent||[]).slice(0,25).forEach(t=>{trows.push(h('tr',{},
   h('td',{class:'sub'},tm(t.ts*1000)),h('td',{},t.label),h('td',{},t.chain==='eth'?'ETH':'BTC'),h('td',{},t.asset),
   h('td',{class:t.dir==='in'?'up':'dn'},t.dir==='in'?'转入':'转出'),h('td',{},fmt(t.amount,4)),
   h('td',{class:'sub'},t.usd_at==null?'—':'$'+fmt(t.usd_at,0))))});
 tx.replaceChildren(...trows);
 sum.textContent=(c.recent||[]).length?('共 '+(c.pnl||[]).length+' 个地址 · 变动记录 '+(c.recent||[]).length+' 条'):'（首轮仅登记，之后变动实时推送）';
 rl.textContent='每次链上变动（转入/转出）实时推送邮件 + 电报，标注 噪音1 / 噪音2。';
}
function posCard(p){const side=p.side>0?'多':p.side<0?'空':'空仓',on=p.side!==0;
 const kv=on?[['方向',side+' ▲▼'.charAt(p.side>0?1:2)],['名义',fmt(p.notional,0)+' U'],['开仓价',fmt(p.entry)],['现价',fmt(p.price)],['浮盈亏',h('b',{class:cls(p.upnl)},sg(p.upnl)+' U')],['止损',p.stop?fmt(p.stop):'无（≥15天不平）'],['剩余',countdown(p.exit_ms)],['权益',fmt(p.equity)+' U']]
  :[['权益',fmt(p.equity)+' U'],['已实现',sg(p.realized)+' U'],['成交笔数',p.n],['胜率',p.win==null?'—':fmt(p.win*100,0)+'%']];const kids=[];kv.forEach(([a,b])=>kids.push(h('span',{},a),h('span',{},b)));
 return h('div',{class:'p'},h('h3',{},h('span',{},KEYN[p.key]+' · '+(p.hz==='short'?'1小时':'15天')),h('span',{class:'chip '+(p.side>0?'ok':p.side<0?'bad':'')},side)),h('div',{class:'kv'},kids),on?null:h('div',{class:'sub',style:'margin-top:6px'},p.reason||''))}
function ctlPosTab(){seg($('#ptab'),[['all','全部'],['short','短线'],['long','长线']],S.posTab,k=>{S.posTab=k;ctlPosTab();renderPos()})}
async function renderPos(){const st=S.state;if(!st)return;const P=st.positions,eq=P.reduce((a,p)=>a+p.equity,0),up=P.reduce((a,p)=>a+p.upnl,0),re=P.reduce((a,p)=>a+p.realized,0);
 $('#psum').replaceChildren(h('span',{},'总权益'),h('b',{},fmt(eq)+' / '+fmt(st.config.capital*4,0)+' U'),h('span',{},'相对本金'),h('b',{class:cls(eq-st.config.capital*4)},sg(eq-st.config.capital*4)+' U'),h('span',{},'浮动盈亏'),h('b',{class:cls(up)},sg(up)+' U'),h('span',{},'已实现（含成本）'),h('b',{class:cls(re)},sg(re)+' U'),
  h('span',{},'成本模型'),h('span',{},'往返 '+fmt(st.config.cost_rt*100,2)+'%，'+(st.config.strict?'严格模式（预期收益低于成本不开仓）':'主动模式（信号达标即开仓，成本照计）')));
 const shown=S.posTab==='all'?P:P.filter(p=>p.hz===S.posTab);
 $('#pos').replaceChildren(...shown.map(posCard));ctlPosTab();
 renderAcct();
 try{S.trades=await api('/api/hist/trades?limit=30');renderTrades()}catch(e){}}
function renderTrades(){const rows=S.trades||[],shown=S.trAll?rows:rows.slice(0,5);
 $('#trades').replaceChildren(h('tr',{},...['时间','仓位','方向','开仓','平仓','净盈亏','原因','持有'].map(x=>h('th',{},x))),...shown.map(t=>h('tr',{},h('td',{},tm(t.ts,true)),h('td',{},KEYN[t.k]),h('td',{},t.side>0?'多':'空'),h('td',{},fmt(t.entry)),h('td',{},fmt(t.exit)),h('td',{class:cls(t.pnl)},sg(t.pnl)+' U'),h('td',{},t.reason),h('td',{},fmt(t.held_h,1)+'h'))));
 $('#trsum').textContent=rows.length?('共 '+rows.length+' 笔'):'';
 $('#trmore').style.display=rows.length<=5?'none':'inline-block';
 $('#trmore').textContent=S.trAll?'收起':'显示全部（'+rows.length+'）'}

/* ---------- 我的模拟账户（现货 + 合约 / 逐仓 / 统一总资产） ---------- */
async function postJSON(url,body,ms=12000){const ac=new AbortController();const t=setTimeout(()=>ac.abort(),ms);
 try{const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:ac.signal,cache:'no-store'});
  const j=await r.json().catch(()=>({error:'响应解析失败 HTTP '+r.status}));if(!r.ok&&j.error==null)j.error='HTTP '+r.status;return j}
 finally{clearTimeout(t)}}

async function acctAct(body){$('#myerr').textContent='';
 try{const j=await postJSON('/api/mypos',body);
  if(j.error){$('#myerr').textContent='操作失败：'+j.error;return false}
  if(j.myacct&&S.state)S.state.myacct=j.myacct;renderAcct();return true}
 catch(e){$('#myerr').textContent=(e.name==='AbortError'?'请求超时，请重试':'操作失败：'+e.message);return false}}

function renderAcct(){const st=S.state;if(!st||!st.myacct)return;const A=st.myacct,W=A.wallet;
 const w=$('#wallet');w.replaceChildren(
  h('span',{class:'sub'},'总资产'),h('b',{class:'big',style:cls(W.equity)},fmt(W.equity,2)+' U'),
  h('span',{class:'sub'},'本金'),h('span',{},fmt(W.principal,2)+' U'),
  h('span',{class:'sub'},'盈亏'),h('b',{class:cls(W.pnl)},sg(W.pnl,2)+' U'+(W.pnl_pct==null?'':'（'+sg(W.pnl_pct,2)+'%）')));
 const a=A[S.acctAcct];
 seg($('#accttab'),[['spot','📈 现货'],['futures','⚙️ 合约（逐仓）']],S.acctAcct,k=>{S.acctAcct=k;S.acctSig=null;renderAcct()});
 const body=$('#acct-body');
 // 表单只在账户/本金/持仓结构变化时重建，避免 3s 轮询清空正在输入的内容
 const sig=[S.acctAcct,a&&a.principal,a&&a.positions?a.positions.length:0,a&&a.positions?a.positions.map(p=>p.id+':'+p.qty.toFixed(6)).join(','):''].join('|');
 if(S.acctSig===sig&&body.dataset.built==='1'){acctLive(a);return}
 S.acctSig=sig;body.dataset.built='1';
 if(!a||!(a.principal>0)){
  body.replaceChildren(h('div',{class:'sub',style:'margin-bottom:8px'},'该账户尚未设置本金。填入本金并重置即可开始。'),
   h('div',{class:'row'},h('input',{id:'rstp',class:'inp',type:'number',step:'any',min:'0',placeholder:'本金 USDT'}),
    h('button',{class:'btn',id:'rstdo'},'设置本金 / 重置账户')),
   h('div',{class:'sub'},'提示：重置会清空该账户的现金与持仓，回到刚设好本金的状态。'));
  $('#rstdo').onclick=()=>{const p=parseFloat($('#rstp').value);if(!(p>=0)){$('#myerr').textContent='请填本金';return}
   if(confirm('重置'+(S.acctAcct==='spot'?'现货':'合约')+'账户？将清空现金与持仓。'))acctAct({action:'reset',account:S.acctAcct,principal:p})};
  return}
 const isFut=S.acctAcct==='futures';
 // 交易面板
 const mkt=S.mtop==='ETHUSDT'?'ETH':'BTC';
 const px=(st.prices||{})[mkt+'USDT']?st.prices[mkt+'USDT'].price:null;
 const panel=h('div',{class:'p',style:'margin-bottom:10px'},
  h('h3',{},h('span',{},'下单'),h('span',{class:'sub',id:'tPxNow'},'现价 '+(px==null?'—':fmt(px)))),
  h('div',{class:'row',style:'margin-top:6px'},
   h('select',{id:'tSym'},h('option',{value:'BTC'},'BTC'),h('option',{value:'ETH'},'ETH')),
   isFut?h('select',{id:'tSide'},h('option',{value:'1'},'做多'),h('option',{value:'-1'},'做空')):null,
   isFut?h('input',{id:'tLev',class:'inp',type:'number',min:'1',step:'1',value:'10',style:'width:70px',placeholder:'杠杆'}):null,
   h('input',{id:'tQty',class:'inp',type:'number',step:'any',min:'0',placeholder:'数量'}),
   isFut?h('button',{class:'btn',id:'tQuick'},'按保证金'):null),
  h('div',{class:'row',style:'margin-top:0'},
   h('input',{id:'tPx',class:'inp',type:'number',step:'any',min:'0',placeholder:'价格（留空=实时价）',style:'flex:1 1 140px'}),
   h('input',{id:'tFee',class:'inp',type:'number',step:'any',min:'0',value:String(a.fee*100),style:'width:88px',placeholder:'手续费%'}),
   h('button',{class:'btn',id:'tBuy',style:'flex:1 1 100%'},isFut?'开仓':'买入')),
  h('div',{class:'sub'},isFut?'逐仓：开仓冻结保证金 = 名义 ÷ 杠杆，另收手续费；平仓返还保证金 ± 盈亏。':'现货：只做多，买入花现金得币，卖出得现金。'));
 body.replaceChildren(panel);
 const setQty=v=>{$('#tQty').value=v};
 if($('#tQuick'))$('#tQuick').onclick=()=>{const lev=Math.max(1,+$('#tLev').value||1),pr=+$('#tPx').value||px||0;
  if(!pr){$('#myerr').textContent='需要价格（现价未就绪时请手填）';return}setQty(((a.cash*0.95*lev)/pr).toFixed(6))};
 $('#tBuy').onclick=()=>{const sym=$('#tSym').value,qty=parseFloat($('#tQty').value),price=parseFloat($('#tPx').value)||0,
  fee=(parseFloat($('#tFee').value)||0)/100, side=isFut?(+$('#tSide').value):1, lev=isFut?Math.max(1,+$('#tLev').value||1):1;
  if(!(qty>0)){$('#myerr').textContent='请填数量';return}
  acctAct({action:'trade',account:S.acctAcct,op:isFut?'open':'buy',sym,side,qty,price,leverage:lev,fee}).then(ok=>{if(ok){$('#tQty').value=''}})};
 body.append(h('div',{id:'acct-live'}));
 body.append(h('div',{class:'row'},h('span',{class:'sp'}),
  h('button',{class:'btn',onclick:()=>{const p=prompt('重置为多少本金？（清空现金与持仓）',String(a.principal));if(p!==null&&!(isNaN(parseFloat(p))))acctAct({action:'reset',account:S.acctAcct,principal:parseFloat(p)})}},'重置账户本金/持仓')));
 buildAcctLive(a);
 eqCurve(A.history,s => S.acctAcct==='futures'?s.futures:s.spot, a.principal);
}
function buildAcctLive(a){const box=$('#acct-live');if(!box)return;
 const cols=['币种','方向','杠杆','数量','入场价','现价','保证金','强平价','浮盈$','收益率%','操作'];
 const rows=[h('tr',{},...cols.map(x=>h('th',{},x)))];
 (a.positions||[]).forEach(p=>{const cells=[h('td',{},h('b',{},SHORT[p.sym]||p.sym)),h('td',{class:p.side>0?'up':'dn'},p.side>0?'多':'空'),h('td',{},p.leverage>1?p.leverage+'x':'—'),
   h('td',{},fmt(p.qty,6)),h('td',{},fmt(p.entry)),h('td',{},p.price==null?'—':fmt(p.price)),h('td',{},fmt(p.margin,0)),
   p.liq==null?h('td',{class:'sub'},'—'):h('td',{class:'sub'},fmt(p.liq,0)),
   h('td',{class:cls(p.pnl)},p.pnl==null?'—':sg(p.pnl,1)),h('td',{class:cls(p.pnl_pct)},p.pnl_pct==null?'—':sg(p.pnl_pct,1)+'%'),
   h('td',{},h('button',{class:'btn',onclick:()=>doClose(S.acctAcct,p)},'平'))];
  rows.push(h('tr',{},...cells))});
 box.replaceChildren(
  h('div',{class:'kv',style:'margin:4px 0 8px'},
   h('span',{},'权益'),h('b',{class:cls(a.pnl)},fmt(a.equity,2)+' U'),
   h('span',{},'可用现金'),h('span',{},fmt(a.cash,2)+' U'),
   h('span',{},'持仓保证金'),h('span',{},fmt(a.margin,2)+' U'),
   h('span',{},'浮动盈亏'),h('b',{class:cls(a.upnl)},sg(a.upnl,2)+' U'),
   h('span',{},'本账户盈亏'),h('b',{class:cls(a.pnl)},sg(a.pnl,2)+' U'+(a.pnl_pct==null?'':'（'+sg(a.pnl_pct,2)+'%）'))),
  h('div',{class:'scroll'},h('table',{},...rows)));}
function acctLive(a){buildAcctLive(a);
 const st=S.state,el=$('#tPxNow');if(!el)return;const mkt=S.mtop==='ETHUSDT'?'ETH':'BTC',px=(st.prices||{})[mkt+'USDT']?st.prices[mkt+'USDT'].price:null;
 if(px!=null)el.textContent='现价 '+fmt(px);}
function doClose(acct,p){const px=prompt('平仓数量（留空=全部 ' + fmt(p.qty,6) + '）：','');
 if(px===null)return;const q=(px.trim()==='')?p.qty:parseFloat(px);if(!(q>0)){$('#myerr').textContent='数量无效';return}
 acctAct({action:'trade',account:acct,op:'close',id:p.id,sym:p.sym,qty:q})}

function eqCurve(hist,pick,principal){const cv=$('#eqcv');if(!cv)return;
 const pts=(hist||[]).map(s=>[s.ts,pick(s)]).filter(p=>p[1]!=null);
 const dpr=window.devicePixelRatio||1,W=cv.clientWidth,H=cv.clientHeight;cv.width=W*dpr;cv.height=H*dpr;
 const ctx=cv.getContext('2d');ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,W,H);
 const st=getComputedStyle(document.documentElement),MU=st.getPropertyValue('--mu').trim(),BD=st.getPropertyValue('--bd').trim(),UP=st.getPropertyValue('--up').trim(),DN=st.getPropertyValue('--dn').trim();
 ctx.font='11px -apple-system,sans-serif';
 if(pts.length<2){ctx.fillStyle=MU;ctx.fillText('曲线需要积累数据（后台每分钟记录一次，稍后回来看看）',10,H/2);return}
 const pl=8,pr=8,pt=10,pb=18,cw=W-pl-pr,ch=H-pt-pb;
 let lo=Math.min(...pts.map(p=>p[1]),principal||Infinity),hi=Math.max(...pts.map(p=>p[1]),principal||-Infinity);
 if(hi===lo){hi+=1;lo-=1}const pad=(hi-lo)*0.08;lo-=pad;hi+=pad;
 const x0=pts[0][0],x1=pts[pts.length-1][0]||1;
 const X=t=>pl+(t-x0)/((x1-x0)||1)*cw,Y=v=>pt+(hi-v)/(hi-lo)*ch;
 ctx.strokeStyle=BD;ctx.fillStyle=MU;
 for(let k=0;k<=3;k++){const v=lo+(hi-lo)*k/3,y=Y(v);ctx.beginPath();ctx.moveTo(pl,y);ctx.lineTo(W-pr,y);ctx.stroke();ctx.fillText(fmt(v,0),pl+2,y-2)}
 if(principal){const y=Y(principal);ctx.setLineDash([4,3]);ctx.strokeStyle=MU;ctx.beginPath();ctx.moveTo(pl,y);ctx.lineTo(W-pr,y);ctx.stroke();ctx.setLineDash([])}
 const last=pts[pts.length-1][1],col=last>=(principal||last)?UP:DN;
 ctx.strokeStyle=col;ctx.lineWidth=1.7;ctx.beginPath();pts.forEach((p,i)=>i?ctx.lineTo(X(p[0]),Y(p[1])):ctx.moveTo(X(p[0]),Y(p[1])));ctx.stroke();}

/* ---------- 历史页 ---------- */
function line(cv,series,opt={}){const ctx=cv.getContext('2d'),dpr=window.devicePixelRatio||1,W=cv.clientWidth,H=cv.clientHeight;cv.width=W*dpr;cv.height=H*dpr;ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,W,H);
 const st=getComputedStyle(document.documentElement),MU=st.getPropertyValue('--mu').trim(),BD=st.getPropertyValue('--bd').trim();ctx.font='11px sans-serif';
 const all=series.flatMap(s=>s.pts.map(p=>p[1]));if(!all.length){ctx.fillStyle=MU;ctx.fillText('暂无数据（需要积累）',12,24);return}
 let lo=Math.min(...all,opt.min??Infinity),hi=Math.max(...all,opt.max??-Infinity);if(hi===lo){hi+=1;lo-=1}const pd=(hi-lo)*.08;lo-=pd;hi+=pd;const pl=44,pb=18,pt=8,cw=W-pl-6,ch=H-pb-pt;
 const x0=Math.min(...series.flatMap(s=>s.pts.map(p=>p[0]))),x1=Math.max(...series.flatMap(s=>s.pts.map(p=>p[0])))||1,X=v=>pl+(v-x0)/((x1-x0)||1)*cw,Y=v=>pt+(hi-v)/(hi-lo)*ch;
 ctx.strokeStyle=BD;ctx.fillStyle=MU;for(let k=0;k<=3;k++){const v=lo+(hi-lo)*k/3,y=Y(v);ctx.beginPath();ctx.moveTo(pl,y);ctx.lineTo(W-6,y);ctx.stroke();ctx.fillText(opt.pct?fmt(v*100,0)+'%':fmt(v,0),2,y+4)}
 if(opt.ref!=null){const y=Y(opt.ref);ctx.setLineDash([4,3]);ctx.beginPath();ctx.moveTo(pl,y);ctx.lineTo(W-6,y);ctx.stroke();ctx.setLineDash([])}
 for(const s of series){ctx.strokeStyle=s.color;ctx.lineWidth=1.6;ctx.beginPath();s.pts.forEach((p,i)=>i?ctx.lineTo(X(p[0]),Y(p[1])):ctx.moveTo(X(p[0]),Y(p[1])));ctx.stroke()}
 if(opt.time){ctx.fillStyle=MU;ctx.fillText(tm(x0,true),pl,H-4);const s=tm(x1,true);ctx.fillText(s,W-6-ctx.measureText(s).width,H-4)}}
const KCOL={BTC_short:'#f7931a',ETH_short:'#627eea',BTC_long:'#d6334a',ETH_long:'#0a8f6a'};
async function loadHist(reset){if(reset){S.hist.off=0}
 const sel=$('#hk');if(!sel.options.length){sel.replaceChildren(h('option',{value:'all'},'全部仓位'),...Object.entries(KEYN).map(([k,v])=>h('option',{value:k},v)));sel.onchange=()=>loadHist(true);$('#hs').onchange=()=>loadHist(true);$('#hh').onchange=()=>loadHist(true)}
 const k=sel.value;try{const s=await api('/api/hist/summary');
  $('#hsum').replaceChildren(h('tr',{},...['仓位','已核对','命中率','Brier技能','区间覆盖(期望80%)','平均实际涨跌','待核对','成交','累计盈亏'].map(x=>h('th',{},x))),
   ...Object.entries(KEYN).map(([key,name])=>{const r=s.keys[key]||{n:0};return h('tr',{},h('td',{},name),h('td',{},r.n),h('td',{},r.n?fmt(r.hit*100,1)+'%':'—'),h('td',{class:r.bss==null?'':cls(r.bss)},r.bss==null?'样本不足':sg(r.bss,3)),h('td',{},r.n?fmt(r.cover*100,0)+'%':'—'),h('td',{class:r.n?cls(r.avg_ret):''},r.n?sg(r.avg_ret*100,3)+'%':'—'),h('td',{},r.open||0),h('td',{},r.trades?r.trades.c:0),h('td',{class:cls(r.trades?r.trades.pnl:0)},r.trades?sg(r.trades.pnl)+' U':'—'))}));
  $('#hwf').textContent='历史滚动回测（样本外，启动时用历史数据重算）：'+Object.entries(KEYN).map(([key,name])=>{const w=s.wf[key].stats;return name+' '+(w.n?fmt(w.hit*100,1)+'%（n='+w.n+'）':'—')}).join('；')+'。命中率接近 50% 说明目前没有可靠优势。';
  const ck=k==='all'?'BTC_short':k;$('#hck').textContent='（'+KEYN[ck]+'）';const cal=s.calibration.filter(c=>c.k===ck);
  $('#hcal').replaceChildren(h('tr',{},...['预测上涨概率区间','样本数','实际上涨比例','偏差'].map(x=>h('th',{},x))),...cal.map(c=>{const mid=(c.b+.5)/10;return h('tr',{},h('td',{},c.b*10+'%–'+(c.b*10+10)+'%'),h('td',{},c.n),h('td',{},fmt(c.up*100,1)+'%'),h('td',{class:cls(c.up-mid)},sg((c.up-mid)*100,1)+'%'))}));
  const ser=await api('/api/hist/series?k='+ck);$('#hrk').textContent='（'+KEYN[ck]+'，虚线为 50%）';line($('#cvr'),[{color:'#2962ff',pts:ser.rolling.map(r=>[r.i,r.v])}],{pct:1,ref:.5,min:.4,max:.6});
  const eqs=await Promise.all(Object.keys(KEYN).map(async key=>({key,s:(await api('/api/hist/series?k='+key)).equity})));
  line($('#cve'),eqs.map(e=>({color:KCOL[e.key],pts:e.s.map(r=>[r.ts,r.equity])})),{time:1,ref:S.state?S.state.config.capital:10000});$('#hleg').replaceChildren(...Object.entries(KEYN).map(([key,n])=>h('span',{style:'margin-right:10px;color:'+KCOL[key]},'● '+n)));
  const rows=await api(`/api/hist/preds?k=${k}&status=${$('#hs').value}&hit=${$('#hh').value}&limit=40&offset=${S.hist.off}`);
  const tb=$('#hp');if(reset||!tb.children.length)tb.replaceChildren(h('tr',{},...['预测时间','仓位','方向','概率','预期','区间','起点价','到期价','实际','结果'].map(x=>h('th',{},x))));
  rows.forEach(r=>tb.append(h('tr',{},h('td',{},tm(r.t_pred,true)+(r.src==='warm'?' ·补':'')),h('td',{},KEYN[r.k]),h('td',{class:dcol(r.direction)},DIR[r.direction]),h('td',{},fmt(r.p*100,1)+'%'),h('td',{class:cls(r.mu)},sg(r.mu*100,2)+'%'),h('td',{},sg(r.q10*100,1)+'~'+sg(r.q90*100,1)+'%'),h('td',{},fmt(r.price0)),
   h('td',{},r.resolved?fmt(r.price1):'待核对'),h('td',{class:r.resolved?cls(r.ret):''},r.resolved?sg(r.ret*100,2)+'%':'—'),h('td',{class:r.resolved?(r.hit?'up':'dn'):'mu'},r.resolved?(r.hit?'✓ 对':'✗ 错'):'…'))));
  $('#more').style.display=rows.length<40?'none':'inline-block';$('#more').onclick=()=>{S.hist.off+=40;loadHist(false)}}catch(e){warn('历史加载失败：'+e.message)}}

/* ---------- 股票页 ---------- */
function spark(a,up){const n=a.length,ns='http://www.w3.org/2000/svg',s=document.createElementNS(ns,'svg');s.setAttribute('viewBox','0 0 100 34');s.setAttribute('preserveAspectRatio','none');if(n<2)return s;
 const lo=Math.min(...a),hi=Math.max(...a),Y=v=>30-(v-lo)/((hi-lo)||1)*26,p=document.createElementNS(ns,'polyline');p.setAttribute('points',a.map((v,i)=>(i/(n-1)*100).toFixed(1)+','+Y(v).toFixed(1)).join(' '));
 p.setAttribute('fill','none');p.setAttribute('stroke',up?'var(--up)':'var(--dn)');p.setAttribute('stroke-width','1.6');p.setAttribute('vector-effect','non-scaling-stroke');s.append(p);return s}
function renderStocks(force){const st=S.state;if(!st)return;const q=st.stocks.q;if(!force&&!sig('stocks',[q,sc.sym]))return;$('#sg').replaceChildren(...st.stocks.list.map(s=>{const d=q[s]||{};
  return h('div',{class:'sc'+(sc.sym===s?' on':''),onclick:()=>{sc.sym=s;sc.load();renderStocks(true)}},h('div',{style:'display:flex;justify-content:space-between'},h('b',{},s),h('span',{class:'t'},d.open_now?'交易中':'休市')),
   h('div',{},d.price!=null?fmt(d.price):'—',' ',h('span',{class:d.chg_pct==null?'mu':cls(d.chg_pct)},d.chg_pct==null?'':sg(d.chg_pct)+'%')),d.err&&d.price==null?h('div',{class:'sub'},d.err):spark(d.spark||[],(d.chg_pct||0)>=0))}));
 const d=q[sc.sym]||{};$('#snm').textContent=sc.sym;$('#spx').textContent=d.price!=null?fmt(d.price):'—';const c=$('#schg');c.className=d.chg_pct==null?'mu':cls(d.chg_pct);c.textContent=d.chg_pct==null?'':sg(d.chg_pct)+'% 今日'}
function ctlStock(){seg($('#srng'),SRNG,sc.range,k=>{sc.range=k;ctlStock();sc.load()});seg($('#ssty'),[['area','面积'],['candle','K线']],sc.style,k=>{sc.style=k;ctlStock();sc.draw()})}
async function stockSearch(){const q=$('#sq').value.trim();if(!q){$('#sres').replaceChildren();return}
 $('#smk').textContent='搜索中…';try{const j=await api('/api/stocks/search?q='+encodeURIComponent(q));
  $('#smk').textContent=j.results.length?'':'无匹配结果';
  $('#sres').replaceChildren(...j.results.map(r=>h('div',{class:'r'},h('b',{},r.symbol),h('span',{class:'sub'},r.name+(r.exch?' · '+r.exch:'')),h('span',{class:'sp'}),
   (S.state&&(S.state.stocks.list||[]).includes(r.symbol))?h('span',{class:'sub'},'已关注'):h('button',{class:'btn',onclick:()=>watchAct('add',r.symbol)},'+ 关注'))))}catch(e){$('#smk').textContent='搜索失败：'+e.message}}
async function watchAct(action,symbol){try{const j=await postJSON('/api/watch',{action,symbol});
 if(j.error){$('#smk').textContent=j.error;return}S.sig={};if(S.state&&j.list)S.state.stocks.list=j.list;renderStocks(true);stockSearch()}catch(e){$('#smk').textContent='操作失败：'+e.message}}
$('#sgo').onclick=stockSearch;$('#sq').addEventListener('keydown',e=>{if(e.key==='Enter')stockSearch()});
$('#sdel').onclick=()=>{if(S.state&&(S.state.stocks.list||[]).length<=1)return;$('#smk').textContent='';watchAct('remove',sc.sym)};

/* ---------- 全局 ---------- */
function warn(t){const w=$('#warn');w.textContent=t;w.style.display=t?'block':'none'}
function renderTop(){const st=S.state;if(!st)return;const errs=Object.entries(st.status.errors||{}).map(([k,v])=>k+': '+v);warn(errs.length?'注意：'+errs.join('；'):'');
 $('#cPhase').textContent=st.status.phase+(st.status.last_cycle?' · 预测 '+tm(st.status.last_cycle*1000):'');
 const t=st.telegram,c=$('#cTg');c.className='chip '+(t.enabled&&!t.err?'ok':t.enabled?'bad':'');c.textContent=t.enabled?(t.err?'电报异常':'电报已连接'):'电报未配置'}
async function poll(){try{S.state=await api('/api/state');renderTop();renderWhaleList();if(S.whaleSel)renderWhaleAddr(S.whaleSel,'w'+S.whaleSel.slice(-4));renderChain();const v=(location.hash||'#market').slice(1);
 if(v==='market'){$('#monsum').textContent='巨鲸实时持仓 · 链上变动实时推送';renderMarket()}else if(v==='pos'){renderPos()}else if(v==='news'){renderNews()}}catch(e){warn('状态获取失败：'+e.message)}}
async function whoami(){try{const w=await api('/api/whoami');const c=$('#cAcc');c.textContent=w.mode==='tailscale'?'Tailscale'+(w.user?' · '+w.user.split('@')[0]:''):'本机';c.className='chip ok'}catch(e){$('#cAcc').textContent='连接异常';$('#cAcc').className='chip bad'}}
async function ping(){const c=$('#cAcc'),t0=performance.now();try{const r=await fetch('/api/ping',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({t:Date.now()})}),j=await r.json();if(!r.ok)throw new Error(j.error||r.status);
 c.textContent=(j.mode==='tailscale'?'Tailscale':'本机')+' ✓ '+Math.round(performance.now()-t0)+'ms'}catch(e){c.textContent='测试失败：'+e.message;c.className='chip bad'}}
$('#cAcc').addEventListener('click',ping);
$('#refresh').onclick=async()=>{const b=$('#refresh');const old=b.textContent;b.disabled=true;b.textContent='刷新中…';
 try{const j=await postJSON('/api/refresh',{});if(j.error){warn('刷新失败：'+j.error)}else{S.sig={};S.acctSig=null;await poll()}}
 catch(e){warn('刷新失败：'+e.message)}finally{b.disabled=false;b.textContent=old}};
$('#histtoggle').onclick=()=>{S.hist=!S.hist;$('#histwrap').style.display=S.hist?'block':'none';
 $('#histtoggle').textContent=S.hist?'📜 隐藏预测历史与回测':'📜 显示预测历史与回测';
 if(S.hist)loadHist(true)};
$('#trmore').onclick=()=>{S.trAll=!S.trAll;renderTrades()};
ctlMarket();ctlStock();ctlTop();ctlMon();ctlPosTab();nav();
$('#mkt-coin').style.display=(S.mtop==='stock')?'none':'block';
$('#mkt-stock').style.display=(S.mtop==='stock')?'block':'none';
mc.load();loadStats();poll();whoami();
setInterval(poll,2000);setInterval(()=>mc.tail(),2000);setInterval(()=>(S.mtop!=='BTCUSDT'&&S.mtop!=='ETHUSDT')&&sc.tail(),20000);setInterval(()=>mc.load(),300000);setInterval(loadStats,300000);setInterval(()=>mc.loadMarks(),60000);
setInterval(()=>S.hist&&loadHist(true),60000);window.addEventListener('resize',()=>{mc.draw();sc.draw();if(S.state&&S.state.myacct)renderAcct()});
</script></body></html>
"""
LOCAL_NAMES = {"127.0.0.1", "localhost", "[::1]"}
LOOPBACK_PEERS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}


def _hostname(netloc: str) -> str:
    netloc = (netloc or "").strip().lower()
    return (netloc.split("]")[0] + "]") if netloc.startswith("[") else netloc.split(":")[0].rstrip(".")


def ts_cli(*args: str, timeout: int = 5):
    """只读调用 tailscale 命令行（不会修改任何 Tailscale/DNS/路由配置）。"""
    try:
        r = subprocess.run(["tailscale", *args], capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except (OSError, subprocess.TimeoutExpired):
        return None, "", ""


def detect_ts_hosts() -> set:
    hosts = {h.lower() for h in DEFAULT_TS_HOSTS}
    hosts |= {h.strip().lower().rstrip(".") for h in os.environ.get("TB_TAILSCALE_HOSTS", "").split(",") if h.strip()}
    rc, out, _ = ts_cli("status", "--json", timeout=4)
    if rc == 0:
        try:
            name = json.loads(out)["Self"]["DNSName"].rstrip(".").lower()
            if name:
                hosts.add(name)
        except (ValueError, KeyError, TypeError):
            pass
    return hosts


class Access:
    """后端只监听 127.0.0.1。允许：本机域名，以及指定的 Tailscale 域名（经 Serve 代理，Host 或 X-Forwarded-Host 命中）。
    拒绝：其他域名（含 DNS 重绑定）、Funnel 公网请求、非回环来源、（若配置）未授权的 Tailscale 用户。"""

    def __init__(self, ts_hosts: set) -> None:
        self.ts = {h.lower() for h in ts_hosts}
        self.users = {u.strip().lower() for u in os.environ.get("TB_TS_USERS", "").split(",") if u.strip()}

    def classify(self, headers, peer: str) -> tuple[dict | None, str]:
        if peer not in LOOPBACK_PEERS:
            return None, "非回环来源被拒绝"
        if headers.get("Tailscale-Funnel-Request"):
            return None, "Funnel（公网）请求被拒绝"
        host = _hostname(headers.get("Host", ""))
        xfh = _hostname((headers.get("X-Forwarded-Host") or "").split(",")[0]) if headers.get("X-Forwarded-Host") else ""
        names = [n for n in (host, xfh) if n]
        if not names or any(n not in LOCAL_NAMES and n not in self.ts for n in names):
            return None, "访问域名未授权"
        mode = "tailscale" if any(n in self.ts for n in names) else "local"
        user = (headers.get("Tailscale-User-Login") or "").strip()
        if mode == "tailscale" and self.users and user.lower() not in self.users:
            return None, "Tailscale 用户未授权"
        proto = (headers.get("X-Forwarded-Proto") or "http").split(",")[0].strip().lower()
        return {"mode": mode, "host": host, "xfh": xfh, "eff_host": xfh or host, "proto": proto, "user": user[:100], "peer": peer}, ""


def make_icon(size: int) -> bytes:
    """纯标准库生成 PNG 图标（供 iPhone「添加到主屏幕」）。"""
    import struct
    import zlib
    bars = [(0.20, 0.32, 0.52, 0.78), (0.44, 0.56, 0.34, 0.78), (0.68, 0.80, 0.18, 0.78)]
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        fy = y / size
        for x in range(size):
            fx = x / size
            on = any(a <= fx <= b and c <= fy <= d for a, b, c, d in bars)
            rows += bytes((43, 196, 143) if on else (15, 23, 42))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))


MANIFEST = json.dumps({"name": "森林时钟 模拟盘", "short_name": "Forest Clock", "start_url": "/", "display": "standalone",
                       "background_color": "#0b0e13", "theme_color": "#0b0e13",
                       "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
                                 {"src": "/apple-touch-icon.png", "sizes": "180x180", "type": "image/png"}]}, ensure_ascii=False).encode()
ICONS: dict = {}


class Handler(BaseHTTPRequestHandler):
    engine: Engine
    access: Access
    server_version = "Forest Clock"
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, *a) -> None:
        pass

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None, cache: str = "no-store") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(clean(obj), ensure_ascii=False, allow_nan=False).encode(), "application/json; charset=utf-8")

    def _auth(self, post: bool = False) -> dict | None:
        info, why = self.access.classify(self.headers, self.client_address[0])
        if info is None:
            self._json(403, {"error": why})
            return None
        if post:
            origin = self.headers.get("Origin")
            if origin:
                pu = urllib.parse.urlparse(origin)
                if _hostname(pu.netloc) != info["eff_host"] or (info["mode"] == "tailscale" and pu.scheme != "https"):
                    self._json(403, {"error": "Origin 与访问域名不一致"})
                    return None
            if (self.headers.get("Sec-Fetch-Site") or "same-origin") not in ("same-origin", "none"):
                self._json(403, {"error": "跨站请求被拒绝"})
                return None
        return info

    def _static(self, path: str) -> bool:
        if path == "/manifest.webmanifest":
            self._send(200, MANIFEST, "application/manifest+json; charset=utf-8", cache="public, max-age=3600")
        elif path in ("/apple-touch-icon.png", "/icon-192.png"):
            n = 180 if path.startswith("/apple") else 192
            self._send(200, ICONS.setdefault(n, make_icon(n)), "image/png", cache="public, max-age=86400")
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon", cache="public, max-age=86400")
        else:
            return False
        return True

    def do_OPTIONS(self) -> None:
        self._json(405, {"error": "不支持跨域预检"})

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_POST(self) -> None:
        # 读取请求体（上限 16KB）；PUT/POST 到已知端点。过大或非法直接关闭连接。
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        raw = self.rfile.read(n) if 0 < n <= 16384 else b""
        if n < 0 or n > 16384:
            self.close_connection = True
        info = self._auth(post=True)
        if info is None:
            return
        path = urllib.parse.urlparse(self.path).path
        if path not in ("/api/ping", "/api/watch", "/api/mypos", "/api/refresh",
                        "/api/whale/add", "/api/whale/remove", "/api/whale/config"):
            return self._json(405, {"error": "不支持 POST"})
        try:
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                return self._json(415, {"error": "需要 application/json"})
            if n < 0 or n > 16384:
                return self._json(413, {"error": "请求体过大"})
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError
            if path == "/api/ping":
                return self._json(200, {"ok": True, "echo": str(body.get("t", ""))[:64], "mode": info["mode"], "host": info["eff_host"],
                                        "proto": info["proto"], "server_ts": time.time()})
            if path == "/api/watch":
                return self._watch_post(body)
            if path == "/api/mypos":
                return self._mypos_post(body)
            if path == "/api/refresh":
                eng = self.engine
                for fn in (lambda: eng.tick(), eng.chain._tick):
                    try:
                        fn()
                    except Exception:
                        pass
                eng.watchlist.tick_all()
                return self._json(200, {"ok": True, "ts": time.time()})
            if path == "/api/whale/add":
                eng = self.engine
                addr = str(body.get("address", "")).strip()
                label = str(body.get("label", "")).strip()
                threshold = float(body.get("move_threshold_usd", MOVE_THRESHOLD_USD))
                notify_tg = bool(body.get("notify_tg", True))
                notify_email = bool(body.get("notify_email", True))
                digest = bool(body.get("digest", True))
                if not addr or not addr.startswith("0x"):
                    return self._json(400, {"error": "地址必须以 0x 开头"})
                result = eng.watchlist.add(addr, label=label or "", threshold=threshold,
                                           notify_tg=notify_tg, notify_email=notify_email, digest=digest)
                if "error" in result:
                    return self._json(400, result)
                return self._json(200, {"ok": True, "addr": result})
            if path == "/api/whale/remove":
                eng = self.engine
                addr = str(body.get("address", "")).strip()
                ok = eng.watchlist.remove(addr)
                return self._json(200, {"ok": ok})
            if path == "/api/whale/config":
                eng = self.engine
                addr = str(body.get("address", "")).strip()
                result = eng.watchlist.config(addr, label=body.get("label"),
                                               move_threshold_usd=body.get("move_threshold_usd"),
                                               notify_tg=body.get("notify_tg"),
                                               notify_email=body.get("notify_email"),
                                               digest=body.get("digest"))
                if result is None:
                    return self._json(400, {"error": "未关注该地址"})
                return self._json(200, {"ok": True, "addr": result})
        except (ValueError, TypeError):
            self._json(400, {"error": "请求格式错误"})

    def _watch_post(self, body: dict) -> None:
        """关注股票增删：{action:'add'|'remove', symbol}。"""
        eng = self.engine
        action, symbol = body.get("action"), str(body.get("symbol", "")).strip().upper()
        if not re.fullmatch(r"[A-Z0-9.\-]{1,10}", symbol or ""):
            return self._json(400, {"error": "股票代码不合法"})
        lst = eng.stock_list()
        if action == "add":
            if symbol not in lst:
                lst.append(symbol)
        elif action == "remove":
            lst = [s for s in lst if s != symbol]
            with eng.lock:
                eng.stock_q.pop(symbol, None)
        else:
            return self._json(400, {"error": "action 必须是 add/remove"})
        eng.watch.set({"list": lst})
        return self._json(200, {"ok": True, "list": eng.stock_list()})

    def _mypos_post(self, body: dict) -> None:
        """我的模拟账户：交易 / 重置。{action:'trade'|'reset', ...}。"""
        eng = self.engine
        action = body.get("action")
        if action == "trade":
            r = eng.account_trade(body)
        elif action == "reset":
            r = eng.account_reset(body)
        else:
            return self._json(400, {"error": "action 必须是 trade / reset"})
        if r.get("error"):
            return self._json(400, {"error": r["error"]})
        return self._json(200, {"ok": True, "myacct": eng.my_accounts()})

    def do_GET(self) -> None:
        info = self._auth()
        if info is None:
            return
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        eng = self.engine
        num = lambda name, d: int(q[name]) if q.get(name, "").lstrip("-").isdigit() else d
        try:
            if self._static(u.path):
                return
            if u.path == "/":
                nonce = secrets.token_urlsafe(16)
                csp = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; connect-src 'self'; "
                       "img-src 'self' data:; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
                return self._send(200, PAGE.replace("__NONCE__", nonce).encode(), "text/html; charset=utf-8", {"Content-Security-Policy": csp})
            if u.path == "/api/whoami":
                return self._json(200, {"mode": info["mode"], "host": info["host"], "forwarded_host": info["xfh"], "proto": info["proto"],
                                        "user": info["user"] or None, "peer": info["peer"], "funnel": False, "version": VERSION,
                                        "server_ts": time.time()})
            if u.path == "/api/state":
                return self._json(200, eng.snapshot())
            if u.path == "/api/whale":
                eng = self.engine
                addr = q.get("addr", "")
                if addr:
                    w = eng.watchlist.get(addr)
                    return self._json(200, w.get_snapshot() if w else {"ok": False, "error": "未关注该地址"})
                return self._json(200, {"addrs": eng.watchlist.list(), "snaps": eng.watchlist.all_snapshots()})
            if u.path == "/api/whale/pnl":
                return self._json(200, self.engine.watchlist.pnl())
            if u.path == "/api/chain":
                return self._json(200, {"recent": eng.chain.recent(50), "pnl": eng.chain.pnl_summary()})
            if u.path == "/api/klines":
                sym, rng = q.get("symbol", "BTCUSDT"), q.get("range", "24h")
                if sym not in SYMBOLS or rng not in RANGES:
                    return self._json(400, {"error": "参数错误"})
                interval, limit = RANGES[rng]
                tail = num("tail", 0)
                bars = eng.bn.klines(sym, interval, clip(tail, 1, 5), ttl=1.5) if tail else eng.bn.history(sym, interval, limit, ttl=10)
                try:
                    prev = eng.bn.ticker(sym)["open24"] if rng == "24h" else (bars[0][1] if bars else None)
                except Exception:
                    prev = bars[0][1] if bars else None
                return self._json(200, {"interval": interval, "ims": BAR_MS[interval], "limit": limit, "prev_close": prev,
                                        "bars": [[b[0], b[1], b[2], b[3], b[4], b[5], b[6]] for b in bars]})
            if u.path == "/api/sklines":
                sym, rng = q.get("symbol", ""), q.get("range", "1d")
                if sym not in eng.stock_list() or rng not in YRANGES:
                    return self._json(400, {"error": "参数错误"})
                tail = num("tail", 0)
                d = eng.yh.chart(sym, rng, ttl=20 if tail else 60)
                bars = d["bars"][-3:] if tail else d["bars"]
                prev = d["prev"] if rng == "1d" and d["prev"] else (d["bars"][0][1] if d["bars"] else None)
                return self._json(200, {"interval": YRANGES[rng][0], "ims": d["ims"], "limit": len(d["bars"]), "prev_close": prev,
                                        "open_now": d["open_now"], "bars": [list(b) for b in bars]})
            if u.path == "/api/stocks/search":
                return self._json(200, {"results": eng.yh.search(q.get("q", ""))})
            if u.path == "/api/stats":
                sym = q.get("symbol", "BTCUSDT")
                if sym not in SYMBOLS:
                    return self._json(400, {"error": "参数错误"})
                return self._json(200, {"rows": eng.stats(sym)})
            if u.path == "/api/hist/summary":
                return self._json(200, eng.hist_summary())
            if u.path == "/api/hist/preds":
                return self._json(200, eng.hist_preds(q.get("k"), q.get("status", "all"), q.get("hit", "all"), num("limit", 40), num("offset", 0)))
            if u.path == "/api/hist/trades":
                return self._json(200, eng.hist_trades(num("limit", 30)))
            if u.path in ("/api/hist/series", "/api/hist/marks"):
                k = q.get("k", "")
                if k not in KEYS:
                    return self._json(400, {"error": "参数错误"})
                return self._json(200, eng.hist_series(k) if u.path.endswith("series") else eng.hist_marks(k, num("since", 0)))
            if u.path == "/api/export":
                table = q.get("table", "")
                if table not in EXPORT_TABLES:
                    return self._json(400, {"error": "参数错误"})
                return self._send(200, eng.export_csv(table), "text/csv; charset=utf-8",
                                  {"Content-Disposition": f'attachment; filename="forest-clock_{table}.csv"'})
            self._json(404, {"error": "未找到"})
        except RuntimeError as e:
            self._json(503, {"error": str(e)[:120]})
        except ValueError:
            self._json(400, {"error": "参数错误"})
        except Exception as e:
            log(f"GET {u.path} 异常：{type(e).__name__}")
            self._json(500, {"error": "内部错误"})


# ------------------------------ 自测 ------------------------------
class _Results:
    def __init__(self) -> None:
        self.rows: list[tuple] = []

    def check(self, name: str, cond: bool, detail: str = "") -> None:
        self.rows.append((name, "PASS" if cond else "FAIL", detail))

    def note(self, name: str, status: str, detail: str = "") -> None:
        self.rows.append((name, status, detail))

    def report(self) -> int:
        w = max(len(r[0]) for r in self.rows)
        for n, s, d in self.rows:
            print(f"[{s:4}] {n:<{w}}  {d}")
        bad = sum(1 for r in self.rows if r[1] == "FAIL")
        print(f"\n共 {len(self.rows)} 项：{sum(1 for r in self.rows if r[1] == 'PASS')} 通过，{bad} 失败，"
              f"{sum(1 for r in self.rows if r[1] in ('SKIP', 'INFO'))} 跳过/提示")
        return 1 if bad else 0


def _http(port: int, method: str, path: str, headers: dict | None = None, body: bytes | None = None):
    import http.client
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = dict(headers or {})
    h.setdefault("Host", f"127.0.0.1:{port}")
    try:
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, data
    except OSError:
        return 0, {}, b""      # 连接失败（例如仪表盘没在运行）
    finally:
        c.close()


class _StubEngine:
    class _B:
        def klines(self, *a, **k):
            return [(0, 1.0, 1.0, 1.0, 1.0, 1.0, 59_999, 0.5)] * 3
        history = klines

        def ticker(self, *a, **k):
            return {"price": 1.0, "open24": 1.0, "chg": 0.0, "chg_pct": 0.0}

    class _Y:
        def chart(self, *a, **k):
            return {"bars": [(0, 1.0, 1.0, 1.0, 1.0, 1, 299_999)], "price": 1.0, "prev": 1.0, "ims": 300_000, "open_now": False}
    bn, yh = _B(), _Y()
    snapshot = lambda self: {"stub": True}
    stats = lambda self, s: []
    hist_summary = lambda self: {"keys": {}}
    hist_preds = lambda self, *a: []
    hist_trades = lambda self, n: []
    hist_series = lambda self, k: {"equity": [], "rolling": []}
    hist_marks = lambda self, k, s: []
    export_csv = lambda self, t: b"a,b\n1,2\n"


def selftest() -> int:
    """离线自测：用与 Tailscale Serve 相同的请求头模拟代理，验证访问控制、POST、静态资源。不联网。"""
    R = _Results()
    TS = "demo-host.example-tailnet.ts.net"   # 自测用占位域名
    acc = Access({TS})
    Handler.engine, Handler.access = _StubEngine(), acc
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    R.check("后端只监听回环地址", srv.server_address[0] == "127.0.0.1", srv.server_address[0])
    js = {"Content-Type": "application/json"}
    tsh = {"Host": TS, "X-Forwarded-Proto": "https", "X-Forwarded-For": "100.64.0.9", "Tailscale-User-Login": "me@example.com"}
    for name, host in (("127.0.0.1", f"127.0.0.1:{port}"), ("localhost", f"localhost:{port}"), ("[::1]", f"[::1]:{port}")):
        st, h, b = _http(port, "GET", "/", {"Host": host})
        R.check(f"本机 Host={name} 首页", st == 200 and b"Forest Clock" in b and "content-security-policy" in h, str(st))
    st, h, b = _http(port, "GET", "/api/whoami")
    R.check("本机 whoami 为 local", st == 200 and json.loads(b)["mode"] == "local", b.decode()[:80])
    st, h, b = _http(port, "GET", "/", tsh)
    R.check("Tailscale Host 首页", st == 200 and b"Forest Clock" in b, str(st))
    st, h, b = _http(port, "GET", "/api/whoami", tsh)
    w = json.loads(b) if st == 200 else {}
    R.check("Tailscale whoami（模式/协议/用户）", st == 200 and w.get("mode") == "tailscale" and w.get("proto") == "https"
            and w.get("user") == "me@example.com", b.decode()[:100])
    rew = {"Host": f"127.0.0.1:{port}", "X-Forwarded-Host": TS, "X-Forwarded-Proto": "https"}
    st, h, b = _http(port, "GET", "/api/whoami", rew)
    R.check("代理把 Host 改写为本机、靠 X-Forwarded-Host 识别", st == 200 and json.loads(b)["mode"] == "tailscale", b.decode()[:80])
    for path, ctype in (("/api/state", "json"), ("/api/klines?symbol=BTCUSDT&range=24h", "json"), ("/api/sklines?symbol=NVDA&range=1d", "json"),
                        ("/api/hist/summary", "json"), ("/api/export?table=trades", "csv"), ("/manifest.webmanifest", "manifest"),
                        ("/apple-touch-icon.png", "image/png"), ("/icon-192.png", "image/png")):
        st, h, b = _http(port, "GET", path, tsh)
        R.check(f"Tailscale 下 GET {path}", st == 200 and ctype in h.get("content-type", ""), f"{st} {h.get('content-type', '')}")
    st, h, b = _http(port, "GET", "/apple-touch-icon.png", tsh)
    R.check("图标是合法 PNG", b[:8] == b"\x89PNG\r\n\x1a\n", f"{len(b)} 字节")
    R.check("favicon.ico 返回 204", _http(port, "GET", "/favicon.ico", tsh)[0] == 204)
    st, h, b = _http(port, "HEAD", "/", tsh)
    R.check("HEAD 请求无响应体", st == 200 and b == b"", str(st))
    st, h, b = _http(port, "GET", "/", tsh)
    R.check("CSP 含 nonce 且禁止外部资源", st == 200 and "default-src 'none'" in h["content-security-policy"] and "nonce-" in h["content-security-policy"])
    R.check("未授权 Host 被拒绝", _http(port, "GET", "/api/state", {"Host": "evil.example"})[0] == 403)
    R.check("伪造的类似本机域名被拒绝", _http(port, "GET", "/api/state", {"Host": "127.0.0.1.evil.example:8765"})[0] == 403)
    R.check("Tailscale 域名的相似域名被拒绝", _http(port, "GET", "/", {"Host": TS + ".evil.example"})[0] == 403)
    R.check("X-Forwarded-Host 伪造被拒绝", _http(port, "GET", "/api/state", {"Host": f"127.0.0.1:{port}", "X-Forwarded-Host": "evil.example"})[0] == 403)
    R.check("Host 授权但 X-Forwarded-Host 未授权被拒绝", _http(port, "GET", "/api/state", dict(tsh, **{"X-Forwarded-Host": "evil.example"}))[0] == 403)
    R.check("Funnel 公网请求被拒绝", _http(port, "GET", "/api/state", dict(tsh, **{"Tailscale-Funnel-Request": "?1"}))[0] == 403)
    R.check("缺少 Host 被拒绝", _http(port, "GET", "/api/state", {"Host": ""})[0] == 403)
    info, why = acc.classify({"Host": "127.0.0.1"}, "192.168.1.5")
    R.check("非回环来源被拒绝", info is None, why)
    acc.users = {"me@example.com"}
    R.check("用户白名单：授权用户通过", _http(port, "GET", "/api/state", tsh)[0] == 200)
    R.check("用户白名单：其他用户被拒绝", _http(port, "GET", "/api/state", dict(tsh, **{"Tailscale-User-Login": "x@evil.com"}))[0] == 403)
    R.check("用户白名单：本机不受影响", _http(port, "GET", "/api/state")[0] == 200)
    acc.users = set()
    ok = json.dumps({"t": 1}).encode()
    st, h, b = _http(port, "POST", "/api/ping", dict(js, Origin=f"http://127.0.0.1:{port}"), ok)
    R.check("POST /api/ping 本机同源", st == 200 and json.loads(b)["ok"], str(st))
    st, h, b = _http(port, "POST", "/api/ping", dict(tsh, **js, Origin=f"https://{TS}", **{"Sec-Fetch-Site": "same-origin"}), ok)
    R.check("POST /api/ping Tailscale 同源 https", st == 200 and json.loads(b)["mode"] == "tailscale", str(st))
    R.check("POST 无 Origin（脚本/curl）允许", _http(port, "POST", "/api/ping", js, ok)[0] == 200)
    R.check("POST 外部 Origin 被拒绝", _http(port, "POST", "/api/ping", dict(tsh, **js, Origin="https://evil.example"), ok)[0] == 403)
    R.check("POST Origin=null 被拒绝", _http(port, "POST", "/api/ping", dict(tsh, **js, Origin="null"), ok)[0] == 403)
    R.check("POST Tailscale 模式下 http Origin 被拒绝", _http(port, "POST", "/api/ping", dict(tsh, **js, Origin=f"http://{TS}"), ok)[0] == 403)
    R.check("POST Sec-Fetch-Site=cross-site 被拒绝",
            _http(port, "POST", "/api/ping", dict(tsh, **js, Origin=f"https://{TS}", **{"Sec-Fetch-Site": "cross-site"}), ok)[0] == 403)
    R.check("POST 非 JSON 类型返回 415", _http(port, "POST", "/api/ping", {"Content-Type": "text/plain"}, ok)[0] == 415)
    R.check("POST 请求体过大返回 413", _http(port, "POST", "/api/ping", js, b"{" + b" " * 2000 + b"}")[0] == 413)
    R.check("POST 非法 JSON 返回 400", _http(port, "POST", "/api/ping", js, b"not json")[0] == 400)
    R.check("POST 其他路径返回 405", _http(port, "POST", "/api/state", js, ok)[0] == 405)
    R.check("POST 未授权 Host 被拒绝", _http(port, "POST", "/api/ping", dict(js, Host="evil.example"), ok)[0] == 403)
    R.check("OPTIONS（跨域预检）不放行",
            _http(port, "OPTIONS", "/api/ping", dict(tsh, Origin="https://evil.example", **{"Access-Control-Request-Method": "POST"}))[0] == 405)
    st, h, b = _http(port, "GET", "/api/state", tsh)
    R.check("响应不带 CORS 放行头", "access-control-allow-origin" not in h)
    R.check("参数校验：非法交易对 400", _http(port, "GET", "/api/klines?symbol=../../etc&range=24h", tsh)[0] == 400)
    R.check("未知路径 404", _http(port, "GET", "/nope", tsh)[0] == 404)
    srv.shutdown()
    return R.report()


def selftest_tailscale(port: int) -> int:
    """对真实运行的仪表盘 + 真实 Tailscale Serve 做验收（只读，不修改 Tailscale/Clash/DNS/路由）。需先启动仪表盘。"""
    import socket
    import ssl
    R = _Results()
    ctx = ssl.create_default_context()

    def https(url: str, method: str = "GET", headers: dict | None = None, body: bytes | None = None):
        req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=15, context=ctx) as r:
                return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read(3_000_000)
        except urllib.error.HTTPError as e:
            return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()[:2000]
        except Exception as e:
            return 0, {}, type(e).__name__.encode()

    rc, out, err = ts_cli("status", "--json")
    host = None
    if rc is None:
        R.note("Tailscale 命令行", "FAIL", "找不到 tailscale 命令")
    else:
        try:
            st_ = json.loads(out)
            host = st_["Self"]["DNSName"].rstrip(".").lower()
            R.check("Tailscale 状态为 Running", st_.get("BackendState") == "Running", st_.get("BackendState", "?"))
            R.check("本机 Tailscale 域名已探测", bool(host), host or "")
            R.check("域名在放行列表中", host in detect_ts_hosts(), host)
        except (ValueError, KeyError, TypeError):
            R.note("Tailscale 状态", "FAIL", (err or out)[:120])
    host = host or DEFAULT_TS_HOSTS[0]
    st, h, b = _http(port, "GET", "/api/whoami")
    R.check(f"仪表盘正在运行（127.0.0.1:{port}）", st == 200, "请先启动仪表盘" if st != 200 else "")
    rc, out, err = ts_cli("serve", "status", "--json")
    if rc != 0:
        R.note("读取 Serve 配置", "SKIP", "无权限或命令不可用（" + (err or "").strip()[:80] + "）；已改用实际访问验证")
    else:
        try:
            cfg = json.loads(out or "{}")
            R.check(f"Serve 代理到 127.0.0.1:{port}", f":{port}" in json.dumps(cfg), "")
            fun = cfg.get("AllowFunnel") or {}
            R.check("Funnel（公网）未启用", not any(fun.values()) if isinstance(fun, dict) else True, json.dumps(fun)[:80])
        except ValueError:
            R.note("解析 Serve 配置", "SKIP", out[:80])
    ips = []
    rc, out, _ = ts_cli("ip", "-4")
    if rc == 0:
        ips += out.split()
    try:
        ips += [i for i in subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=3).stdout.split() if ":" not in i]
    except (OSError, subprocess.TimeoutExpired):
        pass
    for ip in dict.fromkeys(ips):
        s = socket.socket()
        s.settimeout(2)
        refused = s.connect_ex((ip, port)) != 0
        s.close()
        R.check(f"{ip}:{port} 不可直连（只经 Serve 暴露）", refused)
    base = f"https://{host}"
    st, h, b = https(base + "/")
    R.check("经 Serve：HTTPS 首页 200", st == 200 and b"Forest Clock" in b, f"{st}")
    if st == 0:
        R.note("提示", "INFO", "无法连到 " + base + "（DNS/路由问题？请确认 MagicDNS 分流与 Clash 绕行配置）")
    R.check("经 Serve：CSP 头存在", "content-security-policy" in h)
    for path, ctype in (("/api/whoami", "json"), ("/api/state", "json"), ("/api/hist/summary", "json"), ("/manifest.webmanifest", "manifest"),
                        ("/apple-touch-icon.png", "image/png"), ("/favicon.ico", "")):
        st, h, b = https(base + path)
        R.check(f"经 Serve：GET {path}", st in (200, 204) and ctype in h.get("content-type", ""), f"{st}")
    for path in ("/api/klines?symbol=BTCUSDT&range=24h", "/api/stats?symbol=BTCUSDT", "/api/sklines?symbol=NVDA&range=1d"):
        st, h, b = https(base + path)
        R.check(f"经 Serve：GET {path}（200，或 503=外部行情暂不可用）", st in (200, 503), str(st))
    st, h, b = https(base + "/api/whoami")
    if st == 200:
        w = json.loads(b)
        R.check("经 Serve：识别为 tailscale 模式", w["mode"] == "tailscale", json.dumps(w, ensure_ascii=False)[:140])
        R.check("经 Serve：X-Forwarded-Proto 为 https", w["proto"] == "https", w["proto"])
        R.note("经 Serve：Tailscale 用户身份头", "INFO", w["user"] or "未收到（不影响访问；如要限制用户，请先确认该头存在再设 TB_TS_USERS）")
    jh = {"Content-Type": "application/json"}
    ok = json.dumps({"t": 1}).encode()
    R.check("经 Serve：POST /api/ping（合法 Origin）", https(base + "/api/ping", "POST", dict(jh, Origin=base), ok)[0] == 200)
    R.check("经 Serve：POST 外部 Origin 被拒绝", https(base + "/api/ping", "POST", dict(jh, Origin="https://evil.example"), ok)[0] == 403)
    R.check("经 Serve：POST 跨站 Sec-Fetch-Site 被拒绝", https(base + "/api/ping", "POST", dict(jh, Origin=base, **{"Sec-Fetch-Site": "cross-site"}), ok)[0] == 403)
    R.check("经 Serve：POST 非 JSON 返回 415", https(base + "/api/ping", "POST", {"Content-Type": "text/plain", "Origin": base}, ok)[0] == 415)
    st, h, b = https(base + "/api/state", headers={"Host": "evil.example"})
    R.check("经 Serve：伪造 Host 不会得到数据", st != 200, str(st))
    st, h, b = https(base + "/api/whoami", headers={"X-Forwarded-Host": "evil.example"})
    R.note("经 Serve：伪造 X-Forwarded-Host", "INFO", f"HTTP {st}（403=后端拒绝；200=代理已覆盖该头）")
    R.check("本机直连：伪造 Host 被拒绝", _http(port, "GET", "/api/state", {"Host": "evil.example"})[0] == 403)
    R.check("本机直连：Host 授权但带 Funnel 头被拒绝", _http(port, "GET", "/api/state", {"Host": host, "Tailscale-Funnel-Request": "?1"})[0] == 403)
    R.check("本机直连：X-Forwarded-Host 伪造被拒绝", _http(port, "GET", "/api/state", {"X-Forwarded-Host": "evil.example"})[0] == 403)
    code = R.report()
    print(f"\niPhone 验收（无法自动化，请手动）：用 Safari 打开 {base}/api/whoami，应看到 mode=tailscale、proto=https；"
          f"再打开 {base}/ ，页面右上角的「连接」标签应显示 Tailscale，点它应显示 ✓ 与毫秒数；"
          "K 线图能随价格更新，底部导航可切换；分享按钮→「添加到主屏幕」可生成图标。")
    return code


# ------------------------------ 开机自启动（systemd 用户服务） ------------------------------
UNIT_NAME = "forest-clock-dashboard.service"


def install_service(port: int) -> int:
    script = Path(__file__).resolve()
    if re.search(r"\s", str(script)) or re.search(r"\s", sys.executable):
        print("脚本或 Python 路径含空格，systemd 单元不支持，请移到不含空格的路径。")
        return 1
    d = Path.home() / ".config" / "systemd" / "user"
    d.mkdir(parents=True, exist_ok=True)
    (d / UNIT_NAME).write_text(
        "[Unit]\nDescription=Forest Clock simulation dashboard\nAfter=network-online.target\nWants=network-online.target\n\n"
        f"[Service]\nType=simple\nWorkingDirectory={script.parents[2]}\nEnvironment=PYTHONUNBUFFERED=1\n"
        f"Environment=TRADINGBOX_DISABLE_BINANCE_FALLBACK=1\nExecStart={sys.executable} {script} --port {port}\n"
        "Restart=on-failure\nRestartSec=15\n\n[Install]\nWantedBy=default.target\n", encoding="utf-8")
    for cmd in (["daemon-reload"], ["enable", "--now", UNIT_NAME]):
        r = subprocess.run(["systemctl", "--user"] + cmd, capture_output=True, text=True)
        if r.returncode != 0:
            print("systemctl 执行失败：", (r.stderr or r.stdout).strip()[:300])
            return 1
    print(f"已安装并启动：{d / UNIT_NAME}\n查看状态：systemctl --user status {UNIT_NAME}\n查看日志：journalctl --user -u {UNIT_NAME} -n 50 --no-pager")
    try:
        lg = subprocess.run(["loginctl", "show-user", os.environ.get("USER", ""), "-p", "Linger"], capture_output=True, text=True).stdout.strip()
        if lg != "Linger=yes":
            print("注意：未开启 linger，开机后需要登录才会启动。要开机即启动，请执行：sudo loginctl enable-linger $USER")
    except OSError:
        pass
    return 0


def uninstall_service() -> int:
    subprocess.run(["systemctl", "--user", "disable", "--now", UNIT_NAME], capture_output=True, text=True)
    (Path.home() / ".config" / "systemd" / "user" / UNIT_NAME).unlink(missing_ok=True)
    subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, text=True)
    print("已卸载自启动服务。")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="Forest Clock 模拟盘仪表盘")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--dash-dir", default=str(Path(__file__).resolve().parents[2] / "data" / "dashboard"))
    ap.add_argument("--data-root", help="已忽略（旧参数）：本仪表盘不读写 24 小时采集的数据目录")
    ap.add_argument("--db-path", help="已忽略（旧参数）")
    ap.add_argument("--allow-host", action="append", default=[], help="额外放行的 Tailscale 域名（可重复）")
    ap.add_argument("--setup-telegram", action="store_true", help="引导配置电报机器人")
    ap.add_argument("--install-service", action="store_true", help="安装为开机自启动服务")
    ap.add_argument("--uninstall-service", action="store_true", help="卸载自启动服务")
    ap.add_argument("--selftest", action="store_true", help="离线自测（访问控制/POST/静态资源）")
    ap.add_argument("--selftest-tailscale", action="store_true", help="对真实运行的仪表盘与真实 Tailscale Serve 做验收")
    a = ap.parse_args()
    if a.setup_telegram:
        raise SystemExit(setup_telegram())
    if a.install_service:
        raise SystemExit(install_service(a.port))
    if a.uninstall_service:
        raise SystemExit(uninstall_service())
    if a.selftest:
        raise SystemExit(selftest())
    if a.selftest_tailscale:
        raise SystemExit(selftest_tailscale(a.port))
    if a.host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("出于安全，后端只允许监听本机回环地址。手机/远程访问请用 Tailscale Serve 代理到 127.0.0.1。")
    if a.data_root or a.db_path:
        log("提示：--data-root/--db-path 已忽略，仪表盘使用独立目录 " + a.dash_dir)
    hosts = detect_ts_hosts() | {h.strip().lower().rstrip(".") for h in a.allow_host if h.strip()}
    Handler.access = Access(hosts)
    notify = Notifier()
    eng = Engine(Path(a.dash_dir), Binance(), Yahoo(), News(), notify)
    Handler.engine = eng
    threading.Thread(target=eng.run, daemon=True, name="engine").start()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    log(f"Forest Clock 仪表盘 v{VERSION}：http://{a.host}:{a.port}  数据目录 {a.dash_dir}")
    log(f"放行域名：本机 + {', '.join(sorted(hosts))}" + (f"；仅限 Tailscale 用户：{', '.join(sorted(Handler.access.users))}" if Handler.access.users else ""))
    rc, out, _ = ts_cli("serve", "status", "--json", timeout=3)
    if rc == 0 and out.strip():
        try:
            if any((json.loads(out).get("AllowFunnel") or {}).values()):
                log("警告：检测到 Tailscale Funnel 已启用！本服务会拒绝 Funnel 请求，但建议关闭 Funnel（tailscale funnel reset）。")
        except ValueError:
            pass
    log(f"电报：{'已配置' if notify.enabled else '未配置（运行 --setup-telegram）'}；模式：{'严格' if STRICT else '主动'}；行情域名：{', '.join(HOSTS)}；股票：{', '.join(STOCKS)}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        eng.stop_flag = True
        eng.save()
        srv.server_close()


if __name__ == "__main__":
    main()
