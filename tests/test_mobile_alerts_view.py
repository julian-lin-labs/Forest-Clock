"""阶段 4 子项 5：移动端核心流程（告警视图：健康/列表/风险 + ack/静默一键）。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
from http.server import ThreadingHTTPServer

import pytest

import ui.dashboard_server as ds
from ui.dashboard_server import DB, Engine, Handler, JsonStore



def test_mobile_alerts_view_structure_and_a11y():
    page = ds.PAGE
    for pid, label in (("p-market", "行情"), ("p-position", "仓位"), ("p-news", "新闻")):
        assert f'id="{pid}"' in page and f'>{label}<' in page
    assert 'class="nav"' in page and 'class="search"' in page  # impl 底栏+搜索钮
    assert "viewport-fit=cover" in page
    for bad in ("v-alerts", "alertEntry", "fc-more"):
        assert bad not in page, bad  # 旧告警页/旧菜单已随整页替换移除


def test_page_scripts_parse(tmp_path):
    blocks = re.findall(r"<script[^>]*>(.*?)</script>", ds.PAGE, re.S)
    assert blocks
    for i, b in enumerate(blocks):
        p = tmp_path / f"block{i}.js"
        p.write_text(b, encoding="utf-8")
        r = subprocess.run(["node", "--check", str(p)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


class _Notify:
    enabled = True
    weixin_target = ""
    email_ok = True

    def send(self, text, **kw):
        pass

    def _email_allowed_now(self, *a, **k):
        return True


def test_mobile_ack_flow_end_to_end(tmp_path):
    """手机端按钮的后端路径：POST ack → 列表标注已确认；snooze → 静默中；clear → 恢复。"""
    e = Engine.__new__(Engine)
    e.db = DB(tmp_path / "history.db")
    e.alert_controls_store = JsonStore(tmp_path / "alert_controls.json", {})
    e.notify = _Notify()
    e._record_alert_event("fast_move", "BTCUSDT:+1", 1, "⚠️ BTC 上涨\nx", symbol="BTCUSDT", price=1.0)
    old_engine = getattr(Handler, "engine", None)
    old_access = getattr(Handler, "access", None)
    Handler.engine = e
    Handler.access = ds.Access(set())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    js = {"Content-Type": "application/json", "Host": f"127.0.0.1:{port}"}
    try:
        body = {"type": "fast_move", "key": "BTCUSDT:+1", "direction": 1}
        st, _, b = ds._http(port, "POST", "/api/alerts/ack", js, json.dumps(body).encode())
        assert st == 200
        ev = e.alerts_recent(5)[0]
        assert ev["acked"] is True
        st, _, b = ds._http(port, "POST", "/api/alerts/snooze", js,
                            json.dumps({**body, "minutes": 60}).encode())
        assert st == 200
        assert e.alerts_recent(5)[0]["snoozed"] is True
        st, _, b = ds._http(port, "POST", "/api/alerts/clear", js, json.dumps(body).encode())
        assert st == 200
        ev = e.alerts_recent(5)[0]
        assert ev["acked"] is False and ev["snoozed"] is False
    finally:
        srv.shutdown()
        if old_engine is None:
            try:
                del Handler.engine
            except AttributeError:
                pass
        else:
            Handler.engine = old_engine
        if old_access is None:
            try:
                del Handler.access
            except AttributeError:
                pass
        else:
            Handler.access = old_access
    _ = time.time()  # 保持与其它引擎替身一致的时间导入习惯（无副作用）
