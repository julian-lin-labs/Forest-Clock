"""
回归测试：24 小时运行实测发现的"奇数分钟系统性丢失"问题的修复验证。

根因（详见 src/ingest/klines.py 的 fetch_klines_range 文档字符串与
src/run_ingest.py 的 compute_loop_start_time 文档字符串）：

    event_time 存的是 K 线的收盘时间（close_time）。下一根 K 线的开盘时间
    应为 "这一根的收盘时间 + 1 毫秒"，不是 "+1 分钟"。用 "+1 分钟" 算出的
    游标/起点比下一根真实的开盘时间晚了近 60 秒，作为 Binance API 的
    startTime 传入后会把"下一根"本身排除在外。这个偏移在批量分页
    （limit=1000，一次覆盖很大范围）场景下不会丢数据，但在 --loop 模式
    "一次只请求 1-2 根"的窄窗口场景下，会导致每隔一根就漏掉一根，形成
    24 小时运行实测报告里"奇数分钟系统性丢失、约占运行期分钟数 50%"的现象。

本文件用一个可控的假客户端模拟真实的 Binance klines 接口行为（按 open_time
过滤、返回包含未收盘记录的响应），驱动 KlineIngestor 走完整的分页与
--loop 续传路径，验证修复后连续多轮运行不再丢失任何一分钟的数据。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from ingest.klines import KlineIngestor
from run_ingest import compute_loop_start_time
from storage.layered_storage import StorageLayer, ingest_with_quality_pipeline


def _utc(*a, **k) -> datetime:
    return datetime(*a, tzinfo=timezone.utc, **k)


class _FakeBinanceServer:
    """模拟真实 Binance klines 接口：按 open_time 过滤，返回区间内全部 K 线
    （含"当前正在形成中"的未收盘那根），由测试代码控制"当前时刻"。

    Binance 的 K 线按 open_time 唯一标识，startTime/endTime 均按 open_time
    比较（见官方文档："Klines are uniquely identified by their open time"）。
    """

    def __init__(self, current_time: datetime):
        self.current_time = current_time

    def get(self, path, params=None):
        params = params or {}
        start_ms = params.get("startTime")
        end_ms = params.get("endTime")
        limit = params.get("limit", 1000)

        start_time = (
            datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc) if start_ms else None
        )

        if start_time is None:
            minute_start = self.current_time.replace(second=0, microsecond=0)
        else:
            # 向上取整到分钟开始（真实 Binance 对齐到分钟边界返回K线）
            minute_start = start_time.replace(second=0, microsecond=0)
            if start_time.second > 0 or start_time.microsecond > 0:
                minute_start += timedelta(minutes=1)

        last_minute = self.current_time.replace(second=0, microsecond=0)

        rows = []
        cursor = minute_start
        while cursor <= last_minute and len(rows) < limit:
            open_ms = int(cursor.timestamp() * 1000)
            close_ms = open_ms + 59999
            rows.append(
                [open_ms, "100", "101", "99", "100", "10", close_ms, "1000", 5, "0", "0", "0"]
            )
            cursor += timedelta(minutes=1)
        return rows


class TestLoopCursorNoOddMinuteGaps:
    """核心回归测试：模拟 --loop 连续多轮运行，验证不再出现系统性分钟丢失。"""

    def test_continuous_loop_rounds_collect_every_minute(self, tmp_path, monkeypatch):
        """模拟连续 20 轮 --loop 运行（每轮间隔 1 分钟的真实时钟推进），
        验证运行期内每一分钟都被采集到，不出现 0/1 交替的系统性缺失。"""
        import common.schema as schema_mod

        sim_now = _utc(2026, 12, 4, 10, 0, 0)
        fake_server = _FakeBinanceServer(sim_now)

        # utcnow() 是 received_at/ingested_at 的时间来源，必须和模拟时钟同步，
        # 否则"未收盘"判定会用真实系统时间，不可控、不可信。
        def fake_utcnow():
            return sim_now

        monkeypatch.setattr(schema_mod, "utcnow", fake_utcnow)
        import ingest.klines as klines_mod
        monkeypatch.setattr(klines_mod, "utcnow", fake_utcnow)
        # run_ingest 的 compute_loop_start_time 也走 utcnow（统一时间源），
        # 必须一并注入，否则首轮起点会用真实系统时间导致 start>=end 全部跳过。
        import run_ingest as run_ingest_mod
        monkeypatch.setattr(run_ingest_mod, "utcnow", fake_utcnow)

        storage = StorageLayer(data_root=str(tmp_path))
        ingestor = KlineIngestor(client=fake_server)

        num_rounds = 20
        for _ in range(num_rounds):
            fake_server.current_time = sim_now

            start_time = compute_loop_start_time(storage, "BTCUSDT")
            end_time = sim_now

            if start_time < end_time:
                records = ingestor.fetch_klines_range("BTCUSDT", start_time, end_time)
                if records:
                    storage.write_raw_ohlcv(records)
                    date_strs = {r.event_time.date().isoformat() for r in records}
                    for date_str in date_strs:
                        storage.materialize_clean_ohlcv("BTCUSDT", date_str)

            sim_now += timedelta(minutes=1)

        # 验证：运行窗口内（10:00 到 结束前一分钟）每一分钟都应该在 Clean 里，
        # 不应该有任何系统性缺失。
        clean_df = storage.query_clean_ohlcv("BTCUSDT").fetchdf()
        collected_event_times = set(clean_df["event_time"])

        expected_count = 0
        missing = []
        t = _utc(2026, 12, 4, 10, 0, 0)
        while t < sim_now - timedelta(minutes=1):
            expected_event_time = t.replace(second=59, microsecond=999000, tzinfo=None)
            expected_count += 1
            if expected_event_time not in collected_event_times:
                missing.append(expected_event_time)
            t += timedelta(minutes=1)

        assert missing == [], (
            f"仍有 {len(missing)}/{expected_count} 分钟缺失（应为 0）："
            f"{[m.isoformat() for m in missing[:5]]}"
        )

    def test_compute_loop_start_time_uses_millisecond_offset_not_minute(self, tmp_path):
        """compute_loop_start_time 必须用 +1 毫秒推进，不是 +1 分钟
        （直接单测这个函数的返回值，隔离验证，不依赖完整的采集流程）。"""
        from common.schema import AssetClass, CryptoOhlcv1m, QualityFlag

        storage = StorageLayer(data_root=str(tmp_path))
        event_time = _utc(2026, 12, 1, 0, 5, 59, 999000)
        bar = CryptoOhlcv1m(
            event_time=event_time, exchange_time=event_time, received_at=event_time,
            available_at=event_time, ingested_at=event_time, asset_class=AssetClass.CRYPTO,
            symbol="BTCUSDT", source="binance_public", open=100, high=101, low=99, close=100,
            volume=10, quote_volume=1000, trade_count=5, quality_flag=QualityFlag.OK,
        )
        storage.write_raw_ohlcv([bar])
        storage.materialize_clean_ohlcv("BTCUSDT", "2026-12-01")

        start_time = compute_loop_start_time(storage, "BTCUSDT")

        expected = event_time + timedelta(milliseconds=1)
        assert start_time == expected, (
            f"应为 event_time + 1毫秒 = {expected.isoformat()}，"
            f"实际为 {start_time.isoformat()}（若等于 event_time + 1分钟，"
            f"说明回归到了 24h 运行中暴露的旧 bug）"
        )
