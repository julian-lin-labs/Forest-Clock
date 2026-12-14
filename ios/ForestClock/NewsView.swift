import SwiftUI

/// 新闻页（照 v9 图）：筛选 比特币 / 以太坊 / 关注股 / 电报通知；标题 + 影响一句 + 来源时间小字右下。
struct NewsView: View {
    @ObservedObject var poller: Poller
    @State private var tab = "BTC"
    @State private var tgItems: [AlertEvent] = []
    @State private var showAll = false

    private var items: [NewsItem] {
        let news = poller.state?.news
        switch tab {
        case "STOCK":
            return news?.stock_items ?? []
        case "tg":
            return tgItems.map { ev in
                NewsItem(title: ev.summary, link: nil, ts: (ev.ts ?? 0) / 1000,
                         impact: ev.importance == "critical" ? 100 : 0,
                         src: [ev.type ?? "通知"], tags: nil, sev: nil, publisher: nil)
            }
        default:
            return (news?.items ?? []).filter { ($0.tags ?? []).contains(tab) }
        }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 10) {
                    Picker("分类", selection: $tab) {
                        Text("比特币").tag("BTC")
                        Text("以太坊").tag("ETH")
                        Text("关注股").tag("STOCK")
                        Text("电报通知").tag("tg")
                    }
                    .pickerStyle(.segmented)
                    let all = items
                    let shown = showAll ? all : Array(all.prefix(8))
                    if shown.isEmpty {
                        Text("暂无新闻").font(.footnote).foregroundStyle(FC.mu)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    ForEach(shown.indices, id: \.self) { idx in
                        newsRow(shown[idx])
                    }
                    if all.count > 8 {
                        Button(showAll ? "收起" : "查看更多 ›") { showAll.toggle() }
                            .buttonStyle(.bordered)
                    }
                }
                .padding(14)
            }
            .background(FC.paper.ignoresSafeArea())
            .navigationTitle("新闻")
            .refreshable { await poller.refresh(); await loadTg() }
            .task { await loadTg() }
            .onChange(of: tab) { _ in showAll = false }
        }
    }

    @ViewBuilder
    private func newsRow(_ it: NewsItem) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            if let link = it.link, let url = URL(string: link) {
                Link(it.title ?? "", destination: url)
                    .font(.body.bold())
                    .foregroundStyle(FC.ink)
            } else {
                Text(it.title ?? "").font(.body.bold())
            }
            if let imp = it.impact {
                Text(imp >= 30 ? "对币价偏利好。" : imp <= -30 ? "对币价偏利空。" : "对币价没什么影响。")
                    .font(.footnote)
                    .foregroundStyle(imp >= 30 ? FC.brand : imp <= -30 ? FC.down : FC.mu)
            }
            HStack {
                Spacer()
                Text(metaText(it)).font(.caption).foregroundStyle(FC.mu)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .fcCard()
    }

    private func metaText(_ it: NewsItem) -> String {
        let src = (it.src ?? []).joined(separator: " · ")
        let d = Date(timeIntervalSince1970: it.ts ?? 0)
        let df = DateFormatter()
        df.dateFormat = "M月d日 HH:mm"
        return src.isEmpty ? df.string(from: d) : "\(src) · \(df.string(from: d))"
    }

    private func loadTg() async {
        if let evs = try? await APIClient.shared.alerts() { tgItems = evs }
    }
}
