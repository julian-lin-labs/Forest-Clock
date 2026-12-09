# Backlog（基线外想法记录区）

> 根据工作流约定：基线外的想法只记录于此，不擅自实施。待用户审阅后决定是否纳入未来版本规划。

## 使用方式

发现任何"不在当前 Phase 任务书范围内，但值得未来考虑"的想法时，在下方以列表形式追加一条，包含：日期、想法简述、触发场景、优先级建议（可选）。

---

## 记录

<!-- 示例格式，无实际内容：
- **2026-12-01** | 想法：xxx | 触发场景：在实现 yyy 时想到 | 优先级建议：低
-->

（暂无记录）

## GitHub 开源项目复用评估（2026-12-05）

调研了 8 个候选开源项目（Cryptofeed、Cryptostore、CCXT、hftbacktest、QuantStats、vectorbt、OpenWick、Microsoft Qlib）及补充项目（NautilusTrader、Freqtrade、Hummingbot、NannyML），结论：
- 数据采集层：CCXT（MIT）可用，Cryptofeed/Cryptostore 为 AGPL-3.0，许可证风险高，不引入代码。
- 回测/绩效层：QuantStats（Apache-2.0）可作报表第二意见；vectorbt 开源版带 Commons Clause 商业限制；OpenWick 算法思路可借鉴，JS 生态不可直接复用。
- ML/研究平台层：Qlib 的 PIT 双时间戳设计思路值得借鉴，但不整体引入（专有二进制格式与 Parquet+DuckDB 架构冲突，且不原生支持加密货币）。
- 执行/风控层：NautilusTrader (LGPL)、Freqtrade (GPL，源码发现真实 TODO 未完成校验和强平价 bug)、Hummingbot (Apache-2.0，风控仅到单仓位颗粒度) 均不适合直接复用其风控/熔断模块。

**决定：当前 V1.0 阶段不引入任何上述外部库（CCXT、QuantStats 等），不提前开发后续阶段模块。核心数据管道、统计验证、执行引擎与风险熔断继续自主实现。** 完整报告见会话工作区 ForestClock_GitHub开源项目复用评估报告.md。

## 已知存量问题（非本次修复引入）

test_loop_cursor_gap_fix.py::TestLoopCursorNoOddMinuteGaps::test_continuous_loop_rounds_collect_every_minute
在 2026-12-06 验收 commit 9 时发现持续失败（duckdb.IOException，Clean 层读不到 parquet）。已用独立 worktree 核实：该失败在 HEAD（未应用任何本次改动）上同样存在，commit 8 时代（2026-12-05）同套件是 79 passed 全绿，推测为日期或环境敏感的存量问题，与游标偏移修复、配置路径修复均无关。需要后续单独排查，不要和其他修复混在一起处理。
