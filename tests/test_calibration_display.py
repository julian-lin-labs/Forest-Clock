"""阶段 4 子项 3：概率校准映射、校准状态接口、看板/摘要诚实展示（长线降级）。"""
from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer

import pytest

import ui.dashboard_server as ds
from ui.dashboard_server import DB, Engine, Handler


def test_calibrate_p_clamps_interpolates_monotonic():
    assert ds.calibrate_p(None) is None
    assert ds.calibrate_p(0.0) == ds.CALIBRATION_POINTS[0][1]
    assert ds.calibrate_p(1.0) == ds.CALIBRATION_POINTS[-1][1]
    # 0.405 位于 (0.36,0.4712)-(0.45,0.5041) 中点附近
    assert ds.calibrate_p(0.405) == pytest.approx(0.4712 + 0.5 * (0.5041 - 0.4712))
    vals = [ds.calibrate_p(i / 100) for i in range(101)]
    assert all(a <= b + 1e-12 for a, b in zip(vals, vals[1:])), "映射整体单调不减"
    assert all(0.4 < v < 0.6 for v in vals), "校准后概率应被压回合理区间"


def _engine_with_db(tmp_path):
    e = Engine.__new__(Engine)
    e.db = DB(tmp_path / "history.db")
    return e


def test_calibration_status_from_resolved_live(tmp_path):
    e = _engine_with_db(tmp_path)
    rows = [(0.8, 1, 1, 1), (0.8, 0, 0, 0), (0.2, 0, 1, 1), (0.2, 1, 0, 0)]
    for p, y, hit, cover in rows:
        e.db.run("INSERT INTO predictions(k,src,resolved,p,y,hit,cover) VALUES('BTC_short','live',1,?,?,?,?)",
                 (p, y, hit, cover))
    # warm 与未结算不入统计
    e.db.run("INSERT INTO predictions(k,src,resolved,p,y,hit,cover) VALUES('BTC_short','warm',1,0.9,1,1,1)")
    e.db.run("INSERT INTO predictions(k,src,resolved,p,y,hit,cover) VALUES('BTC_short','live',0,0.9,NULL,NULL,NULL)")
    st = e.calibration_status()
    assert st["n_resolved_live"] == 4
    assert st["hit_rate"] == pytest.approx(0.5)
    assert st["coverage"] == pytest.approx(0.5)
    assert st["brier"] == pytest.approx(((0.2) ** 2 + (0.8) ** 2 + (0.2) ** 2 + (0.8) ** 2) / 4)
    b8 = next(b for b in st["bins"] if b["bucket"] == "0.8-0.9")
    assert b8["n"] == 2 and b8["up_rate"] == pytest.approx(0.5)
    assert st["mapping_points"] == ds.CALIBRATION_POINTS


def _digest_engine():
    e = Engine.__new__(Engine)
    e.lock = threading.RLock()
    e.prices = {}
    e.stock_q = {}
    e._sl = []
    e.stock_list = lambda: []
    e.pos = {k: {"side": 0, "qty": 0, "entry": 0, "price": 0, "hz": "short", "sym": "BTCUSDT",
                 "realized": 0, "exit_ms": 0, "flat_reason": "", "trades": []} for k in ds.KEYS}
    e.status = {"phase": "运行中", "last_cycle": 0, "errors": {}, "health": {}}
    e.news = type("N", (), {"items": [], "highlights": lambda self: [], "stock_items": []})()
    e.watchlist = type("WL", (), {"list": lambda self: [], "get": lambda self, a: None})()
    e.models = {k: type("M", (), {"st_wf": lambda self: {"n": 0, "neff": 0},
                                   "st_live": lambda self: {"n": 0}})() for k in ds.KEYS}
    e.pred = {
        "BTC_short": {"k": "BTC_short", "p": 0.8, "dir": 1, "mu": 0.01, "q10": -0.02, "q90": 0.03},
        "BTC_long": {"k": "BTC_long", "p": 0.75, "dir": 1, "mu": 0.02, "q10": -0.05, "q90": 0.06},
    }
    return e


def test_digest_calibrated_and_long_downgraded():
    out = _digest_engine().digest()
    # 短线：校准后概率（0.8→0.5041→50%）为主数字，原始值同行可见
    assert "校准后50%" in out and "原始80%" in out
    # 长线：降级为参考信息，不再以看多口吻推送
    long_line = [ln for ln in out.splitlines() if "参考信息（长线方向未证实）" in ln]
    assert long_line and "看多" not in long_line[0]
    assert "长线方向未证实" in out and "未来 15 天（参考信息）" in out
    # 子项 4 诚实展示：短线 p=0.8 落 n=6 分箱 → 样本不足；长线 → 24h样本408·命中34%（未证实）
    assert "样本不足(n=6)" in out
    assert "24h样本408·命中34%" in out


def test_calib_annotation_verdicts():
    assert ds.calib_annotation(0.15, "short") == {"calib_n": 7, "calib_hit": 0.4286, "calib_verdict": "insufficient"}
    a = ds.calib_annotation(0.45, "short")
    assert a["calib_n"] == 268 and a["calib_verdict"] == "unproven"
    assert ds.calib_annotation(0.8, "long") == {"calib_n": 408, "calib_hit": 0.3407, "calib_verdict": "unproven"}
    assert ds.calib_annotation(None, "short")["calib_verdict"] == "insufficient"


def test_page_html_uses_calibrated_probability():
    html = ds.PAGE
    assert "v.p_cal" in html and "参考信息" in html and "24h样本" in html and "未证实优势" in html
    assert "样本不足" in html and "calib_verdict" in html and "calib_n" in html
    assert "子模型（原始p）" in html


def test_calibration_endpoint(tmp_path):
    e = _engine_with_db(tmp_path)
    e.db.run("INSERT INTO predictions(k,src,resolved,p,y,hit,cover) VALUES('BTC_short','live',1,0.6,1,1,1)")
    old_engine = getattr(Handler, "engine", None)
    old_access = getattr(Handler, "access", None)
    Handler.engine = e
    Handler.access = ds.Access(set())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        st, _, b = ds._http(port, "GET", "/api/calibration", {"Host": f"127.0.0.1:{port}"})
        assert st == 200
        body = json.loads(b)
        assert body["n_resolved_live"] == 1 and body["hit_rate"] == 1.0
        assert body["mapping_points"][0] == [0.17, 0.4712]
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
