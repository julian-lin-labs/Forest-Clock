"""巨鲸数据历史台账（智空实现，智深接入采集）。
档案/事件流水/每小时快照/已实现收益。取消关注归档不删。"""
import sqlite3, time

SCHEMA = """
CREATE TABLE IF NOT EXISTS whale_profile(
  address TEXT PRIMARY KEY, label TEXT, joined_at INTEGER,
  left_at INTEGER, threshold REAL);
CREATE TABLE IF NOT EXISTS whale_event(
  id INTEGER PRIMARY KEY AUTOINCREMENT, address TEXT, ts INTEGER,
  kind TEXT, coin TEXT, side TEXT, qty REAL, price REAL,
  estimated INTEGER, realized_pnl REAL, note TEXT);
CREATE TABLE IF NOT EXISTS whale_snapshot(
  address TEXT, ts INTEGER, account_value REAL, floating_pnl REAL,
  margin REAL, PRIMARY KEY(address, ts));
CREATE INDEX IF NOT EXISTS idx_whale_event ON whale_event(address, ts);
"""

class WhaleHistory:
    def __init__(self, db_path):
        self.db = sqlite3.connect(db_path, check_same_thread=False)  # 多线程共用连接（CPython sqlite3 序列化模式）
        self.db.executescript(SCHEMA)

    def join(self, address, label, threshold=None, ts=None):
        ts = ts or int(time.time())
        self.db.execute(
            "INSERT INTO whale_profile(address,label,joined_at,left_at,threshold)"
            " VALUES(?,?,?,NULL,?) ON CONFLICT(address) DO UPDATE SET"
            " label=excluded.label, left_at=NULL, threshold=excluded.threshold",
            (address, label, ts, threshold))
        self.db.commit()

    def leave(self, address, ts=None):
        self.db.execute("UPDATE whale_profile SET left_at=? WHERE address=?",
                        (ts or int(time.time()), address))
        self.db.commit()

    def record_event(self, address, kind, coin, side, qty, price,
                     estimated=False, realized_pnl=None, note="", ts=None):
        self.db.execute(
            "INSERT INTO whale_event(address,ts,kind,coin,side,qty,price,"
            "estimated,realized_pnl,note) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (address, ts or int(time.time()), kind, coin, side, qty, price,
             int(estimated), realized_pnl, note))
        self.db.commit()

    def snapshot(self, address, account_value, floating_pnl, margin=None, ts=None):
        self.db.execute(
            "INSERT OR REPLACE INTO whale_snapshot VALUES(?,?,?,?,?)",
            (address, ts or int(time.time()), account_value, floating_pnl, margin))
        self.db.commit()

    def summary(self, address):
        """第一页汇总 + 历史详情数据。"""
        cur = self.db.cursor()
        realized, wins, closes = cur.execute(
            "SELECT COALESCE(SUM(realized_pnl),0),"
            " SUM(CASE WHEN realized_pnl>0 THEN 1 ELSE 0 END), COUNT(*)"
            " FROM whale_event WHERE address=? AND realized_pnl IS NOT NULL",
            (address,)).fetchone()
        snap = cur.execute(
            "SELECT floating_pnl, account_value FROM whale_snapshot"
            " WHERE address=? ORDER BY ts DESC LIMIT 1", (address,)).fetchone()
        floating = snap[0] if snap else 0.0
        best = cur.execute(
            "SELECT coin, realized_pnl, ts FROM whale_event WHERE address=?"
            " AND realized_pnl IS NOT NULL ORDER BY realized_pnl DESC LIMIT 1",
            (address,)).fetchone()
        worst = cur.execute(
            "SELECT coin, realized_pnl, ts FROM whale_event WHERE address=?"
            " AND realized_pnl IS NOT NULL ORDER BY realized_pnl ASC LIMIT 1",
            (address,)).fetchone()
        return {"total_pnl": realized + floating, "realized": realized,
                "floating": floating, "closes": closes or 0,
                "win_rate": (wins / closes) if closes else None,
                "best": best, "worst": worst}

    def first_page_lines(self, label, address):
        s = self.summary(address)
        def usd(x): return f"{x/10000:+,.1f} 万美元" if abs(x) >= 10000 else f"{x:+,.0f} 美元"
        return [label, f"加入后总盈亏 {usd(s['total_pnl'])}",
                f"其中浮盈浮亏 {usd(s['floating'])}（还没落袋）", "查看历史 ›"]
