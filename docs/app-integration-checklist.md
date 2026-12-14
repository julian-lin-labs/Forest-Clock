# App 联调准备清单（iOS 骨架 ↔ 现网后端）

落地时间：2026-12-14（块6），块G 复核更新（2026-12-14 19:30）；基线后端私有仓 master `1954f8c`。
所有状态码/键名均为当日对现网实测（本机回环 `127.0.0.1:8765` 与 Tailscale Serve 各测一次），非文档转述。

## 1. 基址与网络边界

| 场景 | 基址 | 说明 |
|---|---|---|
| iPhone 真机（定版） | `https://julian-vostro-13-5310.tailef7f46.ts.net` | Tailscale Serve 代理到本机 8765；手机须装 Tailscale 并连同一 Tailnet。2026-12-14 实测 `/api/health` → 200 |
| Mac 模拟器 | 同上（不要用 `127.0.0.1:8765`） | 后端跑在 Ubuntu 上，模拟器的 localhost 是 Mac 自己，除非先做 SSH 端口转发并改 `APIClient.baseURL` 常量 |
| 本机 curl 调试 | `http://127.0.0.1:8765` | 只作后端侧取证样本 |

- 无鉴权、无登录（定版）：网络边界就是 Tailscale 本身。**不要把该基址/端口暴露到公网**。
- `baseURL` 目前硬编码在 `ios/ForestClock/APIClient.swift:7`，换机器部署时改这一处。

## 2. 接口契约实测表（2026-12-14 19:30 复测，六连全 200）

App 只消费公开 JSON 接口；下表为每个调用点的实测响应形状，联调改字段先 curl 对键名再改 `Models.swift`。
复测结果：`api/state` 200/0.010s、`api/calibration` 200/0.010s、`api/klines?range=1h` 200/0.799s、`api/alerts` 200、`api/hist/trades` 200、`api/health` 200；Tailscale 基址 `api/health` → 200。

实测键名补充（19:30）：
- `state.myacct` = `['history','spot','futures','wallet']`
- `state.prices.BTCUSDT` = `['price','ts','open24','chg','chg_pct']`
- `state.preds` = `['BTC_short','ETH_short','BTC_long','ETH_long']`
- `state.positions[0]` = `['key','sym','hz','side','qty','entry','price','notional','stop','exit_ms','entry_ms','equity','realized','upnl','reason','n','win','last']`
- `api/klines` 返回 `{interval:'1m', ims:60000, limit:60, prev_close, bars:[[open_ms,o,h,l,c,vol,close_ms]×N]}`

| 方法/路径 | Swift 入口 | 实测 | 顶层形状与关键键 |
|---|---|---|---|
| GET `api/state` | `APIClient.state()`（Poller 5s 轮询） | 200 | 对象：`prices/preds/positions/myacct/news/stocks/config/whale/chain/status/ts`；`prices.BTCUSDT`={price,chg,chg_pct,open24,ts}；`preds.*` 含 p/dir/mu/sig/q10/q90/calib_hit/calib_verdict；`positions` 为数组（key/sym/hz/side/qty/entry/price/upnl/realized…） |
| GET `api/calibration` | `APIClient.calibration()` | 200 | `last100`={n,hit}（首页记分牌「最近 N 次判断对了 X 次」），另有 bins/brier/coverage/hit_rate |
| GET `api/klines?symbol=&range=` | `APIClient.klines()` | 200（`range=1h` 实测 0.79s 返回 60 根） | `{bars,ims,interval,limit,prev_close}`；`bars` 每根 7 元数组 `[open_ms,o,h,l,c,vol,close_ms]`，与 `KlinesResponse.bars:[[Double]]` 对齐 |
| GET `api/alerts?limit=30` | `APIClient.alerts()`（新闻页「电报通知」档） | 200 | `{events:[...]}`；事件键含 ts/type/key/summary/importance/channels/acked/snoozed |
| GET `api/hist/trades?limit=30` | `APIClient.trades()` | 200 | **裸数组**（无 `{trades:}` 包裹）；每笔含 ts/k/side/entry/exit/pnl/pnl_pct/reason/held_h。⚠️ 2026-12-14 修正：旧骨架按 `TradesResponse` 解码必失败，已改为按 `[TradeRow]` 裸数组解码 |
| POST `api/mypos` | `APIClient.openTrade()` | **只支持 POST**（GET → 404，不是故障） | JSON：`{action:"trade",account:"spot/futures",op:"buy/open",sym,side,qty,leverage,price?}`；与网页端同一后端路径、同一模拟账户落盘。实测拒绝路径：无 `Content-Type` → 415；body 非对象 → 400「请求格式错误」；`sym` 不在白名单 → 400「仅支持已配置标的（BTC / ETH）」 |
| GET `api/health` | （App 内不调用） | 200（回环与 Tailscale 各一次） | 联调探活专用：`health/threads/own_health/errors` |

## 3. 写接口纪律（联调必读）

- `/api/mypos` 是**真写模拟账户**（落盘 `data/dashboard/my_positions.json`，重启不丢），不是假数据接口。
- 联调下单：数量用最小档（如 0.001），测完立即反向平仓或走重置恢复，核对 `GET /api/state.myacct` 前后一致再收工。
- 2026-12-14 已修：`openTrade` 原来丢弃 HTTP 状态码、写失败静默当成功；现校验 2xx 否则抛错，页面应把错误提示出来再继续测。
- 测试环境隔离（`TB_TEST_MODE=1`）只护邮件/电报发送，**不拦截盘面写接口**，不要靠它防误下单。

## 4. Mac / Xcode 前置与验收顺序

1. Mac 克隆私有仓，Xcode 16 打开 `ios/ForestClock.xcodeproj`；Target「ForestClock」签名选个人 Apple ID 团队（免费账号可装自用机，bundle id `com.forestclock.app` 可改）。
2. 部署目标 iOS 17+；本机（Ubuntu）无 Xcode，骨架**从未在本机编译**——首次构建的签名/系统版本提示按默认处理，报错先贴原始错误再定性（字段/工程/签名三类分开）。
3. iPhone 装 Tailscale 同账号并确认 VPN 已连接；先在 Safari 打开基址 `/api/health` 应 200，再开 App。
4. 验收顺序（逐项过，别跳步）：
   - [ ] 行情页价格/涨跌显示且与网页端同值；点 ETH 后主卡跟随切换；
   - [ ] 预测模块有大字与样本标注；记分牌与 `/api/calibration.last100` 一致；
   - [ ] K 线小图出线（空图先查 `range` 取值与网络，不要先改布局）；
   - [ ] 仓位页成交列表能解码显示（裸数组已修；空白先 curl `/api/hist/trades` 看是否真有数据）；
   - [ ] 新闻页「电报通知」档有 alert_events 人话摘要；
   - [ ] 联调小单：下单 → `/api/state.myacct` 可见 → 平仓恢复原状。
5. 轮询口径：Poller 每 5s 全量拉 `state`+`calibration`，下拉刷新手动触发；断网时显示「暂时连不上后端（请确认 Tailscale 已连接）」——出现该文案先查 Tailnet/VPN，不要改 UI 文案。

## 5. 字段维护规则

- `Models.swift` 字段全为 optional：后端少给字段不会崩、只会显示空——**「页面空白」优先怀疑键名对不上，先 curl 样本逐键对照**（state 样本键见 §2），不要先怀疑渲染。
- 后端改名/删字段时同步改本表与 `Models.swift`；新增字段先在 §2 补一行实测形状再进 App。
- 版本对齐点：本清单基线 = 后端 `93299ec` 时刻的形状；后端大改后重跑 §2 的 curl 五连并更新日期。
