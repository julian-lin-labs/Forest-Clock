"""森林时钟 · 公开版预测占位模块。

公开仓库不含核心预测模型（私有实现）。此文件是公开版的**兼容占位**：
- 保留了看板/脚本所需的基础统计工具（收益率、波动、区间、VaR、压力测试、覆盖率核对、
  事件库、复盘包），这些都是教科书公式，不含私有模型逻辑；
- 方向预测一律为**抛硬币占位**（prob=0.5），公开版不提供任何真实预测能力。

对外接口与私有 `research.fc_model` 保持同名同签名，公开版代码无需改动即可运行。
"""
import math
import sqlite3
import statistics
import time


# ---------- 基础统计（公开可复现，非模型） ----------
def log_returns(prices):
    return [math.log(prices[i] / prices[i - 1]) for i in range(1, len(prices))
            if prices[i] > 0 and prices[i - 1] > 0]


def realized_vol(returns, periods_per_year):
    if len(returns) < 2:
        return None
    return statistics.pstdev(returns) * math.sqrt(periods_per_year)


def ewma_vol(returns, lam=0.94):
    if not returns:
        return None
    var = returns[0] ** 2
    for r in returns[1:]:
        var = lam * var + (1 - lam) * r ** 2
    return math.sqrt(var)


def price_interval(price, vol_per_period, periods, z=1.28):
    s = vol_per_period * math.sqrt(periods)
    return price * math.exp(-z * s), price * math.exp(z * s)


def historical_var(returns, confidence=0.95):
    if len(returns) < 20:
        return None
    s = sorted(returns)
    idx = max(0, int((1 - confidence) * len(s)) - 1)
    return -s[idx]


def stress_test(position_usd, leverage, drops=(0.05, 0.10, 0.20, 0.25)):
    margin = position_usd / leverage if leverage else position_usd
    return [{"drop": d, "loss": position_usd * d, "margin": margin,
             "liquidated": position_usd * d >= margin} for d in drops]


def coverage_check(intervals_actual):
    if not intervals_actual:
        return None
    hit = sum(1 for lo, hi, a in intervals_actual if lo <= a <= hi)
    return hit / len(intervals_actual)


def garch_vol(returns, periods=1):
    """公开版不做 GARCH 拟合，直接回退 EWMA（方法名如实标注，不冒充模型）。"""
    r = [float(x) for x in (returns or []) if x is not None]
    return {"vol_per_period": ewma_vol(r), "method": "ewma_fallback_public",
            "omega": None, "alpha": None, "beta": None, "n": len(r)}


# ---------- 方向预测：抛硬币占位 ----------
def coin_flip_direction(_features=None, seed=None):
    """公开版方向预测 = 抛硬币。prob 恒为 0.5，不构成任何预测能力。"""
    return {"dir": 1 if (int(time.time()) if seed is None else seed) % 2 else 0,
            "prob": 0.5, "placeholder": "coin_flip"}


# ---------- 市场事件库（纯 SQLite 记录，无模型判断） ----------
EVENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS market_event(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, category TEXT,
  title TEXT, importance INTEGER, direction TEXT, symbols TEXT,
  source TEXT, url TEXT, price_at REAL);
CREATE INDEX IF NOT EXISTS idx_event_ts ON market_event(ts);
"""
HIGH_KEYWORDS = ["加息", "降息", "量子", "破解", "被盗", "破产", "禁令",
                 "rate hike", "rate cut", "quantum", "hack", "bankrupt", "ban"]


def classify_importance(title):
    t = (title or "").lower()
    return 3 if any(k in t for k in HIGH_KEYWORDS) else 1


class EventStore:
    def __init__(self, db_path):
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.executescript(EVENT_SCHEMA)

    def add(self, title, category="news", direction="unknown", symbols="",
            source="", url="", price_at=None, ts=None, importance=None):
        self.db.execute(
            "INSERT INTO market_event(ts,category,title,importance,direction,"
            "symbols,source,url,price_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (ts or int(time.time()), category, title,
             importance if importance is not None else classify_importance(title),
             direction, symbols, source, url, price_at))
        self.db.commit()

    def recent(self, hours=24, min_importance=1):
        since = int(time.time()) - hours * 3600
        return self.db.execute(
            "SELECT ts,category,title,importance,direction,symbols,source"
            " FROM market_event WHERE ts>=? AND importance>=? ORDER BY ts DESC",
            (since, min_importance)).fetchall()


# ---------- 每周复盘包 ----------
def weekly_review_pack(predictions, alerts, events, params):
    scored = [p for p in predictions if p.get("actual") is not None]
    return {
        "generated_at": int(time.time()),
        "prediction_count": len(scored),
        "direction_hit_rate": None,          # 公开版无方向预测，不给命中率
        "interval_coverage": None,
        "note": "公开版不含核心预测模型，方向判断为抛硬币占位，故不计命中率与覆盖率结论。",
        "alerts": alerts, "events": events, "params": params,
    }


def coverage_report(issued, closes_by_symbol_day):
    """区间覆盖率核对（纯统计，保留可用）。"""
    from datetime import datetime, timedelta, timezone

    def _day(ms):
        return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()

    groups = {}
    for row in issued or []:
        exp_day = (_day(row["ts_ms"]) + timedelta(days=int(row["horizon_days"]))).isoformat()
        series = (closes_by_symbol_day or {}).get(row["symbol"]) or {}
        actual = None
        for d in sorted(series):
            if d >= exp_day:
                actual = series[d]
                break
        if actual is None:
            continue
        key = (row["symbol"], int(row["horizon_days"]), float(row["level"]))
        g = groups.setdefault(key, {"n": 0, "hits": 0})
        g["n"] += 1
        if row["low"] <= actual <= row["high"]:
            g["hits"] += 1
    out = []
    for (sym, hz, lv), g in sorted(groups.items()):
        out.append({"symbol": sym, "horizon_days": hz, "level": lv, "n": g["n"], "hits": g["hits"],
                    "coverage": round(g["hits"] / g["n"], 4) if g["n"] else None})
    return out
