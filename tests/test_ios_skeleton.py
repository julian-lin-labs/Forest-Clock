"""iOS App 骨架结构回归：工程文件、源文件与 pbxproj 引用一致，只消费公开接口。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IOS = ROOT / "ios" / "ForestClock"
SWIFT_FILES = ["ForestClockApp.swift", "ContentView.swift", "APIClient.swift", "Models.swift",
               "Theme.swift", "MarketView.swift", "PositionView.swift", "NewsView.swift", "KLineChart.swift"]


def test_ios_skeleton_structure():
    pbx = (ROOT / "ios" / "ForestClock.xcodeproj" / "project.pbxproj").read_text(encoding="utf-8")
    for f in SWIFT_FILES:
        assert (IOS / f).exists(), f
        assert f in pbx, f  # 每份源文件都在工程里挂名
    assert "Assets.xcassets" in pbx
    assert (IOS / "Assets.xcassets" / "AppIcon.appiconset" / "Contents.json").exists()
    assert (ROOT / "ios" / "README.md").exists()


def test_ios_client_uses_public_endpoints_only():
    src = "\n".join((IOS / f).read_text(encoding="utf-8") for f in SWIFT_FILES)
    assert "julian-vostro-13-5310.tailef7f46.ts.net" in src  # Tailscale Serve 直连
    for ep in ("api/state", "api/calibration", "api/klines", "api/alerts", "api/hist/trades", "api/mypos"):
        assert ep in src, ep
    assert "fc_model" not in src and "model/interval" not in src  # 核心模型不进 App
    assert "Task.sleep(nanoseconds: 5_000_000_000)" in src  # 5 秒轮询
