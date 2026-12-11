"""看板 HTTP 路由与访问控制（阶段 1 拆分 1.4a：从 dashboard_server.py 原样抽取，行为不变）。

Handler 处理全部 /api/* 路由与静态资源；engine/access 由启动代码注入
（Handler.engine / Handler.access 类属性），与原单文件时一致。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler

from market_client import YRANGES, clip
from page_html import PAGE


SYMBOLS = ("BTCUSDT", "ETHUSDT")
RANGES = {"1h": ("1m", 60), "24h": ("5m", 288), "1w": ("1h", 168), "1m": ("4h", 180), "3m": ("1d", 90), "1y": ("1d", 365)}
VERSION = "2.1"
DEFAULT_TS_HOSTS = []   # 你的 Tailscale 域名（启动时自动探测，或用 TB_TAILSCALE_HOSTS 指定）


LOCAL_NAMES = {"127.0.0.1", "localhost", "[::1]"}
LOOPBACK_PEERS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}


def _hostname(netloc: str) -> str:
    netloc = (netloc or "").strip().lower()
    return (netloc.split("]")[0] + "]") if netloc.startswith("[") else netloc.split(":")[0].rstrip(".")


def ts_cli(*args: str, timeout: int = 5):
    """只读调用 tailscale 命令行（不会修改任何 Tailscale/DNS/路由配置）。"""
    try:
        r = subprocess.run(["tailscale", *args], capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except (OSError, subprocess.TimeoutExpired):
        return None, "", ""


def detect_ts_hosts() -> set:
    hosts = {h.lower() for h in DEFAULT_TS_HOSTS}
    hosts |= {h.strip().lower().rstrip(".") for h in os.environ.get("TB_TAILSCALE_HOSTS", "").split(",") if h.strip()}
    rc, out, _ = ts_cli("status", "--json", timeout=4)
    if rc == 0:
        try:
            name = json.loads(out)["Self"]["DNSName"].rstrip(".").lower()
            if name:
                hosts.add(name)
        except (ValueError, KeyError, TypeError):
            pass
    return hosts


class Access:
    """后端只监听 127.0.0.1。允许：本机域名，以及指定的 Tailscale 域名（经 Serve 代理，Host 或 X-Forwarded-Host 命中）。
    拒绝：其他域名（含 DNS 重绑定）、Funnel 公网请求、非回环来源、（若配置）未授权的 Tailscale 用户。"""

    def __init__(self, ts_hosts: set) -> None:
        self.ts = {h.lower() for h in ts_hosts}
        self.users = {u.strip().lower() for u in os.environ.get("TB_TS_USERS", "").split(",") if u.strip()}

    def classify(self, headers, peer: str) -> tuple[dict | None, str]:
        if peer not in LOOPBACK_PEERS:
            return None, "非回环来源被拒绝"
        if headers.get("Tailscale-Funnel-Request"):
            return None, "Funnel（公网）请求被拒绝"
        host = _hostname(headers.get("Host", ""))
        xfh = _hostname((headers.get("X-Forwarded-Host") or "").split(",")[0]) if headers.get("X-Forwarded-Host") else ""
        names = [n for n in (host, xfh) if n]
        if not names or any(n not in LOCAL_NAMES and n not in self.ts for n in names):
            return None, "访问域名未授权"
        mode = "tailscale" if any(n in self.ts for n in names) else "local"
        user = (headers.get("Tailscale-User-Login") or "").strip()
        if mode == "tailscale" and self.users and user.lower() not in self.users:
            return None, "Tailscale 用户未授权"
        proto = (headers.get("X-Forwarded-Proto") or "http").split(",")[0].strip().lower()
        return {"mode": mode, "host": host, "xfh": xfh, "eff_host": xfh or host, "proto": proto, "user": user[:100], "peer": peer}, ""


def make_icon(size: int) -> bytes:
    """纯标准库生成 PNG 图标（供 iPhone「添加到主屏幕」）。"""
    import struct
    import zlib
    bars = [(0.20, 0.32, 0.52, 0.78), (0.44, 0.56, 0.34, 0.78), (0.68, 0.80, 0.18, 0.78)]
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        fy = y / size
        for x in range(size):
            fx = x / size
            on = any(a <= fx <= b and c <= fy <= d for a, b, c, d in bars)
            rows += bytes((43, 196, 143) if on else (15, 23, 42))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))


MANIFEST = json.dumps({"name": "森林时钟 模拟盘", "short_name": "Forest Clock", "start_url": "/", "display": "standalone",
                       "background_color": "#0b0e13", "theme_color": "#0b0e13",
                       "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
                                 {"src": "/apple-touch-icon.png", "sizes": "180x180", "type": "image/png"}]}, ensure_ascii=False).encode()
ICONS: dict = {}


class Handler(BaseHTTPRequestHandler):
    engine: Engine
    access: Access
    server_version = "Forest Clock"
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, *a) -> None:
        pass

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None, cache: str = "no-store") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(clean(obj), ensure_ascii=False, allow_nan=False).encode(), "application/json; charset=utf-8")

    def _auth(self, post: bool = False) -> dict | None:
        info, why = self.access.classify(self.headers, self.client_address[0])
        if info is None:
            self._json(403, {"error": why})
            return None
        if post:
            origin = self.headers.get("Origin")
            if origin:
                pu = urllib.parse.urlparse(origin)
                if _hostname(pu.netloc) != info["eff_host"] or (info["mode"] == "tailscale" and pu.scheme != "https"):
                    self._json(403, {"error": "Origin 与访问域名不一致"})
                    return None
            if (self.headers.get("Sec-Fetch-Site") or "same-origin") not in ("same-origin", "none"):
                self._json(403, {"error": "跨站请求被拒绝"})
                return None
        return info

    def _static(self, path: str) -> bool:
        if path == "/manifest.webmanifest":
            self._send(200, MANIFEST, "application/manifest+json; charset=utf-8", cache="public, max-age=3600")
        elif path in ("/apple-touch-icon.png", "/icon-192.png"):
            n = 180 if path.startswith("/apple") else 192
            self._send(200, ICONS.setdefault(n, make_icon(n)), "image/png", cache="public, max-age=86400")
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon", cache="public, max-age=86400")
        else:
            return False
        return True

    def do_OPTIONS(self) -> None:
        self._json(405, {"error": "不支持跨域预检"})

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_POST(self) -> None:
        # 读取请求体（上限 16KB）；PUT/POST 到已知端点。过大或非法直接关闭连接。
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        raw = self.rfile.read(n) if 0 < n <= 16384 else b""
        if n < 0 or n > 16384:
            self.close_connection = True
        info = self._auth(post=True)
        if info is None:
            return
        path = urllib.parse.urlparse(self.path).path
        if path not in ("/api/ping", "/api/watch", "/api/mypos", "/api/refresh",
                        "/api/whale/add", "/api/whale/remove", "/api/whale/config"):
            return self._json(405, {"error": "不支持 POST"})
        try:
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                return self._json(415, {"error": "需要 application/json"})
            if n < 0 or n > 16384:
                return self._json(413, {"error": "请求体过大"})
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError
            if path == "/api/ping":
                return self._json(200, {"ok": True, "echo": str(body.get("t", ""))[:64], "mode": info["mode"], "host": info["eff_host"],
                                        "proto": info["proto"], "server_ts": time.time()})
            if path == "/api/watch":
                return self._watch_post(body)
            if path == "/api/mypos":
                return self._mypos_post(body)
            if path == "/api/refresh":
                eng = self.engine
                for fn in (lambda: eng.tick(), eng.chain._tick):
                    try:
                        fn()
                    except Exception:
                        pass
                eng.watchlist.tick_all()
                return self._json(200, {"ok": True, "ts": time.time()})
            if path == "/api/whale/add":
                eng = self.engine
                addr = str(body.get("address", "")).strip()
                label = str(body.get("label", "")).strip()
                threshold = float(body.get("move_threshold_usd", MOVE_THRESHOLD_USD))
                notify_tg = bool(body.get("notify_tg", True))
                notify_email = bool(body.get("notify_email", True))
                digest = bool(body.get("digest", True))
                if not addr or not addr.startswith("0x"):
                    return self._json(400, {"error": "地址必须以 0x 开头"})
                result = eng.watchlist.add(addr, label=label or "", threshold=threshold,
                                           notify_tg=notify_tg, notify_email=notify_email, digest=digest)
                if "error" in result:
                    return self._json(400, result)
                return self._json(200, {"ok": True, "addr": result})
            if path == "/api/whale/remove":
                eng = self.engine
                addr = str(body.get("address", "")).strip()
                ok = eng.watchlist.remove(addr)
                return self._json(200, {"ok": ok})
            if path == "/api/whale/config":
                eng = self.engine
                addr = str(body.get("address", "")).strip()
                result = eng.watchlist.config(addr, label=body.get("label"),
                                               move_threshold_usd=body.get("move_threshold_usd"),
                                               notify_tg=body.get("notify_tg"),
                                               notify_email=body.get("notify_email"),
                                               digest=body.get("digest"))
                if result is None:
                    return self._json(400, {"error": "未关注该地址"})
                return self._json(200, {"ok": True, "addr": result})
        except (ValueError, TypeError):
            self._json(400, {"error": "请求格式错误"})

    def _watch_post(self, body: dict) -> None:
        """关注股票增删：{action:'add'|'remove', symbol}。"""
        eng = self.engine
        action, symbol = body.get("action"), str(body.get("symbol", "")).strip().upper()
        if not re.fullmatch(r"[A-Z0-9.\-]{1,10}", symbol or ""):
            return self._json(400, {"error": "股票代码不合法"})
        lst = eng.stock_list()
        if action == "add":
            if symbol not in lst:
                lst.append(symbol)
        elif action == "remove":
            lst = [s for s in lst if s != symbol]
            with eng.lock:
                eng.stock_q.pop(symbol, None)
        else:
            return self._json(400, {"error": "action 必须是 add/remove"})
        eng.watch.set({"list": lst})
        return self._json(200, {"ok": True, "list": eng.stock_list()})

    def _mypos_post(self, body: dict) -> None:
        """我的模拟账户：交易 / 重置。{action:'trade'|'reset', ...}。"""
        eng = self.engine
        action = body.get("action")
        if action == "trade":
            r = eng.account_trade(body)
        elif action == "reset":
            r = eng.account_reset(body)
        else:
            return self._json(400, {"error": "action 必须是 trade / reset"})
        if r.get("error"):
            return self._json(400, {"error": r["error"]})
        return self._json(200, {"ok": True, "myacct": eng.my_accounts()})

    def do_GET(self) -> None:
        info = self._auth()
        if info is None:
            return
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        eng = self.engine
        num = lambda name, d: int(q[name]) if q.get(name, "").lstrip("-").isdigit() else d
        try:
            if self._static(u.path):
                return
            if u.path == "/":
                nonce = secrets.token_urlsafe(16)
                csp = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; connect-src 'self'; "
                       "img-src 'self' data:; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
                return self._send(200, PAGE.replace("__NONCE__", nonce).encode(), "text/html; charset=utf-8", {"Content-Security-Policy": csp})
            if u.path == "/api/whoami":
                return self._json(200, {"mode": info["mode"], "host": info["host"], "forwarded_host": info["xfh"], "proto": info["proto"],
                                        "user": info["user"] or None, "peer": info["peer"], "funnel": False, "version": VERSION,
                                        "server_ts": time.time()})
            if u.path == "/api/state":
                return self._json(200, eng.snapshot())
            if u.path == "/api/whale":
                eng = self.engine
                addr = q.get("addr", "")
                if addr:
                    w = eng.watchlist.get(addr)
                    return self._json(200, w.get_snapshot() if w else {"ok": False, "error": "未关注该地址"})
                return self._json(200, {"addrs": eng.watchlist.list(), "snaps": eng.watchlist.all_snapshots()})
            if u.path == "/api/whale/pnl":
                return self._json(200, self.engine.watchlist.pnl())
            if u.path == "/api/chain":
                return self._json(200, {"recent": eng.chain.recent(50), "pnl": eng.chain.pnl_summary()})
            if u.path == "/api/klines":
                sym, rng = q.get("symbol", "BTCUSDT"), q.get("range", "24h")
                if sym not in SYMBOLS or rng not in RANGES:
                    return self._json(400, {"error": "参数错误"})
                interval, limit = RANGES[rng]
                tail = num("tail", 0)
                bars = eng.bn.klines(sym, interval, clip(tail, 1, 5), ttl=1.5) if tail else eng.bn.history(sym, interval, limit, ttl=10)
                try:
                    prev = eng.bn.ticker(sym)["open24"] if rng == "24h" else (bars[0][1] if bars else None)
                except Exception:
                    prev = bars[0][1] if bars else None
                return self._json(200, {"interval": interval, "ims": BAR_MS[interval], "limit": limit, "prev_close": prev,
                                        "bars": [[b[0], b[1], b[2], b[3], b[4], b[5], b[6]] for b in bars]})
            if u.path == "/api/sklines":
                sym, rng = q.get("symbol", ""), q.get("range", "1d")
                if sym not in eng.stock_list() or rng not in YRANGES:
                    return self._json(400, {"error": "参数错误"})
                tail = num("tail", 0)
                d = eng.yh.chart(sym, rng, ttl=20 if tail else 60)
                bars = d["bars"][-3:] if tail else d["bars"]
                prev = d["prev"] if rng == "1d" and d["prev"] else (d["bars"][0][1] if d["bars"] else None)
                return self._json(200, {"interval": YRANGES[rng][0], "ims": d["ims"], "limit": len(d["bars"]), "prev_close": prev,
                                        "open_now": d["open_now"], "bars": [list(b) for b in bars]})
            if u.path == "/api/stocks/search":
                return self._json(200, {"results": eng.yh.search(q.get("q", ""))})
            if u.path == "/api/stats":
                sym = q.get("symbol", "BTCUSDT")
                if sym not in SYMBOLS:
                    return self._json(400, {"error": "参数错误"})
                return self._json(200, {"rows": eng.stats(sym)})
            if u.path == "/api/hist/summary":
                return self._json(200, eng.hist_summary())
            if u.path == "/api/hist/preds":
                return self._json(200, eng.hist_preds(q.get("k"), q.get("status", "all"), q.get("hit", "all"), num("limit", 40), num("offset", 0)))
            if u.path == "/api/hist/trades":
                return self._json(200, eng.hist_trades(num("limit", 30)))
            if u.path in ("/api/hist/series", "/api/hist/marks"):
                k = q.get("k", "")
                if k not in KEYS:
                    return self._json(400, {"error": "参数错误"})
                return self._json(200, eng.hist_series(k) if u.path.endswith("series") else eng.hist_marks(k, num("since", 0)))
            if u.path == "/api/export":
                table = q.get("table", "")
                if table not in EXPORT_TABLES:
                    return self._json(400, {"error": "参数错误"})
                return self._send(200, eng.export_csv(table), "text/csv; charset=utf-8",
                                  {"Content-Disposition": f'attachment; filename="forest-clock_{table}.csv"'})
            self._json(404, {"error": "未找到"})
        except RuntimeError as e:
            self._json(503, {"error": str(e)[:120]})
        except ValueError:
            self._json(400, {"error": "参数错误"})
        except Exception as e:
            log(f"GET {u.path} 异常：{type(e).__name__}")
            self._json(500, {"error": "内部错误"})


# ------------------------------ 自测 ------------------------------

def clean(o):
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    return o
