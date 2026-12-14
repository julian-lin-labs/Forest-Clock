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
import gzip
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
import logging
from logging.handlers import RotatingFileHandler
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
# src/ 加入路径：market_client 的 `from ingest.binance_client import ...` 需要它（systemd 无 PYTHONPATH）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from whale import HyperliquidWhale, WhaleWatchlist, MOVE_THRESHOLD_USD, format_event  # noqa: E402
from fc_digest import format_alert as fc_format_alert, format_hourly as fc_format_hourly, format_hourly_v4 as fc_format_hourly_v4, format_whale_batch as fc_format_whale_batch, format_whale_change as fc_format_whale_change, format_weekly_report as fc_format_weekly_report, market_clock as fc_market_clock  # noqa: E402
from research import fc_model as fc_model_mod  # noqa: E402
from research import public_ledger as pub_mod  # noqa: E402
from fc_whale_history import WhaleHistory  # noqa: E402
from chainwatch import ChainWatch, format_chain_event  # noqa: E402
from market_client import HOSTS, YRANGES, BinanceClient, Yahoo, clip, log  # noqa: E402
from notifier import load_notify_cfg, NOTIFY_CFG_DEFAULTS, DND_START_H, DND_START_M, DND_END_H, DND_END_M, WEIXIN_TARGET, EMAIL_HOST, EMAIL_PORT, EMAIL_USER, EMAIL_PASS, EMAIL_TO, EMAIL_FROM_NAME, TG_FILE, tg_call, Notifier, setup_telegram, ENS_ETA  # noqa: E402
from account import compute_accounts as _acct_compute_accounts, normalize_stock_list as _acct_normalize_stock_list, position_lines as _acct_position_lines  # noqa: E402
from fundamentals import get_fundamentals as _get_fundamentals  # noqa: E402
from broker_sync import fetch_broker_positions as _broker_fetch  # noqa: E402
from ingest.binance_client import BinancePublicClient as _BinancePublicClient  # noqa: E402（风险面板资金费率，只读公开接口）

# 急涨急跌/回撤/整关口告警阈值
ALERT_MOVE_PCT = float(os.environ.get("TB_ALERT_MOVE_PCT", "1.5"))
POS_STOP_LOSS_U = float(os.environ.get("TB_POS_STOP_LOSS_U", "-30"))
POS_TAKE_PROFIT_U = float(os.environ.get("TB_POS_TAKE_PROFIT_U", "200"))
DIGEST_LANG = os.environ.get("TB_DIGEST_LANG", "zh").lower()
ALERT_PCT = {"BTCUSDT": float(os.environ.get("TB_ALERT_BTC", "1.0")), "ETHUSDT": float(os.environ.get("TB_ALERT_ETH", "1.5"))}
ALERT_WINDOW, ALERT_COOLDOWN = 600, 3600
STOCK_ALERT_PCT = float(os.environ.get("TB_ALERT_STOCK", "1.5"))
STOCK_DIGEST_PCT = 1.0
DIP_LOOKBACK_H = float(os.environ.get("TB_DIP_LOOKBACK_H", "4"))
DIP_PCT = float(os.environ.get("TB_DIP_PCT", "3.0"))
DIP_COOLDOWN = 3600
ROUND_STEP = {"BTCUSDT": 1000.0, "ETHUSDT": 100.0}
ROUND_COOLDOWN = 3600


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
def _parse_symbols_env(raw: str) -> tuple[str, ...]:
    """解析 TB_SYMBOLS（逗号分隔 USDT 现货标的，缺省 BTC/ETH）：只取 *USDT 且去重保序，全无效回退默认。"""
    out: list[str] = []
    for s in (raw or "").split(","):
        s = s.strip().upper()
        if s.endswith("USDT") and len(s) > 4 and s not in out:
            out.append(s)
    return tuple(out) or ("BTCUSDT", "ETHUSDT")


def _short_of(sym: str) -> str:
    return sym[:-4] if sym.endswith("USDT") else sym


def _keys_for(symbols: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(f"{_short_of(s)}_short" for s in symbols) + tuple(f"{_short_of(s)}_long" for s in symbols)


SYMBOLS = _parse_symbols_env(os.environ.get("TB_SYMBOLS", "BTCUSDT,ETHUSDT"))
NAMES = {s: _short_of(s) for s in SYMBOLS}
SHORT = dict(NAMES)
KEYS = _keys_for(SYMBOLS)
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
POS_STOP_LOSS_U = float(os.environ.get("TB_POS_STOP_LOSS_U", "-30"))   # 推送模板：单仓浮亏预警阈值(U)
POS_TAKE_PROFIT_U = float(os.environ.get("TB_POS_TAKE_PROFIT_U", "200"))  # 推送模板：单仓浮盈止盈阈值(U)
DIGEST_LANG = os.environ.get("TB_DIGEST_LANG", "zh").lower()   # 推送语言：zh / en
STOCK_ALERT_PCT = float(os.environ.get("TB_ALERT_STOCK", "1.5"))   # 关注股票急涨急跌阈值（%），默认沿用 BTC 同级 1.5
STOCK_DIGEST_PCT = 1.0                            # 整点报告只列 |24h涨跌| 超过此值的股票（%）
# 累计下跌告警：从近 N 小时高点回撤超过 X% 触发；同品种冷却 1 小时
DIP_LOOKBACK_H = float(os.environ.get("TB_DIP_LOOKBACK_H", "4"))     # 回看窗口（小时）
DIP_PCT = float(os.environ.get("TB_DIP_PCT", "3.0"))                 # 回撤阈值(%)
DIP_COOLDOWN = 3600                                                   # 回撤告警冷却 1 小时
# 整关口穿越告警：BTC 每 1000、ETH 每 100 美元一档；跨界即推，同档冷却 1 小时
ROUND_STEP = {"BTCUSDT": 1000.0, "ETHUSDT": 100.0}
ROUND_COOLDOWN = 3600                                                 # 同档 1 小时内不重复
ALERT_EVENT_RETENTION_DAYS = int(os.environ.get("TB_ALERT_EVENT_RETENTION_DAYS", "90"))  # 告警事件历史保留天数（阶段 4 子项 1）
ALERT_ACK_WINDOW_SEC = int(os.environ.get("TB_ALERT_ACK_WINDOW_SEC", "3600"))  # ack 后同 key 同方向重复推送抑制窗（秒，子项 2）
ALERT_TYPES = ("fast_move", "dip", "round_level", "news", "whale", "chain")
ALERT_SNOOZE_MAX_MIN = 1440
CHAIN_PUSH_MIN_USD = float(os.environ.get("TB_CHAIN_PUSH_MIN_USD", "100000"))
WHALE_BATCH_WINDOW_SEC = 1800  # 巨鲸变动 30 分钟窗口合并推送窗口（秒，julian 2026-12-13 定版：同鲸 30 分钟最多一封合并邮件+一封电报）


def _alert_type_enabled(atype: str, dirp=None) -> bool:
    """类型级开关（阶段 6 子项 2 + 阶段 7 设置面板）：`alert_type_switches.json` 文件值优先，
    其次环境变量 TB_ALERT_PUSH_<TYPE>，缺省开。文件由 /api/settings/alert-type 写入落盘。"""
    if dirp:
        try:
            data = json.loads((Path(dirp) / "alert_type_switches.json").read_text(encoding="utf-8"))
            if atype in data:
                return bool(data[atype])
        except (OSError, ValueError):
            pass
    return os.environ.get(f"TB_ALERT_PUSH_{atype.upper()}", "1") != "0"
FEEDS = {
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Cointelegraph": "https://cointelegraph.com/rss",
    "Decrypt": "https://decrypt.co/feed",
    "TheBlock": "https://www.theblock.co/rss.xml",
}
RANGES = {"1h": ("1m", 60), "24h": ("5m", 288), "1w": ("1h", 168), "1m": ("4h", 180), "3m": ("1d", 90), "1y": ("1d", 365)}
DEFAULT_TS_HOSTS = []   # 你的 Tailscale 域名（启动时自动探测，或用 TB_TAILSCALE_HOSTS 指定）
VERSION = "2.1"

def now_ms() -> int:
    return int(time.time() * 1000)


def write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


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


# 概率校准映射（阶段 4 子项 3）：由阶段 3 反馈报告（experiments/20261211_stage3_feedback_cc2fa6e5）
# live 已结算分箱（平均 p → 实际上涨率）导出：先向 0.5 收缩（k=20，尾部分箱 n 小），再 PAVA 单调化。
# 映射近乎平坦（0.47–0.50）是实测结论本身：原始 p 高段过度自信、无显著区分度。仅用于展示口径，
# 开仓边际判定仍用原始 p（见 docs/stage3-experiment.md 校准节）。
CALIBRATION_POINTS = [(0.17, 0.4712), (0.24, 0.4712), (0.36, 0.4712), (0.45, 0.5041),
                      (0.55, 0.5041), (0.64, 0.5041), (0.74, 0.5041), (0.82, 0.5041)]


def calibrate_p(p) -> float | None:
    """原始概率 → 校准后概率（分段线性插值，端点钳制）；None 透传。"""
    if p is None:
        return None
    pts = CALIBRATION_POINTS
    if p <= pts[0][0]:
        return pts[0][1]
    if p >= pts[-1][0]:
        return pts[-1][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= p <= x1:
            return y0 if x1 == x0 else y0 + (y1 - y0) * (p - x0) / (x1 - x0)
    return pts[-1][1]


# 诚实展示（阶段 6 子项 4）：冻结分箱样本量与历史命中（同 cc2fa6e5 live 已结算分箱，
# realized_up_rate 四舍五入 4 位）；长线用 24h 整体（n=408、命中 0.3407）。与映射同源同冻结合约。
CALIB_BUCKET_STATS = [(0.1, 0.2, 7, 0.4286), (0.2, 0.3, 12, 0.5000), (0.3, 0.4, 84, 0.4524),
                      (0.4, 0.5, 268, 0.5261), (0.5, 0.6, 239, 0.4979), (0.6, 0.7, 101, 0.4455),
                      (0.7, 0.8, 16, 0.5000), (0.8, 0.9, 6, 0.5000)]
LONG_HIST_STATS = {"n": 408, "hit_rate": 0.3407}


def calib_bucket(p) -> dict | None:
    if p is None:
        return None
    for lo, hi, n, hit in CALIB_BUCKET_STATS:
        if lo <= p < hi or (hi >= 0.9 and p == 1.0):
            return {"lo": lo, "hi": hi, "n": n, "hit_rate": hit}
    return None


def calib_annotation(p, hz: str) -> dict:
    """预测旁标注：样本量/历史命中/判定（insufficient n<100；proven 需 n>=100 且命中>=0.55，否则 unproven）。"""
    if hz == "long":
        n, hit = LONG_HIST_STATS["n"], LONG_HIST_STATS["hit_rate"]
    else:
        b = calib_bucket(p)
        n, hit = (b["n"], b["hit_rate"]) if b else (0, None)
    verdict = "insufficient" if n < 100 else ("proven" if (hit is not None and hit >= 0.55) else "unproven")
    return {"calib_n": n, "calib_hit": hit, "calib_verdict": verdict}


def _calib_digest_note(p, hz: str, zh: bool = True) -> str:
    a = calib_annotation(p, hz)
    if a["calib_verdict"] == "insufficient":
        return f"｜样本不足(n={a['calib_n']})" if zh else f"｜insufficient sample (n={a['calib_n']})"
    hit_s = f"{a['calib_hit']:.0%}" if a["calib_hit"] is not None else "—"
    if hz == "long":
        return (f"｜24h样本{a['calib_n']}·命中{hit_s}（未证实）" if zh
                else f"｜24h sample n={a['calib_n']} hit {hit_s} (unproven)")
    if a["calib_verdict"] == "unproven":
        return f"｜样本{a['calib_n']}·历史命中{hit_s}（未证实）" if zh else f"｜sample n={a['calib_n']} hist hit {hit_s} (unproven)"
    return f"｜样本{a['calib_n']}·历史命中{hit_s}" if zh else f"｜sample n={a['calib_n']} hist hit {hit_s}"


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


SCHEMA_VERSION = 2  # 数据库结构版本（阶段 4 子项 1：新增 alert_events 事件表，结构变更时 +1，DB.__init__ 校验并写入 PRAGMA user_version）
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
CREATE TABLE IF NOT EXISTS alert_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, type TEXT, key TEXT, direction INTEGER,
  symbol TEXT, price REAL, summary TEXT, channels TEXT);
CREATE INDEX IF NOT EXISTS ix_alert_events_ts ON alert_events(ts);
"""
EXPORT_TABLES = {"predictions", "trades", "equity"}


class DB:
    def __init__(self, path: Path) -> None:
        self.lock = threading.Lock()
        self.c = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.c.execute("PRAGMA journal_mode=WAL")
        self.c.execute("PRAGMA synchronous=NORMAL")
        # 数据库结构版本管理（子项 4 打回项 4）：先查版本、通过后再建表，
        # 避免高版本库在被拒绝前已被旧代码写入（建表/索引）；拒绝路径关闭连接。
        # 版本低于当前代码（旧库）则写入当前 SCHEMA_VERSION（本阶段无破坏性迁移，仅记录版本）。
        db_ver = self.c.execute("PRAGMA user_version").fetchone()[0]
        if db_ver > SCHEMA_VERSION:
            self.c.close()
            raise RuntimeError(
                f"数据库结构版本 {db_ver} 高于当前代码支持的 {SCHEMA_VERSION}，拒绝启动（请升级代码或恢复兼容备份）"
            )
        if db_ver < SCHEMA_VERSION:
            self.c.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        self.c.executescript(SCHEMA)

    @property
    def schema_version(self) -> int:
        return int(self.c.execute("PRAGMA user_version").fetchone()[0])

    def prune_alert_events(self, before_ms: int) -> int:
        """删除 ts < before_ms 的告警事件，返回删除行数（保留期清理，子项 1）。"""
        with self.lock:
            return self.c.execute("DELETE FROM alert_events WHERE ts < ?", (int(before_ms),)).rowcount

    def run(self, sql: str, args: tuple = ()) -> int:
        with self.lock:
            return self.c.execute(sql, args).rowcount

    def all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            cur = self.c.execute(sql, args)
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]


# ------------------------------ 模拟引擎 ------------------------------
SYM = {NAMES[s]: s for s in SYMBOLS}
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


def _event_direction(v) -> int | None:
    """外部事件的方向归一：多/long/买 → 1，空/short/卖 → -1，其余（未知/平仓/转账）→ None。"""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return 1 if v > 0 else -1 if v < 0 else None
    s = str(v or "").strip().lower()
    if s in ("多", "做多", "long", "buy", "bid", "open_long"):
        return 1
    if s in ("空", "做空", "short", "sell", "ask", "open_short"):
        return -1
    return None






class Engine:
    def __init__(self, dirp: Path, bn: BinanceClient, yh: Yahoo, news: News, notify: Notifier) -> None:
        self.dir, self.bn, self.yh, self.news, self.notify = dirp, bn, yh, news, notify
        try:
            self.notify.settings_path = str(Path(dirp) / "notify_settings.json")
        except Exception:
            pass
        self.last_digest_hour = -1   # 上次推送所在小时桶（每整点推一次）
        dirp.mkdir(parents=True, exist_ok=True)
        # Hyperliquid 链上地址监控（动态关注地址，每个地址独立配置门槛/电报/邮件/汇报）
        # 配置持久化到 data/whale_watchlist.json（或环境变量 TB_WHALE_WATCHLIST 指定路径）
        _wl_path = os.environ.get("TB_WHALE_WATCHLIST", str(dirp / "whale_watchlist.json"))
        self.watchlist = WhaleWatchlist(
            _wl_path,
            on_event=self._on_whale_event,
            health_cb=lambda k, ok, err=None: self.sethealth(k, ok, err),
        )
        # 链上地址监控（噪音1/噪音2，ETH + BTC），每次变动多渠道推送
        self.chain = ChainWatch(
            eth_addrs=CHAIN_ETH_ADDRS, btc_addrs=CHAIN_BTC_ADDRS,
            db_path=str(dirp / "chain_txs.db"), on_event=self._on_chain_event,
            poll_sec=CHAIN_POLL_SEC, price_fn=lambda s: float(self.bn.ticker(s)["price"]),
            health_cb=lambda k, ok, err=None: self.sethealth(k, ok, err),
        )
        try:  # 链上追踪页面运行时新增的地址（chain_extra.json 持久化，重启接续）
            _extra = json.loads((dirp / "chain_extra.json").read_text(encoding="utf-8"))
            for _a, _l in (_extra.get("eth") or {}).items():
                self.chain.eth_addrs.setdefault(_a, _l)
            for _a, _l in (_extra.get("btc") or {}).items():
                self.chain.btc_addrs.setdefault(_a, _l)
            self.chain.disabled = set(_extra.get("disabled") or [])
        except Exception:
            pass
        self.db = DB(dirp / "history.db")
        self._prune_alert_events_once(force=True)  # 子项 1：启动时按保留期清理告警事件历史
        self.alert_controls_store = JsonStore(dirp / "alert_controls.json", {})  # 子项 2：ack/snooze 控制状态
        # 用户自定义：我的模拟持仓（手动登记）+ 关注的股票列表（可增删）
        self.mypos = JsonStore(dirp / "my_positions.json", {"rows": []})
        self.watch = JsonStore(dirp / "watch_stocks.json", {"list": STOCKS_SEED})
        self.lock = threading.RLock()
        self.models = {k: make_ensemble(k.split("_")[1]) for k in KEYS}
        self.pos = {k: new_pos(k) for k in KEYS}
        self.pred: dict = {}
        self.prices: dict = {}
        self._whale_hist_backfill()
        self.hist5: dict = {}
        self.histd: dict = {}
        self.stock_q: dict = {}
        self.pbuf: dict = {}
        self.last_alert: dict = {}
        self.last_dip: dict = {}       # sym -> 上次回撤告警时间
        self.last_round: dict = {}     # (sym, level) -> 上次关口告警时间
        self.prev_price: dict = {}     # sym -> 上一 tick 价格（判断跨越）
        self.status = {"phase": "启动中", "last_cycle": 0, "errors": {}, "health": {}}
        self._own_m = {"boot_ts": time.time(), "collect_ok": 0, "collect_err": 0, "collect_streak": 0,
                       "push_attempted": 0, "push_suppressed": 0, "health_alerted_at": {},
                       "health_alert_text": {}, "health_alert_ch": {}}
        # 健康超时阈值（秒），key 为 health key 的前缀或完整匹配；默认 2×poll_sec
        self.health_timeouts = {
            "whale": 180,         # POLL_SEC=60，给 3 倍余量
            "chainwatch": 180,    # CHAIN_POLL_SEC=60
            "market_tick": 30,
            "cycle": 1800,        # CYCLE_SEC=600，给 3 倍
            "news": 1800,         # NEWS_SEC=600
            "digest": 7200,       # 整点推送 1h
            "stocks": 300,
            "equity": 300,
            "warmup": 60,
        }
        self.long_hour: dict = {}
        self.stats_cache: dict = {}
        self._stop = threading.Event()   # 子项 5：线程生命周期统一——所有内部循环用 Event 门控
        self._thread_registry: list[tuple[str, threading.Thread, threading.Event]] = []
        self._thread_started: dict[str, float] = {}
        self._load()

    # ---------- 子项 5：线程生命周期统一管理 ----------

    @property
    def stop_flag(self) -> bool:
        """向后兼容：只读标志（循环/测试用）；请用 request_stop()/shutdown() 触发停止。"""
        return self._stop.is_set()

    @stop_flag.setter
    def stop_flag(self, v: bool) -> None:
        if v:
            self._stop.set()
        else:
            self._stop.clear()

    def request_stop(self) -> None:
        """请求所有由 Engine 启动的线程停止（幂等）。"""
        self._stop.set()

    def _spawn(self, fn, name: str) -> tuple[threading.Thread, threading.Event]:
        """注册并启动一个后台循环线程（默认 Event 门控，stop_flag/_stop 触发退出）。"""
        ev = threading.Event()
        self._thread_started[name] = time.time()
        t = threading.Thread(target=fn, daemon=True, name=name)
        self._thread_registry.append((name, t, ev))
        t.start()
        return t, ev

    def _loop_body_once(self, ev: threading.Event, body, interval: float) -> bool:
        """执行一轮循环体并等待 interval 秒（被 stop 或 ev 触发则立即退出循环）。

        返回 True=应退出循环；循环体异常已捕获（由调用方负责健康上报）。
        """
        if ev.is_set() or self._stop.is_set():
            return True
        try:
            body()
        except Exception:
            pass
        # 分片等待（≤0.5s 一片），保证停止事件能在合理时间内被感知，不影响原间隔节奏
        deadline = time.time() + interval
        while time.time() < deadline:
            if ev.is_set() or self._stop.is_set():
                return True
            time.sleep(min(0.5, max(0.0, deadline - time.time())))
        return False

    def thread_status(self) -> dict:
        """当前 Engine 线程生命周期状态（/api/health 输出）。"""
        now = time.time()
        out = []
        for name, t, ev in self._thread_registry:
            if not t.is_alive():
                state = "STOPPED"
            elif ev.is_set() or self._stop.is_set():
                state = "STOP_REQUESTED"
            else:
                state = "RUNNING"
            out.append({"name": name, "state": state,
                        "started_at": self._thread_started.get(name, 0.0)})
        return {"stop_requested": self._stop.is_set(),
                "count": len(out),
                "threads": sorted(out, key=lambda x: x["name"])}

    def shutdown(self, join_timeout: float = 2.0) -> None:
        """统一停机入口：请求所有 Engine 线程停止并（有界）等待；幂等。"""
        self._stop.set()
        deadline = time.time() + max(0.0, join_timeout)
        for name, t, ev in list(self._thread_registry):
            ev.set()
            t.join(timeout=max(0.0, deadline - time.time()))
        try:
            self.chain.stop()
        except Exception:
            pass
        try:
            self.watchlist.stop_all()
        except Exception:
            pass
        try:
            self.notify.stop()
        except Exception:
            pass
        log(f"Engine.shutdown：等待完成，存活线程 {sum(1 for _, t, _ in self._thread_registry if t.is_alive())} 个")

    def seterr(self, k: str, v: str | None = None) -> None:
        with self.lock:
            if v is None:
                self.status["errors"].pop(k, None)
            else:
                self.status["errors"][k] = v

    def sethealth(self, k: str, ok: bool, err: str | None = None) -> None:
        """记录数据源/循环健康：ok / err / last_ok_ts / last_err_ts / err_count。"""
        now = time.time()
        with self.lock:
            h = self.status["health"].setdefault(k, {"ok": True, "err": None, "last_ok_ts": 0.0,
                                                      "last_err_ts": 0.0, "err_count": 0})
            h["ok"] = ok
            if ok:
                h["err"] = None
                h["last_ok_ts"] = now
            else:
                h["err"] = err or ""
                h["last_err_ts"] = now
                h["err_count"] = h.get("err_count", 0) + 1

    def _health_status_for(self, key: str, h: dict) -> dict:
        """返回带 status 字段的健康字典：PASS/STALE/UNREACHABLE/RATE-LIMITED..."""
        now = time.time()
        # once-off（一次性）項目不參與 stale 判定，避免啟動後永久 STALE 噪音
        if key == "warmup":
            ok = h.get("ok", True)
            return {
                "ok": ok,
                "status": "PASS" if ok else "UNREACHABLE",
                "err": h.get("err"),
                "last_ok_ts": h.get("last_ok_ts"),
                "last_err_ts": h.get("last_err_ts"),
                "err_count": h.get("err_count", 0),
            }
        # 匹配超时阈值：优先精确匹配，再前缀匹配
        timeout = None
        if key in self.health_timeouts:
            timeout = self.health_timeouts[key]
        else:
            for prefix, t in self.health_timeouts.items():
                if key.startswith(prefix):
                    timeout = t
                    break
        if timeout is None:
            timeout = 1800  # 默认 30 分钟
        last_ok = h.get("last_ok_ts", 0)
        is_stale = False
        if h.get("ok") and (now - last_ok) > timeout:
            is_stale = True
            ok = False
            status = "STALE"
        else:
            status = "PASS"
            ok = h.get("ok", True)
        if not ok and not is_stale:
            status = "UNREACHABLE"
        return {
            "ok": ok,
            "status": status,
            "err": h.get("err"),
            "last_ok_ts": h.get("last_ok_ts"),
            "last_err_ts": h.get("last_err_ts"),
            "err_count": h.get("err_count", 0),
        }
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
                if hit is None and pos.get("hz") == "short":
                    hit = self._sim_short_signal_exit(pos, pr["price"])
                if hit is None and pos.get("hz") != "short" and t >= pos["exit_ms"]:
                    hit = ("到期结算", pr["price"])
                if hit:
                    self._close(pos, hit[1], hit[0])
                    changed = True
        if changed:
            self.save()
        self._enforce_manual_stops()
        _now_s = time.time()
        if _now_s - getattr(self, "_last_resolve_at", 0) > 60:
            self._last_resolve_at = _now_s
            try:
                self.resolve()
            except Exception:
                pass

    def _sim_short_signal_exit(self, pos, price):
        """第四版：短线模拟仓不按小时结算——最新预测转观望（dir=0）或反转时卖出；无预测不卖。"""
        pv = (getattr(self, "pred", {}) or {}).get(pos.get("key") or "")
        d = (pv or {}).get("dir")
        if d is None or d == pos.get("side"):
            return None
        return ("信号转观望" if d == 0 else "信号反转", price)

    def _enforce_manual_stops(self):
        """手动合约止损执行：现价触及用户所设 stop 时按市价平仓（best-effort，失败不阻断 tick）。"""
        try:
            mp = self.mypos.get() or {}
            fut = mp.get("futures") or {}
            for pos in list(fut.get("positions") or []):
                stop = float(pos.get("stop") or 0)
                if stop <= 0:
                    continue
                pxv = self._px(pos.get("sym") or "")
                if not pxv:
                    continue
                sd = 1 if int(pos.get("side", 1)) >= 0 else -1
                if (sd > 0 and pxv <= stop) or (sd < 0 and pxv >= stop):
                    self.account_trade({"account": "futures", "op": "close", "id": pos.get("id"),
                                        "sym": pos.get("sym"), "qty": pos.get("qty"), "price": pxv,
                                        "fee": fut.get("fee", 0.0005)})
        except Exception:
            pass

    # ---------- 告警事件历史（阶段 4 子项 1） ----------
    def _prune_alert_events_once(self, force: bool = False) -> None:
        """消息记录每周清理：启动时强制一次，运行中至多每周一次，按保留期删除过期 alert_events。

        仅清理消息/事件记录（alert_events）；账本表（predictions/trades/equity）不在清理范围、完整保留。
        失败静默（绝不阻断告警路径）。
        """
        now = time.time()
        if not force and now - getattr(self, "_last_alert_prune_t", 0) < 7 * 86400:
            return
        self._last_alert_prune_t = now
        db = getattr(self, "db", None)
        if db is None:
            return
        try:
            db.prune_alert_events(int((now - ALERT_EVENT_RETENTION_DAYS * 86400) * 1000))
        except Exception:
            pass

    def _alert_channels(self, email: bool = True) -> str:
        """按当前通道配置标注本次推送的通道与入队结果（异步发送的最终送达仍以 Notifier last_ok/last_err 为准）。"""
        notify = getattr(self, "notify", None)
        parts = []
        tg = getattr(notify, "enabled", None)
        parts.append("telegram:disabled" if tg is False else "telegram:queued")
        if getattr(notify, "weixin_target", ""):
            parts.append("weixin:queued")
        if not email:
            parts.append("email:disabled_by_rule")
        elif getattr(notify, "email_ok", None) is False:
            parts.append("email:not_configured")
        else:
            allowed_fn = getattr(notify, "_email_allowed_now", None)
            try:
                allowed = True if not callable(allowed_fn) else bool(allowed_fn())
            except Exception:
                allowed = True
            parts.append("email:queued" if allowed else "email:suppressed_dnd")
        return ",".join(parts)

    def _record_alert_event(self, atype: str, key: str, direction, text: str,
                            symbol=None, price=None, channels: str | None = None) -> None:
        """告警触发落盘到 alert_events（时间/类型/key/方向/品种/触发价/文案摘要/通道结果）；失败静默不阻断推送。"""
        try:
            self._note_push_channels(channels)  # 子项 5：推送计数（attempted=已入队发送，suppressed=被门控/开关抑制）
        except Exception:
            pass
        db = getattr(self, "db", None)
        if db is None:
            return
        summary = next((ln.strip() for ln in str(text).splitlines() if ln.strip()), "")[:200]
        try:
            self._prune_alert_events_once()
            db.run("INSERT INTO alert_events(ts,type,key,direction,symbol,price,summary,channels) "
                   "VALUES(?,?,?,?,?,?,?,?)",
                   (now_ms(), atype, str(key), direction, symbol, price, summary,
                    channels if channels is not None else self._alert_channels()))
        except Exception:
            pass

    # ---------- 自身健康监控（阶段 6 子项 5） ----------
    def _own_metrics(self) -> dict:
        m = getattr(self, "_own_m", None)
        if m is None:
            m = self._own_m = {"boot_ts": time.time(), "collect_ok": 0, "collect_err": 0, "collect_streak": 0,
                               "push_attempted": 0, "push_suppressed": 0, "health_alerted_at": {},
                               "health_alert_text": {}, "health_alert_ch": {}}
        # 落盘抑制状态必须回读一次——不限于 _own_m 为空时：生产 __init__ 已预置 _own_m，
        # 若只在新建时回读，重启后 24h 抑制永远失效（同类报错每次重启重复轰炸）。
        if not m.get("_state_loaded"):
            m["_state_loaded"] = True
            # 启动宽限：预热期采集失败是重启常态，不进入连续失败累计，避免 11:26
            # 重启后因旧 accumulate 值在 120s 内误报「采集连续失败 5 轮」。
            m["collect_streak"] = 0
            try:
                _saved = json.loads((Path(self.dir) / "own_health_alert_state.json").read_text(encoding="utf-8"))
                if isinstance(_saved, dict):
                    _at = m.setdefault("health_alerted_at", {})
                    for _k, _v in ((_saved.get("at") or {}).items()):
                        _at.setdefault(str(_k), float(_v))
                    _tx = m.setdefault("health_alert_text", {})
                    for _k, _v in ((_saved.get("text") or {}).items()):
                        _tx.setdefault(str(_k), str(_v))
                    _ch = m.setdefault("health_alert_ch", {})
                    for _k, _v in ((_saved.get("ch") or {}).items()):
                        if isinstance(_v, dict):
                            _ch.setdefault(str(_k), {"telegram": str(_v.get("telegram") or "pending"),
                                                     "email": str(_v.get("email") or "pending")})
            except Exception:
                pass
        return m

    def _save_health_alert_state(self) -> None:
        try:
            m = self._own_m
            Path(self.dir).mkdir(parents=True, exist_ok=True)
            _f = Path(self.dir) / "own_health_alert_state.json"
            _tmp = _f.with_suffix(".json.tmp")
            _tmp.write_text(json.dumps({"at": m.get("health_alerted_at") or {}, "text": m.get("health_alert_text") or {},
                                        "ch": m.get("health_alert_ch") or {}}, ensure_ascii=False), encoding="utf-8")
            _tmp.replace(_f)
        except Exception:
            pass

    def _note_push_channels(self, channels) -> None:
        m = self._own_metrics()
        ch = str(channels or "")
        if "suppressed:" in ch:
            m["push_suppressed"] += 1
        elif "attempted_resend_direct" in ch or "telegram:queued" in ch:
            m["push_attempted"] += 1

    def _feedback_state(self) -> dict:
        d = getattr(self, "dir", None)
        if not d:
            return {}
        try:
            return json.loads((Path(d) / "feedback_cycle_state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _own_degraded(m: dict, fb: dict, fb_age_sec, tg_ok: int, tg_fail: int, boot_age_sec: float) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        if m.get("collect_streak", 0) >= 5 and boot_age_sec > 120:
            out.append(("collect_streak", f"采集连续失败 {m['collect_streak']} 轮"))
        tot = tg_ok + tg_fail
        if tot >= 10 and tg_fail / tot > 0.2:
            out.append(("tg_fail_rate", f"Telegram 推送失败率 {tg_fail / tot:.0%}（{tg_fail}/{tot}）"))
        if fb.get("error") and str(fb.get("last_run_at") or "") > str(fb.get("last_success_at") or ""):
            out.append(("feedback_error", f"反馈循环最近运行失败：{fb['error']}"))
        if fb_age_sec is not None and fb_age_sec > 26 * 3600:
            out.append(("feedback_stale", f"反馈循环无成功已 {int(fb_age_sec // 3600)} 小时"))
        elif fb_age_sec is None and boot_age_sec > 26 * 3600:
            out.append(("feedback_never", "反馈循环从未成功（cron 未运行？）"))
        return out

    def own_health_snapshot(self) -> dict:
        m = self._own_metrics()
        fb = self._feedback_state()
        age = None
        ls = fb.get("last_success_at")
        if ls:
            try:
                age = time.time() - datetime.fromisoformat(str(ls).replace("Z", "+00:00")).timestamp()
            except (ValueError, TypeError):
                age = None
        try:
            nst = self.notify.status() if hasattr(self, "notify") else {}
        except Exception:
            nst = {}
        tg_ok, tg_fail = int(nst.get("tg_ok") or 0), int(nst.get("tg_fail") or 0)
        degraded = self._own_degraded(m, fb, age, tg_ok, tg_fail, time.time() - m["boot_ts"])
        tot = m["collect_ok"] + m["collect_err"]
        return {
            "collect": {"ok": m["collect_ok"], "err": m["collect_err"], "streak": m["collect_streak"],
                        "success_rate": round(m["collect_ok"] / tot, 4) if tot else None},
            "push": {"attempted": m["push_attempted"], "suppressed": m["push_suppressed"],
                     "tg_ok": tg_ok, "tg_fail": tg_fail,
                     "tg_fail_rate": round(tg_fail / (tg_ok + tg_fail), 4) if (tg_ok + tg_fail) else None,
                     "tg_queue_depth": nst.get("tg_queue_depth")},
            "feedback": {"last_success_at": ls, "age_sec": round(age) if age is not None else None,
                         "error": fb.get("error"), "drift_alerts": fb.get("drift_alerts") or []},
            "degraded": [{"id": i, "text": t} for i, t in degraded],
        }

    def _health_tg(self, text) -> str:
        """健康通知电报支：同步直发 Telegram API，返回通道结果串。

        不走内存队列（daemon worker + 进程内 Queue，重启即丢未发消息 → 实测「邮件到、电报没到」）。
        凭据三级解析（_tg_creds）；无凭据/发失败都返回明确状态，绝不沉默吞掉。
        """
        try:
            if os.environ.get("TB_TEST_MODE") == "1":
                # 测试/隔离模式：不直发 Telegram API，只记录测试抑制，保电报/邮箱额度
                return "telegram:suppressed_test"
            _tok, _chat = self._tg_creds()
            if not _tok or not _chat:
                return "telegram:no_creds"
            r = tg_call(_tok, "sendMessage", {"chat_id": _chat, "text": text, "disable_web_page_preview": "true"},
                        timeout=15)
            return "telegram:sent" if (r or {}).get("ok") else "telegram:failed"
        except Exception as e:
            log(f"健康电报发送失败：{type(e).__name__}: {str(e)[:100]}")
            return f"telegram:error:{type(e).__name__}"

    def _health_email(self, text, subject) -> str:
        """健康通知邮件支：Resend 直发，返回通道结果串（False=未配置，None=请求失败，True=已受理）。"""
        try:
            _send = getattr(self, "_send_email", None)
            if _send is None:
                return "email:no_sender"
            _r = _send(text, subject=subject)
            if _r is False:
                return "email:skipped_not_configured"
            return "email:sent" if _r else "email:failed"
        except Exception as e:
            log(f"健康邮件发送失败：{type(e).__name__}: {str(e)[:100]}")
            return f"email:error:{type(e).__name__}"

    def _health_notify(self, text, subject, channels=("telegram", "email")) -> str:
        """健康报错/恢复双通道（julian 2026-12-13 定版）：电报同步直发、邮件直发 Resend。

        **按配置分通道投递**：`notify.send()` 只走 `_health_tg`（不碰邮件——Notifier 默认
        email=True 会再发一封通用主题邮件，与 `_send_email` 重复）；`_send_email` 只走
        `_health_email`。桩/替身没有 `send`/`_send_email` 时走该通道自身的发送函数（getattr 守卫），
        不再出现「一个桩缺方法就整条通知静默不发」。
        每条通道的真实结果返回给调用方写入 `alert_events.channels`，失败进日志。
        `channels` 只含部分通道时（补发场景），未指定通道记 `skipped:not_pending`、不发送——
        已送达的通道不重发，未送达的通道在下一轮补发，保证双通道最终一致。
        """
        tg_st, em_st = "telegram:skipped", "email:skipped"
        try:
            cfg = self._notify_cfg()
        except Exception:
            cfg = dict(NOTIFY_CFG_DEFAULTS)
        _n = getattr(self, "notify", None)
        if "telegram" not in channels:
            tg_st = "telegram:skipped:not_pending"
        elif not cfg.get("tg", True):
            tg_st = "telegram:disabled_by_config"
        elif _n is None or not hasattr(_n, "send") or getattr(_n, "token", ""):
            # 有凭据（生产 Notifier）或没有队列桩时同步直发；无凭据的队列桩才走内存队列
            tg_st = self._health_tg(text)
        else:
            try:
                _n.send(text, email=False)
                tg_st = "telegram:queued"
            except TypeError:
                _n.send(text)
                tg_st = "telegram:queued"
            except Exception as e:
                log(f"健康电报发送失败：{type(e).__name__}: {str(e)[:100]}")
                tg_st = f"telegram:error:{type(e).__name__}"
        if "email" not in channels:
            em_st = "email:skipped:not_pending"
        elif not cfg.get("email", True):
            em_st = "email:disabled_by_config"
        elif getattr(self, "_send_email", None) is not None:
            em_st = self._health_email(text, subject)
        else:
            _n2 = getattr(self, "notify", None)
            if _n2 is not None and hasattr(_n2, "_send_email"):
                try:
                    _n2._send_email(text, subject=subject)
                    em_st = "email:sent"
                except Exception as e:
                    log(f"健康邮件发送失败：{type(e).__name__}: {str(e)[:100]}")
                    em_st = f"email:error:{type(e).__name__}"
            else:
                em_st = "email:no_sender"
        log(f"健康通知 [{subject}] 电报={tg_st} 邮件={em_st}")
        return f"{tg_st};{em_st}"

    def _tg_creds(self) -> tuple[str, str]:
        """电报凭据三级解析：实例属性 → TB_TELEGRAM_TOKEN/CHAT 环境变量 → ~/.forest-clock/telegram.json。

        任一环节异常都继续往下一级，绝不因缺属性抛错；全无则返回空串（由调用方记 no_creds）。
        """
        _n = getattr(self, "notify", None)
        try:
            _tok = str(getattr(_n, "token", "") or "").strip()
            _chat = str(getattr(_n, "chat", "") or "").strip()
            if _tok and _chat:
                return _tok, _chat
        except Exception:
            pass
        _tok = (os.environ.get("TB_TELEGRAM_TOKEN") or "").strip()
        _chat = (os.environ.get("TB_TELEGRAM_CHAT") or "").strip()
        if _tok and _chat:
            return _tok, _chat
        try:
            _d = json.loads((Path.home() / ".forest-clock" / "telegram.json").read_text(encoding="utf-8"))
            return str(_d.get("token", "")).strip(), str(_d.get("chat_id", "")).strip()
        except (OSError, ValueError):
            return "", ""

    @staticmethod
    def _health_ch_ok(channel: str, chans: str) -> bool:
        """通道结果串里该通道是否算「已处理」：送达（sent/queued）或配置性终态
        （disabled/no_creds/no_sender/skipped_not_configured）不再补发；
        failed/error 类才在下一轮补发，保证双通道最终都收到（或明确记终态）。"""
        for _p in str(chans or "").split(";"):
            if _p.startswith(channel + ":"):
                return _p.split(":", 1)[1] in ("sent", "queued", "disabled_by_config", "no_creds",
                                               "no_sender", "skipped_not_configured")
        return False

    def _check_own_health_alerts(self) -> None:
        try:
            snap = self.own_health_snapshot()
        except Exception:
            return
        m = self._own_metrics()
        now = time.time()
        texts = m.setdefault("health_alert_text", {})
        chs = m.setdefault("health_alert_ch", {})
        current = {}
        for d in snap["degraded"]:
            _hid = d["id"]
            current[_hid] = self._human_degraded(_hid, d["text"])
            _first = m["health_alerted_at"].get(_hid)
            _st = chs.get(_hid)
            if _first is not None and now - _first < 24 * 3600:
                if _st is None:  # 旧格式状态（只有时刻无通道记录）：按双通道已尝试处理，不重发
                    _st = chs[_hid] = {"telegram": "ok", "email": "ok"}
                _todo = tuple(c for c in ("telegram", "email") if _st.get(c) == "pending")
                if not _todo:
                    continue  # 双通道都已送达：同一项 24h 内只发一遍
            else:
                _todo = ("telegram", "email")
                m["health_alerted_at"][_hid] = now
                texts[_hid] = current[_hid]
                _st = chs[_hid] = {"telegram": "pending", "email": "pending"}
            text = fc_format_alert("system", "数据出问题了", [texts.get(_hid, current[_hid]), "其他数据正常"])
            try:
                chans = self._health_notify(text, subject=f"⚠️ 数据出问题了 · {_hid}", channels=_todo)
            except Exception as e:
                log(f"健康通知发送失败：{type(e).__name__}: {str(e)[:100]}")
                chans = f"telegram:error:{type(e).__name__};email:error:{type(e).__name__}"
            for _c in _todo:  # 只更新本轮实际尝试过的通道；已送达通道本就不在 _todo 里，不重发
                _st[_c] = "ok" if self._health_ch_ok(_c, chans) else "pending"
            self._record_alert_event("health", _hid, None, text,
                                     channels=f"importance:normal;own_health_alert;{chans}")
            self._save_health_alert_state()
        for _hid in list(m["health_alerted_at"].keys()):
            if _hid in current:
                continue
            _txt = texts.pop(_hid, _hid)
            _st = chs.pop(_hid, None) or {}
            del m["health_alerted_at"][_hid]
            _todo = tuple(c for c in ("telegram", "email") if _st.get(c, "ok") == "ok")
            if not _todo:  # 从未送达任何通道：不发一条对不上的「已恢复」
                self._save_health_alert_state()
                continue
            text = fc_format_alert("system", "数据已恢复", [f"{_txt} 已恢复正常"])
            try:
                chans = self._health_notify(text, subject=f"✅ 数据已恢复 · {_hid}", channels=_todo)
            except Exception as e:
                log(f"健康通知发送失败：{type(e).__name__}: {str(e)[:100]}")
                chans = f"telegram:error:{type(e).__name__};email:error:{type(e).__name__}"
            self._record_alert_event("health", _hid, None, text,
                                     channels=f"importance:normal;own_health_recovery;{chans}")
            self._save_health_alert_state()

    @staticmethod
    def _human_degraded(did: str, raw: str) -> str:
        """把降级条目翻成人话：路径不截断、报错去技术前缀、说清影响与能否自愈。"""
        _path = "/home/julian/forest-clock/data/dashboard/history.db"
        if did == "collect_streak":
            return raw + "（每 10 分钟一轮都失败，行情/预测停更）"
        if did == "feedback_error":
            _detail = str(raw).split("：", 1)[-1]
            _detail = _detail.replace(_path, "行情数据库")
            _detail = re.sub(r"^(RuntimeError|ValueError|OSError|KeyError|TypeError|Exception):\s*", "", _detail)
            _detail = _detail.replace("在 as-of 前无 predictions 记录", "里查不到 As-Of 时点之前的预测记录")
            return f"预测复盘循环最近一次运行失败：{_detail}"
        if did == "tg_fail_rate":
            return raw + "（Telegram 通道不稳定，告警可能漏送）"
        if did == "feedback_stale":
            return raw + "（复盘任务按天运行，长期无成功说明定时任务没有正常跑）"
        if did == "feedback_never":
            return raw + "（定时任务可能没装或从未跑通）"
        return raw

    def _own_health_line(self, zh: bool = True) -> str | None:
        try:
            degraded = self.own_health_snapshot()["degraded"]
        except Exception:
            return None
        if not degraded:
            return None
        joined = ("；" if zh else "; ").join(d["text"] for d in degraded)
        return f"• ⚠ 自身健康异常：{joined}" if zh else f"• ⚠ Self-health abnormal: {joined}"

    def _alert_push(self, atype: str, key: str, direction, text: str,
                    symbol=None, price=None, email: bool = True, critical: bool = True,
                    quiet_hours: bool = False) -> None:
        """统一告警推送入口：先过告警中心门控（ack/snooze，重要事件绕过），再走原有 notify.send，入队后落事件历史。

        被门控抑制时**仍落盘**（channels=importance:*;suppressed:*），历史不丢、可回放核对。
        `quiet_hours=True` 的非重要告警在免打扰时段只记账不推送——同类高频噪音（巨鲸批量、
        整数关口）夜间同样会一条条刷屏，8:50 之后仍在发即此因。
        """
        imp = "critical" if critical else "normal"
        if not _alert_type_enabled(atype, getattr(self, "dir", None)):
            self._record_alert_event(atype, key, direction, text[:120], symbol=symbol, price=price,
                                     channels=f"importance:{imp};suppressed:disabled_by_config")
            return
        reason = self._alert_suppression(atype, key, direction, critical)
        if reason:
            self._record_alert_event(atype, key, direction, text, symbol=symbol, price=price,
                                     channels=f"importance:{imp};suppressed:{reason}")
            return
        if quiet_hours and imp != "critical" and self._in_quiet_hours():
            self._record_alert_event(atype, key, direction, text, symbol=symbol, price=price,
                                     channels=f"importance:{imp};suppressed:quiet_hours")
            return
        # 电报/邮件改同步直发并把真实结果落盘：此前走 notify 内存队列，channels 只记
        # "telegram:queued"（入队≠送达），服务一重启队列里未发的消息全丢——实测「电报通知停更不漏收」。
        parts = []
        _n = getattr(self, "notify", None)
        # 测试桩/纯内存 Notify：无真实 token 凭据但有 send 方法 → 回退记录到桩，不直发
        # Telegram（否则桩里的 sent 永远为空、测试断言 notify.sent 落空）。生产环境（有 token）
        # 继续走 _health_tg/_health_email 同步直发。
        if _n is not None and not getattr(_n, "token", None) and hasattr(_n, "send"):
            # 无真实 token 的纯记录桩：tg 记录进桩；email 按规则判断（email=False/静默窗/正常），
            # 通道结果写进 channels，与旧 queued 契约保持一致，不直发 Telegram API。
            try:
                try:
                    _n.send(text, email=email)
                except TypeError:
                    _n.send(text)
                parts.append("telegram:queued")
            except TypeError:
                parts.append("telegram:queued")
            if not email:
                parts.append("email:disabled_by_rule")
            else:
                _allowed_fn = getattr(_n, "_email_allowed_now", None)
                try:
                    _allowed = True if not callable(_allowed_fn) else bool(_allowed_fn())
                except Exception:
                    _allowed = True
                if not _allowed:
                    parts.append("email:suppressed_dnd")
                else:
                    # 桩/纯内存 Notify：仅 telegram 一次 send 记入 sent；email 只记通道结果，
                    # 不再重复 _n.send 到同一 sent 列表（避免单次事件记两条）
                    parts.append("email:queued")
        else:
            if getattr(_n, "enabled", None) is False:
                parts.append("telegram:disabled")
            else:
                parts.append(self._health_tg(text))
            if not email:
                parts.append("email:disabled_by_rule")
            elif getattr(self, "notify", None) is not None and getattr(self.notify, "email_ok", None) is False:
                parts.append("email:not_configured")
            else:
                _allowed_fn = getattr(_n, "_email_allowed_now", None)
                try:
                    _allowed = True if not callable(_allowed_fn) else bool(_allowed_fn())
                except Exception:
                    _allowed = True
                if not _allowed:
                    parts.append("email:suppressed_dnd")
                else:
                    parts.append(self._health_email(text, subject=f"Forest Clock 提醒 · {atype}"))
        channels = f"importance:{imp};" + ",".join(parts)
        self._record_alert_event(atype, key, direction, text, symbol=symbol, price=price, channels=channels)

    # ---------- 告警中心控制：ack/snooze（阶段 4 子项 2） ----------
    @staticmethod
    def _norm_direction(direction) -> int | None:
        try:
            d = int(direction)
        except (TypeError, ValueError):
            return None
        return d if d in (1, -1) else None

    @classmethod
    def _alert_center_key(cls, atype: str, key: str, direction=None) -> str:
        base = f"{atype}:{key}"
        d = cls._norm_direction(direction)
        return f"{base}:{d}" if d is not None else base

    def _controls_get(self) -> dict:
        store = getattr(self, "alert_controls_store", None)
        if store is not None:
            return store.get()
        return dict(getattr(self, "_alert_controls_mem", {}))

    def _controls_set(self, data: dict) -> None:
        store = getattr(self, "alert_controls_store", None)
        if store is not None:
            store.set(data)
        else:
            self._alert_controls_mem = data

    def _alert_suppression(self, atype: str, key: str, direction, critical: bool = False) -> str | None:
        """门控判定：返回 "snooze"/"ack" 表示抑制本次推送；重要事件（critical）一律绕过、不漏推。"""
        if critical:
            return None
        _all = self._controls_get().get(self._alert_center_key("__all__", "__all__", None))
        if _all and (_all.get("snooze_until") or 0) / 1000 > time.time():
            return "snooze"  # 消息页「静默设置」全局静默（重要事件仍绕过）
        ent = self._controls_get().get(self._alert_center_key(atype, key, direction))
        if not ent:
            return None
        now = time.time()
        if (ent.get("snooze_until") or 0) / 1000 > now:
            return "snooze"
        ack_ts = ent.get("ack_ts") or 0
        if ack_ts and now - ack_ts / 1000 <= ALERT_ACK_WINDOW_SEC:
            return "ack"
        return None

    def _control_update(self, atype: str, key: str, direction, **fields) -> dict:
        data = self._controls_get()
        ck = self._alert_center_key(atype, key, direction)
        ent = dict(data.get(ck, {}))
        ent.update(fields)
        ent["updated_ts"] = int(time.time() * 1000)
        data[ck] = ent
        self._controls_set(data)
        return {**ent, "center_key": ck}

    def alert_ack(self, atype: str, key: str, direction=None) -> dict:
        """确认告警：ack 窗口内同 key 同方向重复推送被抑制（重要事件绕过）。"""
        return self._control_update(atype, key, direction, ack_ts=int(time.time() * 1000))

    def alert_snooze(self, atype: str, key: str, direction=None, minutes=60) -> dict:
        """静默告警：minutes 分钟内同 key 同方向推送被抑制（重要事件绕过），上限 1440 分钟。"""
        try:
            mins = int(minutes)
        except (TypeError, ValueError):
            mins = 60
        mins = max(1, min(mins, ALERT_SNOOZE_MAX_MIN))
        return self._control_update(atype, key, direction,
                                    snooze_until=int((time.time() + mins * 60) * 1000))

    def alert_clear(self, atype: str, key: str, direction=None) -> dict:
        """清除某 key 的 ack/snooze 控制，恢复正常推送。"""
        data = self._controls_get()
        ck = self._alert_center_key(atype, key, direction)
        data.pop(ck, None)
        self._controls_set(data)
        return {"center_key": ck, "cleared": True}

    def alerts_recent(self, limit: int = 50, atype: str | None = None) -> list[dict]:
        """告警中心列表：alert_events 倒序 + 解析重要性/抑制标志 + 叠加当前 ack/snooze 状态。"""
        db = getattr(self, "db", None)
        if db is None:
            return []
        lim = max(1, min(int(limit), 200))
        sql = "SELECT id,ts,type,key,direction,symbol,price,summary,channels FROM alert_events"
        args: tuple = ()
        if atype:
            sql += " WHERE type=?"
            args = (atype,)
        rows = db.all(sql + " ORDER BY id DESC LIMIT ?", args + (lim,))
        controls = self._controls_get()
        now = time.time()
        for r in rows:
            ch = r.get("channels") or ""
            r["importance"] = "critical" if "importance:critical" in ch else "normal"
            r["suppressed"] = "suppressed:" in ch
            ck = self._alert_center_key(r["type"], r["key"], r.get("direction"))
            ent = controls.get(ck, {})
            r["center_key"] = ck
            r["acked"] = bool(ent.get("ack_ts") and now - (ent["ack_ts"] or 0) / 1000 <= ALERT_ACK_WINDOW_SEC)
            r["snoozed_until"] = ent.get("snooze_until")
            r["snoozed"] = (ent.get("snooze_until") or 0) / 1000 > now
        return rows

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
        if threshold is None:
            thr = ALERT_PCT.get(sym)
            if thr is None:  # 新增标的默认阈值（可用 TB_ALERT_<短名> 覆盖）
                thr = float(os.environ.get(f"TB_ALERT_{NAMES.get(sym, '')}", "1.5"))
        else:
            thr = threshold
        name = NAMES.get(sym, _short_of(sym) if sym.endswith("USDT") else sym) if display is None else display
        if abs(ret) >= thr:
            d = 1 if ret > 0 else -1
            crit = abs(ret) >= 2 * thr
            last_crit = getattr(self, "last_critical_alert", None)
            if last_crit is None:
                last_crit = self.last_critical_alert = {}
            if (t - self.last_alert.get((sym, d), 0) > ALERT_COOLDOWN
                    or (crit and t - last_crit.get((sym, d), 0) > ALERT_COOLDOWN)):  # 重要事件绕过冷却（仅本簇首次，子项 2）
                self.last_alert[(sym, d)] = t
                if crit:
                    last_crit[(sym, d)] = t
                self._alert_push("fast_move", f"{sym}:{d:+d}", d,
                                 f"⚠️ {name} 10 分钟内{'上涨' if d > 0 else '下跌'} {abs(ret):.2f}%\n"
                                 f"{buf[0][1]:,.2f} → {price:,.2f} {unit}",
                                 symbol=sym, price=price, critical=abs(ret) >= 2 * thr)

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
            dcrit = drawdown <= -2 * DIP_PCT
            last_crit = getattr(self, "last_critical_dip", None)
            if last_crit is None:
                last_crit = self.last_critical_dip = {}
            if (t - self.last_dip.get(sym, 0) > DIP_COOLDOWN
                    or (dcrit and t - last_crit.get(sym, 0) > DIP_COOLDOWN)):  # 重要回撤绕过冷却（仅本簇首次，子项 2）
                self.last_dip[sym] = t
                if dcrit:
                    last_crit[sym] = t
                self._alert_push("dip", sym, -1,
                                 f"🔻 {NAMES[sym]} 从近 {hours} 小时高点回撤 {drawdown:.1f}%\n"
                                 f"高点 {hi:,.2f} → 现价 {price:,.2f} USDT",
                                 symbol=sym, price=price, critical=drawdown <= -2 * DIP_PCT)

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
                self._alert_push("round_level", f"{sym}:{lv:.0f}", 1 if up else -1,
                                 f"{arrow} {NAMES[sym]} {'上方' if up else '下方'}整数关口 {lv:,.0f}\n"
                                 f"现价 {price:,.2f} USDT（{prev:,.2f} → {price:,.2f}）",
                                 symbol=sym, price=price, email=False,   # 关口只发电报
                                 critical=False, quiet_hours=True)       # 夜间不推开关口（每千美元一档，夜里最吵）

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
            if self.bn.last_error:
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
        if self._sim_hold(hz):
            pos["flat_reason"] = "已暂停跟单（侧边栏/模拟仓页开启）"
            return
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
        self._maybe_collect_public()
        self._issue_model_intervals()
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

    def _digest_loop(self, ev: threading.Event | None = None) -> None:
        """独立整点推送线程。

        - 整点后 5~90 秒窗口内、且本小时未发，则推送一次 digest。
        - 免打扰时段（DND，默认 20:05–07:55）：电报照常每小时发，仅邮件被 Notifier 内部 DND 门控静默。
        - 整点摘要**电报每小时**发；**邮件每 DIGEST_EMAIL_EVERY_H 小时**发一次。
        与 cycle 解耦，避免 warm_up/cycle 时机漂移导致推送落在非整点（如 11:07）。
        """
        ev = ev or threading.Event()
        while not self._stop.is_set():
            if self._loop_body_once(ev, self._digest_once, 15):
                break

    def _weekly_report_text(self, now=None):
        """每周战报文本（周一 9 点窗口由 _digest_once 触发；state 防重复发送）。"""
        now = now or time.time()
        lt = time.localtime(now)
        monday = int((now - (lt.tm_wday * 86400 + lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec)) // 86400 * 86400)
        wk_key = time.strftime("%Y%m%d", time.localtime(monday))
        state_path = Path(self.dir) / "weekly_report_state.json"
        try:
            st = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            st = {}
        if st.get("week") == wk_key:
            return None
        since_ms = int((monday - 7 * 86400) * 1000)
        until_ms = int(monday * 1000)
        preds = self.db.all("SELECT hit FROM predictions WHERE resolved=1 AND src='live' AND hit IS NOT NULL AND matures>=? AND matures<?",
                            (since_ms, until_ms)) if hasattr(self, "db") else []
        whales = []
        hist = self._whale_history()
        if hist is not None:
            try:
                rows = hist.db.execute(
                    "SELECT p.label, COALESCE(SUM(e.realized_pnl),0) FROM whale_event e "
                    "LEFT JOIN whale_profile p ON p.address=e.address "
                    "WHERE e.realized_pnl IS NOT NULL AND e.ts>=? AND e.ts<? GROUP BY e.address ORDER BY 2 DESC",
                    (monday - 7 * 86400, monday)).fetchall()
                whales = [((lb or "巨鲸"), float(pnl or 0)) for lb, pnl in rows]
            except Exception:
                whales = []
        text = fc_format_weekly_report({
            "week_label": f"{time.strftime('%m月%d日', time.localtime(monday - 7 * 86400))}–{time.strftime('%m月%d日', time.localtime(monday - 1))}",
            "pred_n": len(preds), "pred_hit": sum(int(r["hit"]) for r in preds),
            "whales": whales})
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps({"week": wk_key, "sent_at": int(now)}), encoding="utf-8")
        return text

    def _whale_snapshots_ready(self) -> bool:
        """整点推送前查巨鲸首轮采集是否就绪：任一启用+进整点的地址快照 ok 非 True 即未就绪。
        无 watchlist（单测桩）/查不到时按就绪放行，不阻塞整点推送。"""
        wl = getattr(self, "watchlist", None)
        if wl is None:
            return True
        try:
            items = wl.list() or []
        except Exception:
            return True
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("enabled") is False or item.get("digest", True) is False:
                continue
            try:
                w = wl.get(item.get("address") or "")
                snap = w.get_snapshot() if w is not None else {}
            except Exception:
                continue
            if not snap or not snap.get("ok"):
                return False
        return True

    def _digest_once(self) -> None:
        try:
            now = time.time()
            lt = time.localtime(now)
            hour_bucket = int(now // 3600)
            # 整点后 5~90 秒窗口（按「整点后秒数」算，含次分钟前 30 秒；旧判法 tm_min==0 且 sec<=90
            # 中 sec 最大 59，实际窗口只有 60 秒），且本小时尚未推送；电报始终发，邮件受 DND / 节流控制
            sph = lt.tm_min * 60 + lt.tm_sec
            if (5 <= sph <= 90 and hour_bucket != self.last_digest_hour):
                # 重启后巨鲸首轮采集未就绪时不在整点窗口头误发「没有持仓」（2026-12-14 08:00 实锤）：
                # sph<60 暂缓且不设 last_digest_hour，15 秒后的下一轮重试（仍在 90 秒窗口内）；
                # sph>=60 仍未就绪才发出，届时 digest() 对未就绪地址只报「持仓数据获取中」。
                if sph < 60 and not self._whale_snapshots_ready():
                    pass
                else:
                    self.last_digest_hour = hour_bucket
                    # 邮件按 DIGEST_EMAIL_EVERY_H 小时节流；电报每小时不间断
                    send_email = (DIGEST_EMAIL_EVERY_H <= 1
                                  or lt.tm_hour % DIGEST_EMAIL_EVERY_H == 0)
                    if self._notify_cfg().get("hourly", True):
                        self.notify.send(self.digest(), email=send_email)
            _lt2 = time.localtime(now)
            if _lt2.tm_wday == 0 and _lt2.tm_hour == 9 and 5 <= _lt2.tm_sec <= 90:
                _wt = self._weekly_report_text(now)
                if _wt:
                    self.notify.send(_wt)
            self.sethealth("digest", True)
        except Exception as e:
            self.sethealth("digest", False, f"{type(e).__name__}: {str(e)[:80]}")
            log(f"整点推送异常：{type(e).__name__}: {str(e)[:80]}")

    def digest(self, zh=None) -> str:
        if zh is None:
            zh = DIGEST_LANG != "en"
        if zh:
            try:
                return self._fc_hourly_text()
            except Exception as e:
                log(f"fc 整点汇报失败，回退旧模板：{type(e).__name__}: {str(e)[:80]}")
        return self._digest_legacy(zh)

    def _digest_legacy(self, zh: bool) -> str:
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

            # 🔌 源健康（断流后可定位是哪个源、从什么时候开始；走 _health_status_for，把 STALE 也算进异常）
            health_lines = []
            for k, v in self.status["health"].items():
                hs = self._health_status_for(k, v)
                if not hs["ok"]:
                    last_ok = hs.get("last_ok_ts") or 0
                    ok_ago = int(time.time() - last_ok) if last_ok else -1
                    health_lines.append(f"• {k}: {hs.get('err') or '超时未更新' if hs.get('status')=='STALE' else hs.get('err','')}（状态 {hs.get('status')}，上次成功 {ok_ago}s 前，累计失败 {hs.get('err_count',0)}）")
            if health_lines:
                lines.append("")
                lines.append("⚠️ 源健康（部分异常）" if zh else "⚠️ Source health (some degraded)")
                lines.extend(health_lines)
            else:
                lines.append("")
                lines.append("✅ 所有数据源正常" if zh else "✅ All data sources healthy")

            # ⏱ 未来 1 小时 & 📅 未来 15 天（子项 3：概率经校准映射展示；长线降级为参考信息）
            for hz, header in (("short", T["h1"]), ("long", T["h15"])):
                lines.append("")
                lines.append(header + (("（参考信息）" if zh else " (reference)") if hz == "long" else ""))
                for n in [NAMES[s] for s in SYMBOLS]:
                    v = self.pred.get(f"{n}_{hz}")
                    if v:
                        cr = credibility(self.models[v["k"]].st_wf())
                        conf = confs.get(cr["level"], ("⚠️ 低信度" if zh else "⚠️ Low"))
                        p_cal = calibrate_p(v["p"])
                        if p_cal is None:
                            p_cal = v["p"]
                        if hz == "long":
                            head = ("⚪ 参考信息（长线方向未证实）" if zh else "⚪ Reference (long direction unproven)")
                        else:
                            head = dirs[v["dir"]]
                        lines.append(
                            f"• {n}：{head} (校准后{max(p_cal, 1 - p_cal) * 100:.0f}%"
                            f"｜原始{max(v['p'], 1 - v['p']) * 100:.0f}%)"
                            f"｜{'预期' if zh else 'exp'} {v['mu'] * 100:+.2f}%"
                            f"｜{'区间' if zh else 'range'} [{v['q10'] * 100:+.1f}%, {v['q90'] * 100:+.1f}%]"
                            f"｜{conf}{_calib_digest_note(v['p'], hz, zh)}")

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
            _cline = self._chain_digest_line(zh)
            if _cline:
                lines.append(_cline)
            _hline = self._own_health_line(zh)
            if _hline:
                lines.append(_hline)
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


    _FC_KIND = {"新开仓": "open", "加仓": "add", "减仓": "reduce", "平仓": "close", "方向反转": "reverse"}
    _FC_COIN = {"BTC": "比特币", "ETH": "以太坊"}

    @staticmethod
    def _fc_coin_cn(coin):
        """币种人话：xyz:SPCX → SPCX（xyz 市场）；BTC/ETH 中文名。"""
        c = str(coin or "")
        if ":" in c:
            venue, code = c.split(":", 1)
            return f"{code}（{venue} 市场）"
        return {"BTC": "比特币", "ETH": "以太坊"}.get(c, c)

    def _whale_buf(self):
        """巨鲸变动合并缓冲（地址 → [{event,text,change,wkey,wdir,dedup}]），落盘 whale_batch.json 防重启重复补发。"""
        b = getattr(self, "_whale_batch_buf", None)
        if b is None:
            # 落盘的可能比窗口还旧（进程停过很久）：入缓冲前丢掉过期条目，不把旧事件补发出去
            _now, _win = time.time(), WHALE_BATCH_WINDOW_SEC
            _loaded = self._whale_buf_load()
            b = self._whale_batch_buf = {
                a: [it for it in v["items"] if _now - float(it.get("queued_ts") or 0) < _win]
                for a, v in _loaded.items()
                if isinstance(v, dict) and v.get("items")}
            self._whale_flushed_dedup = {
                a: [tuple(d) for d in (v.get("flushed_dedup") or [])]
                for a, v in _loaded.items()
                if isinstance(v, dict) and _now - float(v.get("flushed_ts") or 0) < _win and v.get("flushed_dedup")}
            self._whale_batch_lock = threading.RLock()
        if getattr(self, "_whale_imm_dedup", None) is None:
            self._whale_imm_dedup = {}
        return b

    def _whale_batch_path(self) -> Path | None:
        d = getattr(self, "dir", None)
        return (Path(d) / "whale_batch.json") if d else None

    def _whale_buf_load(self) -> dict:
        """读缓冲原文：{addr: {"flushed_ts": 秒, "items": [...]}}。"""
        p = self._whale_batch_path()
        try:
            data = json.loads(p.read_text(encoding="utf-8")) if p else {}
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _whale_buf_save(self) -> None:
        """缓冲与最近冲刷时刻原子落盘（调用方持锁）。"""
        p = self._whale_batch_path()
        if p is None:
            return
        try:
            buf = getattr(self, "_whale_batch_buf", {}) or {}
            _lf = getattr(self, "_whale_last_flush", {}) or {}
            _now, _win = time.time(), WHALE_BATCH_WINDOW_SEC
            # 过期条目不落盘：重启后的进程只补窗口内的批，不推旧事件
            _fresh = {a: [it for it in (items or [])
                          if _now - float(it.get("queued_ts") or 0) < _win]
                      for a, items in buf.items()}
            _fdmap = getattr(self, "_whale_flushed_dedup", {}) or {}
            def _fd(a):
                return [list(d) for d in (_fdmap.get(a) or [])]
            data = {a: {"flushed_ts": float(_lf.get(a) or 0), "items": items or [], "flushed_dedup": _fd(a)}
                    for a, items in _fresh.items() if items}
            for a, ts in _lf.items():
                if a not in data and float(ts or 0) > 0:
                    data[a] = {"flushed_ts": float(ts), "items": [], "flushed_dedup": _fd(a)}  # 已冲刷地址保留时刻，重启后窗口判定有据
            p.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(p, json.dumps(clean(data), ensure_ascii=False))
        except Exception:
            pass

    def _whale_last_flush_of(self, addr) -> float:
        """该地址最近一次冲刷时刻（秒）：内存优先，重启后读落盘 flushed_ts。"""
        _lf = getattr(self, "_whale_last_flush", None)
        if _lf is None:
            _lf = self._whale_last_flush = {}
            for a, v in (self._whale_buf_load() or {}).items():
                try:
                    _lf[a] = float((v or {}).get("flushed_ts") or 0)
                except (TypeError, ValueError):
                    continue
        return float(_lf.get(addr) or 0.0)

    def _whale_for_event(self, event):
        """由事件解析巨鲸实例与地址：优先事件 address 字段，缺失按标签回退匹配关注列表。"""
        if not hasattr(self, "watchlist"):
            return None, event.get("address", "")
        addr = event.get("address", "") or ""
        w = self.watchlist.get(addr) if addr else None
        if w is None and event.get("label"):
            _list = getattr(self.watchlist, "list", None)
            for item in (_list() if callable(_list) else []):
                if item.get("label") == event["label"]:
                    addr = item.get("address", addr) or addr
                    w = self.watchlist.get(addr)
                    break
        return w, addr

    def _notify_cfg(self):
        return load_notify_cfg(Path(self.dir) / "notify_settings.json") if getattr(self, "dir", None) else dict(NOTIFY_CFG_DEFAULTS)

    def _in_quiet_hours(self, now: datetime | None = None) -> bool:
        """免打扰时段判定（与 Notifier 同源同配置：notify_settings.json 的 dnd_start/dnd_end，分钟精度、可跨零点）。"""
        _n = getattr(self, "notify", None)
        try:
            if isinstance(_n, Notifier):
                return _n._in_quiet_hours(now)
        except Exception:
            pass
        try:
            cfg = self._notify_cfg()
        except Exception:
            cfg = dict(NOTIFY_CFG_DEFAULTS)
        now = now or datetime.now()
        m = now.hour * 60 + now.minute

        def _to_min(v, hh, mm):
            try:
                h, mi = str(v).split(":")
                return int(h) * 60 + int(mi)
            except (ValueError, TypeError):
                return hh * 60 + mm
        start = _to_min(cfg.get("dnd_start"), DND_START_H, DND_START_M)
        end = _to_min(cfg.get("dnd_end"), DND_END_H, DND_END_M)
        if start == end:
            return False
        return (start <= m < end) if start < end else (m >= start or m < end)

    def _sim_hold(self, hz):
        """软件模拟仓暂停跟单标志（sim_hold.json：{"short": true} 表示暂停开新仓）。"""
        try:
            h = json.loads((Path(self.dir) / "sim_hold.json").read_text(encoding="utf-8"))
            return bool(h.get(hz)) if isinstance(h, dict) else False
        except (OSError, ValueError):
            return False

    def _issue_model_intervals(self):
        """核心模型区间发行落盘（阶段 8 子项 2）：每周期对配置标的发行 1d/7d 三档区间，供每周覆盖率核对。"""
        try:
            with self.db.lock:
                self.db.c.execute(
                    "CREATE TABLE IF NOT EXISTS model_intervals("
                    "ts_ms INTEGER, symbol TEXT, horizon_days INTEGER, level REAL,"
                    " low REAL, high REAL, price0 REAL)")
            now_ms = int(time.time() * 1000)
            rows = []
            for sym in (getattr(self, "symbols", None) or ["BTCUSDT", "ETHUSDT"]):
                bars = (getattr(self, "histd", {}) or {}).get(sym) or []
                closes = [b[4] for b in bars if b]
                if len(closes) < 60:
                    continue
                vol_d = fc_model_mod.ewma_vol(fc_model_mod.log_returns(closes))
                price = closes[-1]
                for hz, periods in ((1, 1), (7, 7)):
                    for level, z in ((0.5, 0.67), (0.8, 1.28), (0.95, 1.96)):
                        lo, hi = fc_model_mod.price_interval(price, vol_d, periods, z)
                        rows.append((now_ms, sym, hz, level, lo, hi, price))
            if rows:
                with self.db.lock:
                    self.db.c.executemany(
                        "INSERT INTO model_intervals VALUES(?,?,?,?,?,?,?)", rows)
        except Exception:
            pass

    def _public_ledger(self):
        st = getattr(self, "_public_obj", None)
        if st is None:
            st = self._public_obj = pub_mod.PublicLedger(self.db)
        return st

    def _maybe_collect_public(self):
        """公开数据每日采集（阶段 8 子项 1 记账）：到期才在后台线程跑，失败只记状态。"""
        try:
            led = self._public_ledger()
            if not any(led.due(src) for src in ("defillama", "fred", "etf_flows")):
                return
            if getattr(self, "_pub_collecting", False):
                return
            self._pub_collecting = True

            def _run():
                try:
                    res = pub_mod.collect_all(led, os.environ.get("TB_SOSO_KEY", ""))
                    logging.info("public collect: %s", res)
                except Exception as e:
                    logging.warning("public collect failed: %s", e)
                finally:
                    self._pub_collecting = False

            threading.Thread(target=_run, daemon=True, name="public-collect").start()
        except Exception:
            pass

    def _event_store(self):
        """核心模型市场事件库（market_events.db）：新闻推送时落盘统一事件。"""
        st = getattr(self, "_event_store_obj", None)
        if st is None:
            d = getattr(self, "dir", None)
            if not d:
                return None
            st = self._event_store_obj = fc_model_mod.EventStore(str(Path(d) / "market_events.db"))
        return st

    def _whale_history(self):
        """巨鲸历史台账（design/impl/fc_whale_history.py 接入）。无 dir 的桩引擎返回 None。"""
        h = getattr(self, "_whale_hist_obj", None)
        if h is None:
            d = getattr(self, "dir", None)
            if not d:
                return None
            h = self._whale_hist_obj = WhaleHistory(str(Path(d) / "whale_history.db"))
        return h

    def _whale_hist_backfill(self):
        """回填现有五只巨鲸档案（join 时间取关注配置 joined_at）并落首个快照。"""
        try:
            hist = self._whale_history()
            if hist is None:
                return
            for item in self.watchlist.list():
                addr = item.get("address")
                if not addr:
                    continue
                row = hist.db.execute("SELECT 1 FROM whale_profile WHERE address=?", (addr,)).fetchone()
                if not row:
                    hist.join(addr, item.get("label") or addr, item.get("move_threshold_usd"),
                              ts=int(item.get("joined_at") or time.time()))
                try:
                    snap = self.watchlist.get(addr).get_snapshot()
                except Exception:
                    snap = {}
                if snap.get("ok") and snap.get("account_value") is not None:
                    hist.snapshot(addr, snap.get("account_value"),
                                  sum(p.get("upnl") or 0 for p in snap.get("positions", [])),
                                  snap.get("margin_used"), ts=int(time.time() // 3600 * 3600))
        except Exception:
            pass

    def _hist_dedup(self, addr, kind, coin, side, qty, price, realized, note, ts) -> bool:
        """台账去重：同一笔成交在近 2 小时内重复检测到就丢弃，返回 True 表示「已记过」。

        真 bug（块2）：事件 `ts` 曾用 `time.time()`/开仓时间，接口抖动时同一笔平仓每 20s 被当成新事件，
        同一笔「巨鲸3号 平仓 SOL」一天落盘 100+ 次并逐条推送。判重必须看交易本身（地址+动作+币种+方向+
        数量+价格+价格依据），时间只作 2 小时近邻窗——数字每次检测都一样，窗口内重复即同一笔。
        """
        try:
            hist = self._whale_history()
            if hist is None or not addr:
                return False
            rows = hist.db.execute(
                "SELECT price, realized_pnl FROM whale_event WHERE address=? AND kind=? AND coin=? AND side=? "
                "AND abs(qty-?)<1e-6 AND ts>=? ORDER BY id DESC LIMIT 5",
                (addr, kind, coin, side, abs(float(qty or 0)), int(ts) - 7200)).fetchall()
            for _px, _rp in rows:
                if price is not None and abs(float(_px or 0) - float(price)) > 1e-6:
                    continue
                if realized is None or _rp is None or abs(float(_rp) - float(realized)) < 0.01:
                    return True
            return False
        except Exception:
            return False

    def _hist_record_event(self, event, addr):
        """仓位事件进台账流水（门控只管推送，不管记账）。"""
        try:
            hist = self._whale_history()
            kind = self._FC_KIND.get(event.get("kind") or "")
            if hist is None or not kind or not addr:
                return
            if event.get("side") in ("多", "空"):
                side = "long" if event["side"] == "多" else "short"
            else:
                side = "long" if float(event.get("prev_szi") or 0) > 0 else "short"
            est = False
            price = event.get("entry_px")
            realized = None
            if kind in ("close", "reduce"):
                price = event.get("close_px") or event.get("prev_entry_px") or price
                realized = event.get("pnl_est")
                est = event.get("pnl_basis") not in ("fills_close",)
            qty = abs(float(event.get("delta_szi") or 0))
            ts = int(event.get("trade_ms") or 0) or int(event.get("ts") or time.time())
            if self._hist_dedup(addr, kind, event.get("coin") or "", side, qty, price, realized, "", ts):
                return  # 同一笔成交已记过（接口抖动重复检测）：不重复记账
            hist.record_event(addr, kind, event.get("coin") or "", side, qty, price,
                              estimated=est, realized_pnl=realized,
                              note=f"事件后仓位 {event.get('szi')}", ts=ts)
        except Exception:
            pass

    def _fc_whale_text(self, event, w):
        """用 fc_digest.format_whale_change 组装巨鲸变动汇报；动词无映射返回 None 走旧路径。"""
        e2 = self._fc_whale_event_dict(event, w)
        return fc_format_whale_change(e2) if e2 is not None else None

    def _fc_whale_event_dict(self, event, w):
        kind = self._FC_KIND.get(event.get("kind") or "")
        if not kind:
            return None
        coin = event.get("coin") or ""
        coin_cn = self._fc_coin_cn(coin)
        if event.get("side") in ("多", "空"):
            side = "long" if event["side"] == "多" else "short"
        else:
            side = "long" if float(event.get("prev_szi") or 0) > 0 else "short"
        positions = []
        snap_pos = {}
        if w is not None:
            try:
                positions = w.get_snapshot().get("positions", []) or []
            except Exception:
                positions = []
            snap_pos = next((pp for pp in positions if pp.get("coin") == coin), {})
        e2 = {"whale": event.get("label") or "巨鲸", "kind": kind, "coin": coin_cn, "side": side,
              "qty": abs(float(event.get("delta_szi") or 0)), "notional": event.get("delta_usd"),
              "entry_px": None, "entry_time": None, "exit_px": None,
              "realized_pnl": None, "floating_pnl": None, "estimated": False, "now": None}
        tstr = time.strftime("%m月%d日 %H:%M", time.localtime(event.get("ts") or time.time()))
        if kind in ("close", "reduce"):
            e2["entry_px"] = event.get("prev_entry_px")
            e2["exit_px"] = event.get("close_px")
            e2["realized_pnl"] = event.get("pnl_est")
            e2["estimated"] = event.get("pnl_basis") not in ("fills_close",)
        elif kind == "reverse":
            e2["entry_px"] = snap_pos.get("open_avg_px") or snap_pos.get("entry_px")
            e2["entry_time"] = tstr
            e2["realized_pnl"] = event.get("pnl_est")
            e2["estimated"] = event.get("pnl_basis") not in ("fills_close",)
        else:
            e2["entry_px"] = event.get("entry_px") or snap_pos.get("open_avg_px") or snap_pos.get("entry_px")
            e2["entry_time"] = tstr
            e2["floating_pnl"] = event.get("upnl")
        if kind == "add":
            cnt = 0
            hist = self._whale_history()
            if hist is not None and event.get("address"):
                try:
                    cnt = hist.db.execute("SELECT COUNT(*) FROM whale_event WHERE address=? AND coin=? AND kind='add'",
                                          (event["address"], coin)).fetchone()[0]
                except Exception:
                    cnt = 0
            e2["add_count"] = cnt + 1
            e2["total_qty"] = abs(float(event.get("szi") or 0))
            e2["avg_px"] = snap_pos.get("open_avg_px") or snap_pos.get("entry_px") or e2["entry_px"]
        _ev_szi = float(event.get("szi") or 0)
        if kind in ("open", "add"):
            # impl 以 realized_pnl 缺失时才回退读 floating_pnl：开仓/加仓不设 realized 键，浮盈亏才显示
            e2.pop("realized_pnl", None)
        if positions:
            _sorted = sorted(positions, key=lambda x: -(x.get("notional") or 0))
            _top = _sorted[:2]
            if _ev_szi and not any(pp.get("coin") == coin for pp in _top):
                _top = [{"coin": coin, "side": "多" if _ev_szi > 0 else "空"}] + _top[:1]
            top = "、".join(f"{self._fc_coin_cn(pp.get('coin', ''))}{'做多' if pp.get('side') == '多' else '做空'}单" for pp in _top)
            e2["now"] = f"{top}" + (f"等 {len(positions)} 条仓位" if len(positions) > 2 else f"共 {len(positions)} 条仓位")
        elif _ev_szi:
            # 快照暂缺时以事件仓位为准（标题动词与现状必须自洽）
            _q = abs(_ev_szi)
            _qs = f"{_q:,.0f}" if _q >= 1000 else (f"{_q:,.4f}".rstrip("0").rstrip(".") or "0")
            e2["now"] = f"{coin_cn}{'做多' if _ev_szi > 0 else '做空'} {_qs} 个"
        else:
            e2["now"] = "已无持仓"
        return e2

    def _fc_hourly_text(self):
        """整点汇报（第三版模板）：喂真实数据给 fc_digest.format_hourly，并落巨鲸小时快照。"""
        import math as _m
        with self.lock:
            prices = dict(self.prices)
            pred = dict(getattr(self, "pred", {}) or {})
            hist5 = {k: list(v) for k, v in (getattr(self, "hist5", {}) or {}).items()}
            stock_q = dict(getattr(self, "stock_q", {}) or {})
        now = time.time()
        coin_cn_map = self._FC_COIN
        assets = []
        for sym in SYMBOLS:
            p = prices.get(sym) or {}
            price = p.get("price")
            if price is None:
                continue
            hour_pct = hour_from = None
            target = now * 1000 - 3600_000
            cand = None
            for b in hist5.get(sym) or []:
                if b and b[0] <= target:
                    cand = b
                else:
                    break
            if cand and cand[4]:
                hour_from = float(cand[4])
                hour_pct = (price / hour_from - 1) * 100
            grid = 1000 if price >= 10000 else 100
            above = _m.ceil(price / grid) * grid
            below = _m.floor(price / grid) * grid
            levels = [f"上方 {above:,.0f}（差 {(above / price - 1) * 100:.1f}%）",
                      f"下方 {below:,.0f}（差 {(1 - below / price) * 100:.1f}%）"]
            assets.append({"name": coin_cn_map.get(NAMES.get(sym, ""), NAMES.get(sym, sym.replace("USDT", ""))),
                           "price": price, "day_pct": p.get("chg_pct"),
                           "hour_pct": hour_pct, "hour_from": hour_from, "levels": levels})
        parts = []
        counts = {}
        try:
            import sqlite3 as _sq
            db = _sq.connect(str(Path(self.dir) / "history.db"))
            counts = {t: c for t, c in db.execute("SELECT type, COUNT(*) FROM alert_events WHERE ts>? GROUP BY type", (now - 3600,)).fetchall()}
            db.close()
        except Exception:
            counts = {}
        if counts.get("fast_move") or counts.get("dip"):
            parts.append("过去 1 小时有急涨急跌。")
        if counts.get("news"):
            parts.append("有重要快讯。")
        if counts.get("whale"):
            parts.append(f"巨鲸有 {counts['whale']} 次异动。")
        _cline = self._chain_digest_line(True) if hasattr(self, "chain") else None
        if _cline:
            parts.append(_cline.replace("• 🔗 ", ""))
        try:
            deg = self.own_health_snapshot().get("degraded") or []
        except Exception:
            deg = []
        if deg:
            parts.append("数据异常：" + "；".join(d.get("text", "") for d in deg) + "。")
        situation = " ".join(parts) or "盘面平稳，没有急涨急跌，也没有重大新闻。"

        def _outlook_line(key):
            v = pred.get(key) or {}
            d = v.get("dir") or 0
            word = "偏向看多" if d > 0 else "偏向看空" if d < 0 else "先观望"
            hits = v.get("calib_hit")
            if hits is None:
                return f"{word}，把握不大"
            return f"{word}，把握不大（过去十次大约对{max(0, min(10, round(hits * 10)))}次，跟抛硬币差不多）"

        first_short = NAMES.get(SYMBOLS[0], "BTC") if SYMBOLS else "BTC"
        cur_dirs = {sk: (pred.get(sk) or {}).get("dir") or 0
                    for sk in ("BTC_short", "ETH_short", "BTC_long", "ETH_long")}
        outlook = {"hour": _outlook_line(first_short + "_short"), "long": "方向看不准，只能当参考"}
        prev_dirs = getattr(self, "_prev_pred_dirs", {}) or {}
        change = None
        for sk, lbl in ((first_short + "_short", "1 小时"), (first_short + "_long", "15 天")):
            if prev_dirs and cur_dirs.get(sk) != prev_dirs.get(sk):
                a = "看多" if (prev_dirs.get(sk) or 0) > 0 else "看空" if (prev_dirs.get(sk) or 0) < 0 else "观望"
                b = "看多" if cur_dirs.get(sk, 0) > 0 else "看空" if cur_dirs.get(sk, 0) < 0 else "观望"
                change = f"{lbl}判断从{a}转{b}"
                break
        if change:
            outlook["change"] = change
        outlook["advice"] = "轻仓观望，别追单"
        account = None
        try:
            W = (self.my_accounts().get("wallet") or {})
            if W.get("pnl") is not None:
                account = {"pnl": W["pnl"], "pnl_prev": getattr(self, "_pnl_prev_hour", None),
                           "warn": self._risk_note(True)}
        except Exception:
            account = None
        whales = []
        hist = self._whale_history()
        for item in (self.watchlist.list() if hasattr(self, "watchlist") else []):
            addr = item.get("address") or ""
            label = item.get("label") or addr
            snap = {}
            try:
                snap = self.watchlist.get(addr).get_snapshot()
            except Exception:
                snap = {}
            positions = snap.get("positions", []) or []
            # 快照未就绪（重启后首轮采集未完成 / 拉取失败 / get 不到实例）≠ 真空仓：
            # ok 非 True 时标 unavailable，模板只报「持仓数据获取中」，禁止误报「没有持仓」
            # （2026-12-14 08:00 整点恰在重启后 5 秒发出，1/2/3/4/5/7 全被误报没持仓即此因）。
            snap_unavailable = not snap.get("ok")
            pnl_sum = sum(pp.get("upnl") or 0 for pp in positions)
            pnl_prev = None
            action = None
            if hist is not None:
                try:
                    r = hist.db.execute("SELECT floating_pnl FROM whale_snapshot WHERE address=? ORDER BY ts DESC LIMIT 1", (addr,)).fetchone()
                    pnl_prev = r[0] if r else None
                    ev = hist.db.execute("SELECT kind, coin, side FROM whale_event WHERE address=? AND ts>? ORDER BY ts DESC LIMIT 1", (addr, now - 3600)).fetchone()
                    if ev:
                        vb = {"open": "开仓了", "add": "加仓了", "reduce": "减仓了", "close": "平仓了", "reverse": "反转了"}.get(ev[0], "")
                        action = f"{vb}{self._fc_coin_cn(ev[1] or '')}" + (f"{'做多' if ev[2] == 'long' else '做空'}单" if ev[0] != "reverse" else "仓位")
                except Exception:
                    pass
            if not positions:
                whales.append({"name": label, "positions": [], "summary": "", "pnl": None, "pnl_prev": None, "action": action,
                               "unavailable": snap_unavailable})
            else:
                if len(positions) == 1:
                    p0 = positions[0]
                    summary = f"持仓{'做多' if p0.get('side') == '多' else '做空'}{self._fc_coin_cn(p0.get('coin', ''))}"
                else:
                    summary = f"{len(positions)} 条仓位"
                whales.append({"name": label, "positions": positions, "summary": summary,
                               "pnl": pnl_sum, "pnl_prev": pnl_prev, "action": action,
                               "unavailable": snap_unavailable})
            if hist is not None and snap.get("ok") and snap.get("account_value") is not None:
                try:
                    hist.snapshot(addr, snap.get("account_value"), pnl_sum, snap.get("margin_used"),
                                  ts=int(now // 3600 * 3600))
                except Exception:
                    pass
        stocks = None
        sq = [(s2, q.get("chg_pct")) for s2, q in stock_q.items() if q.get("chg_pct") is not None]
        if sq:
            best = max(sq, key=lambda x: x[1])
            worst = min(sq, key=lambda x: x[1])
            stocks = {"best": f"{best[0]} {best[1]:+.1f}%", "worst": f"{worst[0]} {worst[1]:+.1f}%"}
        analysis = None
        if assets:
            a0 = assets[0]
            analysis = f"今天整体{'在涨' if (a0.get('day_pct') or 0) >= 0 else '在跌'}，短线{'偏强' if cur_dirs.get(first_short + '_short', 0) > 0 else '偏弱' if cur_dirs.get(first_short + '_short', 0) < 0 else '没方向'}。"
        data = {"time": time.strftime("%m月%d日 %H:%M", time.localtime(now)), "assets": assets,
                "analysis": analysis, "situation": situation, "outlook": outlook,
                "account": account, "whales": whales, "stocks": stocks}
        text = None
        _pmap = {a["name"]: a for a in assets}
        if "比特币" in _pmap and "以太坊" in _pmap:
            # 第四版模板（design/impl format_hourly_v4）：价格两行/分析/近期通知/展望/巨鲸/股票涨幅降幅
            _up = sorted([x for x in sq if x[1] >= 1], key=lambda x: -x[1])[:3]
            _down = sorted([x for x in sq if x[1] <= -1], key=lambda x: x[1])[:3]
            _day_abs = abs((_pmap["比特币"].get("day_pct") or 0))
            _opener = ("森林里今天刮大风，感觉要变天了，先稳住。" if _day_abs >= 6 else
                       "森林里今天风大，吹得树都摇晃。" if _day_abs >= 3 else
                       "森林里今天有点风，树叶沙沙响。" if _day_abs >= 1 else
                       "森林里今天风很小，湖面都没有波纹。")
            _d4 = {"date": data["time"], "opener": _opener, "btc": _pmap["比特币"]["price"], "eth": _pmap["以太坊"]["price"],
                   "analysis": analysis, "notices": parts,
                   "market_clock": fc_market_clock(now),
                   "outlook_1h": outlook["hour"], "outlook_15d": outlook["long"],
                   "advice": (f"{change}，轻仓观望，别追单" if change else "轻仓观望，别追单"),
                   "whales": [{"label": w["name"], "positions": (w.get("summary") or "") if w.get("positions") else "",
                               "floating": w.get("pnl") or 0, "prev_floating": w.get("pnl_prev"),
                               "unavailable": bool(w.get("unavailable")),
                               "pos_items": w.get("positions") or [],
                               "action": w.get("action")} for w in whales],
                   "stocks_up": "、".join(f"{s2} {c2:+.1f}%" for s2, c2 in _up),
                   "stocks_down": "、".join(f"{s2} {c2:+.1f}%" for s2, c2 in _down)}
            text = fc_format_hourly_v4(_d4)
        if text is None:
            text = fc_format_hourly(data)
        self._prev_pred_dirs = cur_dirs
        if account is not None:
            self._pnl_prev_hour = account["pnl"]
        return text

    def _flush_whale_batch(self, addr):
        """窗口到期冲刷：缓冲多笔合并一条电报+一条邮件；单笔走原单条模板。

        防重复（julian 2026-12-13）：①取批在锁内一次完成，重复冲刷自然为空批；
        ②发送前重查门控，被静默/确认的事件不因缓冲绕过；③冲刷时刻随缓冲区一起落盘，
        重启后按 flushed_ts 判断是否仍在窗口内，不补发已过期旧批。
        窗口口径：每地址每 WHALE_BATCH_WINDOW_SEC 最多一封（电报+邮件各一），不考虑首笔是否 critical。
        """
        buf = getattr(self, "_whale_batch_buf", None)
        if not buf:
            return
        with self._whale_batch_lock:
            _all = buf.pop(addr, []) or []
            items = []
            for it in _all:
                if self._alert_suppression("whale", it["wkey"], it["wdir"],
                                           abs(float((it.get("event") or {}).get("delta_usd") or 0)) >= 250_000):
                    continue  # 落到冲刷时仍被抑制的事件只记账不推送
                items.append(it)
            if not items:
                self._whale_buf_save()
                return
            self._whale_last_flush = getattr(self, "_whale_last_flush", {}) or {}
            # 冲刷时刻必须用本机当前时间：用「最后一条事件的成交时间」会让后续窗口判断恒为已满，
            # 每笔新事件都立即冲刷成单条（同一天出现上百条 30 分钟窗口内的消息即此因）。
            self._whale_last_flush[addr] = time.time()
            _fdmap = getattr(self, "_whale_flushed_dedup", None)
            if _fdmap is None:
                _fdmap = self._whale_flushed_dedup = {}
            _fdmap[addr] = [tuple(it["dedup"]) for it in items]  # 已发批去重表：重启后重投同一事件不再补发
            self._whale_buf_save()
        first = items[0]["event"]
        try:
            w, _a = self._whale_for_event(first)
        except Exception:
            w = None
        label = first.get("label") or "巨鲸"
        win_min = next((m for m in (10, 30, 60) if WHALE_BATCH_WINDOW_SEC <= m * 60), 30)  # 展示档位：默认 30 分钟
        if len(items) == 1:
            text = items[0]["text"]
            subject = f"🐋 {label}异动 · {first.get('kind', '')}"
        else:
            text = fc_format_whale_batch(label, [it["change"] for it in items], window_min=win_min)
            subject = f"🐋 {label} · {win_min}分钟内 {len(items)} 笔操作"
        send_tg = w.notify_tg if w else True
        send_email = w.notify_email if w else True
        _imp = "critical" if any(abs(float((it.get("event") or {}).get("delta_usd") or 0)) >= 250_000 for it in items) else "normal"
        if _imp != "critical" and self._in_quiet_hours():  # 免打扰：非重要的巨鲸合并只在白天推，夜间只落盘
            self._record_alert_event("whale", f"{label}:batch", None, text[:120],
                                     symbol=first.get("coin"), price=None,
                                     channels="importance:normal;suppressed:quiet_hours")
            return
        try:
            if send_tg:
                self.notify.send(text, email=False)  # 邮件只走下方直发，队列不再重复发（修重复邮件）
        except Exception:
            pass
        email_attempted = False
        try:
            _allowed = self.notify._email_allowed_now()
        except Exception:
            _allowed = False
        if send_email and _allowed:
            email_attempted = True
            self._send_email(text, subject=subject)
        channels = f"importance:{_imp};" + ",".join([
            "telegram:queued" if send_tg else "telegram:disabled_by_config",
            "email:attempted_resend_direct" if email_attempted
            else "email:suppressed_dnd" if send_email else "email:disabled_by_config"])
        self._record_alert_event("whale", items[0]["wkey"], items[0]["wdir"], text,
                                 symbol=first.get("coin"), price=None, channels=channels)

    def _on_whale_event(self, event: dict) -> None:
        """巨鲸异动：根据地址配置决定是否发电报/邮件；邮件在免打扰时段全静默。"""
        w, addr = self._whale_for_event(event)
        self._hist_record_event(event, addr)
        _e2 = None
        try:
            _e2 = self._fc_whale_event_dict(event, w)
            text = fc_format_whale_change(_e2) if _e2 is not None else format_event(event)
        except Exception:
            text = format_event(event)
        send_tg = w.notify_tg if w else True
        send_email = w.notify_email if w else True
        wkey = f"{event.get('label','')}:{event.get('kind','')}:{event.get('coin','')}"  # 事件无 address 字段，用标签+类型+币种作中心键
        wdir = _event_direction(event.get("side"))
        wcrit = abs(float(event.get("delta_usd") or 0)) >= 250_000
        wimp = "critical" if wcrit else "normal"
        if not _alert_type_enabled("whale", getattr(self, "dir", None)):
            self._record_alert_event("whale", wkey, wdir, text, symbol=event.get("coin"),
                                     channels=f"importance:{wimp};suppressed:disabled_by_config")
            return
        reason = self._alert_suppression("whale", wkey, wdir, wcrit)
        if reason:  # 子项 2 门控：抑制推送但仍落盘
            self._record_alert_event("whale", wkey, wdir, text, symbol=event.get("coin"),
                                     channels=f"importance:{wimp};suppressed:{reason}")
            return
        if True:
            # 30 分钟窗口聚合（julian 2026-12-13 定版）：所有事件同地址合并一条，去重同币种/动词/数量/秒时间戳
            _verb_cn = {"新开仓": "开仓", "开仓": "开仓", "加仓": "加仓", "减仓": "减仓", "平仓": "平仓", "方向反转": "反转"}
            _side_cn = "做多" if (event.get("side") == "多" or (event.get("side") not in ("多", "空") and float(event.get("prev_szi") or 0) > 0)) else "做空"
            _change = {"verb": _verb_cn.get(event.get("kind") or "", event.get("kind") or "变动"),
                       "coin": event.get("coin") or "", "side": _side_cn,
                       "qty": abs(float(event.get("delta_szi") or 0)),
                       "usd": abs(float(event.get("delta_usd") or 0)),
                       "price": event.get("close_px") or event.get("entry_px"), "e": _e2}
            _dedup = (event.get("kind", ""), event.get("coin", ""),
                      round(float(event.get("delta_szi") or 0), 6),
                      int(event.get("trade_ms") or float(event.get("ts") or time.time())))
            _ib = getattr(self, "_whale_imm_dedup", None)
            if _ib is None:  # 桩（Engine.__new__）不经过 __init__/缓冲加载：就地建空表
                _ib = self._whale_imm_dedup = {}
            if len(_ib) > 2000:
                _ib.clear()
            _idk = (addr, _dedup)
            if _idk in _ib:  # 同一笔成交反复被检测到（接口抖动/时间漂移重新算出新 ts）：不重推、不重记账
                return
            _ib[_idk] = time.time()
            _buf = self._whale_buf()
            with self._whale_batch_lock:
                _items = _buf.setdefault(addr, [])
                _flushed = (getattr(self, "_whale_flushed_dedup", {}) or {}).get(addr) or []
                if any(tuple(it["dedup"]) == _dedup for it in _items) or _dedup in _flushed:
                    return  # 同一事件重复投递（含重启后重投已冲刷批）：台账已记，推送去重
                _items.append({"event": clean(event), "text": text, "change": clean(_change),
                               "wkey": wkey, "wdir": wdir, "dedup": list(_dedup),
                               "queued_ts": time.time()})  # 入缓冲时刻：重启后据此判断是否过期
                self._whale_buf_save()  # 缓冲随每笔落盘：进程重启不丢、也不重复补发
                _first = len(_items) == 1
            _last_flush = self._whale_last_flush_of(addr)
            if wcrit and _first and time.time() - _last_flush >= WHALE_BATCH_WINDOW_SEC:
                self._flush_whale_batch(addr)  # 孤立重要事件：窗口外立即发出
            elif _first:
                _tmr = threading.Timer(WHALE_BATCH_WINDOW_SEC, self._flush_whale_batch, args=(addr,))
                _tmr.daemon = True
                _tmr.start()
            return

    def _on_chain_event(self, event: dict) -> None:
        """链上变动（噪音1）：营业时段发邮件 + 电报；夜间邮件静默。"""
        try:
            _usd = abs(float(event.get("usd_at") or 0))
            _asset = self._FC_COIN.get(event.get("asset") or "", event.get("asset") or "")
            _amt = event.get("amount")
            _usd_s = f"约 {_usd / 10000:,.0f} 万美元" if _usd >= 10000 else f"约 {_usd:,.0f} 美元" if _usd > 0 else "金额未知"
            _amt_s = f"{float(_amt):,.4f}".rstrip("0").rstrip(".") if _amt is not None else "未知数量"
            _rows = [f"{event.get('label') or '巨鲸地址'}{'转出' if event.get('dir') == 'out' else '转入'} {_amt_s} 个{_asset}（{_usd_s}）",
                     "去向未知；如果进交易所，可能准备卖出" if event.get("dir") == "out" else "来源未知；留意后续是否进交易所"]
            text = fc_format_alert("chain", "大额转账", _rows)
        except Exception:
            text = format_chain_event(event, DIGEST_LANG != "en")
        ckey = f"chain:{event.get('label','')}:{event.get('addr','')}"
        try:
            _es = self._event_store()
            _imp = 3 if _usd >= 1000000 else 2 if _usd >= 250000 else 1
            _es.add(f"{event.get('label') or '巨鲸地址'}{'转出' if event.get('dir') == 'out' else '转入'} {_amt_s} 个{_asset}（{_usd_s}）",
                    category="chain", direction="unknown",
                    symbols=event.get("asset") or "", source="chainwatch",
                    importance=_imp)
        except Exception:
            pass
        cusd = abs(float(event.get("usd_at") or 0))
        ccrit = cusd >= CHAIN_PUSH_MIN_USD
        cimp = "critical" if ccrit else "normal"
        # 排队项决策：噪音标签只落盘不推送；低于金额门槛只落盘不推送（均在告警中心门控之前，仍落 alert_events）
        if "噪音" in str(event.get("label") or ""):
            self._record_alert_event("chain", ckey, None, text, symbol=event.get("asset"),
                                     channels=f"importance:{cimp};suppressed:noise_label")
            return
        if cusd < CHAIN_PUSH_MIN_USD:
            self._record_alert_event("chain", ckey, None, text, symbol=event.get("asset"),
                                     channels=f"importance:{cimp};suppressed:below_threshold")
            return
        if not _alert_type_enabled("chain", getattr(self, "dir", None)):
            self._record_alert_event("chain", ckey, None, text, symbol=event.get("asset"),
                                     channels=f"importance:{cimp};suppressed:disabled_by_config")
            return
        reason = self._alert_suppression("chain", ckey, None, ccrit)
        if reason:  # 子项 2 门控：抑制推送但仍落盘
            self._record_alert_event("chain", ckey, None, text, symbol=event.get("asset"),
                                     channels=f"importance:{cimp};suppressed:{reason}")
            return
        try:
            self.notify.send(text)   # 电报全天；邮件由 send 内部按静默规则拦截
        except Exception:
            pass
        email_attempted = False
        if self.notify._email_allowed_now(False):
            email_attempted = True
            self._send_email(text, subject=f"🔗 链上变动 · {event.get('label','')}")
        channels = f"importance:{cimp};" + ("telegram:queued,email:attempted_resend_direct" if email_attempted
                    else "telegram:queued,email:suppressed_dnd")
        self._record_alert_event("chain", ckey,
                                 None, text, symbol=event.get("asset"), price=None, channels=channels)

    def _send_email(self, text: str, subject: str = "Forest Clock 通知") -> bool | None:
        """经 Resend HTTPS API 发邮件（配置在 ~/.forest-clock/resend.env，不进仓库）。

        返回 True=已受理、False=未配置（缺 key/收件人）、None=已请求但失败（异常已吞、不抛出）。
        """
        if os.environ.get("TB_TEST_MODE") == "1":
            # 测试/隔离模式：邮件不真发 Resend，只标记为测试抑制，保邮件额度
            return True
        import json as _json
        import urllib.request as _ur
        cfg = {}
        try:
            for line in (Path.home() / ".forest-clock" / "resend.env").read_text(encoding="utf-8").splitlines():
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    cfg[k.strip()] = v.strip()
        except OSError:
            return False
        key = cfg.get("RESEND_API_KEY", "")
        if not key:
            return False
        body = _json.dumps({
            "from": cfg.get("RESEND_FROM", "onboarding@resend.dev"),
            "to": [cfg.get("RESEND_TO", "")], "subject": subject, "text": text[:5000],
        }).encode()
        req = _ur.Request("https://api.resend.com/emails", data=body, method="POST",
                          headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                   "User-Agent": "ForestClock/1.0 (+dashboard)"})
        try:
            _ur.urlopen(req, timeout=20).read()
            return True
        except Exception:
            return None

    def _risk_note(self, zh: bool = True) -> str | None:
        """全线低信度 或 短长线方向冲突时，返回一行风控建议；否则 None。"""
        levels, dirs = [], {}
        _names = [NAMES[s] for s in SYMBOLS]
        for hz in ("short", "long"):
            for n in _names:
                v = self.pred.get(f"{n}_{hz}")
                if not v:
                    continue
                levels.append(credibility(self.models[v["k"]].st_wf())["level"])
                dirs.setdefault(hz, {})[n] = v["dir"]
        if levels and all(l == "low" for l in levels):
            return ("当前全线低信度，建议轻仓观望，避免重仓追单。"
                    if zh else "All horizons low-confidence; consider light positions, avoid heavy chasing.")
        for n in _names:
            s, l = dirs.get("short", {}).get(n), dirs.get("long", {}).get(n)
            if s is not None and l is not None and s != 0 and l != 0 and s != l:
                return (f"{n} 短线与长线方向冲突，建议降低该标的仓位、等待信号一致。"
                        if zh else f"{n} short/long signals conflict; reduce exposure and wait for alignment.")
        return None

    def _chain_digest_line(self, zh: bool = True) -> str | None:
        """整点摘要链上一行：当日达门槛的大额变动汇总（噪音标签除外）；无则 None 不提。"""
        try:
            rows = self.chain.recent(200)
        except Exception:
            return None
        today_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        big = [r for r in rows if (r.get("ts") or 0) >= today_start
               and abs(float(r.get("usd_at") or 0)) >= CHAIN_PUSH_MIN_USD
               and "噪音" not in str(r.get("label") or "")]
        if not big:
            return None
        total = sum(abs(float(r.get("usd_at") or 0)) for r in big)
        return (f"• 🔗 链上大额变动今日 {len(big)} 笔，合计 ≈${total:,.0f}（明细见看板链上监控落盘）" if zh
                else f"• 🔗 Large on-chain moves today: {len(big)}, ≈${total:,.0f} total")

    def _position_lines(self, zh: bool = True) -> tuple[list[str], float]:
        return _acct_position_lines(self.pos, self.prices, zh, POS_STOP_LOSS_U, POS_TAKE_PROFIT_U)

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
            if n["sev"] == "高" and abs(n["impact"]) >= 30 or abs(n["impact"]) >= 50:
                if sent < 5:
                    sent += 1
                    self._alert_push("news", key,
                                     1 if n["impact"] > 0 else -1 if n["impact"] < 0 else 0,
                                     f"📰 [{'/'.join(n['tags'])}] 严重度{n['sev']} 影响分{n['impact']:+d}\n{n['title']}\n"
                                     f"来源：{'、'.join(n['src'])}\n{n['link']}",
                                     symbol="/".join(n["tags"]) or None, price=None,
                                     critical=abs(n["impact"]) >= 50)
                    try:
                        _es = self._event_store()
                        if _es is not None:
                            _es.add(n["title"], category="news",
                                    direction="up" if n["impact"] > 0 else "down" if n["impact"] < 0 else "unknown",
                                    symbols=",".join(n.get("tags") or []),
                                    source="、".join(n.get("src") or []), url=n.get("link") or "",
                                    price_at=(self.prices.get("BTCUSDT") or {}).get("price"), ts=int(n["ts"]))
                    except Exception:
                        pass

    # ---------- 后台线程 ----------
    def _news_loop(self, ev: threading.Event | None = None) -> None:
        ev = ev or threading.Event()
        while not self._stop.is_set():
            if self._loop_body_once(ev, self._news_once, NEWS_SEC):
                break

    def _news_once(self) -> None:
        try:
            self.news.refresh()
            try:
                self.news.refresh_stocks(self.stock_list())
            except Exception:
                pass
            self.news_alerts()
            try:
                _cache = Path(self.dir) / "news_cache.json"
                _safe = lambda its: [{k: v for k, v in (i or {}).items() if isinstance(v, (str, int, float, bool, list, type(None)))} for i in (its or [])]
                if self.news.items:
                    _cache.write_text(json.dumps({"ts": int(time.time()), "items": _safe(self.news.items)[:300],
                                                  "stock_items": _safe(self.news.stock_items)[:60]}, ensure_ascii=False), encoding="utf-8")
                elif _cache.exists():
                    _c = json.loads(_cache.read_text(encoding="utf-8"))
                    self.news.items = _c.get("items") or []
                    self.news.stock_items = _c.get("stock_items") or []
            except Exception:
                pass
            self.sethealth("news", True)
        except Exception as e:
            self.sethealth("news", False, f"{type(e).__name__}: {str(e)[:80]}")
            log(f"资讯刷新异常：{type(e).__name__}")

    def stock_list(self) -> list[str]:
        """当前关注股票列表（用户可增删；空则回退默认种子）。"""
        return _acct_normalize_stock_list((self.watch.get() or {}).get("list") or [], STOCKS_SEED)

    # ---------- 我的模拟账户（现货 + 合约，独立账户 / 逐仓 / 统一总资产） ----------

    def _px(self, sym: str):
        """现价优先取内存行情（tick 已刷新），缺失才打 Binance ticker —— 此前每次快照都发网络请求，是 /api/state 4.3s 的根因（阶段 7 第一验收修复）。"""
        try:
            pr = (getattr(self, "prices", {}) or {}).get(SYM.get(sym, sym))
            if pr and pr.get("price"):
                return float(pr["price"])
        except Exception:
            pass
        try:
            return float(self.bn.ticker(SYM[sym])["price"])
        except Exception:
            return None

    def my_accounts(self) -> dict:
        """委托 account.compute_accounts（阶段 1.3 抽取，纯计算）。"""
        return _acct_compute_accounts(self.mypos.get() or {}, self._px)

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
            if sym not in SHORT.values():
                return {"error": "仅支持已配置标的（" + " / ".join(SHORT.values()) + "）"}
            qty = float(body.get("qty") or 0)
            price = float(body.get("price") or 0) or (self._px(sym) or 0)
            side = 1 if int(body.get("side", 1)) >= 0 else -1
            lev = float(body.get("leverage") or 1)
            fee_rate = float(body.get("fee") if body.get("fee") is not None else a.get("fee", 0.0005))
        except (TypeError, ValueError):
            return {"error": "参数格式错误"}
        if action in ("lev", "stop"):
            pid = body.get("id")
            pos = next((p for p in a["positions"] if p.get("id") == pid), None)
            if pos is None:
                return {"error": "找不到该持仓"}
            if action == "lev":
                if acct != "futures":
                    return {"error": "仅合约持仓可改杠杆"}
                try:
                    newlev = float(body.get("leverage") or 0)
                except (TypeError, ValueError):
                    return {"error": "杠杆参数错误"}
                if not (1 <= newlev <= 125):
                    return {"error": "杠杆须在 1-125 之间"}
                _entry2 = float(pos.get("entry") or 0)
                _new_margin = float(pos.get("qty") or 0) * _entry2 / newlev
                _old_margin = float(pos.get("margin") or 0)
                if _new_margin - _old_margin > a.get("cash", 0) + 1e-9:
                    return {"error": "可用资金不足以降低杠杆（需补保证金）"}
                a["cash"] = a.get("cash", 0) - (_new_margin - _old_margin)
                pos["leverage"] = newlev
                pos["margin"] = _new_margin
            else:
                try:
                    _stop_v = float(body.get("stop") or 0)
                except (TypeError, ValueError):
                    return {"error": "止损价参数错误"}
                _px_now = float(body.get("price") or 0) or (self._px(sym) or 0)
                _pside2 = 1 if int(pos.get("side", 1)) >= 0 else -1
                if _stop_v <= 0 or (_pside2 > 0 and _px_now > 0 and _stop_v >= _px_now) or (_pside2 < 0 and _px_now > 0 and _stop_v <= _px_now):
                    return {"error": "止损价方向不对（多单止损须低于现价，空单须高于现价）"}
                pos["stop"] = _stop_v
            a["fee"] = fee_rate
            self.mypos.set(data)
            return {"ok": True}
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

    def _equity_loop(self, ev: threading.Event | None = None) -> None:
        """后台每 60s 记录一次总资产快照（供总资产曲线）。"""
        ev = ev or threading.Event()
        while not self._stop.is_set():
            if self._loop_body_once(ev, self._equity_once, 60):
                break

    def _equity_once(self) -> None:
        try:
            self.snapshot_equity()
            self.sethealth("equity", True)
        except Exception:
            self.sethealth("equity", False, "snapshot_equity 失败")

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

    def _stock_loop(self, ev: threading.Event | None = None) -> None:
        ev = ev or threading.Event()
        while not self._stop.is_set():
            if self._loop_body_once(ev, self._stock_once, 45):
                break

    def _stock_once(self) -> None:
        any_err = False
        for s in self.stock_list():
            try:
                d = self.yh.chart(s, "1d", ttl=45)
                price, prev = d["price"], d["prev"]
                with self.lock:
                    self.stock_q[s] = {"price": price, "prev": prev, "open_now": d["open_now"],
                                       "chg_pct": (price / prev - 1) * 100 if price and prev else None,
                                       "spark": [b[4] for b in d["bars"]][-80:], "ts": time.time(), "err": ""}
                if price:
                    self._stock_fast_alert(s, price)
            except Exception as e:
                any_err = True
                with self.lock:
                    self.stock_q.setdefault(s, {"price": None, "prev": None, "chg_pct": None, "spark": [], "open_now": False})
                    self.stock_q[s]["err"] = str(e)[:60]
            time.sleep(0.6)
        if any_err:
            self.sethealth("stocks", False, "部分股票抓取失败")
        else:
            self.sethealth("stocks", True)

    def _cycle_loop(self, ev: threading.Event | None = None) -> None:
        ev = ev or threading.Event()
        while not self._stop.is_set():
            t = time.time()
            interval = max(5.0, (t // CYCLE_SEC + 1) * CYCLE_SEC + 8 - t)
            if self._loop_body_once(ev, self._cycle_once, interval):
                break

    def _cycle_once(self) -> None:
        m = self._own_metrics()
        try:
            if not self.hist5:
                self.warm_up()
            if self.hist5:
                self.cycle()
                self.sethealth("cycle", True)
                m["collect_ok"] += 1
                m["collect_streak"] = 0
        except Exception as e:
            m["collect_err"] += 1
            m["collect_streak"] += 1
            self.sethealth("cycle", False, f"{type(e).__name__}: {str(e)[:80]}")
            log(f"预测周期异常：{type(e).__name__}: {str(e)[:100]}")
        try:
            self._check_own_health_alerts()
        except Exception:
            pass

    def run(self) -> None:
        try:
            self.warm_up()
        except Exception as e:
            self.seterr("warmup", str(e)[:80])
            self.sethealth("warmup", False, str(e)[:80])
            log(f"预热失败：{e}")
        else:
            self.sethealth("warmup", True)
        self.tick()
        self.sethealth("market_tick", True)
        threading.Thread(target=lambda: self._safe_snapshot_warm(), daemon=True).start()  # 预热快照缓存，首访不冷组装
        for fn, name in ((self._news_loop, "news"), (self._cycle_loop, "cycle"), (self._stock_loop, "stocks"), (self._digest_loop, "digest")):
            self._spawn(fn, name)  # 注册到线程注册表，带独立停止 Event
        self._spawn(self._equity_loop, "equity")
        # watchlist 在构造时已启动所有已关注地址的后台采集线程
        self.chain.start()   # 链上地址监控后台线程（stop() 时由 shutdown() 统一停止）
        while not self._stop.is_set():
            try:
                self.tick()
                self.sethealth("market_tick", True)
            except Exception as e:
                self.sethealth("market_tick", False, f"{type(e).__name__}: {str(e)[:80]}")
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
        rows = [("近 24 小时", tk["chg_pct"])]
        for lab, n in (("近一周", 7), ("近一个月", 30), ("近三个月", 90), ("近半年", 180)):
            rows.append((lab, pc(daily[-1 - n][1]) if len(daily) > n else None))
        rows.append(("今年以来", pc(ytd)))
        rows.append(("近一年", pc(daily[-366][1]) if len(daily) > 365 else None))
        rows.append(("近五年", pc(monthly[-61][1]) if len(monthly) > 60 else None))
        rows.append(("近十年", pc(monthly[-121][1]) if len(monthly) > 120 else None))
        rows.append(("成立以来", pc(monthly[0][1]) if monthly else None))
        out = [{"label": a, "pct": b} for a, b in rows]
        self.stats_cache[sym] = (time.time(), out)
        return out

    def _safe_snapshot_warm(self) -> None:
        try:
            self.snapshot()
        except Exception:
            pass

    def snapshot(self) -> dict:
        """快照缓存（阶段 7 第一验收：慢修复）：5s TTL 内直返缓存；过期时先返旧值并后台单飞刷新（stale-while-revalidate），冷启动才同步组装一次。ts 每次刷新为当前时刻。"""
        now = time.time()
        cache = getattr(self, "_snap_cache", None)
        if cache and now - cache[0] < 5:
            out = dict(cache[1]); out["ts"] = now; return out
        if cache:
            if not getattr(self, "_snap_refreshing", False):
                self._snap_refreshing = True

                def _refresh():
                    try:
                        payload = self._build_snapshot()
                    except Exception:
                        payload = None
                    finally:
                        self._snap_refreshing = False
                    if payload is not None:
                        self._snap_cache = (time.time(), payload)

                threading.Thread(target=_refresh, daemon=True).start()
            out = dict(cache[1]); out["ts"] = now; return out
        payload = self._build_snapshot()
        self._snap_cache = (time.time(), payload)
        out = dict(payload); out["ts"] = now; return out

    def _build_snapshot(self) -> dict:
        with self.lock:
            prices = {s: {k: v for k, v in p.items() if k != "bars"} for s, p in self.prices.items()}
            positions = []
            for k in KEYS:
                p, pr = self.pos[k], self.prices.get(self.pos[k]["sym"])
                price = pr["price"] if pr else p["entry"]
                trades = p["trades"]
                positions.append({
                    "key": k, "sym": p["sym"], "hz": p["hz"], "side": p["side"], "qty": p["qty"], "entry": p["entry"], "price": price,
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
                    base.update({**calib_annotation(v["p"], k.split("_")[1]),
                                 "p": v["p"], "p_cal": calibrate_p(v["p"]), "dir": v["dir"], "sig": v["sig"], "mu": v["mu"], "q10": v["q10"], "q90": v["q90"],
                                 "price0": v["price"], "t": v["t"], "m": v["m"], "H": v["H"], "ts": v["ts"],
                                 "members": [{"name": n, "p": pp, "w": w} for n, pp, w in zip(m.names, v["ps"], v["w"])]})
                preds[k] = base
            status_with_health = dict(self.status)
            status_with_health["health"] = {k: self._health_status_for(k, v) for k, v in self.status["health"].items()}
            ws = self.watchlist.all_snapshots()
            try:  # 台账小时快照：整点桶落盘（同小时覆盖，曲线不依赖整点汇报到达）
                _hist = self._whale_history()
                if _hist is not None:
                    _hb = int(time.time() // 3600 * 3600)
                    for _a in self.watchlist.list():
                        _sn = ws.get(_a.get("address") or "", {})
                        if _sn.get("ok") and _sn.get("account_value") is not None:
                            _hist.snapshot(_a["address"], _sn.get("account_value"),
                                           sum(pp.get("upnl") or 0 for pp in _sn.get("positions", [])),
                                           _sn.get("margin_used"), ts=_hb)
            except Exception:
                pass
            return clean({
                "ts": time.time(), "status": status_with_health, "prices": prices, "positions": positions, "preds": preds,
                "news": {"items": self.news.items[:30], "stock_items": self.news.stock_items[:30],
                         "highlights": self.news.highlights(), "sources": self.news.status},
                "stocks": {"list": self.stock_list(), "q": self.stock_q}, "telegram": self.notify.status(),
                "myacct": self.my_accounts(),
                "whale": {"addrs": self.watchlist.list(),
                          "snaps": ws,
                          "pnl": self.watchlist.pnl()},
                "chain": {"recent": self.chain.recent(30), "pnl": self.chain.pnl_summary()},
                "config": {"strict": STRICT, "cost_rt": COST_RT, "capital": CAPITAL, "edge_min": EDGE_MIN,
                           "symbols": list(SYMBOLS), "shorts": SHORT,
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

    def calibration_status(self) -> dict:
        """校准状态（子项 3）：live 已结算记录的实时分箱/Brier/命中率/覆盖率 + 冻结映射点（展示口径来源可查）。"""
        db = getattr(self, "db", None)
        rows = db.all("SELECT p,y,hit,cover FROM predictions WHERE resolved=1 AND src='live' AND p IS NOT NULL") if db else []
        bins = []
        for i in range(10):
            lo, hi = i / 10, (i + 1) / 10
            sel = [r for r in rows if lo <= (r["p"] or 0) < hi or (i == 9 and r["p"] == 1.0)]
            bins.append({
                "bucket": f"{lo:.1f}-{hi:.1f}", "n": len(sel),
                "mean_p": round(sum(r["p"] for r in sel) / len(sel), 4) if sel else None,
                "up_rate": round(sum(r["y"] or 0 for r in sel) / len(sel), 4) if sel else None,
            })
        hit_rows = [r for r in rows if r.get("hit") is not None]
        _last100 = [r for r in db.all("SELECT hit FROM predictions WHERE resolved=1 AND src='live' AND hit IS NOT NULL ORDER BY matures DESC LIMIT 100")] if db else []
        cov_rows = [r for r in rows if r.get("cover") is not None]
        return {
            "n_resolved_live": len(rows),
            "last100": {"n": len(_last100), "hit": sum(int(r["hit"]) for r in _last100)},
            "hit_rate": round(sum(r["hit"] for r in hit_rows) / len(hit_rows), 4) if hit_rows else None,
            "brier": round(sum((r["p"] - (r["y"] or 0)) ** 2 for r in rows) / len(rows), 4) if rows else None,
            "coverage": round(sum(r["cover"] for r in cov_rows) / len(cov_rows), 4) if cov_rows else None,
            "bins": bins,
            "mapping_points": CALIBRATION_POINTS,
            "mapping_source": "stage3 feedback cc2fa6e5 live bins; shrink k=20 to 0.5 + PAVA mono",
            "note": "校准概率仅用于看板/推送展示；开仓判定仍用原始 p。",
        }

    def _funding_rate(self, sym: str) -> float | None:
        """当前资金费率（Binance premiumIndex，只读），60s 缓存；失败返回过期缓存或 None（绝不抛错阻断面板）。"""
        cache = getattr(self, "_funding_cache", None)
        if cache is None:
            cache = self._funding_cache = {}
        ent = cache.get(sym)
        now = time.time()
        if ent and now - ent[0] < 60:
            return ent[1]
        try:
            client = getattr(self, "_funding_client", None)
            if client is None:
                # premiumIndex 在期货域（共享客户端默认现货域名会 404/403）
                client = self._funding_client = _BinancePublicClient(base_urls=("https://fapi.binance.com",))
            rate = float(client.get("/fapi/v1/premiumIndex", {"symbol": sym})["lastFundingRate"])
            cache[sym] = (now, rate)
            return rate
        except Exception:
            return ent[1] if ent else None

    def broker_panel(self) -> dict:
        """券商模拟盘只读同步（子项 4）：默认未配置禁用；配置后 GET 拉取、60s 缓存，失败回退上次成功并标 stale。"""
        url = (os.environ.get("TB_BROKER_SYNC_URL") or "").strip()
        token = (os.environ.get("TB_BROKER_SYNC_TOKEN") or "").strip() or None
        cache = getattr(self, "_broker_cache", None)
        if cache is None:
            cache = self._broker_cache = {}
        ent = cache.get("snap")
        now = time.time()
        if not url:
            return {"configured": False, "ok": False, "positions": [], "fetched_at": None,
                    "stale": True, "error": "未配置券商同步（TB_BROKER_SYNC_URL）",
                    "note": "只读同步未启用，不影响手动账户与模拟仓。"}
        if ent and now - ent[0] < 60:
            snap = dict(ent[1])
            snap["stale"] = now - (snap.get("fetched_at") or now) > 300
            return snap
        fresh = _broker_fetch(url, token)
        if fresh.get("ok"):
            cache["snap"] = (now, fresh)
            fresh["stale"] = False
            return fresh
        if ent:  # 拉取失败：回退上次成功快照并标 stale（不清空已有持仓镜像）
            snap = dict(ent[1])
            snap["stale"] = True
            snap["error"] = fresh.get("error")
            return snap
        fresh["stale"] = True
        return fresh

    def risk_panel(self) -> dict:
        """风险面板 10s 缓存（页面 15s 节流拉取，缓存命中免重复组装；as_of 允许 ≤10s 旧）。"""
        now = time.time()
        cache = getattr(self, "_risk_cache", None)
        if cache and now - cache[0] < 10:
            return cache[1]
        payload = self._build_risk_panel()
        self._risk_cache = (now, payload)
        return payload

    def _build_risk_panel(self) -> dict:
        """账户风险面板（子项 4，只读不下单）：策略模拟仓 + 手动账户的持仓/保证金/强平(止损)距离/资金费预估。

        数据来源与刷新：策略仓为内存状态（随预测周期 CYCLE_SEC 刷新）、手动账户读
        my_positions.json + 实时价格、资金费率为 Binance premiumIndex（缓存 60s）。
        stale 以 last_cycle 距今 >2 个周期判定；as_of 为组装时刻。
        """
        now = time.time()
        with self.lock:
            pos_copy = {k: dict(v) for k, v in self.pos.items()}
            prices = {s: dict(p) for s, p in self.prices.items()}
            last_cycle = self.status.get("last_cycle", 0) or 0
        rates = {sym: self._funding_rate(sym) for sym in SYMBOLS}
        sim = []
        for k in KEYS:
            p = pos_copy.get(k) or {}
            sym = p.get("sym") or SYM[k.split("_")[0]]
            price = (prices.get(sym) or {}).get("price") or p.get("entry") or 0
            side, qty, entry = p.get("side", 0), p.get("qty", 0.0), p.get("entry", 0.0)
            notional = qty * price
            upnl = side * qty * (price - entry) if side else 0.0
            stop = p.get("stop") or 0.0
            stop_dist = None
            if side and stop > 0 and price > 0:
                stop_dist = round(((price - stop) / price * 100) if side > 0 else ((stop - price) / price * 100), 4)
            rate = rates.get(sym)
            fund_est = round(side * notional * rate, 4) if (side and rate is not None) else None
            sim.append({
                "key": k, "sym": sym, "hz": p.get("hz"), "side": side, "qty": qty,
                "entry": entry, "price": price, "notional": round(notional, 4), "margin": round(notional, 4),
                "upnl": round(upnl, 4), "equity": round(self.equity(p, price), 4) if p else None,
                "stop": stop, "stop_distance_pct": stop_dist, "liq_distance_pct": None,
                "funding_rate": rate, "funding_est_8h": fund_est,
            })
        manual = self.my_accounts()
        manual_positions = []
        for acct in ("spot", "futures"):
            for mp in (manual.get(acct) or {}).get("positions") or []:
                liq = mp.get("liq")
                price = mp.get("price") or 0
                dist = round(abs(price - liq) / price * 100, 4) if liq and price else None
                rate = rates.get(SYM.get(mp.get("sym"), "")) if acct == "futures" else None
                fund_est = round(mp["side"] * (mp.get("value") or 0) * rate, 4) if rate is not None else None
                manual_positions.append({
                    "account": acct, "sym": mp.get("sym"), "side": mp.get("side"), "qty": mp.get("qty"),
                    "entry": mp.get("entry"), "price": price, "leverage": mp.get("leverage"),
                    "margin": mp.get("margin"), "liq": liq, "liq_distance_pct": dist,
                    "funding_rate": rate, "funding_est_8h": fund_est,
                })
        fund_vals = [x["funding_est_8h"] for x in sim + manual_positions if x["funding_est_8h"] is not None]
        stale_sec = round(now - last_cycle, 1) if last_cycle else None
        return {
            "as_of": datetime.fromtimestamp(now).isoformat(),
            "stale": stale_sec is None or stale_sec > 2 * CYCLE_SEC,
            "stale_sec": stale_sec,
            "last_cycle_ts": last_cycle,
            "sim_positions": sim,
            "manual_positions": manual_positions,
            "broker": self.broker_panel(),
            "manual": {
                "spot_equity": manual["spot"]["equity"], "futures_equity": manual["futures"]["equity"],
                "futures_margin": manual["futures"]["margin"], "wallet": manual["wallet"],
            },
            "funding_rates": rates,
            "totals": {
                "sim_notional": round(sum(x["notional"] for x in sim), 4),
                "sim_upnl": round(sum(x["upnl"] for x in sim), 4),
                "manual_futures_margin": manual["futures"]["margin"],
                "funding_est_8h_total": round(sum(fund_vals), 4) if fund_vals else None,
            },
            "sources": [
                {"name": "策略模拟仓位", "detail": f"内存状态，随预测周期刷新（{CYCLE_SEC}s）", "refresh_sec": CYCLE_SEC},
                {"name": "手动账户", "detail": "my_positions.json + 实时价格", "refresh_sec": None},
                {"name": "资金费率", "detail": "Binance premiumIndex 公开接口，缓存 60s；预估为下一结算周期口径", "refresh_sec": 60},
                {"name": "券商模拟盘", "detail": "TB_BROKER_SYNC_URL 只读 GET 同步（未配置则禁用），缓存 60s、失败标 stale；与手动/模拟分开标注", "refresh_sec": 60},
                {"name": "行情/周期", "detail": "status.last_cycle；距今 >2 周期标记 stale", "refresh_sec": CYCLE_SEC},
            ],
            "note": "只读面板，不下单。模拟仓位无真实爆仓：止损距离指模拟止损价距离（长线无止损为 null）；手动合约强平价为逐仓近似（不含维持保证金率）；资金费预估正值=预计支出、负值=预计收入。",
        }

    def stock_fundamentals(self, sym: str) -> dict:
        """美股基本面快照（子项 3）：SEC EDGAR 为源、6h 内存缓存；响应带 fetched_at/stale，失败 ok=False 不抛错。"""
        price = (self.stock_q.get(sym) or {}).get("price")
        cache = getattr(self, "_fund_cache", None)
        if cache is None:
            cache = self._fund_cache = {}
        ent = cache.get(sym)
        if ent and time.time() - ent[0] < 21600:
            snap = dict(ent[1])
        else:
            snap = _get_fundamentals(sym, price)
            if snap.get("ok"):
                cache[sym] = (time.time(), snap)
        snap["stale"] = (time.time() - (snap.get("fetched_at") or 0) > 21600) if snap.get("fetched_at") else True
        snap["as_of"] = snap.get("fetched_at")
        return snap

    def data_quality(self) -> dict:
        """只读：市场数据质量报告（新鲜度、缺口、重复、质量标记），不改动任何业务数据。"""
        now = time.time()
        now_ms_v = now_ms()
        syms = {}
        with self.lock:
            prices = dict(self.prices)
            hist5 = {k: list(v) for k, v in self.hist5.items()}
        for sym in SYMBOLS:
            p = prices.get(sym, {})
            bars = p.get("bars") or []
            gap = 0
            dup = 0
            prev_close = None
            last_bar_ts = 0
            quality_flags = []
            price = p.get("price")
            if price in (None, 0):
                quality_flags.append("price_zero_or_none")
            for b in bars:
                if len(b) >= 3 and b[1] < b[2]:
                    quality_flags.append("high_lt_low")
                    break
            h5 = hist5.get(sym, [])
            for b in h5:
                ct = b[6] if len(b) > 6 else 0
                if ct:
                    if last_bar_ts and ct == last_bar_ts:
                        dup += 1
                    if prev_close is not None and ct - prev_close > 450000:
                        gap += 1
                    prev_close = ct
                    last_bar_ts = ct
            syms[sym] = {
                "price": price,
                "price_ts": p.get("ts"),
                "freshness_sec": (now_ms_v - p.get("ts")) / 1000.0 if p.get("ts") else None,
                "last_bar_ts": last_bar_ts or None,
                "last_bar_age_sec": (now_ms_v - last_bar_ts) / 1000.0 if last_bar_ts else None,
                "gap_count_5m": gap,
                "dup_count_5m": dup,
                "bars": len(bars),
                "quality_flags": quality_flags,
            }
        pred_rows = self.db.all("SELECT COUNT(*) c, SUM(resolved) r, MAX(t_pred) last_t FROM predictions")
        trade_rows = self.db.all("SELECT COUNT(*) c FROM trades")
        eq_rows = self.db.all("SELECT MAX(ts) last_ts, COUNT(*) c FROM equity")
        pr = pred_rows[0] if pred_rows else {}
        tr = trade_rows[0] if trade_rows else {}
        eq = eq_rows[0] if eq_rows else {}
        dbq = {
            "predictions": {
                "total": pr.get("c", 0) or 0,
                "resolved": pr.get("r", 0) or 0,
                "unresolved": (pr.get("c", 0) or 0) - (pr.get("r", 0) or 0),
                "last_pred_age_sec": (now_ms_v - (pr.get("last_t") or 0)) / 1000.0 if pr.get("last_t") else None,
            },
            "trades": {"total": tr.get("c", 0) or 0},
            "equity": {
                "total": eq.get("c", 0) or 0,
                "last_equity_age_sec": (now_ms_v - (eq.get("last_ts") or 0)) / 1000.0 if eq.get("last_ts") else None,
            },
        }
        return {"ts": now_ms_v, "symbols": syms, "db": dbq}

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
from page_html import PAGE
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


def _logo_bytes() -> bytes:
    """定版 Logo（阶段 7 子项 1）：assets/logo.png 进程内缓存一次。favicon/触摸图标同源于此。"""
    global _LOGO_BYTES
    if _LOGO_BYTES is None:
        _base = Path(__file__).resolve().parents[2] / "assets"
        _p = _base / "logo-192.png"  # Web 出图用 192px（39KB，原 512 定版 179KB 留仓作母版）
        _LOGO_BYTES = (_p if _p.exists() else _base / "logo.png").read_bytes()
    return _LOGO_BYTES


_LOGO_BYTES: bytes | None = None


class Handler(BaseHTTPRequestHandler):
    engine: Engine
    access: Access
    server_version = "Forest Clock"
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, *a) -> None:
        pass

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None, cache: str = "no-store") -> None:
        # 传输优化（阶段 7 验收补）：文本/JSON 响应在客户端接受时 gzip，Tailscale 链路体积大降；ETag/304 由各路由自理
        if (body and len(body) > 4096 and self.command != "HEAD"
                and ("text/" in ctype or "json" in ctype)
                and "gzip" in (self.headers.get("Accept-Encoding") or "")):
            body = gzip.compress(body, compresslevel=6)
            extra = {**(extra or {}), "Content-Encoding": "gzip"}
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

    def _json(self, code: int, obj, extra: dict | None = None) -> None:
        self._send(code, json.dumps(clean(obj), ensure_ascii=False, allow_nan=False).encode(), "application/json; charset=utf-8", extra)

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
        elif path in ("/logo.png", "/favicon.ico", "/apple-touch-icon.png", "/icon-192.png"):
            try:
                self._send(200, _logo_bytes(), "image/png", cache="public, max-age=86400")
            except OSError:
                self._send(404, b"{}", "application/json")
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
                        "/api/whale/add", "/api/whale/remove", "/api/whale/config",
                        "/api/settings/alert-type", "/api/settings/test-notify",
                        "/api/settings/feedback", "/api/settings/snooze-all", "/api/chain/add", "/api/settings/notify", "/api/settings/chain-toggle", "/api/sim/hold", "/api/sim/reset",
                        "/api/alerts/ack", "/api/alerts/snooze", "/api/alerts/clear"):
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
            if path in ("/api/alerts/ack", "/api/alerts/snooze", "/api/alerts/clear"):
                eng = self.engine
                atype = str(body.get("type", "")).strip()
                akey = str(body.get("key", "")).strip()
                if atype not in ALERT_TYPES or not akey or len(akey) > 128:
                    return self._json(400, {"error": "type/key 不合法"})
                direction = body.get("direction")
                if path == "/api/alerts/ack":
                    ent = eng.alert_ack(atype, akey, direction)
                elif path == "/api/alerts/snooze":
                    ent = eng.alert_snooze(atype, akey, direction, body.get("minutes", 60))
                else:
                    ent = eng.alert_clear(atype, akey, direction)
                return self._json(200, {"ok": True, "control": ent})
            if path == "/api/settings/alert-type":
                eng = self.engine
                atype = str(body.get("type", "")).strip()
                if atype not in ALERT_TYPES or not isinstance(body.get("enabled"), bool):
                    return self._json(400, {"error": "type/enabled 不合法"})
                spath = Path(eng.dir) / "alert_type_switches.json"
                try:
                    cur = json.loads(spath.read_text(encoding="utf-8"))
                    if not isinstance(cur, dict):
                        cur = {}
                except (OSError, ValueError):
                    cur = {}
                cur[atype] = body["enabled"]
                spath.parent.mkdir(parents=True, exist_ok=True)
                _tmp = spath.with_suffix(".json.tmp")
                _tmp.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
                _tmp.replace(spath)
                return self._json(200, {"ok": True, "alert_types": {t: _alert_type_enabled(t, eng.dir) for t in ALERT_TYPES}})
            if path == "/api/settings/notify":
                eng = self.engine
                cfg = eng._notify_cfg()
                for k in ("tg", "email", "hourly"):
                    if k in body:
                        if not isinstance(body[k], bool):
                            return self._json(400, {"error": f"{k} 须为开关布尔值"})
                        cfg[k] = body[k]
                for k in ("dnd_start", "dnd_end"):
                    if k in body:
                        v = str(body[k])
                        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
                            return self._json(400, {"error": f"{k} 须为 HH:MM"})
                        cfg[k] = v
                spath = Path(eng.dir) / "notify_settings.json"
                spath.parent.mkdir(parents=True, exist_ok=True)
                _tmp = spath.with_suffix(".json.tmp")
                _tmp.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
                _tmp.replace(spath)
                return self._json(200, {"ok": True, "notify": cfg})
            if path == "/api/settings/chain-toggle":
                eng = self.engine
                addr = str(body.get("address", "")).strip()
                if not addr or not isinstance(body.get("enabled"), bool):
                    return self._json(400, {"error": "address/enabled 不合法"})
                with eng.chain._lock:
                    if body["enabled"]:
                        eng.chain.disabled.discard(addr)
                    else:
                        eng.chain.disabled.add(addr)
                    _dis = sorted(eng.chain.disabled)
                fpath = Path(eng.dir) / "chain_extra.json"
                try:
                    cur = json.loads(fpath.read_text(encoding="utf-8"))
                    if not isinstance(cur, dict):
                        cur = {}
                except (OSError, ValueError):
                    cur = {"eth": {}, "btc": {}}
                cur["disabled"] = _dis
                _tmp = fpath.with_suffix(".json.tmp")
                _tmp.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
                _tmp.replace(fpath)
                return self._json(200, {"ok": True, "address": addr, "enabled": body["enabled"]})
            if path == "/api/sim/hold":
                eng = self.engine
                hz = str(body.get("hz", "")).strip()
                if hz not in ("short", "long") or not isinstance(body.get("hold"), bool):
                    return self._json(400, {"error": "hz/hold 不合法"})
                spath = Path(eng.dir) / "sim_hold.json"
                try:
                    cur = json.loads(spath.read_text(encoding="utf-8"))
                    if not isinstance(cur, dict):
                        cur = {}
                except (OSError, ValueError):
                    cur = {}
                cur[hz] = body["hold"]
                _tmp = spath.with_suffix(".json.tmp")
                _tmp.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
                _tmp.replace(spath)
                return self._json(200, {"ok": True, "hz": hz, "hold": body["hold"]})
            if path == "/api/sim/reset":
                eng = self.engine
                hz = str(body.get("hz", "")).strip()
                if hz not in ("short", "long"):
                    return self._json(400, {"error": "hz 须为 short/long"})
                closed = 0
                with eng.lock:
                    for _k, _pos in list(eng.pos.items()):
                        if _pos.get("hz") == hz and _pos.get("side", 0) != 0:
                            _pr = (eng.prices.get(_pos["sym"]) or {}).get("price") or _pos.get("entry") or 0
                            eng._close(_pos, _pr, "手动重置模拟仓")
                            closed += 1
                    eng.save()
                return self._json(200, {"ok": True, "hz": hz, "closed": closed})
            if path == "/api/settings/test-notify":
                eng = self.engine
                try:
                    eng.notify.send("🔧 测试通知 · 森林时钟连接正常", email=False)
                    return self._json(200, {"ok": True})
                except Exception as e:
                    return self._json(200, {"ok": False, "error": str(e)[:120]})
            if path == "/api/settings/feedback":
                eng = self.engine
                text = str(body.get("text", "")).strip()[:2000]
                if not text:
                    return self._json(400, {"error": "反馈内容不能为空"})
                fpath = Path(eng.dir) / "feedback.txt"
                with open(fpath, "a", encoding="utf-8") as fh:
                    fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {text}\n")
                return self._json(200, {"ok": True})
            if path == "/api/settings/snooze-all":
                eng = self.engine
                mins = body.get("minutes", 0)
                try:
                    mins = int(mins)
                except (TypeError, ValueError):
                    return self._json(400, {"error": "minutes 不合法"})
                if mins <= 0:
                    eng.alert_clear("__all__", "__all__", None)
                    return self._json(200, {"ok": True, "snoozed_minutes": 0})
                ent = eng.alert_snooze("__all__", "__all__", None, mins)
                return self._json(200, {"ok": True, "snoozed_minutes": max(1, min(mins, ALERT_SNOOZE_MAX_MIN)), "control": ent})
            if path == "/api/chain/add":
                eng = self.engine
                addr = str(body.get("address", "")).strip()
                label = str(body.get("label", "")).strip() or addr[:10] + "…"
                if len(addr) < 8 or len(addr) > 128:
                    return self._json(400, {"error": "地址不合法"})
                is_eth = addr.lower().startswith("0x")
                with eng.chain._lock:
                    (eng.chain.eth_addrs if is_eth else eng.chain.btc_addrs)[label] = addr
                fpath = Path(eng.dir) / "chain_extra.json"
                try:
                    cur = json.loads(fpath.read_text(encoding="utf-8"))
                    if not isinstance(cur, dict):
                        cur = {}
                except (OSError, ValueError):
                    cur = {"eth": {}, "btc": {}}
                cur.setdefault("eth" if is_eth else "btc", {})[label] = addr
                fpath.parent.mkdir(parents=True, exist_ok=True)
                _tmp = fpath.with_suffix(".json.tmp")
                _tmp.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
                _tmp.replace(fpath)
                return self._json(200, {"ok": True, "address": addr, "label": label})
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
                try:  # 台账接采集：关注建档（重新关注接续并标注中断期）
                    _hist = eng._whale_history()
                    if _hist is not None:
                        _hist.join(addr, result.get("label") or label or addr,
                                   result.get("move_threshold_usd", threshold),
                                   ts=int(result.get("joined_at") or time.time()))
                except Exception:
                    pass
                return self._json(200, {"ok": True, "addr": result})
            if path == "/api/whale/remove":
                eng = self.engine
                addr = str(body.get("address", "")).strip()
                ok = eng.watchlist.remove(addr)
                if ok:
                    try:  # 台账：取消关注归档（历史保留）
                        _hist = eng._whale_history()
                        if _hist is not None:
                            _hist.leave(addr)
                    except Exception:
                        pass
                return self._json(200, {"ok": ok})
            if path == "/api/whale/config":
                eng = self.engine
                addr = str(body.get("address", "")).strip()
                result = eng.watchlist.config(addr, label=body.get("label"),
                                               move_threshold_usd=body.get("move_threshold_usd"),
                                               notify_tg=body.get("notify_tg"),
                                               notify_email=body.get("notify_email"),
                                               digest=body.get("digest"),
                                               enabled=body.get("enabled"))
                if result is None:
                    return self._json(400, {"error": "未关注该地址"})
                if body.get("move_threshold_usd") is not None:
                    try:  # 台账：门槛变更留痕
                        _hist = eng._whale_history()
                        if _hist is not None:
                            _hist.record_event(addr, "threshold", "", "",
                                               0, None, note=f"提醒门槛改为 {result.get('move_threshold_usd')}")
                            _hist.db.execute("UPDATE whale_profile SET threshold=? WHERE address=?",
                                             (result.get("move_threshold_usd"), addr))
                            _hist.db.commit()
                    except Exception:
                        pass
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
            if u.path == "/api/health":
                health = {k: eng._health_status_for(k, v) for k, v in eng.status["health"].items()}
                return self._json(200, {"phase": eng.status["phase"], "last_cycle": eng.status["last_cycle"],
                                        "errors": eng.status["errors"], "health": health,
                                        "own_health": eng.own_health_snapshot(),
                                        "threads": eng.thread_status()})
            if u.path == "/api/digest/preview":
                # 只读预览整点报文本（不发任何消息），供验收核对
                try:
                    return self._json(200, {"ok": True, "text": self.engine.digest()})
                except Exception as e:
                    return self._json(500, {"ok": False, "err": f"{type(e).__name__}: {str(e)[:120]}"})
            if u.path == "/api/settings":
                eng = self.engine
                return self._json(200, {
                    "version": VERSION,
                    "alert_types": {t: _alert_type_enabled(t, getattr(eng, "dir", None)) for t in ALERT_TYPES},
                    "whales": (eng.watchlist.list() if hasattr(eng, "watchlist") else []),
                    "notify": (eng._notify_cfg() if hasattr(eng, "_notify_cfg") else dict(NOTIFY_CFG_DEFAULTS)),
                    "sim_hold": ({"short": eng._sim_hold("short"), "long": eng._sim_hold("long")} if hasattr(eng, "_sim_hold") else {})})
            if u.path == "/api/settings/logs":
                lines = []
                try:
                    import subprocess as _sp
                    r = _sp.run(["journalctl", "--user", "-u", "forest-clock-dashboard.service",
                                 "-n", "60", "--no-pager", "-o", "short-iso"], capture_output=True, text=True, timeout=6)
                    if r.returncode == 0 and r.stdout.strip():
                        lines = r.stdout.splitlines()[-60:]
                except Exception:
                    lines = []
                if not lines:
                    try:
                        _lp = Path(self.engine.dir) / "feedback_cycle.log"
                        lines = _lp.read_text(encoding="utf-8", errors="replace").splitlines()[-60:]
                    except OSError:
                        lines = []
                return self._json(200, {"lines": lines})
            if u.path == "/api/data_quality":
                return self._json(200, eng.data_quality())
            if u.path == "/api/state":
                payload = eng.snapshot()
                _etag_src = {k: v for k, v in payload.items() if k != "ts"}
                _etag = '"' + hashlib.sha256(json.dumps(clean(_etag_src), ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:32] + '"'
                if (self.headers.get("If-None-Match") or "") == _etag:
                    return self._send(304, b"", "application/json", {"ETag": _etag})
                return self._json(200, payload, {"ETag": _etag})
            if u.path == "/api/whale":
                eng = self.engine
                addr = q.get("addr", "")
                if addr:
                    w = eng.watchlist.get(addr)
                    return self._json(200, w.get_snapshot() if w else {"ok": False, "error": "未关注该地址"})
                return self._json(200, {"addrs": eng.watchlist.list(), "snaps": eng.watchlist.all_snapshots()})
            if u.path == "/api/whale/pnl":
                return self._json(200, self.engine.watchlist.pnl())
            if u.path == "/api/whale/history":
                # 巨鲸历史台账（第一页两行汇总 + 查看历史详情）：档案/汇总/事件/快照/按币种与按月拆分
                eng = self.engine
                addr = q.get("addr", "")
                hist = eng._whale_history() if hasattr(eng, "_whale_history") else None
                if hist is None or not addr:
                    return self._json(200, {"ok": False, "error": "台账不可用"})
                try:
                    prof = hist.db.execute("SELECT label, joined_at, left_at, threshold FROM whale_profile WHERE address=?", (addr,)).fetchone()
                    summ = hist.summary(addr)
                    best, worst = summ.get("best"), summ.get("worst")
                    evs = hist.db.execute("SELECT ts, kind, coin, side, qty, price, estimated, realized_pnl, note FROM whale_event WHERE address=? ORDER BY ts DESC LIMIT 30", (addr,)).fetchall()
                    snaps = hist.db.execute("SELECT ts, account_value, floating_pnl FROM whale_snapshot WHERE address=? ORDER BY ts ASC LIMIT 96", (addr,)).fetchall()
                    by_coin = hist.db.execute("SELECT coin, side, COALESCE(SUM(realized_pnl),0) FROM whale_event WHERE address=? AND realized_pnl IS NOT NULL GROUP BY coin, side ORDER BY 3 DESC", (addr,)).fetchall()
                    monthly = hist.db.execute("SELECT strftime('%Y-%m', ts, 'unixepoch', 'localtime') AS m, COALESCE(SUM(realized_pnl),0) FROM whale_event WHERE address=? AND realized_pnl IS NOT NULL GROUP BY m ORDER BY m", (addr,)).fetchall()
                    return self._json(200, {
                        "ok": True,
                        "profile": {"label": prof[0] if prof else None, "joined_at": prof[1] if prof else None,
                                    "left_at": prof[2] if prof else None, "threshold": prof[3] if prof else None},
                        "summary": {"total_pnl": summ["total_pnl"], "realized": summ["realized"], "floating": summ["floating"],
                                    "closes": summ["closes"], "win_rate": summ["win_rate"],
                                    "best": {"coin": best[0], "pnl": best[1], "ts": best[2]} if best else None,
                                    "worst": {"coin": worst[0], "pnl": worst[1], "ts": worst[2]} if worst else None},
                        "events": [{"ts": e[0], "kind": e[1], "coin": e[2], "side": e[3], "qty": e[4], "price": e[5],
                                    "estimated": bool(e[6]), "realized_pnl": e[7], "note": e[8]} for e in evs],
                        "snapshots": [{"ts": s2[0], "account_value": s2[1], "floating_pnl": s2[2]} for s2 in snaps],
                        "by_coin": [{"coin": b[0], "side": b[1], "pnl": b[2]} for b in by_coin],
                        "monthly": [{"month": m2[0], "pnl": m2[1]} for m2 in monthly]})
                except Exception as e:
                    return self._json(200, {"ok": False, "error": str(e)[:120]})
            if u.path == "/api/model/events":
                eng = self.engine
                try:
                    _hours = min(168, max(1, int(q.get("hours", "24"))))
                except ValueError:
                    _hours = 24
                try:
                    _minimp = min(3, max(1, int(q.get("min_importance", "2"))))
                except ValueError:
                    _minimp = 2
                try:
                    _rows = eng._event_store().recent(hours=_hours, min_importance=_minimp)
                except Exception as e:
                    return self._json(200, {"ok": False, "error": str(e)[:120], "events": []})
                _evs = [{"ts": r[0], "category": r[1], "title": r[2], "importance": r[3],
                         "direction": r[4], "symbols": r[5], "source": r[6]} for r in _rows]
                _reaction = None
                try:
                    _bars = (getattr(eng, "hist5", {}) or {}).get("BTCUSDT") or []
                    _closes = [b[4] for b in _bars if b]
                    if len(_closes) > 12 and _closes[-13]:
                        _reaction = round((_closes[-1] / _closes[-13] - 1) * 100, 2)
                except Exception:
                    _reaction = None
                return self._json(200, {"ok": True, "events": _evs, "btc_reaction_1h_pct": _reaction})
            if u.path in ("/api/model/coverage", "/api/model/stress"):
                eng = self.engine
                if u.path == "/api/model/coverage":
                    try:
                        with eng.db.lock:
                            eng.db.c.execute(
                                "CREATE TABLE IF NOT EXISTS model_intervals("
                                "ts_ms INTEGER, symbol TEXT, horizon_days INTEGER, level REAL,"
                                " low REAL, high REAL, price0 REAL)")
                            _rows = eng.db.c.execute(
                                "SELECT ts_ms, symbol, horizon_days, level, low, high FROM model_intervals").fetchall()
                        from datetime import datetime, timezone as _tz
                        _closes = {}
                        for _sym, _bars in (getattr(eng, "histd", {}) or {}).items():
                            _m = {}
                            for _b in (_bars or []):
                                try:
                                    _m[datetime.fromtimestamp(_b[0] / 1000, tz=_tz).date().isoformat()] = _b[4]
                                except Exception:
                                    continue
                            _closes[_sym] = _m
                        _issued = [{"ts_ms": r[0], "symbol": r[1], "horizon_days": r[2], "level": r[3], "low": r[4], "high": r[5]} for r in _rows]
                        _groups = fc_model_mod.coverage_report(_issued, _closes)
                        return self._json(200, {"ok": True, "issued_total": len(_issued),
                                                "matured": sum(g["n"] for g in _groups), "groups": _groups})
                    except Exception as e:
                        return self._json(200, {"ok": False, "error": str(e)[:160]})
                try:
                    _snap = eng.snapshot()
                except Exception:
                    _snap = {}
                _out_sim = []
                for _p in (_snap.get("positions") or []):
                    if (_p.get("side") or 0) == 0:
                        continue
                    _notional = abs((_p.get("qty") or 0) * (_p.get("price") or _p.get("entry") or 0))
                    _out_sim.append({"key": _p.get("key"), "sym": _p.get("sym"), "hz": _p.get("hz"),
                                     "notional_usd": round(_notional, 2),
                                     "stress": fc_model_mod.stress_test(_notional, float(_p.get("lev") or 1))})
                _conc: dict = {}
                for _addr, _snapw in ((_snap.get("whale") or {}).get("snaps") or {}).items():
                    for _pos in ((_snapw or {}).get("positions") or []):
                        _coin = str(_pos.get("coin") or "?")
                        _g = _conc.setdefault(_coin, {"notional": 0.0, "whales": set(), "nearest_liq_dist_pct": None})
                        _g["notional"] += abs(_pos.get("notional") or 0)
                        _g["whales"].add(_addr)
                        _liq = _pos.get("liq_px"); _mark = _pos.get("mark_px") or _pos.get("entry_px")
                        if _liq and _mark:
                            _dist = ((float(_mark) - float(_liq)) / float(_mark) if _pos.get("side") == "多"
                                     else (float(_liq) - float(_mark)) / float(_mark))
                            if _g["nearest_liq_dist_pct"] is None or _dist < _g["nearest_liq_dist_pct"]:
                                _g["nearest_liq_dist_pct"] = round(_dist * 100, 2)
                for _g in _conc.values():
                    _g["whales"] = len(_g["whales"])
                _warns = [f"{_c} 巨鲸合计名义 ${v['notional']:,.0f}、最近爆仓距离 {v['nearest_liq_dist_pct']}%"
                          for _c, v in _conc.items() if v["nearest_liq_dist_pct"] is not None and v["nearest_liq_dist_pct"] < 10]
                return self._json(200, {"ok": True, "sim_stress": _out_sim, "whale_concentration": _conc, "warnings": _warns})
            if u.path in ("/api/public/series", "/api/public/status"):
                eng = self.engine
                try:
                    led = eng._public_ledger()
                except Exception as e:
                    return self._json(500, {"error": f"{type(e).__name__}: {str(e)[:120]}"})
                if u.path == "/api/public/status":
                    return self._json(200, {"sources": led.status()})
                src = q.get("source", "")
                ser = q.get("series", "")
                try:
                    n = min(2000, max(1, int(q.get("n", "365"))))
                except ValueError:
                    n = 365
                pts = led.series(src, ser, n) if src and ser else []
                return self._json(200, {"source": src, "series": ser,
                                        "points": [[d, v] for d, v in pts],
                                        "latest": pts[-1] if pts else None})
            if u.path == "/api/model/interval":
                # 核心模型第一层：波动区间（EWMA）+ 历史模拟 VaR，按真实 K 线算
                eng = self.engine
                sym = q.get("symbol", "BTCUSDT")
                horizon = q.get("horizon", "24h")
                try:
                    if horizon == "1h":
                        closes = [b[4] for b in (getattr(eng, "hist5", {}) or {}).get(sym, []) if b]
                        periods = 12
                        src = "5mK线"
                    elif horizon == "7d":
                        closes = [b[4] for b in (getattr(eng, "histd", {}) or {}).get(sym, []) if b]
                        periods = 7
                        src = "日K线"
                    else:
                        horizon = "24h"
                        closes = [b[4] for b in (getattr(eng, "histd", {}) or {}).get(sym, []) if b]
                        periods = 1
                        src = "日K线"
                    price = closes[-1] if closes else ((getattr(eng, "prices", {}) or {}).get(sym) or {}).get("price")
                    rets = fc_model_mod.log_returns(closes)
                    vol = fc_model_mod.ewma_vol(rets)
                    daily_rets = fc_model_mod.log_returns([b[4] for b in (getattr(eng, "histd", {}) or {}).get(sym, []) if b])
                    var95 = fc_model_mod.historical_var(daily_rets, 0.95)
                    if price is None or vol is None:
                        return self._json(200, {"ok": False, "error": "历史数据不足"})
                    per = vol * (1 if src == "日K线" else 1)
                    iv = {str(z): [round(v, 2) for v in fc_model_mod.price_interval(price, per, periods, z)] for z in (0.67, 1.28, 1.96)}
                    try:
                        _g = fc_model_mod.garch_vol(rets)
                    except Exception:
                        _g = None
                    _rv = {}
                    for _w in (30, 90):
                        try:
                            _rv[_w] = round(fc_model_mod.realized_vol(rets[-_w:] if len(rets) >= _w else rets, 1) * 100, 3)  # 日频每期波动%
                        except Exception:
                            _rv[_w] = None
                    return self._json(200, {"ok": True, "symbol": sym, "horizon": horizon, "price": price,
                                            "garch_vol_per_period_pct": round(_g["vol_per_period"] * 100, 3) if _g else None,
                                            "garch_params": ({k: _g.get(k) for k in ("omega", "alpha", "beta", "method", "clamped_to_ewma_band")} if _g else None),
                                            "realized_vol_pct": _rv,
                                            "intervals": iv, "var95_1d_pct": (round(var95 * 100, 2) if var95 is not None else None),
                                            "ewma_vol_per_period_pct": round(vol * 100, 3), "n_closes": len(closes), "source": src})
                except Exception as e:
                    return self._json(200, {"ok": False, "error": str(e)[:120]})
            if u.path == "/api/chain":
                eng = self.engine
                _addrs = ([{"addr": l, "label": a, "chain": "eth"} for a, l in eng.chain.eth_addrs.items()]
                          + [{"addr": l, "label": a, "chain": "btc"} for a, l in eng.chain.btc_addrs.items()])
                return self._json(200, {"recent": eng.chain.recent(50), "pnl": eng.chain.pnl_summary(), "addresses": _addrs,
                                        "disabled": sorted(getattr(eng.chain, "disabled", set()) or [])})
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
            if u.path == "/api/alerts":
                return self._json(200, {"events": eng.alerts_recent(num("limit", 50), q.get("type") or None)})
            if u.path == "/api/calibration":
                return self._json(200, eng.calibration_status())
            if u.path == "/api/risk":
                return self._json(200, eng.risk_panel())
            if u.path == "/api/stocks/fundamentals":
                sym = (q.get("symbol") or "").strip().upper()
                if not sym or sym not in eng.stock_list():
                    return self._json(400, {"error": "symbol 不在关注列表"})
                return self._json(200, eng.stock_fundamentals(sym))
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
    stock_list = lambda self: ["NVDA", "AAPL", "TSLA"]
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
        R.check(f"本机 Host={name} 首页", st == 200 and "森林时钟".encode() in b and "content-security-policy" in h, str(st))
    st, h, b = _http(port, "GET", "/api/whoami")
    R.check("本机 whoami 为 local", st == 200 and json.loads(b)["mode"] == "local", b.decode()[:80])
    st, h, b = _http(port, "GET", "/", tsh)
    R.check("Tailscale Host 首页", st == 200 and "森林时钟".encode() in b, str(st))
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
    R.check("favicon.ico 返回定版 Logo PNG", _http(port, "GET", "/favicon.ico", tsh)[0] == 200 and _http(port, "GET", "/favicon.ico", tsh)[2][:8] == b"\x89PNG\r\n\x1a\n")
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
    R.check("POST 请求体过大返回 413", _http(port, "POST", "/api/ping", js, b"{" + b" " * 20000 + b"}")[0] == 413)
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
    R.check("经 Serve：HTTPS 首页 200", st == 200 and "森林时钟".encode() in b, f"{st}")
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


def _service_unit_text(script: Path, python: str, port: int) -> str:
    """systemd 用户单元文本（与 deploy/forest-clock-dashboard.service 模板同口径；密钥一律走 EnvironmentFile，不写进单元）。"""
    return (
        "[Unit]\nDescription=Forest Clock simulation dashboard\nAfter=network-online.target\nWants=network-online.target\n\n"
        f"[Service]\nType=simple\nWorkingDirectory={script.parents[2]}\nEnvironment=PYTHONUNBUFFERED=1\n"
        "EnvironmentFile=-%h/.config/forest-clock/dashboard.env\n"
        "EnvironmentFile=-%h/.config/hermes-mail.env\n"
        f"ExecStart={python} {script} --port {port}\n"
        "StandardOutput=journal\nStandardError=journal\nSyslogIdentifier=forest-clock\n"
        "Restart=always\nRestartSec=5\n\n[Install]\nWantedBy=default.target\n"
    )


def install_service(port: int) -> int:
    script = Path(__file__).resolve()
    if re.search(r"\s", str(script)) or re.search(r"\s", sys.executable):
        print("脚本或 Python 路径含空格，systemd 单元不支持，请移到不含空格的路径。")
        return 1
    d = Path.home() / ".config" / "systemd" / "user"
    d.mkdir(parents=True, exist_ok=True)
    (d / UNIT_NAME).write_text(_service_unit_text(script, sys.executable, port), encoding="utf-8")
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
    # 日志轮转：stdout 保持兼容，并落文件 <dash_dir>/dashboard.log，单文件 5MB 保留 3 份（不引入新依赖）。
    try:
        Path(a.dash_dir).mkdir(parents=True, exist_ok=True)
        _log_path = Path(a.dash_dir) / "dashboard.log"
        _file_handler = RotatingFileHandler(_log_path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
        _file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        _root = logging.getLogger()
        if not any(isinstance(h, RotatingFileHandler) for h in _root.handlers):
            _root.addHandler(_file_handler)
        _root.setLevel(logging.INFO)
    except Exception:
        pass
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
    eng = Engine(Path(a.dash_dir), BinanceClient(), Yahoo(), News(), notify)
    Handler.engine = eng
    threading.Thread(target=eng.run, daemon=True, name="engine").start()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    log(f"Forest Clock 仪表盘 v{VERSION}：http://{a.host}:{a.port}  数据目录 {a.dash_dir}")
    logging.info(f"Forest Clock 仪表盘启动：http://{a.host}:{a.port} 数据目录={a.dash_dir}")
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
        eng.shutdown(join_timeout=3.0)   # 统一停机：置 stop + join Engine 线程 + 停 chain/watchlist/notifier
        eng.save()
        srv.server_close()


if __name__ == "__main__":
    main()
