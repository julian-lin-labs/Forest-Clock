import Foundation

/// 后端接口客户端：Tailscale Serve 直连现有看板后端（不做账号登录）。
/// 注意：iPhone 需装 Tailscale App 并连接同一 Tailnet，URLSession 流量自动走隧道。
final class APIClient {
    static let shared = APIClient()
    let baseURL = URL(string: "https://julian-vostro-13-5310.tailef7f46.ts.net")!

    private func get<T: Decodable>(_ path: String) async throws -> T {
        let url = baseURL.appendingPathComponent(path)
        let (data, resp) = try await URLSession.shared.data(from: url)
        guard let http = resp as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw URLError(.badServerResponse)
        }
        return try JSONDecoder().decode(T.self, from: data)
    }

    func state() async throws -> StateResponse { try await get("api/state") }
    func calibration() async throws -> CalibrationResponse { try await get("api/calibration") }
    func klines(symbol: String, range: String) async throws -> [[Double]] {
        let r: KlinesResponse = try await get("api/klines?symbol=\(symbol)&range=\(range)")
        return r.bars
    }
    func alerts() async throws -> [AlertEvent] {
        let r: AlertsResponse = try await get("api/alerts?limit=30")
        return r.events ?? []
    }
    func trades() async throws -> [TradeRow] {
        // 后端 /api/hist/trades 返回裸数组（无 {trades:} 包裹），按裸数组解码；
        // 旧实现按 TradesResponse 解码必失败，2026-12-14 联调实测修正。
        return try await get("api/hist/trades?limit=30")
    }

    /// 手动开仓（合约走 op=open，现货 op=buy），与网页端同一后端路径。
    func openTrade(account: String, sym: String, side: Int, qty: Double, price: Double?, leverage: Int) async throws {
        let url = baseURL.appendingPathComponent("api/mypos")
        var body: [String: Any] = [
            "action": "trade", "account": account,
            "op": account == "futures" ? "open" : "buy",
            "sym": sym, "side": side, "qty": qty,
            "leverage": leverage,
        ]
        if let price = price { body["price"] = price }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (_, resp) = try await URLSession.shared.data(for: req)
        guard let http = resp as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw URLError(.badServerResponse)  // 写接口失败必须抛错，不静默当成功（块6 联调）
        }
    }
}

/// 每 5 秒轮询一次看板状态；页面下拉可手动刷新（refreshable 调用方触发）。
@MainActor
final class Poller: ObservableObject {
    @Published var state: StateResponse?
    @Published var last100: Last100?
    @Published var errorText: String?

    func refresh() async {
        do {
            async let s = APIClient.shared.state()
            async let c = APIClient.shared.calibration()
            state = try await s
            if let cal = try? await c { last100 = cal.last100 }
            errorText = nil
        } catch {
            errorText = "暂时连不上后端（请确认 Tailscale 已连接）"
        }
    }

    func run() async {
        while !Task.isCancelled {
            await refresh()
            try? await Task.sleep(nanoseconds: 5_000_000_000)
        }
    }
}
