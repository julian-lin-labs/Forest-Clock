#!/usr/bin/env bash
# 一键备份：SQLite 一致性快照 + 分层行情数据 + 状态/配置，产出 tar.gz。
# 用法：bash scripts/backup.sh [输出目录，默认 data/backups]
# 不引入新依赖：sqlite3 CLI（一致性快照）、tar、python3（缺失 sqlite3 时回退到 Python 标准库）。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_ROOT="${REPO_ROOT}/data"
OUT_DIR="${1:-${DATA_ROOT}/backups}"
TS="$(date +%Y%m%d-%H%M%S)"
STAGING="$(mktemp -d)"
trap 'rm -rf "${STAGING}"' EXIT

mkdir -p "${OUT_DIR}"
echo "[backup] 目标目录：${OUT_DIR}/backup-${TS}.tar.gz"

# 1) SQLite 一致性快照（WAL 模式直接 cp 可能拿到不一致快照，用 .backup 或 Python backup()）
snapshot_db() {
  local src="$1" dst="$2"
  if command -v sqlite3 >/dev/null 2>&1; then
    sqlite3 "${src}" ".backup '${dst}'"
  else
    python3 - "$src" "$dst" <<'PY'
import sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
src_con = sqlite3.connect(src)
dst_con = sqlite3.connect(dst)
src_con.backup(dst_con)
dst_con.close()
src_con.close()
PY
  fi
}

mkdir -p "${STAGING}/dashboard"
if [ -d "${DATA_ROOT}/dashboard" ]; then
  for db in "${DATA_ROOT}/dashboard"/*.db; do
    [ -e "${db}" ] || continue
    echo "[backup] SQLite 一致性快照：$(basename "${db}")"
    snapshot_db "${db}" "${STAGING}/dashboard/$(basename "${db}")"
  done
  # 状态/配置文件（JSON、心跳等，直接拷贝）
  find "${DATA_ROOT}/dashboard" -maxdepth 1 -type f \
    \( -name '*.json' -o -name '*.txt' \) -exec cp -a {} "${STAGING}/dashboard/" \;
fi

# 2) 分层行情数据（raw / clean / quarantine，纯文件树）
for layer in raw clean quarantine; do
  if [ -d "${DATA_ROOT}/${layer}" ]; then
    echo "[backup] 分层行情：${layer}"
    cp -a "${DATA_ROOT}/${layer}" "${STAGING}/"
  fi
done

# 3) data 根下状态文件（心跳、STOP 等）
find "${DATA_ROOT}" -maxdepth 1 -type f \( -name '*.txt' -o -name '*.json' \) \
  -exec cp -a {} "${STAGING}/" \; 2>/dev/null || true

# 4) 打包（排除日志 dashboard.log*）
echo "[backup] 打包…"
tar -czf "${OUT_DIR}/backup-${TS}.tar.gz" -C "${STAGING}" .
chmod 600 "${OUT_DIR}/backup-${TS}.tar.gz"  # 备份含持仓/账户状态，多用户机器防同机他用户读取（块6）
echo "[backup] 注意：仓库外凭据不在备份内（~/.forest-clock/telegram.json|resend.env|scan.env 与 ~/.config/forest-clock/dashboard.env），换机恢复须单独布回，勿打进 tar。"
echo "[backup] 完成：${OUT_DIR}/backup-${TS}.tar.gz"
ls -lh "${OUT_DIR}/backup-${TS}.tar.gz"
