import Foundation

/// 与后端 /api/state 对应的解码模型（只取界面需要的字段，其余忽略）。
struct StateResponse: Decodable {
    var prices: [String: PriceQuote]?
    var preds: [String: Prediction]?
    var whale: WhaleState?
    var positions: [SimPosition]?
    var myacct: MyAcct?
    var news: NewsState?
    var stocks: StocksState?
    var config: ConfigState?
}

struct PriceQuote: Decodable {
    var price: Double?
    var chg_pct: Double?
}

struct Prediction: Decodable {
    var p: Double?
    var dir: Int?
    var calib_hit: Double?
    var calib_verdict: String?
}

struct WhaleState: Decodable {
    var addrs: [WhaleAddr]?
    var snaps: [String: WhaleSnap]?
}

struct WhaleAddr: Decodable {
    var label: String?
    var address: String?
    var enabled: Bool?
}

struct WhaleSnap: Decodable {
    var ok: Bool?
    var account_value: Double?
    var positions: [WhalePos]?
}

struct WhalePos: Decodable {
    var coin: String?
    var side: String?
    var szi: Double?
    var upnl: Double?
    var notional: Double?
    var entry_px: Double?
    var mark_px: Double?
}

struct SimPosition: Decodable {
    var key: String?
    var sym: String?
    var hz: String?
    var side: Int?
    var qty: Double?
    var entry: Double?
    var price: Double?
    var realized: Double?
    var upnl: Double?
}

struct MyAcct: Decodable {
    var wallet: Wallet?
}

struct Wallet: Decodable {
    var equity: Double?
    var pnl: Double?
    var pnl_pct: Double?
    var principal: Double?
}

struct NewsState: Decodable {
    var items: [NewsItem]?
    var stock_items: [NewsItem]?
}

struct NewsItem: Decodable, Identifiable {
    var id: String { (title ?? "") + String(ts ?? 0) }
    var title: String?
    var link: String?
    var ts: Double?
    var impact: Double?
    var src: [String]?
    var tags: [String]?
    var sev: String?
    var publisher: String?
}

struct StocksState: Decodable {
    var list: [String]?
    var q: [String: StockQuote]?
}

struct StockQuote: Decodable {
    var price: Double?
    var chg_pct: Double?
    var name: String?
}

struct ConfigState: Decodable {
    var symbols: [String]?
}

struct CalibrationResponse: Decodable {
    var last100: Last100?
}

struct Last100: Decodable {
    var n: Int?
    var hit: Int?
}

struct KlinesResponse: Decodable {
    var bars: [[Double]]
}

struct AlertsResponse: Decodable {
    var events: [AlertEvent]?
}

struct AlertEvent: Decodable, Identifiable {
    var id: Int?
    var ts: Double?
    var type: String?
    var summary: String?
    var importance: String?
}

struct TradesResponse: Decodable {
    var trades: [TradeRow]?
}

struct TradeRow: Decodable, Identifiable {
    var id: Int? { nil }
    var k: String?
    var ts: Double?
    var pnl: Double?
}
