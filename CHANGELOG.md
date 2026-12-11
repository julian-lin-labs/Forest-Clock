# 更新日志（CHANGELOG）

## v0.1.2（阶段 1 收尾）

- 阶段 1 看板模块化：将 `src/ui/dashboard_server.py` 从约 3359 行拆分为 `market_client.py`、`notifier.py`、`account.py`、`page_html.py` 等独立模块，前端 HTML/JS 统一为 `page_html.py` 一份真身，删除历史 `dashboard.html` 与未接线的 `api_routes.py` 副本
- 修复巨鲸平仓价 0.00：平仓/方向反转时从同币种最近的反向成交取均价，取不到回退开仓价，不再推送占位 0
- 修复新闻推送语义：严重度高但影响分为 0 时不再实时推送；要求“严重度高且影响分≥30，或影响分≥50”才推送
- 新增测试：`tests/test_whale3_monitor.py` 平仓成交价回归测试，`tests/test_news_alerts.py` 推送过滤测试；全量 220 项测试通过
- 修复 `--selftest` 两项失败（sklines StubEngine 缺 stock_list、413 测试体过小），自测 47/47 通过，退出码语义清晰
- 清理重复定义与死代码：删除 `new_pos`/`clean`/`dir_label` 重复副本，删除 `News.highlights` 后残留的 DB 初始化代码
- 版本/文档对齐：pyproject.toml、README、CHANGELOG 统一到 0.1.2，测试数更新为 220

## v0.1.1（阶段 1 拆分基线）

- 阶段 1 看板模块化初版：抽取 `page_html.py`（PAGE 前端真身）与 `api_routes.py`（Access/Handler/MANIFEST），`dashboard_server.py` 从约 3359 行压至约 2837 行
- 阶段 1.3 账户/模拟持仓：新增 `src/ui/account.py` 纯函数模块，`dashboard_server.py` 改为薄包装调用

## v0.1.0（阶段 0 公开基线）

首个公开版本：个人加密货币量化研究、风险辅助与实时监控看板（模拟仓，不下真实订单）。

### 新增与整理
- 阶段 0 可信化基线：重写 README（功能、架构、快速开始、配置矩阵、已知问题）、新增 MIT LICENSE 与 `.env.example`、统一包名 `forest-clock` 与版本 `0.1.0`、GitHub Actions CI（pytest + compileall + 密钥扫描）。
- 历史审查材料归档到 `docs/history/` 并建立索引，不删除已跟踪的历史文件。
- 链上地址监控：看板「监控」页可输入任意 Hyperliquid 地址（0x 开头）添加关注，支持独立设置异动门槛、标签备注、电报/邮件通知开关、是否加入整点汇报；列表按编号顺序显示，持仓默认显示 5 条可展开；新增每个地址加入关注后的账户盈亏记录。
- 模拟账户：现货与合约（逐仓）独立账户，总资产统一汇总并醒目显示，支持实时价或手填价下单、重置本金、总资产曲线。

### 修复（Day 3 全新克隆冒烟发现）
- `pandas` 加回开发依赖：存储层与质量检查仍使用 DuckDB `fetchdf()`，Day 2 移除后全新克隆测试失败；现以干净 venv 验证 215 项测试全绿、看板可启动且健康接口正常。
- 文档对齐：巨鲸地址改为看板内管理并持久化到 `data/dashboard/whale_watchlist.json`，README 与 `.env.example` 不再要求用环境变量注入监控地址；接口表更新为 `/api/whale` 与 `/api/whale/pnl`。

### 已知限制
- 不含真实自动下单；不含任何真实监控地址、密钥或电报/邮件凭据，克隆后需自行配置。
- 巨鲸盈亏为账户总价值变化口径（加入时快照为基线），地址自行出入金会影响该数值。
