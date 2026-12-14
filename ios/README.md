# Forest Clock iOS App 骨架

照 `design/app-plan-v1.md`（智空定版 2026-12-13）：仅 iOS、SwiftUI 原生、直连现有后端、轮询刷新、三色、照 v9 布局。核心模型只在后端，App 只消费公开 JSON 接口。

## 打开方式（需要 Mac + Xcode）

1. 在 Mac 上克隆本仓库（私有仓），用 Xcode 16 打开 `ios/ForestClock.xcodeproj`。
2. Target「ForestClock」签名选你自己的 Apple ID 团队（免费账号即可装自用机，包名 `com.forestclock.app` 可在 Signing & Capabilities 里改成你自己的）。
3. iPhone 装 Tailscale App 并登录同一账号、打开 VPN 连接——App 的 HTTPS 请求经 Tailnet 直连后端 `https://julian-vostro-13-5310.tailef7f46.ts.net`（后端仅监听本机回环，靠 Tailscale Serve 代理）。
4. 构建运行（⌘R）到 iPhone。部署目标 iOS 17+。

> 本骨架在 Ubuntu 上开发、无 Xcode，未能在本机编译验证；首次在 Xcode 打开时如有签名/系统版本提示按默认处理即可。字段已按线上 `/api/state`、`/api/calibration`、`/api/klines`、`/api/alerts`、`/api/hist/trades` 的真实结构解码。

## 结构

| 文件 | 说明 |
|---|---|
| `ForestClockApp.swift` | App 入口 |
| `ContentView.swift` | 三页 Tab（行情/仓位/新闻） |
| `APIClient.swift` | 接口客户端 + 5 秒轮询器（Poller） |
| `Models.swift` | 与后端 JSON 对应的解码模型 |
| `Theme.swift` | 品牌色与液态玻璃卡片（三色：深绿/黑灰/红） |
| `MarketView.swift` | 首页：数据 → 预测（短/长切换+自动轮换+记分牌）→ 巨鲸 → K线小图 |
| `KLineChart.swift` | Canvas 面积线小图 |
| `PositionView.swift` | 仓位页：模拟账户、软件短/长仓两块、最近成交、下单面板 |
| `NewsView.swift` | 新闻页：比特币/以太坊/关注股/电报通知四档筛选 |

## 约束（定版）

- 不做账号登录；多用户后端预留、App 暂不暴露。
- 轮询 + 下拉刷新，不做系统推送。
- 布局有疑问先问智空，不自创。
