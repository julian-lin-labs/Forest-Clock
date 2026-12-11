# 数据字典（Data Dictionary）

- **版本：** 0.0
- **原则：** 统一目录规范 + 统一时间字段标准 + 按资产与数据类型分表。拒绝"大宽表通吃"——加密货币（1 分钟 K 线、资金费率、未平仓量、7×24 无休市）与美股（日线、交易日历、分红拆股、季度财报）结构差异极大，禁止强行塞进同一张表。

## 1. 通用规范（所有表强制遵守）

### 1.1 统一时间字段（UTC）

所有表必须包含以下标准 UTC 时间字段（命名固定，类型固定为 `TIMESTAMP`，带时区信息，内部一律存 UTC）：

| 字段名 | 含义 | 是否必填 |
|---|---|---|
| `event_time` | 事件/数据点本身对应的业务时间（例如一根 K 线的收盘时间、一条财报记录对应的报告期） | 是 |
| `exchange_time` | 交易所/数据源标记的时间（如交易所返回的 K 线时间戳），用于核对与溯源 | 视数据源可用性，缺失时等于 `event_time` 并在 `quality_flag` 标注 |
| `received_at` | 本系统采集进程实际收到原始响应的时间 | 是（采集类数据） |
| `available_at` | 该数据点在"可被策略/回测合法使用"的时间点；详细定义见 [`time_spec.md`](time_spec.md) | 是 |
| `ingested_at` | 数据写入 Raw/Clean 层存储的时间 | 是 |

> 历史回补的数据，`received_at` / `ingested_at` 记录的是本次回补写入时间，不等于历史真实时刻；`available_at` 才是回测/研究中唯一允许用来做时间过滤的字段。

### 1.2 通用元数据字段

| 字段名 | 类型 | 含义 |
|---|---|---|
| `asset_class` | `VARCHAR` | 资产大类，枚举：`crypto`（加密货币）、`us_equity`（美股，V1.1 预留） |
| `symbol` | `VARCHAR` | 标准化后的标的代码（如 `BTCUSDT`、`AAPL`） |
| `source` | `VARCHAR` | 数据来源标识（如 `binance_public`、`sec_edgar`、`polygon` 预留） |
| `quality_flag` | `VARCHAR` | 数据质量标记，见 §1.3 |

### 1.3 `quality_flag` 枚举约定

| 值 | 含义 |
|---|---|
| `ok` | 正常 |
| `backfilled` | 历史回补数据（非实时采集） |
| `gap_filled` | 原始存在缺口，已通过回补/插值补齐（必须可追溯来源，不得静默修改） |
| `duplicate_resolved` | 检测到重复记录并已按幂等规则去重 |
| `suspect_outlier` | 检测到极端跳变/异常值，保留原值但标记可疑 |
| `exchange_time_missing` | 原始响应缺少交易所时间戳，已用替代字段填充 |

## 2. V1.0：加密货币表（Binance 公开数据，BTC/ETH）

### 2.1 `crypto_ohlcv_1m` —— 1 分钟 K 线（更高周期由此聚合生成，不另行抓取）

| 字段 | 类型 | 单位/格式 | 说明 |
|---|---|---|---|
| `event_time` | TIMESTAMP (UTC) | - | K 线收盘时间（即该分钟区间结束时刻） |
| `exchange_time` | TIMESTAMP (UTC) | - | 交易所返回的时间戳 |
| `received_at` | TIMESTAMP (UTC) | - | 本地采集收到响应的时间 |
| `available_at` | TIMESTAMP (UTC) | - | 该 K 线可用于回测的时间点，定义见 time_spec.md |
| `ingested_at` | TIMESTAMP (UTC) | - | 写入存储层时间 |
| `asset_class` | VARCHAR | - | 固定 `crypto` |
| `symbol` | VARCHAR | - | `BTCUSDT` / `ETHUSDT` |
| `source` | VARCHAR | - | `binance_public` |
| `open` | DOUBLE | 计价货币 (USDT) | 开盘价 |
| `high` | DOUBLE | 计价货币 (USDT) | 最高价 |
| `low` | DOUBLE | 计价货币 (USDT) | 最低价 |
| `close` | DOUBLE | 计价货币 (USDT) | 收盘价 |
| `volume` | DOUBLE | 基础货币数量 (BTC/ETH) | 成交量 |
| `quote_volume` | DOUBLE | 计价货币 (USDT) | 成交额 |
| `trade_count` | BIGINT | 笔数 | 成交笔数 |
| `quality_flag` | VARCHAR | - | 见 §1.3 |

### 2.2 `crypto_derivatives` —— 衍生品基础数据（资金费率、未平仓量）

> **重要说明（Phase 1 修复补充）：**
> - 资金费率（`funding_rate`）与未平仓量（`open_interest`）数据来自 **Binance USDT 本位合约
>   （Futures）产品线**，与 `crypto_ohlcv_1m` 的现货（Spot）K 线不是同一产品线——
>   现货本身没有资金费率概念。调用的接口 base path 也不同（`/fapi/v1/...`、
>   `/futures/data/...`，见 `src/ingest/derivatives.py`），但同样无需 API Key、
>   同样走公开行情域名。
> - 未平仓量历史接口（`openInterestHist`）只支持查询**最近约 30 天**的数据，
>   这是 Binance 公开接口本身的限制，不是本系统施加的约束；更早期的历史数据
>   目前没有官方批量回补渠道。
> - `available_at` 取值规则：与 `crypto_ohlcv_1m` 一致，
>   `available_at = max(event_time, received_at)`（实时采集场景），
>   `received_at` 的取值必须在拿到 HTTP 响应之后，不得把重试等待时间计入。

| 字段 | 类型 | 单位/格式 | 说明 |
|---|---|---|---|
| `event_time` | TIMESTAMP (UTC) | - | 该记录对应的业务时间点（资金费率结算时间 / OI 快照时间） |
| `exchange_time` | TIMESTAMP (UTC) | - | 交易所时间戳 |
| `received_at` | TIMESTAMP (UTC) | - | 采集时间 |
| `available_at` | TIMESTAMP (UTC) | - | 可用于回测的时间点 |
| `ingested_at` | TIMESTAMP (UTC) | - | 写入时间 |
| `asset_class` | VARCHAR | - | 固定 `crypto` |
| `symbol` | VARCHAR | - | `BTCUSDT` / `ETHUSDT` |
| `source` | VARCHAR | - | `binance_public` |
| `metric_type` | VARCHAR | - | 枚举：`funding_rate` / `open_interest` |
| `value` | DOUBLE | 费率为比例，OI 为合约张数或名义价值 | 具体数值 |
| `quality_flag` | VARCHAR | - | 见 §1.3 |

## 3. V1.1 预留：美股表结构（本阶段只定义字段，不采集不实现）

> 验收要求：数据字典必须能**无改动**容纳以下表。字段设计时已考虑财报时间点正确性（Point-in-Time）与公司行动（拆股/分红）还原需求。

### 3.1 `us_equity_daily` —— 美股日线

| 字段 | 类型 | 单位/格式 | 说明 |
|---|---|---|---|
| `event_time` | TIMESTAMP (UTC) | - | 交易日收盘对应时间（美东收盘时间转换为 UTC） |
| `exchange_time` | TIMESTAMP (UTC) | - | 交易所/数据源时间戳 |
| `received_at` | TIMESTAMP (UTC) | - | 采集时间 |
| `available_at` | TIMESTAMP (UTC) | - | 数据可用时间（日线通常为收盘后数据源发布时间） |
| `ingested_at` | TIMESTAMP (UTC) | - | 写入时间 |
| `asset_class` | VARCHAR | - | 固定 `us_equity` |
| `symbol` | VARCHAR | - | 股票代码（如 `AAPL`） |
| `source` | VARCHAR | - | 数据来源（预留：免费公开日线源 / Polygon / Tiingo / FMP） |
| `trading_date` | DATE | - | 交易日（美东时区日期） |
| `open` | DOUBLE | USD | 未复权开盘价 |
| `high` | DOUBLE | USD | 未复权最高价 |
| `low` | DOUBLE | USD | 未复权最低价 |
| `close` | DOUBLE | USD | 未复权收盘价 |
| `adj_close` | DOUBLE | USD | 复权收盘价 |
| `volume` | BIGINT | 股 | 成交量 |
| `quality_flag` | VARCHAR | - | 见 §1.3 |

### 3.2 `us_equity_actions` —— 公司行动（拆股、分红）

| 字段 | 类型 | 单位/格式 | 说明 |
|---|---|---|---|
| `event_time` | TIMESTAMP (UTC) | - | 公司行动生效日期对应时间 |
| `received_at` | TIMESTAMP (UTC) | - | 采集时间 |
| `available_at` | TIMESTAMP (UTC) | - | 公告披露时间，必须是实际披露日期，不得用生效日代替 |
| `ingested_at` | TIMESTAMP (UTC) | - | 写入时间 |
| `asset_class` | VARCHAR | - | 固定 `us_equity` |
| `symbol` | VARCHAR | - | 股票代码 |
| `source` | VARCHAR | - | 数据来源 |
| `action_type` | VARCHAR | - | 枚举：`split` / `dividend` |
| `ratio` | DOUBLE | - | 拆股比例（如 2-for-1 记为 2.0），分红行动可为空 |
| `cash_amount` | DOUBLE | USD/股 | 现金分红金额，拆股行动可为空 |
| `ex_date` | DATE | - | 除权除息日 |
| `quality_flag` | VARCHAR | - | 见 §1.3 |

### 3.3 `us_equity_fundamentals` —— 基本面（财报）数据

| 字段 | 类型 | 单位/格式 | 说明 |
|---|---|---|---|
| `event_time` | TIMESTAMP (UTC) | - | 财报对应报告期期末时间 |
| `received_at` | TIMESTAMP (UTC) | - | 采集时间 |
| `available_at` | TIMESTAMP (UTC) | - | **必须取财报实际披露（SEC EDGAR 公开）日期，不得用报告期末日期代替**（Point-in-Time 核心要求） |
| `ingested_at` | TIMESTAMP (UTC) | - | 写入时间 |
| `asset_class` | VARCHAR | - | 固定 `us_equity` |
| `symbol` | VARCHAR | - | 股票代码 |
| `source` | VARCHAR | - | 数据来源，预留 `sec_edgar` |
| `fiscal_period` | VARCHAR | - | 报告期标识（如 `2026Q3`） |
| `filing_type` | VARCHAR | - | 披露类型（如 `10-Q` / `10-K`） |
| `metric_name` | VARCHAR | - | 财务指标名称（如 `revenue`、`net_income`、`eps_diluted`） |
| `value` | DOUBLE | 依指标而定 | 指标数值 |
| `quality_flag` | VARCHAR | - | 见 §1.3 |

### 3.4 股票池纳入/退出记录（V1.1 实现时的表，字段先占位）

为避免幸存者偏差，V1.1 起步股票池（限定不超过 50 只高流动性大盘股）必须记录纳入与退出时间，不得只用当前存活的股票回测。该记录表结构将在 V1.1 启动时在本文档补充，不在 Phase 0 创建实体表。

## 4. 变更记录

| 版本 | 日期 | 变更 |
|---|---|---|
| 0.0 | 2026-12-01 | 初版，随基线 0.0 创建 |
