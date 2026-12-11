import urllib.error
import urllib.request

from research.binance_market import BINANCE_FALLBACK, BINANCE_PRIMARY, BinanceMarketClient


class _Resp:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return b'{"ok": true}'


def test_primary_failure_falls_back_to_api(monkeypatch):
    monkeypatch.delenv("TRADINGBOX_DISABLE_BINANCE_FALLBACK", raising=False)
    seen = []

    def fake_urlopen(req, timeout):
        seen.append(req.full_url)
        if req.full_url.startswith(BINANCE_PRIMARY):
            raise urllib.error.URLError("primary down")
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    client = BinanceMarketClient()
    assert client._get_json("/api/v3/ping") == {"ok": True}
    assert seen[0].startswith(BINANCE_PRIMARY)
    assert seen[1].startswith(BINANCE_FALLBACK)
    assert len(seen) == 2


def test_disable_fallback_env_only_uses_primary(monkeypatch):
    monkeypatch.setenv("TRADINGBOX_DISABLE_BINANCE_FALLBACK", "1")
    seen = []

    def fake_urlopen(req, timeout):
        seen.append(req.full_url)
        raise urllib.error.URLError("primary down")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    client = BinanceMarketClient()
    try:
        client._get_json("/api/v3/ping")
    except urllib.error.URLError:
        pass
    else:
        raise AssertionError("expected URLError")
    assert len(seen) == 1
    assert seen[0].startswith(BINANCE_PRIMARY)


def test_primary_success_does_not_use_fallback(monkeypatch):
    monkeypatch.delenv("TRADINGBOX_DISABLE_BINANCE_FALLBACK", raising=False)
    seen = []

    def fake_urlopen(req, timeout):
        seen.append(req.full_url)
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    client = BinanceMarketClient()
    assert client._get_json("/api/v3/ping") == {"ok": True}
    assert len(seen) == 1
    assert seen[0].startswith(BINANCE_PRIMARY)
