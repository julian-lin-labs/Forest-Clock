"""块6 公开快照准备脚本：核心排除、引用断裂清单、密钥扫描（且不泄漏密钥原文）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import prepare_public_snapshot as pps  # noqa: E402  # type: ignore[import-not-found]


def _mk_tree(root: Path) -> None:
    (root / "src/research").mkdir(parents=True)
    (root / "src/research/fc_model.py").write_text("# core\n", encoding="utf-8")
    (root / "design").mkdir()
    (root / "design/model-spec-v1.md").write_text("# core spec\n", encoding="utf-8")
    (root / "src/app.py").parent.mkdir(parents=True, exist_ok=True)
    (root / "src/app.py").write_text("from research import fc_model\nprint('ok')\n", encoding="utf-8")
    (root / "README.md").write_text("# public ok; prose mentions fc_model but no import\n", encoding="utf-8")
    fake = "sk-" + "A" * 24  # 拼写避免本测试文件本身被扫出真命中
    (root / "src/leak.py").write_text(f'KEY = "{fake}"\n', encoding="utf-8")


def test_prepare_excludes_core_and_reports(tmp_path):
    src = tmp_path / "repo"
    _mk_tree(src)
    out = tmp_path / "export"
    m = pps.prepare(src, out)
    assert not (out / "design/model-spec-v1.md").exists()
    assert (out / "src/app.py").exists() and (out / "README.md").exists()
    assert "src/research/fc_model.py" in m["excluded_core"]
    # 核心文件不进快照；公开版由注入的 fc_model 占位桩满足 import，故不断链
    assert "src/research/fc_model.py" in m["public_stubs"]
    assert (out / "src/research/fc_model.py").read_text(encoding="utf-8").count("抛硬币") > 0
    assert m["broken_core_refs"] == []
    assert m["verify"]["ok"] is True
    assert any(h["file"] == "src/leak.py" and h["pattern"] == "openai_key" for h in m["secret_hits"])
    manifest_text = (out / "MANIFEST.json").read_text(encoding="utf-8")
    assert "sk-" + "A" * 24 not in manifest_text  # 密钥原文绝不进 MANIFEST
    json.loads(manifest_text)  # 合法 JSON


def test_verify_detects_missing_module(tmp_path):
    out = tmp_path / "export"
    (out / "src/ui").mkdir(parents=True)
    (out / "src/ui/x.py").write_text("from research.fc_model import nope\n", encoding="utf-8")
    v = pps.verify_snapshot(out)
    assert v["ok"] is False and v["broken"], v
    assert v["broken"][0]["missing"].startswith("research.fc_model")


def test_verify_detects_missing_symbol(tmp_path):
    out = tmp_path / "export"
    (out / "src/research").mkdir(parents=True)
    (out / "src/research/fc_model.py").write_text("def other():\n    pass\n", encoding="utf-8")
    (out / "src/ui").mkdir(parents=True)
    (out / "src/ui/x.py").write_text("from research import fc_model\n", encoding="utf-8")
    v = pps.verify_snapshot(out)
    assert v["ok"] is True  # 子模块存在即可
    (out / "src/ui/x.py").write_text("from research.fc_model import missing_fn\n", encoding="utf-8")
    v = pps.verify_snapshot(out)
    assert v["ok"] is False and v["broken"][0]["missing"] == "research.fc_model.missing_fn"


def test_is_core_excluded_paths():
    assert pps.is_core_excluded("src/research/fc_model.py")
    assert pps.is_core_excluded("design/impl/fc_model.py")
    assert pps.is_core_excluded(".venv/lib/x.py")
    assert not pps.is_core_excluded("src/ui/dashboard_server.py")
    assert not pps.is_core_excluded("scripts/check_interval_calibration.py")


def test_export_is_self_consistent_and_reexportable(tmp_path):
    """快照必须自洽：保留了 prepare 脚本就必须保留 public_stub，且在快照内能再导出一次。"""
    src = tmp_path / "repo"
    _mk_tree(src)
    stub = src / "scripts/public_stub"
    stub.mkdir(parents=True)
    (src / "scripts/prepare_public_snapshot.py").write_text("# exporter\n", encoding="utf-8")
    (stub / "fc_model.py").write_text('"""桩：抛硬币占位。"""\n', encoding="utf-8")
    out = tmp_path / "export"
    m = pps.prepare(src, out)
    assert (out / "scripts/public_stub/fc_model.py").exists()
    assert m["broken_core_refs"] == [] and m["verify"]["ok"] is True
    m2 = pps.prepare(out, tmp_path / "export2")     # 快照内再导一次
    assert m2["verify"]["ok"] is True, m2["broken_core_refs"]
