#!/usr/bin/env bash
# 一键恢复：解包备份 tar.gz 覆盖 data/（覆盖前先把现有目录改名 .bak-<ts> 留底）。
# 用法：bash scripts/restore.sh data/backups/backup-<ts>.tar.gz [数据根目录，默认 data]
# 恢复前请先停服务（dashboard_server / run_ingest --loop）。
set -euo pipefail

if [ $# -lt 1 ]; then
  echo "用法：$0 <backup.tar.gz> [数据根目录，默认 data]" >&2
  exit 2
fi

ARCHIVE="$1"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_ROOT="${2:-${REPO_ROOT}/data}"
TS="$(date +%Y%m%d-%H%M%S)"

if [ ! -f "${ARCHIVE}" ]; then
  echo "[restore] 找不到备份文件：${ARCHIVE}" >&2
  exit 1
fi

echo "[restore] 备份：${ARCHIVE}"
echo "[restore] 目标：${DATA_ROOT}"

# 1) 停服务提示（不自动 kill，避免破坏性操作）
if pgrep -f "dashboard_server.py" >/dev/null 2>&1; then
  echo "[restore] 警告：检测到 dashboard_server.py 正在运行，恢复前请先停服务。"
fi

# 2) 现有数据改名留底（不删除）；备份文件若在 data/ 内需先复制出来，避免改名后路径失效
ARCHIVE_TMP="$(mktemp)"
cp -a "${ARCHIVE}" "${ARCHIVE_TMP}"
if [ -d "${DATA_ROOT}" ]; then
  mv "${DATA_ROOT}" "${DATA_ROOT}.bak-${TS}"
  echo "[restore] 现有数据已改名为：${DATA_ROOT}.bak-${TS}"
fi
mkdir -p "${DATA_ROOT}"

# 3) 解包（用临时副本，原备份可能已在被改名的目录里）
tar -xzf "${ARCHIVE_TMP}" -C "${DATA_ROOT}"
rm -f "${ARCHIVE_TMP}"
echo "[restore] 已解包到：${DATA_ROOT}"

# 4) 恢复后自检：校验数据库结构版本（用标准库 sqlite3 直接读 PRAGMA user_version，不依赖仓库代码）
DB="${DATA_ROOT}/dashboard/history.db"
if [ -f "${DB}" ]; then
  EXPECTED_VERSION="${TB_SCHEMA_VERSION:-1}"
  ACTUAL_VERSION="$(python3 - "${DB}" <<'PY'
import sqlite3, sys
con = sqlite3.connect(sys.argv[1])
print(con.execute("PRAGMA user_version").fetchone()[0])
con.close()
PY
)"
  echo "[restore] schema_version = ${ACTUAL_VERSION} (expected <= ${EXPECTED_VERSION}, 旧库启动时自动升级)"
  if [ "${ACTUAL_VERSION}" -gt "${EXPECTED_VERSION}" ] 2>/dev/null; then
    echo "[restore] 错误：schema_version 高于当前代码支持，结构版本不符（恢复到更新的备份但代码是旧版本）。" >&2
    exit 1
  fi
  echo "[restore] 数据库结构版本校验通过（≤ 期望版本，启动时自动升级到 ${EXPECTED_VERSION}）。"
fi

echo "[restore] 完成。请启动服务后访问 /api/health 与 /api/data_quality 确认恢复完整。"
