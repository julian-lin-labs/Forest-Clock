import SwiftUI

/// 森林时钟品牌色（与网页端同源：深绿 #195432 / 墨色 #131722 / 红 #D92D20 / 浅绿 #D1E4D4）
enum FC {
    static let brand = Color(red: 0x19 / 255, green: 0x54 / 255, blue: 0x32 / 255)
    static let ink = Color(red: 0x13 / 255, green: 0x17 / 255, blue: 0x22 / 255)
    static let down = Color(red: 0xD9 / 255, green: 0x2D / 255, blue: 0x20 / 255)
    static let soft = Color(red: 0xD1 / 255, green: 0xE4 / 255, blue: 0xD4 / 255)
    static let paper = Color(red: 0xF1 / 255, green: 0xF1 / 255, blue: 0xEF / 255)
    static let mu = Color(red: 0x6B / 255, green: 0x72 / 255, blue: 0x80 / 255)
}

extension View {
    /// 液态玻璃卡片：ultraThinMaterial + 24pt 圆角（照 v9 定版）
    func fcCard() -> some View {
        self
            .padding(16)
            .background(
                RoundedRectangle(cornerRadius: 24, style: .continuous)
                    .fill(.ultraThinMaterial)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 24, style: .continuous)
                    .stroke(Color.white.opacity(0.65), lineWidth: 1)
            )
    }

    func fcUpDown(_ positive: Bool) -> some View {
        self.foregroundStyle(positive ? FC.brand : FC.down)
    }
}

func fcFmt(_ v: Double?, _ digits: Int = 2) -> String {
    guard let v = v, v.isFinite else { return "—" }
    let nf = NumberFormatter()
    nf.numberStyle = .decimal
    nf.minimumFractionDigits = digits
    nf.maximumFractionDigits = digits
    return nf.string(from: NSNumber(value: v)) ?? "—"
}

func fcSgn(_ v: Double?, _ digits: Int = 2) -> String {
    guard let v = v, v.isFinite else { return "—" }
    return (v >= 0 ? "+" : "") + fcFmt(v, digits)
}

func fcCoinCn(_ coin: String) -> String {
    if coin.contains(":") {
        let parts = coin.split(separator: ":", maxSplits: 1)
        if parts.count == 2 { return "\(parts[1])（\(parts[0]) 市场）" }
    }
    switch coin {
    case "BTC", "BTCUSDT": return "比特币"
    case "ETH", "ETHUSDT": return "以太坊"
    default: return coin.replacingOccurrences(of: "USDT", with: "")
    }
}
