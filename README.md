# Forest Clock

量化数据基础设施与策略研究框架 —— 基线版本 **0.0**（Phase 0：基础设计）

## 项目定位

- **V1.0（当前主线）：** BTC/ETH，Phase 0–3（数据基础、数学基线、验证系统）。
- **V1.1：** 美股日线 + 基本面 + 价值投资模块，在 V1.0 数据与验证框架上扩展。
- **V1.2（暂定）：** 港股；币安真实下单（实盘执行部分）。

当前阶段（Phase 0）**只交付基础设计**：目录结构、数据字典、时间一致性规范、实验与成本记录规范、测试框架骨架。不包含任何数据采集或业务逻辑实现（见 Phase 1）。

## 技术栈（极简原则）

当前阶段只使用：`Python`、`Parquet + DuckDB`、`Git`、`pytest`。
暂不部署：ClickHouse、Redis、Grafana、Docker 编排。

## 目录结构

```
forest-clock/
├── src/            # 核心源码（Phase 0 仅占位骨架）
│   ├── ingest/     # 数据采集层（Adapter 模式，Phase 1 实现）
│   ├── storage/    # 分层存储（Raw → Clean，DuckDB + Parquet，Phase 1 实现）
│   ├── quality/     # 数据质量检查（Phase 1 实现）
│   └── common/     # 公共工具（时间处理、配置加载等）
├── tests/          # pytest 测试（含时间泄漏检查骨架）
├── docs/           # 规范文档（数据字典、时间规范、实验/成本规范）
├── data/           # 本地数据产物（不入库，见 .gitignore）
├── experiments/    # 实验记录（填写模板见 docs/experiment_spec.md）
└── configs/        # 配置文件（YAML，不含任何密钥）
```

## 环境搭建

要求 Python ≥ 3.10。

```bash
# 1. 创建独立虚拟环境
python -m venv .venv

# 2. 激活虚拟环境
#    Windows (PowerShell):
.venv\Scripts\Activate.ps1
#    Windows (cmd):
.venv\Scripts\activate.bat
#    macOS / Linux:
source .venv/bin/activate

# 3. 安装锁定版本依赖
pip install -r requirements.txt

# 4. 运行测试，确认环境可用
pytest
```

预期结果：全部测试通过（Phase 0 阶段测试仅覆盖骨架与时间泄漏检查逻辑本身，不访问网络、不使用任何 API Key）。

## 同时运行多个交易对（BTCUSDT + ETHUSDT）

每个交易对用独立进程运行 `--loop` 模式，共用同一个 `--data-root` 即可，
心跳文件会按交易对自动区分，不会互相覆盖：

```bash
# 分别在两个终端/进程里运行（或用 systemd 模板单元，见下）
python -m run_ingest --symbol BTCUSDT --mode live --loop --data-root data
python -m run_ingest --symbol ETHUSDT --mode live --loop --data-root data
```

- **心跳文件**：默认 `data/heartbeat_BTCUSDT.txt`、`data/heartbeat_ETHUSDT.txt`
  （按交易对自动区分），可用 `--heartbeat-file` 覆盖为自定义路径。
- **STOP 文件**：默认 `data/STOP`，两个交易对共用同一个 `--data-root` 时
  会共用这一个文件——创建这个文件会让两个进程都在当前轮结束后退出。
  如果需要分别停止某一个交易对，用 `--stop-file` 给每个进程指定独立路径。
- **24 小时正式运行建议**：设置环境变量
  `TRADINGBOX_DISABLE_BINANCE_FALLBACK=1`，确保全程只访问
  `data-api.binance.vision`，不回退到 `api.binance.com`，便于审计网络访问范围
  （详见 [`docs/quality_spec.md`](docs/quality_spec.md) 第 7 节）。

### 用 systemd 模板单元运行（推荐，Ubuntu 等 Linux 环境）

用模板单元（如 `forest-clock@.service`），实例名即交易对代码：

```ini
[Service]
WorkingDirectory=/path/to/forest-clock/src
Environment=PYTHONPATH=/path/to/forest-clock/src
Environment=TRADINGBOX_DISABLE_BINANCE_FALLBACK=1
ExecStart=/path/to/forest-clock/.venv/bin/python -m run_ingest --symbol %i --mode live --loop --data-root /path/to/forest-clock/data
Restart=on-failure
RestartSec=30
RestartPreventExitStatus=3
```

`RestartPreventExitStatus=3` 对应 418（IP 被封）的专用退出码，触发后不自动
重启，需要人工确认解封后再手动启动。启动两个实例：
`systemctl --user start forest-clock@BTCUSDT forest-clock@ETHUSDT`。

## 合规原则（贯穿全部阶段）

- **不使用任何交易所 API Key**：Phase 0–3 全程只用公开可抓取数据。
- **不提交任何密钥**：`.gitignore` 严格排除 `data/`、`.env`、虚拟环境与缓存文件；仓库与日志中不应能搜到任何密钥字符串。
- **时间一致性（Point-in-Time）**：所有判断在时刻 `t` 只能使用 `available_at <= t` 的数据，详见 [`docs/time_spec.md`](docs/time_spec.md)。
- **真实可运行**：每个模块必须真实可运行且通过 `pytest` 才能进入下一阶段；不允许用 Mock/模拟功能冒充真实逻辑。

## 规范文档索引

| 文档 | 内容 |
|---|---|
| [`docs/data_dictionary.md`](docs/data_dictionary.md) | 统一时间字段 + 分表存储规范；V1.0 加密货币表字段与预留 V1.1 美股表字段 |
| [`docs/time_spec.md`](docs/time_spec.md) | 时间一致性（Point-in-Time）策略与 `available_at` 定义 |
| [`docs/experiment_spec.md`](docs/experiment_spec.md) | 实验记录追踪模板 |
| [`docs/cost_spec.md`](docs/cost_spec.md) | 手续费（Maker/Taker）、点差、滑点、资金费率字段与默认假设 |
| [`docs/backlog.md`](docs/backlog.md) | 基线外的想法记录区（不擅自实施） |

## 角色分工

- **AWS Quick：** 唯一主力代码编写者（核心架构、数据管道、业务逻辑与单元测试）。
- **Hermes：** 轻量级辅助工具（低 Token 消耗的杂务：环境初始化、运行本地脚本、过滤长日志、格式检查等）。
- **Claude：** 阶段性架构与统计/回测正确性审阅（只读，仅在 Phase 结束节点触发）。
- **GPT：** 阶段性安全与边界审阅（只读，仅在 Phase 结束节点触发）。
- **用户：** 最终决策者、任务分发与验收人。

## Phase 0 验收标准

- [ ] 新克隆仓库后，按本 README 能一次装好环境并让 `pytest` 通过。
- [ ] 仓库与日志中搜不到任何密钥。
- [ ] 数据字典能无改动地容纳 V1.1 美股日线与基本面分表。

## 路线图

- Phase 0：基础设计（本阶段）
- Phase 1：数据基础（BTC/ETH 采集器、分层存储、数据质量检查）
- Phase 2+：数学基线、验证系统（规划中，详见基线文档）

暂不做（防止范围漂移）：港股数据；币安账户与下单接口；机器学习与深度学习模型；ClickHouse、Redis、Grafana；多 Agent 编排；美股与价值模块的实现（Phase 0 仅为其预留数据结构位置）。
