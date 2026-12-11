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

---

## 子项 4：最小样本数据 / 一键短区间回补、数据库结构版本、备份恢复

### 1. 一键短区间回补（最小样本数据）

```bash
# 一键回补最近 7 天 BTCUSDT K线 + 资金费率（阶段 2 总验收「全新环境 10 分钟采 7 天」）
PYTHONPATH=src .venv/bin/python -m run_ingest \
  --symbol BTCUSDT --mode sample --sample-days 7 --data-root data

# 同样支持 ETHUSDT；--sample-days 可调整天数（默认 7）
PYTHONPATH=src .venv/bin/python -m run_ingest \
  --symbol ETHUSDT --mode sample --sample-days 7 --data-root data
```

`--mode sample` 内部依次调用 `run_backfill`（K线，走完整质量流水线 Raw→Clean）与 `run_derivatives`（资金费率，Raw 层），不新增业务逻辑。精确区间仍用 `--mode backfill --start --end`。

### 2. 数据库结构版本（dashboard_server SQLite）

- `dashboard_server.py` 定义 `SCHEMA_VERSION = 1`（结构变更时 +1）。
- `DB.__init__` 打开库时校验 `PRAGMA user_version`：
  - 版本 > 当前代码（来自未来版本）→ 报错拒绝启动；
  - 版本 < 当前代码（旧库）→ 写入当前 `SCHEMA_VERSION`（本阶段无破坏性迁移，仅记录版本）。
- 读取方式：`db.schema_version` 属性。
- 备份恢复时若恢复到更高版本的备份而代码是旧版本，会在启动时被该检查拦下，避免用旧代码跑新结构。

### 3. 备份与恢复说明

需要备份的数据分两部分：

**a) dashboard_server SQLite（`data/dashboard/*.db`：history.db / whale_watchlist.json / chain_txs.db 等）**

- SQLite 为 WAL 模式，备份必须用 `sqlite3 .backup` 或 Python `sqlite3.Connection.backup()`（直接 `cp` 可能拿到不一致快照）。
- 一键备份脚本（Python 标准库，见下）会做一致性快照 + 打包成带时间戳的 tar.gz。
- 恢复：停服务 → 解包覆盖 → 启动。`PRAGMA user_version` 版本检查会在启动时校验结构兼容性。

**b) 分层行情数据（`data/raw/`、`data/clean/`、`data/quarantine/` Parquet 分区）**

- 纯文件树，直接 `tar` 打包即可（原子写入已保证无半截文件）。
- 恢复：解包覆盖，无需迁移（无 schema 版本概念，Parquet 自描述）。

**备份命令示例（见 `scripts/backup.sh`）：**

```bash
# 备份 SQLite（一致性快照）+ 分层数据 + 状态文件，产出 data/backups/backup-<ts>.tar.gz
bash scripts/backup.sh

# 恢复（覆盖前会先将现有目录改名为 <dir>.bak-<ts>）
bash scripts/restore.sh data/backups/backup-<ts>.tar.gz
```

**备份内容清单：**

| 内容 | 路径 | 方式 |
|---|---|---|
| SQLite 库 | `data/dashboard/*.db` | `sqlite3 .backup`（一致性） |
| 分层行情 | `data/raw/`、`data/clean/`、`data/quarantine/` | 文件树 tar |
| 状态/配置 | `data/dashboard/*.json`、`data/*.txt` | 直接 tar |
| 日志 | `data/dashboard/dashboard.log*` | 可选排除 |

**恢复后自检：**

```bash
# 启动前先校验库结构版本（db.schema_version 应 == SCHEMA_VERSION）
PYTHONPATH=src .venv/bin/python -c "from ui.dashboard_server import DB, SCHEMA_VERSION; db = DB(__import__('pathlib').Path('data/dashboard/history.db')); print('schema_version =', db.schema_version, '(expected', SCHEMA_VERSION, ')')"

# 启动服务后访问 /api/health 与 /api/data_quality 确认恢复完整
curl -s http://127.0.0.1:8765/api/health | python3 -m json.tool
curl -s http://127.0.0.1:8765/api/data_quality | python3 -m json.tool
```

实演恢复（阶段 2 总验收前会再跑一次完整流程）：备份 → 删除/损坏库 → 恢复 → 启动 → 校验 `schema_version` 与 `/api/data_quality` 行数一致。
