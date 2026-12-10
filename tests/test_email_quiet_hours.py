"""夜间邮件静默规则测试：22:00-08:00 只有巨鲸1号邮件放行，电报不受影响。"""
from __future__ import annotations

from datetime import datetime

import pytest

from ui.dashboard_server import Notifier


def _at(hour, minute=0):
    return datetime(2026, 12, 10, hour, minute)


@pytest.mark.parametrize("hour,expect", [
    (22, True), (23, True), (0, True), (3, True), (7, True),   # 静默时段
    (21, False), (8, False), (12, False), (19, False),        # 营业时段
])
def test_in_quiet_hours_boundaries(hour, expect):
    assert Notifier._in_quiet_hours(_at(hour)) is expect


def test_quiet_window_edge_minutes():
    # 21:59 营业；22:00 起静默；07:59 静默；08:00 营业
    assert Notifier._in_quiet_hours(_at(21, 59)) is False
    assert Notifier._in_quiet_hours(_at(22, 0)) is True
    assert Notifier._in_quiet_hours(_at(7, 59)) is True
    assert Notifier._in_quiet_hours(_at(8, 0)) is False


class _FakeNotifier(Notifier):
    """避开真实配置/线程，只测开关注入逻辑。"""
    def __init__(self, quiet_now):
        # 不调用父类 __init__，手工设必要字段
        self.email_ok = True
        self.email_to = "x@example.com"
        self._quiet_now = quiet_now
        import queue
        self.eq = queue.Queue()
        self.q = queue.Queue()
        self.wq = queue.Queue()
        self.weixin_target = ""
        self.token = self.chat = ""
        self.last_ok = self.last_err = 0.0
        self.wx_last_ok = self.wx_last_err = 0.0
        self.em_last_ok = self.em_last_err = 0.0

    def _in_quiet_hours(self, now=None):
        return self._quiet_now

    # 让 send 走自己的实现
    send = Notifier.send
    _email_allowed_now = Notifier._email_allowed_now
    enabled = property(lambda self: False)


def test_quiet_hours_blocks_normal_email():
    n = _FakeNotifier(quiet_now=True)
    n.send("普通消息")
    assert n.eq.qsize() == 0           # 夜间普通消息不进邮件队列


def test_quiet_hours_allows_whale1_email():
    n = _FakeNotifier(quiet_now=True)
    n.send("巨鲸1号异动", email_priority=True)
    assert n.eq.qsize() == 1           # 夜间巨鲸1号放行


def test_daytime_allows_all_email():
    n = _FakeNotifier(quiet_now=False)
    n.send("普通消息")
    n.send("巨鲸1号异动", email_priority=True)
    assert n.eq.qsize() == 2


def test_email_false_never_sends_mail_even_daytime():
    """整数关口用 email=False：电报走、邮件永不发（无论白天夜间）。"""
    n = _FakeNotifier(quiet_now=False)
    n.send("整数关口", email=False)
    assert n.eq.qsize() == 0
    n2 = _FakeNotifier(quiet_now=True)
    n2.send("整数关口", email=False)
    assert n2.eq.qsize() == 0


def test_fast_alert_still_emails_by_default():
    """急涨急跌白天正常发邮件。"""
    n = _FakeNotifier(quiet_now=False)
    n.send("急涨急跌")
    assert n.eq.qsize() == 1
