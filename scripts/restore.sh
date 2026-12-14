#!/usr/bin/env bash
# 一键恢复（打回项 1 重写：staging 校验通过后再做目录交换，失败时原 data/ 原封不动）。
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
EXPECTED_VERSION="${TB_SCHEMA_VERSION:-2}"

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

# 2) 解包到临时 staging 目录（原 data/ 此刻不被触碰；校验失败直接清理退出）
STAGING="$(mktemp -d)"
trap 'rm -rf "${STAGING}"' EXIT
if ! tar -xzf "${ARCHIVE}" -C "${STAGING}"; then
  echo "[restore] 错误：tar 解包失败（文件可能已损坏），原数据未被触碰。" >&2
  exit 1
fi
echo "[restore] 已解包到 staging（原数据未动）"

# 3) 在 staging 内校验 tar 内容完整性与 schema 版本（不依赖仓库代码）
if [ ! -f "${STAGING}/dashboard/history.db" ]; then
  echo "[restore] 错误：staging 内缺 dashboard/history.db（备份内容不完整），原数据未被触碰。" >&2
  exit 1
fi
ACTUAL_VERSION="$(python3 - "${STAGING}/dashboard/history.db" <<'PY'
import sqlite3, sys
con = sqlite3.connect(sys.argv[1])
print(con.execute("PRAGMA user_version").fetchone()[0])
con.close()
PY
)"
echo "[restore] schema_version = ${ACTUAL_VERSION} (expected <= ${EXPECTED_VERSION}, 旧库启动时自动升级)"
case "${ACTUAL_VERSION}" in
  ''|*[!0-9]*)
    echo "[restore] 错误：读不到有效的 schema_version（实际='${ACTUAL_VERSION}'），原数据未被触碰。" >&2
    exit 1 ;;
esac
if [ "${ACTUAL_VERSION}" -gt "${EXPECTED_VERSION}" ] 2>/dev/null; then
  echo "[restore] 错误：schema_version 高于当前代码支持（恢复到更新的备份但代码是旧版本），原数据未被触碰。" >&2
  exit 1
fi
echo "[restore] 数据库结构版本校验通过"

# 4) 校验全部通过后才做目录交换：现有 data/ 改名留底，staging 改名进位。
#    data/backups/ 在交换前位于原 data/ 下，改名 .bak-<ts> 后仍在该留底目录内，
#    不会随“新 data/”被清掉；恢复完成后旧备份位于 data.bak-<ts>/backups/。
if [ -d "${DATA_ROOT}" ]; then
  mv "${DATA_ROOT}" "${DATA_ROOT}.bak-${TS}"
  echo "[restore] 现有数据已改名为：${DATA_ROOT}.bak-${TS}（留底，不自动删除）"
fi
mkdir -p "$(dirname "${DATA_ROOT}")"
mv "${STAGING}" "${DATA_ROOT}"
trap - EXIT   # staging 已挪进位，取消清理
echo "[restore] 已恢复到：${DATA_ROOT}"
echo "[restore] 提醒：仓库外凭据不在备份内，换机恢复须把 ~/.forest-clock/ 与 ~/.config/forest-clock/dashboard.env 单独布回（权限 600），否则服务能起但推送哑火。"
echo "[restore] 完成。请启动服务后访问 /api/health 与 /api/data_quality 确认恢复完整。"
