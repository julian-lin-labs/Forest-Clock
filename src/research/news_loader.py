from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from research.news_pit import NewsItem


def _parse_utc_dt(value: Any, field_name: str, news_id: str) -> datetime:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
    else:
        raise ValueError(f"Invalid {field_name} on news {news_id}: {value!r}")

    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _row_to_news_item(row: dict[str, Any], index: int) -> NewsItem:
    news_id = str(row.get("news_id") or f"news_{index}")
    symbol = str(row.get("symbol") or "ALL").strip().upper()
    title = str(row.get("title") or "").strip()
    if not title:
        raise ValueError(f"Missing title on news item {news_id}")

    published_at = _parse_utc_dt(row.get("published_at"), "published_at", news_id)
    available_raw = row.get("available_at") if row.get("available_at") is not None else published_at
    available_at = _parse_utc_dt(available_raw, "available_at", news_id)

    sentiment_val = row.get("sentiment", 0.0)
    sentiment = float(0.0 if sentiment_val is None else sentiment_val)
    sentiment = max(-1.0, min(1.0, sentiment))

    source = str(row.get("source") or "local_file").strip()
    summary = str(row.get("summary") or "").strip()

    return NewsItem(
        news_id=news_id,
        symbol=symbol,
        title=title,
        published_at=published_at,
        available_at=available_at,
        sentiment=sentiment,
        source=source,
        summary=summary,
    )


def _load_from_jsonl_or_json(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return []

    if path.suffix.lower() == ".json":
        data = json.loads(text)
        if isinstance(data, list):
            return [dict(item) for item in data]
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return [dict(item) for item in data["items"]]
        raise ValueError(f"Unsupported JSON structure in {path}")

    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows


def _load_from_parquet(path: Path) -> list[dict[str, Any]]:
    escaped = str(path.resolve()).replace("'", "''")
    conn = duckdb.connect(":memory:")
    try:
        rel = conn.execute(f"SELECT * FROM read_parquet('{escaped}')")
        cols = [d[0] for d in rel.description]
        return [dict(zip(cols, r)) for r in rel.fetchall()]
    finally:
        conn.close()


def _load_from_duckdb(path: Path, table_name: str = "news_items") -> list[dict[str, Any]]:
    escaped_db = str(path.resolve()).replace("'", "''")
    safe_table = "".join(ch for ch in table_name if ch.isalnum() or ch == "_") or "news_items"
    conn = duckdb.connect(escaped_db, read_only=True)
    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }
        if safe_table not in tables:
            return []
        rel = conn.execute(f"SELECT * FROM {safe_table}")
        cols = [d[0] for d in rel.description]
        return [dict(zip(cols, r)) for r in rel.fetchall()]
    finally:
        conn.close()


def load_news_items(
    source_path: str | Path | None,
    duckdb_table: str = "news_items",
) -> list[NewsItem]:
    """从本地 JSONL/JSON/Parquet/DuckDB 读取资讯；缺失或空源安全返回空列表。"""
    if not source_path:
        return []

    path = Path(source_path)
    if not path.exists() or not path.is_file():
        return []

    suffix = path.suffix.lower()
    if suffix in {".jsonl", ".json"}:
        raw_rows = _load_from_jsonl_or_json(path)
    elif suffix == ".parquet":
        raw_rows = _load_from_parquet(path)
    elif suffix == ".duckdb":
        raw_rows = _load_from_duckdb(path, table_name=duckdb_table)
    else:
        raw_rows = _load_from_jsonl_or_json(path)

    return [_row_to_news_item(row, idx) for idx, row in enumerate(raw_rows)]