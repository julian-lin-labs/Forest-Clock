"""阶段 2 总验收回归测试：

- 裸启动等价于 systemd 服务：无 PYTHONPATH 直接执行 dashboard_server.py --selftest
  必须全绿（曾因 market_client 依赖 ingest.*、脚本只把 src/ui 加入路径，
  在 PYTHONPATH=src 下全绿、systemd 重启却 ModuleNotFoundError）。
- DND 时段整点摘要电报照发（f91d2f7）：_digest_once 在免打扰时段仍调用
  notify.send；邮件由 Notifier 内部 DND 门控静默（见 test_email_quiet_hours.py）。
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import ui.dashboard_server as ds
from ui.dashboard_server import Engine

REPO = Path(__file__).resolve().parents[1]


def test_bare_selftest_without_pythonpath():
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc = subprocess.run(
        [sys.executable, str(REPO / "src/ui/dashboard_server.py"), "--selftest"],
        cwd=str(REPO), env=env, capture_output=True, text=True, timeout=180,
    )
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    assert "47 通过" in proc.stdout


class _CaptureNotify:
    def __init__(self):
        self.sent = []

    def send(self, text, **kw):
        self.sent.append((text, kw))


def _eng_stub():
    eng = Engine.__new__(Engine)
    eng.lock = type("L", (), {"__enter__": lambda self: None,
                                "__exit__": lambda *a: False})()
    eng.status = {"phase": "运行中", "last_cycle": 0, "errors": {}, "health": {}}
    eng.last_digest_hour = 0
    eng.notify = _CaptureNotify()
    eng.digest = lambda: "DIGEST-TEXT"
    return eng


def test_digest_once_sends_telegram_in_dnd(monkeypatch):
    """21:00（DND 内）整点后 10 秒：_digest_once 仍发摘要（电报），同小时不重复。"""
    fake_ts = datetime(2026, 12, 11, 21, 0, 10).timestamp()
    monkeypatch.setattr(ds.time, "time", lambda: fake_ts)
    eng = _eng_stub()
    eng._digest_once()
    assert eng.notify.sent == [("DIGEST-TEXT", {"email": False})]
    # 同一小时桶内第二次调用不重发
    eng._digest_once()
    assert len(eng.notify.sent) == 1
    assert eng.status["health"]["digest"]["ok"] is True
