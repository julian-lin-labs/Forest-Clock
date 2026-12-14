import SwiftUI

/// K 线小图（面积线）：bars 为后端 [ts, open, high, low, close, volume, closeTime] 数组。
struct KLineChart: View {
    var bars: [[Double]]
    var height: CGFloat = 130

    var body: some View {
        GeometryReader { geo in
            Canvas { ctx, size in
                let closes = bars.compactMap { $0.count >= 5 ? $0[4] : nil }
                guard closes.count > 1 else { return }
                let lows = bars.map { $0.count >= 4 ? $0[3] : 0 }
                let highs = bars.map { $0.count >= 3 ? $0[2] : 0 }
                let mn = lows.min() ?? 0
                let mx = highs.max() ?? 1
                let range = max(mx - mn, 0.0001)
                let w = size.width, h = size.height
                func x(_ i: Int) -> CGFloat { CGFloat(i) / CGFloat(closes.count - 1) * (w - 4) + 2 }
                func y(_ v: Double) -> CGFloat { h - CGFloat((v - mn) / range) * (h - 10) - 5 }
                var path = Path()
                for i in closes.indices {
                    let p = CGPoint(x: x(i), y: y(closes[i]))
                    if i == 0 { path.move(to: p) } else { path.line(to: p) }
                }
                let up = (closes.last ?? 0) >= (closes.first ?? 0)
                let col = up ? FC.brand : FC.down
                ctx.stroke(path, with: .color(col), lineWidth: 2)
                var fill = path
                fill.addLine(to: CGPoint(x: w - 2, y: h))
                fill.addLine(to: CGPoint(x: 2, y: h))
                fill.closeSubpath()
                ctx.fill(fill, with: .color(col.opacity(0.12)))
            }
        }
        .frame(height: height)
    }
}
