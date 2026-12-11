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
