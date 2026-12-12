# 阶段 6 子项 1：告警级反馈报告（alert_events 全量事件）

- as_of: `2026-12-12T04:39:00+00:00`；data_hash: `6e9fdd79390c9d05`；git: `0a58c5f`
- 事件共 43 条，实际推送 43 条；主统计只用实际推送事件（channels 不含 suppressed:），被抑制单列计数。
- 命中 = 方向 × 前向收益 > 0（0 收益记未命中）；p 为相对 0.5 基准的二项双侧检验，另报 Bonferroni 校正（格子数含 n>0 者）显著性；n<30 标记「样本不足」，不下结论。
- 方向取事件落盘 direction；无方向/新闻多标签/无价格序列事件计入排除并在缺口列明。

## 按类型 × 周期

| 类型 | 周期(min) | n | 命中率 | 平均方向收益 | p(二项) | Bonf显著 | 样本 |
|---|---|---|---|---|---|---|---|
| chain | 15 | 0 | - | - | 1.0 | False | 样本不足 |
| chain | 60 | 0 | - | - | 1.0 | False | 样本不足 |
| chain | 240 | 0 | - | - | 1.0 | False | 样本不足 |
| chain | 1440 | 0 | - | - | 1.0 | False | 样本不足 |
| fast_move | 15 | 0 | - | - | 1.0 | False | 样本不足 |
| fast_move | 60 | 0 | - | - | 1.0 | False | 样本不足 |
| fast_move | 240 | 0 | - | - | 1.0 | False | 样本不足 |
| fast_move | 1440 | 0 | - | - | 1.0 | False | 样本不足 |
| news | 15 | 2 | 0.5 | 0.00023902 | 1.0 | False | 样本不足 |
| news | 60 | 2 | 1.0 | 0.00299713 | 0.5 | False | 样本不足 |
| news | 240 | 2 | 0.5 | 0.00280009 | 1.0 | False | 样本不足 |
| news | 1440 | 0 | - | - | 1.0 | False | 样本不足 |
| round_level | 15 | 2 | 0.5 | -0.00080162 | 1.0 | False | 样本不足 |
| round_level | 60 | 2 | 0.5 | 0.00216526 | 1.0 | False | 样本不足 |
| round_level | 240 | 2 | 0.5 | 0.00134067 | 1.0 | False | 样本不足 |
| round_level | 1440 | 0 | - | - | 1.0 | False | 样本不足 |
| whale | 15 | 23 | 0.478261 | 0.00023549 | 1.0 | False | 样本不足 |
| whale | 60 | 23 | 0.217391 | -0.00142128 | 0.01062202 | False | 样本不足 |
| whale | 240 | 23 | 0.304348 | -0.00217602 | 0.09313965 | False | 样本不足 |
| whale | 1440 | 0 | - | - | 1.0 | False | 样本不足 |

## 各类型事件计数（total/pushed/suppressed）

- chain: total=12, pushed=12, suppressed=0
- fast_move: total=2, pushed=2, suppressed=0
- news: total=2, pushed=2, suppressed=0
- round_level: total=2, pushed=2, suppressed=0
- whale: total=25, pushed=25, suppressed=0

## 缺口（样本不足/排除如实标注）

- news/15m 仅 n=2（<30），样本不足
- news/60m 仅 n=2（<30），样本不足
- news/240m 仅 n=2（<30），样本不足
- round_level/15m 仅 n=2（<30），样本不足
- round_level/60m 仅 n=2（<30），样本不足
- round_level/240m 仅 n=2（<30），样本不足
- whale/15m 仅 n=23（<30），样本不足
- whale/60m 仅 n=23（<30），样本不足
- whale/240m 仅 n=23（<30），样本不足
- 推送事件排除 no_direction: 14 条（口径见模块 docstring）
- 推送事件排除 unsupported: 2 条（口径见模块 docstring）
