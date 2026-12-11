# 统一实验报告（阶段 3）

一条命令对每个「品种 × 策略」同时给出三口径结果，并生成可复现的报告：

```bash
cd ~/forest-clock
.venv/bin/python scripts/run_experiment.py --data-root data/ingest \
    [--symbols BTCUSDT,ETHUSDT] \
    [--strategies buy_and_hold,sma_crossover,momentum_reversal] \
    [--start 2026-12-04T00:00:00Z] [--as-of-end 2026-12-11T00:00:00Z] \
    [--window-hours 24] [--out-dir experiments]
```

产出两份文件（文件名含合并数据哈希前 8 位）：
`experiments/<YYYYMMDD>_stage3_experiment_<hash8>.json|md`
另在 `experiments/charts/` 下按「品种×策略」生成 SVG 图表
（累计净收益曲线 + regime 净收益柱状，纯标准库生成），MD 里引用同名文件。

## 报告回答什么

- **全区间**：成交次数、毛收益、总成本（手续费+点差+滑点+资金费）、净收益；胜率二项检验。
- **滚动验证**：固定窗口（默认 24h、不重叠）逐子区间回测，合计净收益、胜率检验、
  收益率 t 检验、子区间一致性占比（细节在 JSON 的 `subintervals`）。
- **跨环境（regime）**：按趋势/震荡 × 高/低波动四类状态分别回测的成交/胜率/净收益，
  以及「是否只在单一环境盈利」的环境依赖提示。
- **过拟合/可靠性提示**（`overfit_hints`，只提示不自动下结论）：成交样本过少、
  资金费为空、多重比较（Bonferroni 校正后 α=0.05/m）后不再显著、
  滚动一致性不足、全区间与滚动合计方向不一致、regime 环境依赖。

## 可复现约定

- 报告记录 Git commit、成本假设、regime 参数、滚动窗口、策略集（配置哈希），
  以及实际加载数据的 SHA256（逐根 K 线 + 逐条资金费规范化后计算）。
- 相同数据/配置重复运行，数值字段逐字节一致；JSON 仅 `generated_at`（生成时刻）不同。
- 数据读取走 PIT 加载层（`available_at <= as-of-end`），不引入未来数据；
  回测撮合与成本口径同 Phase 2（下一根开盘价成交、四项成本齐全）。

## 样本外口径约定

- 报告的「滚动验证」把固定窗口子区间当作稳定性检查：基线策略是零参数规则、
  不在样本上拟合任何参数，因此子区间结果不依赖「训练段」——它回答的是
  「换一段时间还成不成立」，不是严格意义的样本外绩效估计。
- 一旦策略引入在数据上拟合的参数（阈值、窗口长度等），必须遵守：参数只能在
  冻结的样本内区间上确定，样本外结论只认参数冻结之后、从未参与调参的数据；
  报告的 `overfit_hints`（多重比较校正、一致性、环境依赖）是提示层，不替代这一纪律。
- 同一数据上反复尝试多种策略/参数时，假阳性风险按比较组数放大（报告里的
  Bonferroni α=0.05/m），样本外结论要连同 m 一起读。

## 告警/预测反馈报告（阶段 3 子项 4）

```bash
cd ~/forest-clock
.venv/bin/python scripts/run_alert_feedback.py --db-path data/dashboard/history.db \
    [--symbols BTCUSDT,ETHUSDT] [--as-of 2026-12-11T15:11:00Z] \
    [--horizons-min 15,60,240,1440] [--dedup-window-min 60] [--out-dir experiments]
```

产出 `experiments/<YYYYMMDD>_stage3_feedback_<hash8>.json|md`，核心逻辑在
`src/research/alert_feedback.py`（纯函数）。口径要点：

- 反馈对象是已落盘的线上预测记录（`predictions` 表，`src='live'`）与模拟成交
  （`trades` 表），前向价格走 Binance 公开 1m K 线（只取已收盘根）逐条算
  t+15m/1h/4h/24h 实际收益，给出命中率、误报率、平均方向收益。本地 Clean
  数据根（`data/ingest`，止于 2026-12-06）与 live 预测起始（2026-12-09）零
  重叠，不用本地根冒充前向价格。
- `src='warm'` 是启动时登记的历史滚动回测预测，严格分开、只作校准对照并
  标注「非线上」；不拿回测结果冒充线上表现。概率校准只对已结算记录算
  （等宽分箱平均 p vs 实际上涨率、Brier、自身 horizon 命中率、区间覆盖率）。
- 重复率按「同 k 同方向、距上一条 ≤ 窗口（默认 60 分钟）」计；预测按周期
  重新登记会使该率偏高，读数时连同 by_k 拆解一起看。
- 已知缺口如实标注在报告 `gaps`：阶段 3 时点 `alerts` 表只有每个 key 的最后触发时间
  （哈希 key、无事件级历史），告警级逐条前向统计无数据可算；long 周期
  （15 天）未到期，其自身 horizon 结算为空缺，表中 15m–24h 是价格序列
  前向评估，与到期结算口径分开。阶段 4 子项 1 起新增 `alert_events`
  事件级落盘（见 `docs/operations.md` 2.1），此后告警级统计有数据可算，
  上线前的历史仍不可回溯。
- 可复现：`--as-of` 给定快照时刻后记录按 `t_pred/trades.ts <= as-of` 过滤、
  价格只拉 as-of 前已收盘根，相同 as-of 双跑数据哈希与数值一致（仅
  `generated_at` 不同）；报告带数据哈希、配置哈希与生成时 Git commit。
