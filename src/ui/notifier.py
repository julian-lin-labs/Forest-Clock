"""通知模块（阶段 1 拆分 1.2：从 dashboard_server.py 原样抽取，行为不变）。

tg_call / Notifier / setup_telegram：电报、邮件、微信推送，含免打扰与整点摘要门控。
配置常量（DND_* / EMAIL_* / WEIXIN_TARGET / TG_FILE）随模块一并迁入。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import re
import getpass
import time
import threading
import urllib.error
import urllib.request
from datetime import datetime


DND_START_H, DND_START_M = 20, 5
DND_END_H, DND_END_M = 7, 55
ALERT_MOVE_PCT = float(os.environ.get("TB_ALERT_MOVE_PCT", "1.5"))   # 推送模板：15m 急涨急跌阈值(%)
# 微信推送目标（Hermes 通道，形如 weixin:<chat_id>）。空 = 不发微信。
# 通过本机 `hermes send --to <target>` 外发，复用 Hermes gateway 凭据，不在此进程直连 iLink。
WEIXIN_TARGET = os.environ.get("TB_WEIXIN_TARGET", "").strip()
# 邮件推送：发件凭据走环境变量（不入库、不硬编码）。收件人 TB_EMAIL_TO，空 = 不发邮件。
EMAIL_HOST = os.environ.get("TB_EMAIL_SMTP_HOST", "smtp.qq.com").strip()
EMAIL_PORT = int(os.environ.get("TB_EMAIL_SMTP_PORT", "465"))
EMAIL_USER = os.environ.get("TB_EMAIL_USER", "").strip()
EMAIL_PASS = os.environ.get("TB_EMAIL_PASS", "").strip()
EMAIL_TO = os.environ.get("TB_EMAIL_TO", "").strip()
EMAIL_FROM_NAME = os.environ.get("TB_EMAIL_FROM_NAME", "Forest-Clock").strip()  # 发件人显示名
ENS_ETA = 40.0                                   # 集成权重：exp(-ETA × 近期 Brier)
ALERT_PCT = {"BTCUSDT": float(os.environ.get("TB_ALERT_BTC", "1.0")), "ETHUSDT": float(os.environ.get("TB_ALERT_ETH", "1.5"))}
ALERT_WINDOW, ALERT_COOLDOWN = 600, 3600         # 急涨急跌：10 分钟窗口；同方向 1 小时内不重复
TG_FILE = Path(os.environ.get("TB_TELEGRAM_FILE") or Path.home() / ".forest-clock" / "telegram.json")

# ------------------------------ 电报推送（token 只在本机文件/环境变量中） ------------------------------
def tg_call(token: str, method: str, data: dict, timeout: int = 20) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode())
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(1_000_000))

NOTIFY_CFG_DEFAULTS = {"tg": True, "email": True, "hourly": True, "dnd_start": "20:05", "dnd_end": "07:55"}


def load_notify_cfg(path) -> dict:
    """读取通知设置文件（data/dashboard/notify_settings.json），缺失/损坏回退默认全开。"""
    cfg = dict(NOTIFY_CFG_DEFAULTS)
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for k in cfg:
                if k in raw:
                    cfg[k] = raw[k]
    except (OSError, ValueError):
        pass
    return cfg


class Notifier:
    def __init__(self) -> None:
        self.settings_path = None
        self._cfg_cache = (0.0, dict(NOTIFY_CFG_DEFAULTS))
        self.token, self.chat = self._load()
        self.q: queue.Queue = queue.Queue(maxsize=200)
        self.wq: queue.Queue = queue.Queue(maxsize=200)   # 微信发送队列
        self.eq: queue.Queue = queue.Queue(maxsize=200)   # 邮件发送队列
        self.tg_ok = 0   # 电报实际投递成功计数（阶段 6 子项 5）
        self.tg_fail = 0  # 电报投递最终失败计数（重试用尽/不可重试错误）
        self.weixin_target = WEIXIN_TARGET
        # 邮件通道走 Resend（本机 SMTP 出站被阻断）：以 ~/.forest-clock/resend.env 是否有 key 判定
        _resend_key = ""
        try:
            for line in (Path.home() / ".forest-clock" / "resend.env").read_text(encoding="utf-8").splitlines():
                if line.startswith("RESEND_API_KEY="):
                    _resend_key = line.split("=", 1)[1].strip()
        except OSError:
            _resend_key = ""
        self.email_ok = bool(_resend_key)
        self.email_to = EMAIL_TO
        self.last_ok, self.last_err = 0.0, "" if self.enabled else "未配置（运行 --setup-telegram）"
        self.wx_last_ok, self.wx_last_err = 0.0, "" if self.weixin_target else "未配置（TB_WEIXIN_TARGET 为空）"
        self.em_last_ok, self.em_last_err = 0.0, ("" if self.email_ok else "未配置（缺 ~/.forest-clock/resend.env RESEND_API_KEY）")
        self._stop = threading.Event()  # 子项 5：worker 生命周期统一
        self._threads: list[threading.Thread] = []
        if self.enabled:
            self._spawn(self._worker, "telegram")
        if self.weixin_target:
            self._spawn(self._weixin_worker, "weixin")
        if self.email_ok:
            self._spawn(self._email_worker, "email")

    def _spawn(self, fn, name: str) -> threading.Thread:
        t = threading.Thread(target=fn, daemon=True, name=name)
        self._threads.append(t)
        t.start()
        return t

    def stop(self, join_timeout: float = 2.0) -> None:
        """请求停止所有通知 worker 并（可选）等待退出。幂等。"""
        self._stop.set()
        for t in self._threads:
            if t.is_alive() and t is not threading.current_thread():
                t.join(timeout=join_timeout)

    @property
    def threads_alive(self) -> int:
        return sum(1 for t in self._threads if t.is_alive())

    @staticmethod
    def _load() -> tuple[str, str]:
        t, c = os.environ.get("TB_TELEGRAM_TOKEN", "").strip(), os.environ.get("TB_TELEGRAM_CHAT", "").strip()
        if not (t and c):
            try:
                d = json.loads(TG_FILE.read_text(encoding="utf-8"))
                t, c = str(d.get("token", "")).strip(), str(d.get("chat_id", "")).strip()
            except (OSError, ValueError):
                t = c = ""
        return t, c

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat)

    def _cfg(self) -> dict:
        path = getattr(self, "settings_path", None)
        if not path:
            return NOTIFY_CFG_DEFAULTS
        now = time.time()
        cache = getattr(self, "_cfg_cache", (0.0, dict(NOTIFY_CFG_DEFAULTS)))
        if now - cache[0] > 5:
            cache = (now, load_notify_cfg(path))
            self._cfg_cache = cache
        return cache[1]

    def _in_quiet_hours(self, now: datetime | None = None) -> bool:
        """当前是否处于免打扰（DND）时段 [DND_START, DND_END)（分钟精度，可跨零点）。

        默认 [20:05, 07:55)。此期间所有邮件静默；整点摘要也完全停发。
        兼容类级调用 Notifier._in_quiet_hours(dt)（历史测试写法）。
        """
        if not isinstance(self, Notifier):
            now, self = self, None  # type: ignore[assignment]
        now = now or datetime.now()
        m = now.hour * 60 + now.minute
        cfg = self._cfg() if self is not None else NOTIFY_CFG_DEFAULTS
        def _to_min(v, hh, mm):
            try:
                h, mi = str(v).split(":")
                return int(h) * 60 + int(mi)
            except (ValueError, TypeError):
                return hh * 60 + mm
        start = _to_min(cfg.get("dnd_start"), DND_START_H, DND_START_M)
        end = _to_min(cfg.get("dnd_end"), DND_END_H, DND_END_M)
        if start == end:
            return False
        if start < end:
            return start <= m < end
        return m >= start or m < end   # 跨零点，如 20:05..07:55

    def _email_allowed_now(self, email_priority: bool = False) -> bool:
        """免打扰时段所有邮件全静默（不再有白名单）；其余时段放行。邮件开关关闭时一律不发。"""
        return bool(self._cfg().get("email", True)) and not self._in_quiet_hours()

    def send(self, text: str, email_priority: bool = False, email: bool = True) -> None:
        """推送一条消息。

        - 电报/微信：始终发送（除整点摘要在 DND 时段由 _digest_loop 整体跳过）。
        - 邮件：email=False 时完全不发（整数关口用）；否则 DND 时段全静默、其余时段发。
          （email_priority 保留参数位，当前 DND 无白名单。）
        """
        if self.enabled and self._cfg().get("tg", True):
            try:
                self.q.put_nowait(text[:3500])
            except queue.Full:
                pass
        if self.weixin_target:
            try:
                self.wq.put_nowait(text[:3500])
            except queue.Full:
                pass
        if email and self.email_ok and self._email_allowed_now(email_priority):
            try:
                self.eq.put_nowait(text[:50000])
            except queue.Full:
                pass

    def _email_worker(self) -> None:
        """邮件通道：经 Resend HTTPS API 发送（本机 SMTP 出站被阻断，不能用）。

        凭据读 ~/.forest-clock/resend.env（RESEND_API_KEY/FROM/TO），绝不进仓库。
        """
        import urllib.request as _ur
        if os.environ.get("TB_TEST_MODE") == "1":
            # 测试/隔离模式：邮件不真发 Resend，只入队记录为抑制，保邮件额度
            self.em_last_err = "suppressed_test"
            time.sleep(1.1)
            return
        while not self._stop.is_set():
            try:
                text = self.eq.get(timeout=0.5)
            except queue.Empty:
                continue
            cfg = {}
            try:
                for line in (Path.home() / ".forest-clock" / "resend.env").read_text(encoding="utf-8").splitlines():
                    if "=" in line and not line.startswith("#"):
                        k, v = line.split("=", 1)
                        cfg[k.strip()] = v.strip()
            except OSError:
                cfg = {}
            key = cfg.get("RESEND_API_KEY", "")
            to = cfg.get("RESEND_TO", "") or self.email_to
            if not key:
                self.em_last_err = "未配置（缺 ~/.forest-clock/resend.env RESEND_API_KEY）"
                time.sleep(1.1)
                continue
            body = json.dumps({
                "from": cfg.get("RESEND_FROM", "onboarding@resend.dev"), "to": [to],
                "subject": self._email_subject(text), "text": text[:5000],
            }).encode()
            req = _ur.Request("https://api.resend.com/emails", data=body, method="POST",
                              headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                       "User-Agent": "ForestClock/1.0 (+dashboard)"})
            for _ in range(3):
                try:
                    with _ur.urlopen(req, timeout=25) as r:
                        r.read()
                    self.em_last_ok, self.em_last_err = time.time(), ""
                    break
                except Exception as e:
                    self.em_last_err = f"Resend 发送失败（{type(e).__name__}: {str(e)[:150]}）"
                    time.sleep(5)
            time.sleep(1.1)

    @staticmethod
    def _email_subject(text: str) -> str:
        """从推送文本首行生成邮件主题（截断到 78 字符）。"""
        head = next((ln.strip() for ln in text.splitlines() if ln.strip()), "Forest Clock")
        head = head[:78]
        return f"[Forest Clock] {head}"

    def _weixin_worker(self) -> None:
        """微信通道：走本机 `hermes send --to <target>`（Hermes gateway 凭据），不直连 iLink。"""
        hermes = os.environ.get("HERMES_BIN") or "hermes"
        while not self._stop.is_set():
            try:
                text = self.wq.get(timeout=0.5)
            except queue.Empty:
                continue
            for _ in range(3):
                try:
                    r = subprocess.run([hermes, "send", "--to", self.weixin_target, text],
                                       capture_output=True, text=True, timeout=60)
                    if r.returncode == 0:
                        self.wx_last_ok, self.wx_last_err = time.time(), ""
                    else:
                        self.wx_last_err = f"hermes send 退出码 {r.returncode}: {(r.stderr or r.stdout or '')[:200]}"
                        time.sleep(3)
                    break
                except subprocess.TimeoutExpired:
                    self.wx_last_err = "hermes send 超时"
                    time.sleep(3)
                except Exception as e:
                    self.wx_last_err = f"微信发送失败（{type(e).__name__}）"
                    time.sleep(3)
            time.sleep(1.1)

    def _worker(self) -> None:
        while not self._stop.is_set():
            try:
                text = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            delivered = False
            for _ in range(3):
                try:
                    tg_call(self.token, "sendMessage", {"chat_id": self.chat, "text": text, "disable_web_page_preview": "true"})
                    self.last_ok, self.last_err = time.time(), ""
                    delivered = True
                    break
                except urllib.error.HTTPError as e:
                    self.last_err = f"Telegram HTTP {e.code}"
                    if e.code == 429:
                        try:
                            time.sleep(clip(float(json.loads(e.read()).get("parameters", {}).get("retry_after", 5)), 1, 60))
                        except Exception:
                            time.sleep(5)
                    elif e.code in (400, 401, 403, 404):
                        break
                    else:
                        time.sleep(3)
                except Exception as e:
                    self.last_err = f"Telegram 发送失败（{type(e).__name__}）"
                    time.sleep(3)
            if delivered:
                self.tg_ok += 1
            else:
                self.tg_fail += 1
            time.sleep(1.1)

    def status(self) -> dict:
        return {"enabled": self.enabled, "last_ok": self.last_ok, "err": self.last_err,
                "weixin_enabled": bool(self.weixin_target), "weixin_target": self.weixin_target,
                "weixin_last_ok": self.wx_last_ok, "weixin_err": self.wx_last_err,
                "email_enabled": self.email_ok, "email_to": self.email_to,
                "email_last_ok": self.em_last_ok, "email_err": self.em_last_err,
                "tg_ok": self.tg_ok, "tg_fail": self.tg_fail, "tg_queue_depth": self.q.qsize()}


def setup_telegram() -> int:
    token = getpass.getpass("粘贴机器人 token（输入时不会显示）：").strip()
    if not re.fullmatch(r"\d{6,12}:[A-Za-z0-9_\-]{30,50}", token):
        print("token 格式不对，应类似 123456789:AAxxxxxxxx…（请从 @BotFather 复制）")
        return 1
    try:
        me = tg_call(token, "getMe", {})["result"]
    except Exception as e:
        print(f"无法连接 Telegram 或 token 无效（{type(e).__name__}）。请检查 token 和网络。")
        return 1
    print(f"机器人：@{me.get('username')}。请现在打开它，点 Start 并随便发一句话（例如 hi），最多等 5 分钟…")
    chat, offset, end = None, 0, time.time() + 300
    while time.time() < end and chat is None:
        try:
            for u in tg_call(token, "getUpdates", {"timeout": 25, "offset": offset}, timeout=40).get("result", []):
                offset = u["update_id"] + 1
                m = u.get("message") or {}
                if (m.get("chat") or {}).get("type") == "private":
                    chat = m["chat"]["id"]
        except Exception:
            time.sleep(2)
    if chat is None:
        print("没有收到消息，已取消。请再运行一次，并确认是在机器人的私聊里发的消息。")
        return 1
    TG_FILE.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(TG_FILE.parent, 0o700)
    fd = os.open(TG_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"token": token, "chat_id": str(chat)}, f)
    try:
        tg_call(token, "sendMessage", {"chat_id": str(chat), "text": "✅ Forest Clock 已连接电报。之后每个整点推送一次行情与预测，急涨急跌和重要新闻会单独提醒。"})
        print(f"完成：已保存到 {TG_FILE}（权限 600），测试消息已发送。重启仪表盘后生效。")
    except Exception as e:
        print(f"已保存配置，但测试消息发送失败（{type(e).__name__}）。")
    return 0
