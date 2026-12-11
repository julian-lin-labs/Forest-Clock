# 外部项目评估（纳入 Forest Clock 后续规划）

## 数字松果 (digital-oracle)（MIT 许可，github.com/komako-workshop/digital-oracle）
**定位**：免 API Key 的市场数据层 + Agent Skill，**不包含回测、PIT 存储、告警、模拟仓**，**不替代 Forest Clock 核心**，只作为数据源参考和设计参考。

### 可借鉴的四项内容
1. **信号卡设计**：每个信号带数值、as_of 数据日期、是否过期 stale、7d/30d 变化、方向判定带死区。用于整点报告每个数字标“数值＋数据日期＋新鲜度”；解决新闻“严重度高、影响分+0”的语义混淆。
2. **数据源健康体检分类法**：PASS / STALE / SCHEMA-DRIFT / RATE-LIMITED / GEO-BLOCKED / UNREACHABLE，配每晚自动冒烟 CI。作为阶段 2 运营可观测与断流告警的直接模板。
3. **数据源**：DefiLlama（稳定币增发/销毁）、Hyperliquid（跨所资金费率与未平仓量）、Deribit（期权偏度）、Polymarket/Kalshi（事件概率）、FRED（信用利差与盈亏平衡通胀）、Cboe（VIX 期限结构）。其 btc_crypto 预设快照可作加密市场环境面板。
4. **Provider 工程模式**：一个数据源一个模块、可注入 http_client 离线测试、gather() 并行容忍部分失败。作为阶段 2 统一行情客户端的接口范本。

### 注意事项
- 免费非官方接口无 SLA，会限流改版；Polymarket/Yahoo/DuckDuckGo 在大陆网络需代理。
- 预测市场流动性薄，成交额低于约 10 万美元只作弱证据；事件概率只作环境参考，**不作触发器**。
- 加密信号含资金费率等期货内容，**森林时钟内部可用，但不得混入金融日报**（日报完全禁止期货内容）。

### 接入时序
- 阶段 1.5：不动
- 阶段 2：借健康分类法与 provider 接口
- 阶段 3：信号卡语义用于告警审计台账并接入环境信号
- 阶段 4：看板加市场环境快照面板
- 24 个源不要全搬，先挑 DefiLlama、Hyperliquid、FRED、Cboe、Polymarket 五个，引入前逐个审查 provider 代码，再决定直接依赖还是只借设计自研。

---

## 第二批开源项目评估

### 第一梯队：直接对症
| 项目 | 许可 | 星级 | 用途 | 在 Forest Clock 的位置 |
|------|------|------|------|----------------------|
| caronc/apprise | BSD-2 | ★18k | 统一通知层：一个接口发 Telegram/邮件/微信等 100+ 通道 | 阶段 4 用它替换 `notifier.py` 手写发送层；免打扰与分级逻辑保留自己 |
| healthchecks/healthchecks | BSD | ★10.6k | 定时任务心跳监控：任务按时 ping，没 ping 就告警 | 阶段 2 可观测的核心：覆盖采集 loop、整点摘要、新闻轮询“悄悄死了没人知道”；可自托管或只借 dead man's switch 设计自研轻量版 |
| hyperliquid-dex/hyperliquid-python-sdk | 官方 | ★1.9k | 字段定义规范 | 阶段 1.5 修巨鲸平仓价 0.00 时顺手评估；只读 info 接口、不碰交易签名 |

### 第二梯队：研究层增强
| 项目 | 许可 | 星级 | 用途 | 在 Forest Clock 的位置 |
|------|------|------|------|----------------------|
| online-ml/river | BSD-3 | ★6.2k | 在线机器学习，自带概念漂移检测（ADWIN 等） | 阶段 3 告警/预测反馈闭环：方向预测模型“最近是不是失效了” |
| deepcharles/ruptures | BSD-2 | ★2.1k | 变点检测 | 阶段 3：区分趋势切换与噪音尖刺，改善急涨急跌固定阈值告警误报，并用于 regime 分段 |
| kernc/backtesting.py | - | ★9.4k | 回测框架 | **不替换自有回测**（成本模型与 PIT 是定核心），只做对照实验 |

### 已避开的项目（backlog 已评估，不再重复）
CCXT、QuantStats、vectorbt、Qlib、NautilusTrader、Freqtrade、Hummingbot。

### 接入顺序（总览）
- 阶段 1.5：不动任何外部项目，只记录
- 阶段 2：借 healthchecks 思路做健康/就绪检查与断流告警；统一行情客户端可参考 hyperliquid SDK 的字段定义；digital-oracle 借健康分类法与 provider 接口
- 阶段 3：引入 river（概念漂移）和 ruptures（变点检测），建立预测反馈闭环；digital-oracle 信号卡语义用于告警审计台账并接入环境信号
- 阶段 4：用 apprise 替换 notifier 手写发送层；digital-oracle 接入环境信号，看板加市场环境快照面板

**本阶段（1.5）只记录，不引入任何新依赖。**
