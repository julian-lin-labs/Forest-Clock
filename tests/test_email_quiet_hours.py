"""免打扰(DND)时段测试：20:05–07:55 所有邮件静默；08:00 恢复。

- DND 内：所有邮件都不发（无白名单，巨鲸也不发）；整点摘要电报由 _digest_once
  照发（f91d2f7），邮件被 Notifier 门控静默。
- DND 外：邮件正常。
"""
from __future__ import annotations

from datetime import datetime

import pytest

from ui.dashboard_server import Notifier


def _at(h, m=0):
    return datetime(2026, 12, 10, h, m)


@pytest.mark.parametrize("h,m,expect", [
    (20, 4, False),   # 20:04 仍免打扰外
    (20, 5, True),    # 20:05 进入 DND
    (22, 0, True),
    (0, 0, True),
    (7, 54, True),
    (7, 55, False),   # 07:55 起退出 DND
    (8, 0, False),
    (12, 0, False),
    (19, 59, False),
])
def test_in_quiet_hours_boundaries(h, m, expect):
    assert Notifier._in_quiet_hours(_at(h, m)) is expect


class _FakeNotifier(Notifier):
    """避开真实配置/线程，只测开关注入逻辑。"""
    def __init__(self, quiet_now):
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

    send = Notifier.send
    _email_allowed_now = Notifier._email_allowed_now
    enabled = property(lambda self: False)


def test_dnd_blocks_all_email_no_whitelist():
    """免打扰时段所有邮件都不发——巨鲸1号/2号也不发。"""
    n = _FakeNotifier(quiet_now=True)
    n.send("巨鲸1号异动")
    n.send("巨鲸2号异动")
    n.send("回撤")
    assert n.eq.qsize() == 0


def test_outside_dnd_all_email_sent():
    n = _FakeNotifier(quiet_now=False)
    n.send("巨鲸1号异动")
    n.send("新闻")
    assert n.eq.qsize() == 2


def test_round_level_never_emails():
    n = _FakeNotifier(quiet_now=False)
    n.send("整数关口", email=False)
    assert n.eq.qsize() == 0
    n2 = _FakeNotifier(quiet_now=True)
    n2.send("整数关口", email=False)
    assert n2.eq.qsize() == 0


def test_fast_alert_emails_outside_dnd():
    n = _FakeNotifier(quiet_now=False)
    n.send("急涨急跌")
    assert n.eq.qsize() == 1
