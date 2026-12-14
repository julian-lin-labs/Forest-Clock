import SwiftUI

/// 首页（照 v9 图）：数据 → 预测 → 巨鲸 → K线小图。一页一屏，只上下滑 + 点击。
struct MarketView: View {
    @ObservedObject var poller: Poller
    @State private var symbol = "BTCUSDT"
    @State private var predTab = "short" // short 长线 short
    @State private var manualAt: Date = .distantPast
    @State private var bars: [[Double]] = []
    @State private var klRange = "24h"

    private var symbols: [String] {
        let fromCfg = poller.state?.config?.symbols ?? []
        return fromCfg.isEmpty ? ["BTCUSDT", "ETHUSDT"] : fromCfg
    }

    private func predLine(_ hz: String) -> (text: String, dir: Int?) {
        let pre = symbol.replacingOccurrences(of: "USDT", with: "")
        guard let v = poller.state?.preds?["\(pre)_\(hz)"] else {
            return ("未来 \(hz == "short" ? "1小时" : "15天")：预测暂不可用", nil)
        }
        let word = (v.dir ?? 0) > 0 ? "偏向看多" : (v.dir ?? 0) < 0 ? "偏向看空" : "先观望"
        let hits = v.calib_hit.map { max(0, min(10, Int(round($0 * 10)))) }
        var text = "未来 \(hz == "short" ? "1小时" : "15天")：\(word)，把握不大"
        if let hits = hits { text += "（过去十次大约对\(hits)次）" }
        text += "，先等一等。"
        if hz == "long", v.calib_verdict != "proven" {
            text += "（长线仅供参考）"
        } else if v.calib_verdict == "insufficient" {
            text += "（样本不足，仅供参考）"
        }
        return (text, v.dir)
    }

    private var riskText: String {
        let chg = abs(poller.state?.prices?[symbol]?.chg_pct ?? 0)
        if chg > 3 { return "风险温度计 · 高" }
        if chg > 1.2 { return "风险温度计 · 中" }
        return "风险温度计 · 低"
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 12) {
                    if let err = poller.errorText {
                        Text(err).font(.footnote).foregroundStyle(FC.mu)
                    }
                    priceCard
                    predCard
                    whaleCard
                    klineCard
                }
                .padding(14)
            }
            .background(FC.paper.ignoresSafeArea())
            .navigationTitle("行情")
            .refreshable { await poller.refresh(); await loadKlines() }
            .task { await loadKlines() }
            .task(id: symbol + klRange) { await loadKlines() }
            .task {
                while !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: 8_000_000_000)
                    if Date().timeIntervalSince(manualAt) > 30 {
                        predTab = predTab == "short" ? "long" : "short"
                    }
                }
            }
        }
    }

    private var priceCard: some View {
        let q = poller.state?.prices?[symbol]
        return VStack(alignment: .leading, spacing: 8) {
            Picker("币种", selection: $symbol) {
                ForEach(symbols, id: \.self) { s in
                    Text(fcCoinCn(s)).tag(s)
                }
            }
            .pickerStyle(.segmented)
            Text(fcFmt(q?.price, (q?.price ?? 100000) < 100 ? 3 : 2))
                .font(.system(size: 42, weight: .bold))
                .monospacedDigit()
            Text("今天 \(fcSgn(q?.chg_pct))%")
                .font(.headline)
                .fcUpDown((q?.chg_pct ?? 0) >= 0)
            Text(riskText).font(.footnote).foregroundStyle(FC.mu)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .fcCard()
    }

    private var predCard: some View {
        let cur = predLine(predTab)
        let other = predLine(predTab == "short" ? "long" : "short")
        let conflict = cur.dir != nil && other.dir != nil && cur.dir != 0 && other.dir != 0 && cur.dir != other.dir
        return VStack(alignment: .leading, spacing: 8) {
            HStack {
                Picker("周期", selection: $predTab) {
                    Text("短线").tag("short")
                    Text("长线").tag("long")
                }
                .pickerStyle(.segmented)
                .frame(width: 150)
                .onChange(of: predTab) { _, _ in manualAt = Date() }
                Spacer()
                if let l100 = poller.last100, l100.n ?? 0 >= 20 {
                    Text("最近100次对 \(l100.hit ?? 0) 次")
                        .font(.footnote.bold())
                        .padding(.horizontal, 10).padding(.vertical, 5)
                        .background(FC.soft, in: Capsule())
                        .foregroundStyle(FC.brand)
                }
            }
            Text(cur.text)
                .font(.system(size: 22, weight: .bold))
                .foregroundStyle(.white)
                .fixedSize(horizontal: false, vertical: true)
            Text(other.text)
                .font(.footnote).foregroundStyle(Color.white.opacity(0.75))
            Text("建议：\(conflict ? "轻仓观望，别追单" : "继续观察，别追单")")
                .font(.footnote).foregroundStyle(Color.white.opacity(0.85))
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(16)
        .background(FC.brand, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
    }

    private struct WhaleRow: Identifiable {
        var id: String { label }
        var label: String
        var poss: [WhalePos]
    }

    private var whaleRows: [WhaleRow] {
        let snap = poller.state?.whale
        return (snap?.addrs ?? []).compactMap { addr in
            guard let a = addr.address, addr.enabled != false,
                  let poss = snap?.snaps?[a]?.positions, !poss.isEmpty else { return nil }
            return WhaleRow(label: addr.label ?? "巨鲸", poss: poss)
        }
    }

    private var whaleCard: some View {
        let rows = whaleRows
        return VStack(alignment: .leading, spacing: 4) {
            Text("巨鲸在做什么").font(.headline)
            ForEach(rows) { row in
                let poss = row.poss
                let label = row.label
                let lp = poss.max(by: { ($0.notional ?? 0) < ($1.notional ?? 0) })
                let tot = poss.reduce(0) { $0 + ($1.upnl ?? 0) }
                HStack {
                    Text(label).font(.body)
                    Spacer()
                    if let lp = lp {
                        Text("\(fcCoinCn(lp.coin ?? ""))\(lp.side == "多" ? "做多" : "做空") · \(tot >= 0 ? "浮盈" : "浮亏") \(fcFmt(abs(tot) / 10000, 1))万")
                            .font(.footnote.bold())
                            .foregroundStyle(tot >= 0 ? FC.brand : FC.down)
                    }
                }
                .padding(.vertical, 8)
                .overlay(Divider(), alignment: .top)
            }
            if rows.isEmpty {
                Text("暂无巨鲸持仓").font(.footnote).foregroundStyle(FC.mu)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .fcCard()
    }

    private var klineCard: some View {
        VStack(alignment: .leading, spacing: 8) {
            Picker("周期", selection: $klRange) {
                Text("1小时").tag("1h")
                Text("24小时").tag("24h")
                Text("7天").tag("1w")
            }
            .pickerStyle(.segmented)
            KLineChart(bars: bars, height: 140)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .fcCard()
    }

    private func loadKlines() async {
        if let b = try? await APIClient.shared.klines(symbol: symbol, range: klRange) {
            bars = b
        }
    }
}
