#!/usr/bin/env bash
# Forest Clock systemd 用户服务安装（阶段 5 子项 1）：幂等安装 + 旧单元备份 + 健康校验。
# 用法：
#   bash deploy/install-systemd.sh            # 真实安装（写 ~/.config/systemd/user + enable --now + 重启校验）
#   bash deploy/install-systemd.sh --dry-run  # 只渲染单元文本到 stdout，不写盘、不动服务
# 环境变量可选：TB_REPO_DIR（覆盖仓库路径，默认脚本上两级目录）。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${TB_REPO_DIR:-$(cd "$SCRIPT_DIR/.." && pwd)}"
UNIT_NAME="forest-clock-dashboard.service"
UNIT_DIR="$HOME/.config/systemd/user"
ENV_DIR="$HOME/.config/forest-clock"
TEMPLATE="$SCRIPT_DIR/forest-clock-dashboard.service"

render_unit() {
  sed "s|__REPO__|$REPO_DIR|g" "$TEMPLATE"
}

if [[ "${1:-}" == "--dry-run" ]]; then
  render_unit
  exit 0
fi

mkdir -p "$UNIT_DIR" "$ENV_DIR"
if [[ ! -f "$ENV_DIR/dashboard.env" ]]; then
  install -m 600 "$SCRIPT_DIR/dashboard.env.example" "$ENV_DIR/dashboard.env"
  echo "[install] 已生成示例环境文件：$ENV_DIR/dashboard.env（请填真值后重启；密钥勿提交入仓）"
fi
if [[ -f "$UNIT_DIR/$UNIT_NAME" ]]; then
  cp "$UNIT_DIR/$UNIT_NAME" "$UNIT_DIR/$UNIT_NAME.bak.$(date +%Y%m%d%H%M%S)"
  echo "[install] 旧单元已备份为 $UNIT_DIR/$UNIT_NAME.bak.*"
fi
render_unit > "$UNIT_DIR/$UNIT_NAME"
chmod 644 "$UNIT_DIR/$UNIT_NAME"

systemctl --user daemon-reload
systemctl --user enable "$UNIT_NAME"
systemctl --user restart "$UNIT_NAME"

echo "[install] 等待服务就绪（最多 60s）..."
for _ in $(seq 1 30); do
  if curl -fsS -o /dev/null "http://127.0.0.1:8765/api/health" 2>/dev/null; then
    echo "[install] OK：服务 active 且 /api/health 可达"
    systemctl --user is-enabled "$UNIT_NAME" | sed 's/^/[install] enabled=/'
    exit 0
  fi
  sleep 2
done
echo "[install] 健康检查超时，最近日志：" >&2
journalctl --user -u "$UNIT_NAME" -n 30 --no-pager >&2 || true
exit 1
