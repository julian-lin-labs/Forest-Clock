"""2026-12-14 紧急修复回归：
- 整点报巨鲸持仓全没了：重启后首轮快照未就绪（ok=False）≠ 真空仓，
  模板必须报「持仓数据获取中」；整点窗口头未就绪时暂缓发送、窗口内重试。
- 时间窗口口径改真空窗口（北京时间）：周末全天 + 工作日 05:00-08:30 / 12:00-16:00 / 20:00-22:25，
  报距下个窗口多久（窗口中另报距结束多久）。
"""
import sys
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent / "src/ui"))
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import dashboard_server as ds  # noqa: E402
from fc_digest import format_hourly, format_hourly_v4, market_clock  # noqa: E402

BJ = ZoneInfo("Asia/Shanghai")


def _bj_ts(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=BJ).timestamp()


# ---------- 时间窗口：真空窗口口径（北京时间） ----------

def test_market_clock_in_morning_vacuum():
    lines = market_clock(_bj_ts("2026-12-14 06:00"))  # 周一 06:00 BJ
    assert lines[0].startswith("北京时间 12月14日 周一 06:00 / 美东 12月13日 周日 17:00")
    assert "真空窗口中（05:00-08:30）" in lines[1]
    assert "距窗口结束 2 小时 30 分钟" in lines[1]
    assert "下个真空窗口 12:00-16:00，距开始 6 小时" in lines[1]


def test_market_clock_before_noon_vacuum():
    lines = market_clock(_bj_ts("2026-12-14 10:00"))
    assert "距下个真空窗口 12:00-16:00，距开始 2 小时" in lines[1]


def test_market_clock_afternoon_and_evening_vacuum():
    assert "真空窗口中（12:00-16:00）" in market_clock(_bj_ts("2026-12-14 13:00"))[1]
    assert "真空窗口中（20:00-22:25）" in market_clock(_bj_ts("2026-12-14 21:00"))[1]
    # 22:30 已出晚窗 → 下个是次日 05:00-08:30
    assert "距下个真空窗口 05:00-08:30，距开始 6 小时 30 分钟" in market_clock(_bj_ts("2026-12-14 22:30"))[1]


def test_market_clock_weekend_vacuum():
    lines = market_clock(_bj_ts("2026-12-19 10:00"))  # 周六
    assert "真空窗口中（周末）" in lines[1]
    assert "下个真空窗口 05:00-08:30" in lines[1]
    # 周五晚窗的下个窗口是周末（周六 00:00，距周五 21:00 为 3 小时）
    fri = market_clock(_bj_ts("2026-12-18 21:00"))[1]
    assert "真空窗口中（20:00-22:25）" in fri and "下个真空窗口 周末，距开始 3 小时" in fri
    # 周日深夜仍在周末窗口，距结束 1 小时，下个是周一 05:00
    sun = market_clock(_bj_ts("2026-12-20 23:00"))[1]
    assert "真空窗口中（周末），距窗口结束 1 小时" in sun
    assert "下个真空窗口 05:00-08:30，距开始 6 小时" in sun


# ---------- 巨鲸未就绪 ≠ 没有持仓 ----------

def test_v4_unavailable_whale_not_reported_empty():
    txt = format_hourly_v4({
        "date": "12月14日 08:00", "btc": 48000.0, "eth": 1500.0,
        "outlook_1h": "x", "outlook_15d": "y", "advice": "z",
        "whales": [{"label": "巨鲸1号", "positions": "", "floating": 0,
                    "prev_floating": None, "action": None, "unavailable": True},
                   {"label": "巨鲸2号", "positions": "", "floating": 0,
                    "prev_floating": None, "action": None}]})
    assert "巨鲸1号 持仓数据获取中" in txt
    assert "巨鲸1号 没有持仓" not in txt
    assert "巨鲸2号 没有持仓" in txt  # ok 且真空仓仍照常报没有持仓


def test_legacy_unavailable_whale_not_reported_empty():
    txt = format_hourly({
        "time": "12月14日 08:00", "assets": [],
        "whales": [{"name": "巨鲸1号", "positions": [], "unavailable": True},
                   {"name": "巨鲸2号", "positions": []}]})
    assert "巨鲸1号 持仓数据获取中" in txt
    assert "巨鲸2号 没有持仓" in txt


def test_whale_format_digest_distinguishes_not_ready():
    from whale import HyperliquidWhale
    w = HyperliquidWhale(address="0x0", label="巨鲸X")
    w.snapshot = {"ok": False, "positions": [], "ts": 0}
    assert "持仓数据获取中" in w.format_digest(zh=True)
    w.snapshot = {"ok": True, "positions": [], "ts": 0}
    assert "暂无持仓" in w.format_digest(zh=True)


def _digest_stub(tmp_path, snap):
    e = ds.Engine.__new__(ds.Engine)
    e.lock = threading.RLock()
    e.dir = str(tmp_path)
    e.prices = {"BTCUSDT": {"price": 47491.0, "chg_pct": 2.6},
                "ETHUSDT": {"price": 1460.0, "chg_pct": 1.8}}
    e.pred = {"BTC_short": {"dir": 1, "calib_hit": 0.5}, "ETH_short": {"dir": 1},
              "BTC_long": {"dir": 0}, "ETH_long": {"dir": 0}}
    e.hist5 = {}
    e.stock_q = {}
    e.watchlist = SimpleNamespace(
        list=lambda: [{"address": "0xA", "label": "巨鲸1号", "digest": True, "enabled": True}],
        get=lambda a: SimpleNamespace(get_snapshot=lambda: snap))
    return e


def test_engine_digest_not_ready_snapshot_says_fetching(tmp_path):
    """重启后首轮快照 ok=False 时整点报不得误报「没有持仓」。"""
    out = _digest_stub(tmp_path, {"ok": False, "positions": [], "ts": 0}).digest()
    assert "巨鲸1号 持仓数据获取中" in out
    assert "巨鲸1号 没有持仓" not in out


def test_engine_digest_ready_empty_snapshot_says_no_position(tmp_path):
    out = _digest_stub(tmp_path, {"ok": True, "account_value": 1000, "positions": []}).digest()
    assert "巨鲸1号 没有持仓" in out


# ---------- 整点推送：未就绪暂缓、窗口内重试 ----------

class _CaptureNotify:
    def __init__(self):
        self.sent = []

    def send(self, text, **kw):
        self.sent.append((text, kw))


def _digest_once_stub(snap_holder):
    eng = ds.Engine.__new__(ds.Engine)
    eng.lock = type("L", (), {"__enter__": lambda self: None,
                              "__exit__": lambda *a: False})()
    eng.status = {"phase": "运行中", "last_cycle": 0, "errors": {}, "health": {}}
    eng.last_digest_hour = 0
    eng.notify = _CaptureNotify()
    eng.digest = lambda: "DIGEST-TEXT"
    eng.watchlist = SimpleNamespace(
        list=lambda: [{"address": "0xA", "label": "巨鲸1号", "digest": True, "enabled": True}],
        get=lambda a: SimpleNamespace(get_snapshot=lambda: snap_holder[0]))
    return eng


def test_digest_once_defers_until_whale_ready(monkeypatch):
    snap = [{"ok": False, "positions": [], "ts": 0}]
    eng = _digest_once_stub(snap)
    fake_ts = datetime(2026, 12, 11, 21, 0, 10).timestamp()  # 整点后 10 秒（窗口头）
    monkeypatch.setattr(ds.time, "time", lambda: fake_ts)
    eng._digest_once()
    assert eng.notify.sent == []           # 未就绪：暂缓，不误发
    assert eng.last_digest_hour == 0       # 不设桶，下一轮（15 秒后）重试
    snap[0] = {"ok": True, "positions": [], "ts": 0}   # 首轮采集完成
    eng._digest_once()
    assert eng.notify.sent == [("DIGEST-TEXT", {"email": False})]
    assert eng.status["health"]["digest"]["ok"] is True


def test_digest_once_sends_anyway_late_in_window(monkeypatch):
    """整点后 60 秒（90 秒窗口尾部）仍未就绪也发出（digest 内标获取中），不能整点不出。"""
    snap = [{"ok": False, "positions": [], "ts": 0}]
    eng = _digest_once_stub(snap)
    fake_ts = datetime(2026, 12, 11, 21, 1, 10).timestamp()  # 整点后 70 秒，窗口尾部
    monkeypatch.setattr(ds.time, "time", lambda: fake_ts)
    eng._digest_once()
    assert eng.notify.sent == [("DIGEST-TEXT", {"email": False})]


# ---------- 抬头结构（2026-12-14 julian 定版顺序） ----------

def _v4_head_doc():
    return {"date": "12月14日 12:00", "btc": 47000.0, "eth": 1450.0,
            "opener": "森林里今天有点风，树叶沙沙响。",
            "market_clock": market_clock(_bj_ts("2026-12-14 12:00")),
            "outlook_1h": "偏多", "outlook_15d": "观望", "advice": "别追单",
            "whales": [], }


def test_v4_header_order_lines_1_to_6():
    """行序断言（块D）：1 标题 / 2 双时区 / 3 开场白 / 4 空行 / 5【时间窗口】+窗口行 / 6 空行+【价格】。"""
    lines = format_hourly_v4(_v4_head_doc()).split("\n")
    i = {k: next(n for n, ln in enumerate(lines) if pred(ln))
         for k, pred in {"title": lambda ln: ln.startswith("🌲 森林时钟 · "),
                         "tz": lambda ln: ln.startswith("北京时间 "),
                         "opener": lambda ln: ln == "森林里今天有点风，树叶沙沙响。",
                         "winh": lambda ln: ln == "【时间窗口】",
                         "win": lambda ln: "真空窗口中" in ln or "距下个真空窗口" in ln,
                         "price": lambda ln: ln == "【价格】"}.items()}
    # 1-6 严格递增
    assert i["title"] < i["tz"] < i["opener"] < i["winh"] < i["win"] < i["price"]
    # 抬头三行连续（0/1/2），中间不插东西
    assert (i["title"], i["tz"], i["opener"]) == (0, 1, 2)
    assert lines[1] == "北京时间 12月14日 周一 12:00 / 美东 12月13日 周日 23:00"
    # 4：开场白与【时间窗口】之间恰好一个空行
    assert lines[i["opener"] + 1] == ""
    assert i["winh"] == i["opener"] + 2
    # 5：【时间窗口】下一行起是真空窗口行（窗口内可能有 2 行：距结束 + 距下个）
    assert i["win"] == i["winh"] + 1
    assert lines[i["win"]].startswith("真空窗口中（12:00-16:00），距窗口结束 4 小时")
    # 6：窗口段最后一行之后一个空行再进【价格】
    j = i["win"]
    while j + 1 < i["price"] and lines[j + 1].strip():
        j += 1
    assert lines[j + 1] == "" and i["price"] == j + 2


def test_v4_opener_and_timezone_appear_once():
    txt = format_hourly_v4(_v4_head_doc())
    assert txt.count("森林里今天有点风，树叶沙沙响。") == 1
    assert txt.count("北京时间") == 1
    assert "美东" in txt and txt.count("美东") == 1
    assert txt.count("【时间窗口】") == 1  # 抬头第 5 行的节标题，只此一处


def test_v4_whale_side_uses_zuoduo_word():
    d = _v4_head_doc()
    d["whales"] = [{"label": "巨鲸1号", "positions": "BTC 做多 2 个", "floating": 123000,
                    "prev_floating": None, "action": None,
                    "pos_items": [{"coin": "BTC", "side": "多", "value": 94000,
                                   "entry": 46000, "upnl": 123000}]}]
    txt = format_hourly_v4(d)
    assert "比特币 做多，均价 46,000 美元" in txt
    assert "比特币 多，" not in txt
