# configs/ 示例配置（脱敏版，供审计参考）

> 本文件为示例/占位说明，Phase 0/1 范围内未创建任何真实配置文件（见 README.md 环境搭建说明）。
> 项目当前不依赖任何密钥、Token 或账户凭证即可运行——全部数据源均为 Binance 公开接口
> （data-api.binance.vision / data.binance.vision），采集器不读取、不使用任何 API Key。

## 网络目标地址（写死在代码中，非用户可配置项）

| 用途 | 域名 | 是否需要密钥 |
|---|---|---|
| 实时/增量行情（K线、资金费率、OI） | `data-api.binance.vision`（主） / `api.binance.com`（备用） | 否 |
| 历史批量归档下载 | `data.binance.vision` | 否 |

目标地址定义位置：
- `src/ingest/binance_client.py` 顶部 `DEFAULT_BASE_URLS` 常量
- `src/ingest/backfill.py` 顶部 `DATA_VISION_BASE_URL` 常量

这两处均为模块级常量，**不从环境变量或外部配置文件读取**，因此不存在"运行时被篡改为访问未授权地址"的注入面；但反过来说，这也意味着当前版本**无法在不改代码的情况下切换数据源地址**——这是刻意的简化（Phase 0-3 范围内只用这两个固定的公开域名），如需支持自定义数据源地址，需要改代码并走代码评审，不是配置项。

## 未来配置文件占位（`configs/cost_defaults.yaml`，尚未创建）

参考 `docs/cost_spec.md`，预期字段（均为策略成本假设，不含任何密钥）：

```yaml
# 示例，文件尚未创建，仅供参考格式
maker_fee_rate: 0.0002
taker_fee_rate: 0.0004
spread_bps: 1.0
slippage_bps: 2.0
```

## 示例 .env（本项目实际不需要 .env，此处仅说明"如果将来需要"应遵循的格式）

```bash
# 本项目当前不需要任何 .env 文件即可运行。
# 如未来接入需要密钥的数据源（如 Polygon/Tiingo/FMP），应遵循以下格式，
# 且 .env 文件已被 .gitignore 排除，绝不提交到版本库：
# POLYGON_API_KEY=<请替换为你自己的密钥，不要提交到任何地方>
```
