"""巨鲸 builder dex (xyz) 持仓采集：主 dex 之外的 xyz:XYZ100 不再漏显。"""
from __future__ import annotations

import pytest

import ui.whale as whale_mod
from ui.whale import HyperliquidWhale


def _state(coin, szi, entry, account, margin):
    return {
        "marginSummary": {"accountValue": str(account), "totalMarginUsed": str(margin)},
        "assetPositions": [{"position": {
            "coin": coin, "szi": str(szi), "entryPx": str(entry),
            "leverage": {"value": 20, "type": "cross"},
            "unrealizedPnl": "10", "liquidationPx": None,
        }}],
    }


def test_fetch_state_merges_xyz_dex(monkeypatch):
    def fake_post(body):
        if body.get("dex") == "xyz":
            return _state("xyz:XYZ100", -1000, 26304.64, 300, 30)
        return _state("BTC", -200, 50742.6, 1000, 100)

    monkeypatch.setattr(whale_mod, "_post", fake_post)
    w = HyperliquidWhale(address="0x1", label="巨鲸1号")
    st = w._fetch_state()
    coins = [p["coin"] for p in st["positions"]]
    assert coins == ["BTC", "xyz:XYZ100"]
    assert st["account_value"] == pytest.approx(1300)
    assert st["margin_used"] == pytest.approx(130)
    assert st["xyz_account_value"] == pytest.approx(300)
    xyz = st["positions"][1]
    assert xyz["side"] == "空" and xyz["szi"] == -1000.0
    assert xyz["notional"] == pytest.approx(1000 * 26304.64)


def test_fetch_state_xyz_failure_degrades_to_main_only(monkeypatch):
    def fake_post(body):
        if body.get("dex") == "xyz":
            raise RuntimeError("dex down")
        return _state("BTC", 1, 50000, 1000, 100)

    monkeypatch.setattr(whale_mod, "_post", fake_post)
    w = HyperliquidWhale(address="0x1", label="t")
    st = w._fetch_state()
    assert [p["coin"] for p in st["positions"]] == ["BTC"]
    assert st["account_value"] == pytest.approx(1000)
    assert st["xyz_account_value"] == 0.0


def _tick_whale(monkeypatch, joined):
    def fake_post(body):
        if body.get("type") == "userFills":
            return []
        if body.get("dex") == "xyz":
            return _state("xyz:XYZ100", -1000, 26304.64, 300, 30)
        return _state("BTC", -200, 50742.6, 1000, 100)

    monkeypatch.setattr(whale_mod, "_post", fake_post)
    w = HyperliquidWhale(address="0x1", label="巨鲸1号", joined_account_value=joined)
    ok, err = w._tick()
    assert ok, err
    return w


def test_xyz_baseline_adjusted_once(monkeypatch):
    # 旧基线（主 dex 口径 1000）首 tick 并入 xyz 当前值 300 → 1300，且只调一次
    w = _tick_whale(monkeypatch, joined=1000.0)
    assert w.joined_account_value == pytest.approx(1300)
    assert w._xyz_baseline_adjusted is True
    ok, err = w._tick()
    assert ok, err
    assert w.joined_account_value == pytest.approx(1300)


def test_new_whale_baseline_is_merged_without_double_count(monkeypatch):
    w = _tick_whale(monkeypatch, joined=None)
    assert w.joined_account_value == pytest.approx(1300)
    assert w._xyz_baseline_adjusted is True


def test_xyz_baseline_flag_persists_in_config(monkeypatch):
    w = _tick_whale(monkeypatch, joined=1000.0)
    cfg = w.to_config()
    assert cfg["xyz_baseline_adjusted"] is True
    w2 = HyperliquidWhale.from_config(cfg)
    assert w2._xyz_baseline_adjusted is True
    ok, err = w2._tick()
    assert ok, err
    assert w2.joined_account_value == pytest.approx(1300)
