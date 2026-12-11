# experiments/ 目录说明

实验记录存放目录，命名与填写格式见 [`docs/experiment_spec.md`](../docs/experiment_spec.md)。
使用约定（样本外口径、确定性要求）见 [`docs/stage3-experiment.md`](../docs/stage3-experiment.md)。

## 当前权威报告（阶段 3 起）

| 文件 | 内容 | 数据窗口 | 生成时 commit |
|---|---|---|---|
| `20261211_stage3_experiment_dc4152e4.md` / `.json` | 统一实验报告：全区间 + 滚动验证 + 跨 regime 三口径，含数据哈希/配置哈希/多重比较提示；`charts/stage3_dc4152e4_*.svg` 为对应图表 | BTC/ETH 各 5211 根 1m K 线（2026-12-02T11:58:59Z ~ 2026-12-06T06:40:59Z）+ 各 395 条资金费 | `cff783c` |
| `20261211_stage3_feedback_cc2fa6e5.md` / `.json` | 告警/预测反馈报告（子项 4）：live 预测 t+15m/1h/4h/24h 前向命中与误报、重复率、已结算概率校准（Brier/覆盖率）、模拟成交结算；warm 仅作非线上对照，alerts 事件级缺口见报告 `gaps` | predictions 1878 条（live=1593，2026-12-09~12-11）+ trades 99 条 + BTC/ETH 各 3561 根 1m 前向价格（as-of 2026-12-11T15:11:00Z） | `0ba2522` |

重新生成：`.venv/bin/python scripts/run_experiment.py --data-root data/ingest --out-dir experiments`
（同数据同配置重复运行，数值字段逐字节一致，仅 `generated_at` 不同。）

此后做新实验一律用统一入口，不再用 Phase 2/3 旧脚本产出新记录（旧脚本保留，仅用于复现下方历史记录）。

## 历史记录（保留原文，不修改、不删除）

下列 2026-12-06 记录与当前报告是**同一数据窗口**（5211 根，2026-12-02 ~ 12-06），
但生成于旧代码、旧口径（无数据哈希、无 regime、无多重比较校正；
Phase 3 记录里「资金费为空」的已知缺口注记也已过时——资金费数据现已齐全）。
结论以当前权威报告为准，这批文件只作历史追溯：

| 记录组 | 文件 | 生成时 commit | 口径 |
|---|---|---|---|
| Phase 2 基线全区间回测 ×6 | `20261206_phase2_<symbol>_<strategy>.md` | `c364488` | 全区间单次回测（四项成本） |
| Phase 3 滚动验证 ×6 | `20261206_phase3_<symbol>_<strategy>.md` | `2dfdf1d` | 24h 固定窗口滚动 + 胜率/t 检验 + 一致性 |

其中 `<symbol>` ∈ `btcusdt`/`ethusdt`，`<strategy>` ∈ `buy_and_hold`/`sma_crossover`/`momentum_reversal`。
