#!/usr/bin/env bash
# 安装预测反馈自动循环（阶段 6 子项 3）：每天 08:05 运行 run_feedback_cycle.py。
# 幂等：同标记行先删后加；--dry-run 只打印将执行的变更。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MARKER="# forest-clock-feedback-cycle"
LINE="5 8 * * * cd ${ROOT} && .venv/bin/python scripts/run_feedback_cycle.py >> data/dashboard/feedback_cycle.log 2>&1 ${MARKER}"

if [[ "${1:-}" == "--dry-run" ]]; then
  echo "DRY_RUN 将安装 crontab 行：${LINE}"
  crontab -l 2>/dev/null | grep -F "${MARKER}" || echo "DRY_RUN 当前无该行"
  exit 0
fi

TMP="$(mktemp)"
trap 'rm -f "${TMP}"' EXIT
crontab -l 2>/dev/null | grep -vF "${MARKER}" > "${TMP}" || true
echo "${LINE}" >> "${TMP}"
crontab "${TMP}"
echo "FEEDBACK_CRON_INSTALLED"
crontab -l | grep -F "${MARKER}"
