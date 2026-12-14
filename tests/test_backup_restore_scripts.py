"""块6 备份/恢复脚本演练（tmp 假仓）：正常恢复/损坏tar/高版本库三路径，原数据不动。"""
from __future__ import annotations

import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run(cmd, cwd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=120, cwd=str(cwd))


def _make_db(path: Path, version: int, n: int = 3) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE t(id INTEGER)")
    con.executemany("INSERT INTO t VALUES(?)", [(i,) for i in range(n)])
    con.execute(f"PRAGMA user_version={version}")
    con.commit()
    con.close()


def _fake_repo(base: Path) -> Path:
    (base / "scripts").mkdir(parents=True)
    for name in ("backup.sh", "restore.sh"):
        shutil.copy2(ROOT / "scripts" / name, base / "scripts" / name)
    _make_db(base / "data/dashboard/history.db", 2)
    (base / "data/dashboard/state.json").write_text('{"ok": 1}', encoding="utf-8")
    return base


def _count(db: Path) -> int:
    con = sqlite3.connect(db)
    try:
        return con.execute("SELECT COUNT(*) FROM t").fetchone()[0]
    finally:
        con.close()


def test_backup_restore_roundtrip_and_rejections(tmp_path):
    repo = _fake_repo(tmp_path / "repo")
    outdir = tmp_path / "backups"
    r = _run(["bash", "scripts/backup.sh", str(outdir)], repo)
    assert r.returncode == 0, r.stdout + r.stderr
    tars = sorted(outdir.glob("backup-*.tar.gz"))
    assert len(tars) == 1
    archive = tars[0]

    # 1) 正常恢复：目标原有标记被留底到 .bak-*，恢复库行数一致
    target = tmp_path / "recovered"
    target.mkdir()
    (target / "MARKER").write_text("old", encoding="utf-8")
    r = _run(["bash", "scripts/restore.sh", str(archive), str(target)], repo)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _count(target / "dashboard/history.db") == 3
    assert not (target / "MARKER").exists()
    assert list(tmp_path.glob("recovered.bak-*/MARKER"))

    # 2) 损坏 tar：exit 1 且原目标逐字不动
    bad = tmp_path / "bad.tar.gz"
    bad.write_bytes(b"not a tar")
    keep = tmp_path / "keep"
    keep.mkdir()
    (keep / "MARKER").write_text("keep-me", encoding="utf-8")
    r = _run(["bash", "scripts/restore.sh", str(bad), str(keep)], repo)
    assert r.returncode == 1, r.stdout + r.stderr
    assert (keep / "MARKER").read_text(encoding="utf-8") == "keep-me"

    # 3) 高版本库（user_version=99 > 代码 2）：exit 1 且原目标不动
    stage = tmp_path / "stage/dashboard"
    _make_db(stage / "history.db", 99)
    hi = tmp_path / "hi.tar.gz"
    r = _run(["tar", "-czf", str(hi), "-C", str(stage.parent),
              "dashboard"], tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    r = _run(["bash", "scripts/restore.sh", str(hi), str(keep)], repo)
    assert r.returncode == 1, r.stdout + r.stderr
    assert (keep / "MARKER").read_text(encoding="utf-8") == "keep-me"
