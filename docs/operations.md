# 运维说明：日志与服务

## 日志轮转（阶段 2 子项 3 交付）

线上服务以裸 `python3 dashboard_server.py --port 8765` 运行（`ps` 可见），无 systemd unit、无 `/etc/logrotate.d/tradingbox`，日志原先只写 stdout。

子项 3 交付时补最小轮转，不引入新依赖：

- `dashboard_server.py main()` 初始化 `logging.handlers.RotatingFileHandler`，落文件 `<dash_dir>/dashboard.log`（默认 `<仓库>/data/dashboard/dashboard.log`）。
- 单文件上限：5 MB；保留份数：3 份（`dashboard.log.1/2/3`，自动滚动）。
- stdout 保持兼容，`log()` 继续向控制台输出；文件日志与控制台并行。
- systemd unit 示例留阶段 5；本阶段不安装开机自启服务。

配置项均为代码内写死常量，不读环境变量（保持最小改动）；如需调整上限/保留份数，修改 `dashboard_server.py` 中 `RotatingFileHandler` 的 `maxBytes` / `backupCount` 后重启。

## 与子项 1 的关系

子项 1（可观测与断流告警）已通过：私有仓 `64a6508`、公开仓 `Forest-Clock main 64a6508`，全量 228 passed、selftest 47/47 exit 0。公开仓同步与日志轮转随子项 3 一并交付。
