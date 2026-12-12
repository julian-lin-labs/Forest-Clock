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
    html = ds.PAGE
    # 视图与导航（桌面顶栏 + ≤820px 底部导航共用 VIEWS）
    assert 'id="v-alerts"' in html and "'alerts','告警','alerts'" in html and "NAVICONS" in html  # 阶段 7 验收修复：emoji 图标改 SVG
    assert 'id="arefresh"' not in html and "ptr-spin" in html  # iOS 规范: 下拉刷新唯一入口, 无刷新按钮
    for el in ("ahealth", "aalerts", "arisk"):
        assert f'id="{el}"' in html
    # 移动端三件套数据：健康 / 告警列表 / 风险，仅在告警视图拉取
    for path in ("api('/api/health')", "api('/api/alerts?limit=30')", "api('/api/risk')"):
        assert path in html
    # 一键操作走既有告警中心接口，按钮带 aria-label
    assert "alertAct('ack'" in html and "alertAct('snooze'" in html and "alertAct('clear'" in html
    assert "aria-label" in html and "静默60分" in html
    # 可达性/性能基本项：44px 触控目标、焦点可见、减动效、视口齐全、告警页 15s 节流
    assert "min-height:44px" in html
    assert ":focus-visible" in html and "prefers-reduced-motion" in html
    assert 'name="viewport"' in html and "now-S._alertsAt<15000" in html


@pytest.mark.skipif(shutil.which("node") is None, reason="node 不可用")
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
