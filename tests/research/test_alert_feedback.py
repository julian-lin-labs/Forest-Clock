"""告警/预测反馈闭环（阶段 3 子项 4）单测：前向评估、校准、重复率、确定性、CLI 加载层。"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

from research.alert_feedback import (
    build_feedback_markdown,
    build_feedback_report,
    compute_records_hash,
)

T0 = 1_700_000_040_000  # 整分钟对齐的基准时刻（ms)
MIN = 60_000


def _rec(rid, t_pred, direction=1, k="BTC_short", src="live", price0=100.0, **kw):
    r = {
        "id": rid, "ts": t_pred, "k": k, "hz": "short", "t_pred": t_pred,
        "matures": t_pred + 60 * MIN, "price0": price0, "p": 0.6,
        "direction": direction, "src": src, "resolved": 0,
        "ret": None, "y": None, "hit": None, "cover": None,
    }
    r.update(kw)
    return r


def _prices(overrides=None, minutes=300, base=100.0):
    overrides = overrides or {}
    return {"BTCUSDT": [(T0 + i * MIN, overrides.get(i, base)) for i in range(minutes + 1)]}


def _build(records, trades=(), prices=None, **kw):
    return build_feedback_report(
        records=list(records), trades=list(trades),
        price_series=prices if prices is not None else _prices(),
        horizons_min=(15, 60, 1440), git_commit="deadbeef",
        generated_at="2026-12-11T00:00:00+00:00", **kw)


def test_forward_horizons_hit_false_and_unavailable():
    prices = _prices({15: 110.0, 60: 90.0})
    records = [
        _rec(1, T0, direction=1),    # 15m: +10% 命中；1h: -10% 未命中
        _rec(2, T0, direction=-1),   # 15m: -10% 未命中；1h: +10% 命中
        _rec(3, T0, direction=1),    # 同 1
        _rec(4, T0, direction=0),    # 中性剔除
        _rec(5, T0 + 10_000 * MIN, direction=1, k="BTC_short"),  # 超出价格序列
    ]
    report = _build(records, prices=prices)
    h15 = report["forward_horizons_live"]["15m"]
    assert h15["overall"]["n"] == 3
    assert h15["overall"]["hits"] == 2
    assert h15["overall"]["hit_rate"] == pytest.approx(2 / 3)
    assert h15["overall"]["false_alarm_rate"] == pytest.approx(1 / 3)
    assert h15["overall"]["mean_signed_ret"] == pytest.approx(0.1 / 3)
    assert h15["n_neutral_excluded"] == 1
    assert h15["n_unavailable_price"] == 1
    assert h15["by_k"]["BTC_short"]["n"] == 3
    h1 = report["forward_horizons_live"]["1h"]["overall"]
    assert h1["hits"] == 1 and h1["hit_rate"] == pytest.approx(1 / 3)
    # 24h 目标全部超出 300 分钟价格序列
    assert report["forward_horizons_live"]["24h"]["overall"]["n"] == 0
    assert report["forward_horizons_live"]["24h"]["n_unavailable_price"] == 4


def test_warm_strictly_separated_from_live():
    records = [
        _rec(1, T0, direction=1, src="live"),
        _rec(2, T0, direction=1, src="warm", resolved=1, p=0.9, y=1, hit=1, cover=1),
        _rec(3, T0, direction=1, src="mystery"),
    ]
    report = _build(records)
    assert report["sources"]["n_live"] == 1
    assert report["sources"]["n_warm"] == 1
    assert report["sources"]["n_other_src"] == 1
    assert report["forward_horizons_live"]["15m"]["overall"]["n"] == 1
    assert report["calibration"]["live"]["n_resolved"] == 0
    assert report["calibration"]["warm_historical_not_online"]["n_resolved"] == 1
    assert any("warm 记录" in g and "不计入线上口径" in g for g in report["gaps"])
    assert any("其他src" not in g and "src 非 live/warm" in g for g in report["gaps"])


def test_calibration_buckets_brier_and_coverage():
    records = [
        _rec(1, T0, direction=0, resolved=1, p=0.85, y=1, hit=1, cover=1),
        _rec(2, T0, direction=0, resolved=1, p=0.85, y=0, hit=0, cover=0),
        _rec(3, T0, direction=0, resolved=1, p=0.15, y=0, hit=1, cover=1),
        _rec(4, T0, direction=0, resolved=0, p=0.5, y=None),  # 未结算不入校准
        _rec(5, T0, direction=0, resolved=1, p=1.0, y=1, hit=1, cover=1),  # p=1 落最后一桶
    ]
    cal = _build(records)["calibration"]["live"]
    assert cal["n_resolved"] == 4
    assert cal["brier"] == pytest.approx(((0.15) ** 2 + (0.85) ** 2 + (0.15) ** 2 + 0.0) / 4)
    assert cal["own_horizon_hit_rate"] == pytest.approx(3 / 4)
    assert cal["interval_coverage"] == pytest.approx(3 / 4)
    b8 = next(b for b in cal["buckets"] if b["bucket"] == "0.8-0.9")
    assert b8["n"] == 2 and b8["mean_p"] == pytest.approx(0.85)
    assert b8["realized_up_rate"] == pytest.approx(0.5)
    b9 = next(b for b in cal["buckets"] if b["bucket"] == "0.9-1.0")
    assert b9["n"] == 1 and b9["realized_up_rate"] == 1.0
    empty = next(b for b in cal["buckets"] if b["bucket"] == "0.5-0.6")
    assert empty["n"] == 0 and empty["mean_p"] is None and empty["gap"] is None


def test_duplicate_rate_window_and_direction():
    records = [
        _rec(1, T0, direction=1),
        _rec(2, T0 + 30 * MIN, direction=1),    # 同向 30m 内：重复
        _rec(3, T0 + 120 * MIN, direction=1),   # 距上一条同向 90m：非重复
        _rec(4, T0 + 40 * MIN, direction=-1),   # 反向首条：非重复
        _rec(5, T0 + 50 * MIN, direction=-1),   # 同向 10m 内：重复
        _rec(6, T0 + 35 * MIN, direction=0),    # 中性不计
    ]
    dup = _build(records)["duplicate_rate_live"]
    assert dup["n_directional"] == 5
    assert dup["n_repeats"] == 2
    assert dup["duplicate_rate"] == pytest.approx(2 / 5)
    assert dup["by_k"]["BTC_short"]["n_repeats"] == 2


def test_trade_stats_by_k_and_reason():
    trades = [
        {"id": 1, "k": "BTC_short", "pnl": 10.0, "p": 0.6, "reason": "止损"},
        {"id": 2, "k": "BTC_short", "pnl": -5.0, "p": 0.6, "reason": "止损"},
        {"id": 3, "k": "ETH_long", "pnl": 0.0, "p": 0.5, "reason": "到期结算"},
    ]
    st = _build([_rec(1, T0)], trades=trades)["sim_trades"]
    assert st["n"] == 3 and st["win_rate"] == pytest.approx(1 / 3)
    assert st["total_pnl"] == pytest.approx(5.0)
    assert st["by_reason"]["止损"]["win_rate"] == pytest.approx(0.5)
    assert st["by_k"]["ETH_long"]["total_pnl"] == 0.0


def test_deterministic_and_hash_sensitive():
    records = [_rec(1, T0, direction=1)]
    r1 = _build(records)
    r2 = _build(records)
    assert json.dumps(r1, ensure_ascii=False, sort_keys=True) == \
        json.dumps(r2, ensure_ascii=False, sort_keys=True)
    assert len(r1["data_hash"]) == 64 and len(r1["config"]["config_hash"]) == 64
    # 价格变化或记录变化都必须改变数据哈希
    assert compute_records_hash(records, [], _prices({15: 101.0})) != r1["data_hash"]
    changed = [_rec(1, T0, direction=1, p=0.61)]
    assert compute_records_hash(changed, [], _prices()) != r1["data_hash"]


def test_empty_report_no_crash_and_gap_notes():
    report = build_feedback_report(records=[], trades=[], price_series={},
                                   git_commit="deadbeef",
                                   generated_at="2026-12-11T00:00:00+00:00")
    assert report["forward_horizons_live"]["15m"]["overall"]["hit_rate"] is None
    assert report["calibration"]["live"]["brier"] is None
    assert any("未注入价格序列" in g for g in report["gaps"])
    md = build_feedback_markdown(report)
    assert "alerts 表仅存" in md and "未用预测数据冒充告警表现" in md
    assert "数据哈希" in md and "前向评估" in md


def test_markdown_labels_warm_not_online():
    report = _build([_rec(1, T0, src="warm", resolved=1, p=0.7, y=1, hit=1, cover=1)])
    md = build_feedback_markdown(report)
    assert "非线上" in md and "15m" in md and "重复率" in md


def _load_cli_module():
    path = Path(__file__).resolve().parents[2] / "scripts" / "run_alert_feedback.py"
    spec = importlib.util.spec_from_file_location("run_alert_feedback", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cli_fetch_paginates_and_drops_incomplete():
    mod = _load_cli_module()
    all_rows = [[T0 + i * MIN, "100", "100", "100", str(100 + i), "1"] for i in range(1500)]

    class FakeClient:
        def __init__(self):
            self.calls = 0

        def get(self, path, params):
            self.calls += 1
            rows = [r for r in all_rows if params["startTime"] <= r[0] <= params["endTime"]][:params["limit"]]
            return rows + [[params["endTime"] + MIN, "0", "0", "0", "999", "0"]]  # 未收盘根（越界）

    end = T0 + 1499 * MIN
    series = mod.fetch_price_series(FakeClient(), ["BTCUSDT"], T0, end)
    pts = series["BTCUSDT"]
    assert len(pts) == 1500
    assert pts[0] == (T0, 100.0) and pts[-1] == (end, 100 + 1499.0)


def test_cli_load_records_readonly_and_as_of_filter(tmp_path):
    mod = _load_cli_module()
    db = tmp_path / "history.db"
    c = sqlite3.connect(str(db))
    c.execute("CREATE TABLE predictions(id INTEGER PRIMARY KEY, ts,k,hz,t_pred,matures,"
              "price0,p,direction,src,resolved,ret,y,hit,cover)")
    c.execute("CREATE TABLE trades(id INTEGER PRIMARY KEY, ts,k,pnl,p,reason)")
    for rid, t in ((1, T0), (2, T0 + 60 * MIN), (3, T0 + 120 * MIN)):
        c.execute("INSERT INTO predictions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (rid, t, "BTC_short", "short", t, t, 100.0, 0.6, 1, "live", 0, None, None, None, None))
    c.execute("INSERT INTO trades VALUES(1,?,'BTC_short',3.5,0.6,'止损')", (T0 + 30 * MIN,))
    c.execute("INSERT INTO trades VALUES(2,?,'BTC_short',9.9,0.6,'止损')", (T0 + 120 * MIN,))
    c.commit(); c.close()

    records, trades = mod.load_records(str(db), as_of_ms=T0 + 60 * MIN)
    assert [r["id"] for r in records] == [1, 2]
    assert trades == [{"id": 1, "k": "BTC_short", "pnl": 3.5, "p": 0.6, "reason": "止损"}]
    all_records, _ = mod.load_records(str(db))
    assert len(all_records) == 3
