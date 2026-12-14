import SwiftUI

/// 仓位页（照 v9 图）：模拟账户 → 软件短仓/长仓两块 → 最近成交。点块开整页详情。
struct PositionView: View {
    @ObservedObject var poller: Poller
    @State private var trades: [TradeRow] = []
    @State private var showTrade = false
    @State private var detailHz: String?
    @State private var detailItem: HzItem?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 12) {
                    accountCard
                    HStack(spacing: 12) {
                        simBlock(hz: "short", title: "软件短仓")
                        simBlock(hz: "long", title: "软件长仓")
                    }
                    tradesCard
                }
                .padding(14)
            }
            .background(FC.paper.ignoresSafeArea())
            .navigationTitle("仓位")
            .refreshable { await poller.refresh(); await loadTrades() }
            .task { await loadTrades() }
            .sheet(isPresented: $showTrade) { TradeSheet(poller: poller) }
            .sheet(item: $detailItem) { item in
                SimDetailView(poller: poller, hz: item.hz, trades: trades)
            }
        }
    }

    private var accountCard: some View {
        let w = poller.state?.myacct?.wallet
        return VStack(alignment: .leading, spacing: 8) {
            Text("我的模拟盘").font(.headline)
            Text("\(fcFmt(w?.equity)) U")
                .font(.system(size: 36, weight: .bold)).monospacedDigit()
            Text("总盈亏 \(fcSgn(w?.pnl))（\(fcSgn(w?.pnl_pct))%）")
                .font(.subheadline)
                .fcUpDown((w?.pnl ?? 0) >= 0)
            Button("交易") { showTrade = true }
                .buttonStyle(.borderedProminent)
                .tint(FC.brand)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .fcCard()
    }

    private func simPositions(_ hz: String) -> [SimPosition] {
        (poller.state?.positions ?? []).filter { $0.hz == hz }
    }

    @ViewBuilder
    private func simBlock(hz: String, title: String) -> some View {
        let ps = simPositions(hz)
        let tot = ps.reduce(0.0) { $0 + ($1.realized ?? 0) + ($1.upnl ?? 0) }
        let open = ps.filter { ($0.side ?? 0) != 0 }
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.headline)
            Text("\(fcSgn(tot, 0)) U")
                .font(.system(size: 22, weight: .bold))
                .fcUpDown(tot >= 0)
            Text(open.isEmpty ? "空仓" : open.map { "\($0.sym?.replacingOccurrences(of: "USDT", with: "") ?? "") \(($0.side ?? 0) > 0 ? "多" : "空") \(fcFmt($0.qty, 4))" }.joined(separator: " · "))
                .font(.footnote).foregroundStyle(FC.mu)
                .lineLimit(2)
            if hz == "short", let l100 = poller.last100, l100.n ?? 0 >= 20 {
                Text("最近100次对\(l100.hit ?? 0)次").font(.footnote).foregroundStyle(FC.mu)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .fcCard()
        .onTapGesture { detailItem = HzItem(hz: hz) }
    }

    private var tradesCard: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("最近成交").font(.headline)
            if trades.isEmpty {
                Text("暂无成交记录").font(.footnote).foregroundStyle(FC.mu)
            } else {
                ForEach(Array(trades.prefix(5))) { t in
                    HStack {
                        Text(t.k ?? "").font(.subheadline)
                        Spacer()
                        Text(fcSgn(t.pnl, 0) + " U")
                            .font(.subheadline.bold())
                            .fcUpDown((t.pnl ?? 0) >= 0)
                    }
                    .padding(.vertical, 4)
                    .overlay(Divider(), alignment: .top)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .fcCard()
    }

    private func loadTrades() async {
        if let t = try? await APIClient.shared.trades() { trades = t }
    }
}

struct HzItem: Identifiable {
    var id: String { hz }
    var hz: String
}

/// 软件模拟仓整页详情：总盈亏、规则、持仓、逐笔成绩（近 10 笔）。
struct SimDetailView: View {
    @ObservedObject var poller: Poller
    var hz: String
    var trades: [TradeRow]
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    let ps = (poller.state?.positions ?? []).filter { $0.hz == hz }
                    let tot = ps.reduce(0.0) { $0 + ($1.realized ?? 0) + ($1.upnl ?? 0) }
                    Text("\(fcSgn(tot, 0)) U")
                        .font(.system(size: 30, weight: .bold))
                        .fcUpDown(tot >= 0)
                    Text(hz == "short" ? "规则：信号转观望或反转才卖" : "规则：持有到期结算（15 天）")
                        .font(.footnote).foregroundStyle(FC.mu)
                    ForEach(ps.filter { ($0.side ?? 0) != 0 }, id: \.key) { p in
                        HStack {
                            Text("\(p.sym ?? "") \( (p.side ?? 0) > 0 ? "多" : "空") \(fcFmt(p.qty, 4)) @\(fcFmt(p.entry, 0))")
                                .font(.subheadline)
                            Spacer()
                            Text(fcSgn(p.upnl, 0) + " U")
                                .font(.subheadline.bold())
                                .fcUpDown((p.upnl ?? 0) >= 0)
                        }
                        .padding(.vertical, 6)
                        .overlay(Divider(), alignment: .top)
                    }
                    Text("逐笔成绩").font(.headline).padding(.top, 6)
                    let mine = trades.filter { ($0.k ?? "").hasSuffix("_" + hz) }
                    if mine.isEmpty {
                        Text("暂无该仓成交").font(.footnote).foregroundStyle(FC.mu)
                    } else {
                        ForEach(Array(mine.prefix(10))) { t in
                            HStack {
                                Text(t.k ?? "").font(.subheadline)
                                Spacer()
                                Text(fcSgn(t.pnl, 0) + " U")
                                    .font(.subheadline.bold())
                                    .fcUpDown((t.pnl ?? 0) >= 0)
                            }
                            .padding(.vertical, 4)
                        }
                    }
                }
                .padding(16)
            }
            .background(FC.paper.ignoresSafeArea())
            .navigationTitle(hz == "short" ? "软件短仓" : "软件长仓")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { dismiss() }
                }
            }
        }
    }
}

/// 下单面板（骨架版）：账户/币种/方向/数量 → 后端 /api/mypos。
struct TradeSheet: View {
    @ObservedObject var poller: Poller
    @Environment(\.dismiss) private var dismiss
    @State private var account = "futures"
    @State private var sym = "BTCUSDT"
    @State private var side = 1
    @State private var qtyText = "0.01"
    @State private var levText = "5"
    @State private var msg = ""

    var body: some View {
        NavigationStack {
            Form {
                Section("账户") {
                    Picker("账户", selection: $account) {
                        Text("现货").tag("spot")
                        Text("合约").tag("futures")
                    }.pickerStyle(.segmented)
                }
                Section("下单") {
                    Picker("币种", selection: $sym) {
                        Text("比特币").tag("BTCUSDT")
                        Text("以太坊").tag("ETHUSDT")
                    }.pickerStyle(.segmented)
                    Picker("方向", selection: $side) {
                        Text(account == "futures" ? "做多" : "买入").tag(1)
                        Text(account == "futures" ? "做空" : "卖出").tag(-1)
                    }.pickerStyle(.segmented)
                    TextField("数量", text: $qtyText).keyboardType(.decimalPad)
                    if account == "futures" {
                        TextField("杠杆", text: $levText).keyboardType(.numberPad)
                    }
                    if !msg.isEmpty { Text(msg).font(.footnote).foregroundStyle(FC.mu) }
                    Button("确认下单") {
                        Task { await submit() }
                    }
                }
            }
            .navigationTitle("下单")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { dismiss() }
                }
            }
        }
    }

    private func submit() async {
        guard let qty = Double(qtyText), qty > 0 else { msg = "数量无效"; return }
        let price = poller.state?.prices?[sym]?.price
        do {
            try await APIClient.shared.openTrade(
                account: account, sym: sym, side: side, qty: qty,
                price: price, leverage: Int(levText) ?? 5)
            msg = "已下单"
            await poller.refresh()
        } catch {
            msg = "下单失败：\(error.localizedDescription)"
        }
    }
}
