# Forest Clock · 森林时钟

个人加密货币量化研究、风险辅助与实时监控看板。

> ⚠️ **研究框架，不构成投资建议，不保证任何收益。** 所有仓位均为**模拟**；本项目不使用交易所 API Key，不下真实订单。

当前公开版本目标：**0.1.2**。阶段 0 决策见 [`docs/decisions/public-2026-12-11.md`](docs/decisions/public-2026-12-11.md)。

## 能做什么

- **数据基础**：采集 BTC/ETH 公开 K 线与资金费率，Raw → Clean 分层存储，带质量检查、异常隔离与历史回补。
- **预测与回测**：短/长周期方向预测、历史滚动验证、成本模型（手续费/滑点/点差/资金费）、跨市场环境验证。
- **模拟交易**：四仓位自动模拟；同时提供个人现货/合约账户（逐仓），可按实时价或手填价下单。
- **交易前风控**：仓位、杠杆、止损、强平距离和极端行情损失检查。
- **实时看板**：行情与预测、个人账户、历史复盘、股票关注列表、新闻、手动刷新。
- **监控**：Hyperliquid 巨鲸、链上地址、急涨急跌/阶段回撤/整数关口、股票异动。
- **通知**：Telegram、邮件和可选微信；支持免打扰时段与通知频率控制。

**当前不含**：真实自动下单、商业/多用户服务、任意交易所密钥。

## 架构与目录

```text
forest-clock/
├── src/
│   ├── common/            # schema、PIT/时间工具
│   ├── ingest/            # Binance K 线、回补、资金费率
│   ├── storage/           # Raw/Clean/Quarantine，Parquet + DuckDB
│   ├── quality/           # 数据质量规则与报告
│   ├── research/          # 特征、预测、回测、验证、风控、账本
│   ├── ui/                # 本地看板与实时监控
│   ├── run_ingest.py      # 数据采集 CLI
│   └── run_advisor.py     # 建议/结算/复盘 CLI
├── scripts/               # 验证与实验脚本
├── configs/               # YAML 配置，不含密钥
├── docs/                  # 规范、决策与 backlog
├── experiments/           # 实验记录
├── tests/                 # pytest
└── data/                  # 本地运行数据，不入 Git
```

**当前真身**：看板前端内嵌于 `src/ui/dashboard_server.py` 的 `PAGE` 常量；`src/ui/dashboard.html` 暂为历史文件，修改它对当前运行页面无效。阶段 1 将统一为单一前端真身。

## 环境要求

- Python **3.10+**（本项目当前验证：**3.12.3**）
- pytest
- Git
- 看板默认只监听 `127.0.0.1`

## 快速开始

### 1. 创建环境并运行测试

```bash
git clone https://github.com/julian-lin-labs/Forest-Clock.git
cd Forest-Clock

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

PYTHONPATH=src .venv/bin/pytest -q
```

基线预期：**220 tests passed**。测试结果以实际输出为准。

### 2. 启动本地看板

```bash
.venv/bin/python src/ui/dashboard_server.py --port 8765
```

打开 <http://127.0.0.1:8765>。

离线自检（不访问外部行情）：

```bash
.venv/bin/python src/ui/dashboard_server.py --selftest
```

当前已知基线：**47 项，45 通过，2 项环境/测试预期问题**，详见「已知问题」。自检非零退出不应被误判为 pytest 回归。

### 3. 采集数据

```bash
# 回补历史 K 线
PYTHONPATH=src .venv/bin/python -m run_ingest \
  --symbol BTCUSDT --mode backfill \
  --start 2026-12-01 --end 2026-12-10 \
  --data-root data

# 回补资金费率（BTC/ETH 同样用法）
PYTHONPATH=src .venv/bin/python -m run_ingest \
  --symbol BTCUSDT --mode derivatives \
  --start 2026-12-01 --end 2026-12-10 \
  --data-root data

# 持续采集（每交易对独立进程）
PYTHONPATH=src .venv/bin/python -m run_ingest \
  --symbol BTCUSDT --mode live --loop --data-root data
PYTHONPATH=src .venv/bin/python -m run_ingest \
  --symbol ETHUSDT --mode live --loop --data-root data
```

### 4. 跑研究脚本

```bash
PYTHONPATH=src .venv/bin/python scripts/run_phase2_baselines.py --data-root data
PYTHONPATH=src .venv/bin/python scripts/run_phase3_validation.py --data-root data
PYTHONPATH=src .venv/bin/python scripts/run_regime_validation.py --data-root data

PYTHONPATH=src .venv/bin/python -m run_advisor advise --symbol BTCUSDT --data-root data
PYTHONPATH=src .venv/bin/python -m run_advisor review
```

命令入口与参数以 `--help` 为准：

```bash
PYTHONPATH=src .venv/bin/python -m run_ingest --help
PYTHONPATH=src .venv/bin/python -m run_advisor --help
PYTHONPATH=src .venv/bin/python scripts/run_regime_validation.py --help
```

## 配置原则

- **密钥绝不写入仓库或源码。** 运行时配置放在环境变量或本机 `~/.forest-clock/` 下的 600 权限文件。
- **公开仓库不含任何真实监控地址。** 巨鲸/链上地址均须自行配置。
- 数据、SQLite、DuckDB、Parquet、日志与虚拟环境均被 `.gitignore` 排除。

### 可选功能配置

| 功能 | 关键配置 | 说明 |
|---|---|---|
| Telegram | `TB_TELEGRAM_TOKEN`, `TB_TELEGRAM_CHAT`；或 `~/.forest-clock/telegram.json` | 不配置则不推送 |
| 邮件 | `~/.forest-clock/resend.env`（`RESEND_API_KEY`/`FROM`/`TO`） | Resend HTTPS，不写源码 |
| 巨鲸监控 | 看板「监控」页输入地址添加，配置存 `data/dashboard/whale_watchlist.json` | Hyperliquid 公开接口，无需 API Key；可设门槛、电报/邮件开关、是否加入整点汇报 |
| 链上地址 | `TB_CHAIN_ETH_ADDRS`, `TB_CHAIN_BTC_ADDRS` | JSON 字典 `{标签: 地址}` |
| 关注股票 | `TB_STOCKS` | 默认一组常用股票，可在看板搜索增删 |
| 行情域名 | `TRADINGBOX_DISABLE_BINANCE_FALLBACK=1` | 长运行时仅访问 `data-api.binance.vision` |
| 看板语言 | `TB_DIGEST_LANG=zh\\|en` | 推送语言 |
| 阈值 | `TB_ALERT_*`, `TB_DIP_*`, `TB_DIGEST_EMAIL_EVERY_H` | 默认值见源码顶部常量区 |

**通知规则（当前实现）**

- 电报实时告警全天可用；整点摘要电报每小时。
- 邮件默认按品类分级；整数关口只在整点摘要体现。
- 免打扰默认 `[20:05, 07:55)`：所有邮件静默、整点摘要停发，实时电报告警仍可发送。
- 整点摘要邮件默认每 4 小时一次，可由 `TB_DIGEST_EMAIL_EVERY_H` 调整。

## 主要看板接口

仅列当前稳定主要接口，实际以 `Handler.do_GET/do_POST` 为准：

| 接口 | 用途 |
|---|---|
| `/api/state` | 看板综合状态 |
| `/api/klines` | 加密货币 K 线 |
| `/api/sklines` | 股票 K 线 |
| `/api/stocks/search` | 股票搜索 |
| `/api/whale`, `/api/whale/pnl` | 巨鲸关注列表、持仓快照与加入后盈亏 |
| `/api/chain` | 链上地址记录 |
| `/api/hist/summary`, `/api/hist/preds`, `/api/hist/trades` | 历史与复盘 |
| `/api/export` | CSV 导出 |
| `POST /api/mypos` | 个人模拟账户交易/重置 |
| `POST /api/watch` | 关注股票增删 |
| `POST /api/whale/add`, `/api/whale/remove`, `/api/whale/config` | 巨鲸关注增删与配置（门槛/标签备注/通知开关） |
| `POST /api/refresh` | 手动刷新行情/监控 |

## 本地运行注意

- 所有 Python 命令建议使用项目 `.venv`，并设置 `PYTHONPATH=src`。
- 多交易对采集使用独立进程并共享 `--data-root`；心跳按交易对分文件。
- 看板、研究 CLI 与 24h 数据采集可各自独立运行；不要把 `data/` 提交到仓库。
- systemd 用户服务仅用于本机长期运行，不是公开仓库的默认前提。

## 合规与研究原则

- **无交易所 API Key、无真实下单。**
- **Point-in-Time**：时刻 `t` 只能使用 `available_at <= t` 的数据。
- **成本完整**：回测计入手续费、滑点、点差与资金费率。
- **不做幸存者偏差回测**；样本外、跨市场环境验证优先于短期收益。
- **AI 不接入**：当前代码不含 LLM/OpenRouter 调用，不引入模型服务。
- 演示数据必须来自真实接口；无数据时显示“暂无”，不得伪造行情或胜率。

## 文档

| 文档 | 内容 |
|---|---|
| [`docs/time_spec.md`](docs/time_spec.md) | Point-in-Time 与 `available_at` |
| [`docs/data_dictionary.md`](docs/data_dictionary.md) | 分表与字段定义 |
| [`docs/quality_spec.md`](docs/quality_spec.md) | 质量检查、异常与运行退出码 |
| [`docs/cost_spec.md`](docs/cost_spec.md) | 成本字段与默认假设 |
| [`docs/experiment_spec.md`](docs/experiment_spec.md) | 可复现实验记录模板 |
| [`docs/backlog.md`](docs/backlog.md) | 基线外想法与已知问题 |
| [`docs/decisions/`](docs/decisions/) | 公开发布决策记录 |
| [`docs/history/`](docs/history/) | 历史审查与修复材料归档 |

## 已知问题（阶段 0 基线）

1. `--selftest` 的 `Tailscale 下 GET /api/sklines...` 使用离线 StubEngine，外部行情路径可能返回 500。
2. `--selftest` 的 413 用例仍按旧的小请求体预期；当前生产 POST 上限为 16KB。
3. 历史版本曾停留在 Phase 0 描述，本轮按当前代码重写；后续仍需补齐演示材料并完成首次正式 Tag。
4. 根目录历史审查/冒烟文件已归档至 `docs/history/`；`src/ui/dashboard.html` 仍是历史文件，统一前端真身留待阶段 1。

## 许可证

许可证：**MIT**，见 [`LICENSE`](LICENSE)。
