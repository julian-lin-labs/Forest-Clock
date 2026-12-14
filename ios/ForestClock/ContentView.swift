import SwiftUI

/// 三页骨架（照 v9 已确认布局）：行情 / 仓位 / 新闻。下拉刷新与页面内轮询由各页 Poller 承担。
struct ContentView: View {
    @StateObject private var poller = Poller()

    var body: some View {
        TabView {
            MarketView(poller: poller)
                .tabItem { Label("行情", systemImage: "chart.line.uptrend.xyaxis") }
            PositionView(poller: poller)
                .tabItem { Label("仓位", systemImage: "briefcase") }
            NewsView(poller: poller)
                .tabItem { Label("新闻", systemImage: "newspaper") }
        }
        .tint(FC.brand)
        .task { await poller.run() }
    }
}
