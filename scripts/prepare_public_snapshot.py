"""块6 公开快照准备：导出 tracked 文件（剔除核心模型）、扫密钥与核心引用断裂，产出 MANIFEST。

只准备不推送：导出目录由 --out 指定（建议 scratch），本脚本不执行任何 git push。
出口径：核心模型文件（fc_model / model-spec）整文件排除；仍引用核心模型的文件引用
fc_model)列入 broken_core_refs 供人工决定加守卫/桩，脚本不擅自改写源码。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

CORE_EXCLUDED = {
    "src/research/fc_model.py",
    "design/model-spec-v1.md",
    "design/impl/fc_model.py",
    "tests/test_fc_model.py",
}
SKIP_PARTS = {".git", ".venv", "venv", "__pycache__", "node_modules"}

# 纯内部脚本：只在私有环境跑（依赖本机数据目录/凭据/内部台账），不进公开快照。
# 注意：scripts/public_stub/ 必须保留——它是公开版 src/research/fc_model.py 的来源，
# 且 scripts/prepare_public_snapshot.py 自己也要 import 它；剔除任何一个都会让快照自相矛盾。
INTERNAL_DROP = {
    "scripts/run_coverage_check.py",
    "scripts/run_event_study.py",
    "scripts/run_weekly_review_pack.py",
    "scripts/install_coverage_cron.sh",
    "scripts/install_feedback_cron.sh",
    "scripts/install_weekly_review_cron.sh",
}

# 断裂引用只认真实 import（注释/文档里提一句 fc_model 不算断裂）
CORE_IMPORT_RE = re.compile(
    r"(?m)^\s*(?:from\s+\S*fc_model\S*\s+import|from\s+\S+\s+import\s+[^\n]*\bfc_model\b|import\s+\S*fc_model\b)")

SECRET_PATTERNS = {
    "telegram_bot_token": re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,40}\b"),
    "openai_key": re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
    "github_token": re.compile(r"\b(?:ghp|gho)_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{30,}\b"),
    "aws_access_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "resend_key": re.compile(r"\bre_[A-Za-z0-9]{20,}\b"),
    "private_key_block": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "hardcoded_secret_assignment": re.compile(
        r"(?i)\b(?:api[_-]?key|secret|password|passwd)\s*[:=]\s*[\"'][^\"'\s]{12,}[\"']"),
}


def is_core_excluded(rel: str) -> bool:
    return rel in CORE_EXCLUDED or any(part in SKIP_PARTS for part in Path(rel).parts)


def scan_text(text: str, rel: str):
    hits = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for name, pat in SECRET_PATTERNS.items():
            if pat.search(line):
                hits.append({"file": rel, "line": lineno, "pattern": name})  # 不记录密钥原文
    return hits


def collect_files(source: Path):
    """git tracked 文件优先；非 git 树则走 walk（跳过缓存/数据大目录）。"""
    try:
        r = subprocess.run(["git", "-C", str(source), "ls-files"], capture_output=True,
                           text=True, timeout=60)
        if r.returncode == 0 and r.stdout.strip():
            return [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    except Exception:
        pass
    out = []
    for p in sorted(source.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(source).as_posix()
        if any(part in SKIP_PARTS for part in Path(rel).parts):
            continue
        if rel.startswith(("data/", "experiments/")):
            continue
        out.append(rel)
    return out


def prepare(source: Path, out_dir: Path):
    source, out_dir = Path(source), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    excluded, secret_hits, included, dropped, stubbed = [], [], [], [], []
    stub_dir = Path(__file__).resolve().parent / "public_stub"
    for rel in collect_files(source):
        if is_core_excluded(rel):
            excluded.append(rel)
            continue
        if rel in INTERNAL_DROP:
            dropped.append(rel)
            continue
        src = source / rel
        try:
            text = src.read_text(encoding="utf-8", errors="ignore")
            if src.stat().st_size > 512 * 1024:
                text = ""
        except OSError:
            text = ""
        secret_hits.extend(scan_text(text, rel))
        dst = out_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        included.append(rel)
    # 注入公开占位模块：核心模型文件不进快照，公开版靠它跑通（抛硬币方向，无真实预测）
    for stub in sorted(stub_dir.glob("*.py")):
        dst = out_dir / "src" / "research" / stub.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(stub, dst)
        stubbed.append(f"src/research/{stub.name}")
        if f"src/research/{stub.name}" not in included:
            included.append(f"src/research/{stub.name}")
    try:
        commit = subprocess.run(["git", "-C", str(source), "rev-parse", "--short", "HEAD"],
                                capture_output=True, text=True, timeout=30).stdout.strip()
    except Exception:
        commit = ""
    # 导出后复查：快照内是否还有指向缺失模块的 import（把快照当 source 再扫一遍真实存在性）
    verify = verify_snapshot(out_dir)
    manifest = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": str(source),
        "source_commit": commit,
        "included_count": len(included),
        "excluded_core": sorted(excluded),
        "dropped_internal": sorted(dropped),
        "public_stubs": sorted(stubbed),
        "broken_core_refs": verify["broken"],
        "secret_hits": secret_hits,
        "verify": verify,
        "files": sorted(included),
        "note": "准备件，未推送公开仓。核心模型整文件排除，公开版用 src/research/fc_model.py 占位桩"
                "（抛硬币方向，无真实预测）；内部脚本按 INTERNAL_DROP 剔除，理由见 dropped_internal。",
    }
    (out_dir / "MANIFEST.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


def verify_snapshot(out_dir: Path) -> dict:
    """在导出目录内复查：①核心 import 但目标模块是否已存在 ②核心文件是否缺席 ③关键模块能否导入。"""
    out_dir = Path(out_dir)
    broken = []
    # 公开版的 fc_model 是注入的桩，不算"核心文件泄漏"
    stub_paths = {f"src/research/{p.name}" for p in (Path(__file__).resolve().parent / "public_stub").glob("*.py")}
    core_check = CORE_EXCLUDED - stub_paths
    for rel in collect_files(out_dir):
        try:
            text = (out_dir / rel).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for m in re.finditer(r"(?m)^\s*from\s+(research[.\w]*)\s+import\s+([^\n#]+)", text):
            mod, names = m.group(1), m.group(2)
            modp = out_dir / "src" / Path(*mod.split("."))
            is_pkg = (modp / "__init__.py").exists() or modp.is_dir()
            if not (modp.with_suffix(".py").exists() or is_pkg):
                broken.append({"file": rel, "line": text[:m.start()].count("\n") + 1, "missing": mod})
                continue
            for nm in [x.strip().strip("()") for x in names.split(",")]:
                nm = nm.split(" as ")[0].strip()
                if not nm:
                    continue
                # 包分支：from research import fc_model → 可能导入子模块，也可能是模块内符号
                sub = modp / f"{nm}.py"
                if is_pkg and sub.exists():
                    continue
                f = modp.with_suffix(".py") if not is_pkg else modp / "__init__.py"
                body = f.read_text(encoding="utf-8", errors="ignore") if f.exists() else ""
                if not re.search(rf"(?m)^(?:def|class)\s+{re.escape(nm)}\b|^\s*{re.escape(nm)}\s*=",
                                 body):
                    broken.append({"file": rel, "line": text[:m.start()].count("\n") + 1,
                                   "missing": f"{mod}.{nm}"})
    core_present = [r for r in core_check if (out_dir / r).exists()]
    smoke = []
    py = sys.executable
    for mod in ("research.fc_model",):
        code = (f"import sys;sys.path.insert(0,'src');import {mod};"
                f"print(((getattr({mod},'__doc__','') or '').strip().splitlines() or ['ok'])[0][:40])")
        r = subprocess.run([py, "-c", code], cwd=str(out_dir), capture_output=True, text=True, timeout=120)
        smoke.append({"import": mod, "ok": r.returncode == 0,
                      "stderr": (r.stderr or "").strip().splitlines()[-1][:160] if r.returncode else ""})
    return {"broken": broken, "core_present": core_present, "smoke": smoke,
            "ok": not broken and not core_present and all(s["ok"] for s in smoke)}


def main(argv=None):
    ap = argparse.ArgumentParser(description="公开骨架快照准备（只导出不推送）")
    ap.add_argument("--source", default=str(Path(__file__).resolve().parent.parent))
    ap.add_argument("--out", required=True, help="导出目录（建议 scratch，绝不直接指向公开仓工作区）")
    args = ap.parse_args(argv)
    m = prepare(Path(args.source), Path(args.out))
    print(f"included={m['included_count']} excluded_core={len(m['excluded_core'])} "
          f"dropped_internal={len(m['dropped_internal'])} stubs={len(m['public_stubs'])} "
          f"broken_core_refs={len(m['broken_core_refs'])} secret_hits={len(m['secret_hits'])} "
          f"verify_ok={m['verify']['ok']} -> {args.out}")
    return 0 if m["verify"]["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
