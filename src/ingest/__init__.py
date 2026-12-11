"""
数据采集层（Adapter 模式）。

Phase 1 实现：Binance 公开行情接口的 BTC/ETH 采集器。
- binance_client: 底层 REST 客户端（限频感知、指数退避重试，不持有任何密钥）。
- klines: 1 分钟 K 线实时/区间采集。
- backfill: 基于 Binance Data Vision 每日归档的历史批量回补。
- derivatives: 资金费率与未平仓量（合约数据）采集。

遵循基线要求：
- 不使用任何交易所 API Key。
- 数据采集层使用 Adapter 接口设计，预留未来接入付费合规数据源
  （如 Polygon/Tiingo/FMP）的可插拔空间（见 docs/data_dictionary.md）。
"""
