"""新闻急涨急跌/异动推送的过滤逻辑测试（阶段 1.5 P1-4）。"""
import time
from ui.dashboard_server import Engine


class _DB:
    def __init__(self):
        self.seen = set()
    def all(self, sql, args=()):
        if "WHERE key=?" in sql:
            return []  # 该 key 未记录，会推送
        return [1]  # LIMIT 1：已有记录，非首次运行
    def run(self, sql, args=()):
        self.seen.add(args[0])


class _Notify:
    def __init__(self):
        self.sent = []
    def send(self, text):
        self.sent.append(text)


class _News:
    def __init__(self, items):
        self.items = items


def _news_item(title, sev, impact, tags, ts_offset=0):
    return {
        "title": title,
        "sev": sev,
        "impact": impact,
        "tags": tags,
        "ts": time.time() + ts_offset,
        "src": ["测试"],
        "link": "https://example.com",
        "n": 1,
    }


def test_严重度高但影响分为0不推送():
    db = _DB()
    notify = _Notify()
    news = _News([
        _news_item("高严重度零影响新闻", "高", 0, ["BTC"]),
    ])
    eng = Engine.__new__(Engine)
    eng.db = db
    eng.news = news
    eng.notify = notify
    eng.news_alerts()
    assert notify.sent == [], notify.sent


def test_严重度高且影响分达标推送():
    db = _DB()
    notify = _Notify()
    news = _News([
        _news_item("高严重度高影响", "高", 35, ["BTC"]),
    ])
    eng = Engine.__new__(Engine)
    eng.db = db
    eng.news = news
    eng.notify = notify
    eng.news_alerts()
    assert len(notify.sent) == 1, notify.sent


def test_严重度低但影响分高推送():
    db = _DB()
    notify = _Notify()
    news = _News([
        _news_item("低严重度高影响", "中", 55, ["ETH"]),
    ])
    eng = Engine.__new__(Engine)
    eng.db = db
    eng.news = news
    eng.notify = notify
    eng.news_alerts()
    assert len(notify.sent) == 1, notify.sent


def test_严重度高影响分为0但超6小时不推送():
    db = _DB()
    notify = _Notify()
    news = _News([
        _news_item("旧新闻高严重零影响", "高", 0, ["BTC"], ts_offset=-7 * 3600),
    ])
    eng = Engine.__new__(Engine)
    eng.db = db
    eng.news = news
    eng.notify = notify
    eng.news_alerts()
    assert notify.sent == [], notify.sent
