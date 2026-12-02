"""SQLite TTL/content-hash cache and structured observability log for webaccess (M6)."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Iterator, Optional

_DEFAULT_DB = Path(__file__).resolve().parent.parent / "memory" / "webaccess_cache.sqlite"


class WebAccessCache:
    """Thread-safe SQLite cache for web_search, web_fetch, and structured telemetry."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else _DEFAULT_DB
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS search_cache (
                    cache_key TEXT PRIMARY KEY,
                    query TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    recency TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    fetched_at REAL NOT NULL,
                    ttl_sec INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS fetch_cache (
                    url_hash TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    final_url TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    fetched_at REAL NOT NULL,
                    ttl_sec INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS telemetry_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    target TEXT NOT NULL,
                    backend TEXT NOT NULL,
                    status TEXT NOT NULL,
                    latency_ms INTEGER NOT NULL,
                    bytes INTEGER NOT NULL,
                    cache_hit INTEGER NOT NULL,
                    injection_flags TEXT NOT NULL
                )
                """
            )

    @staticmethod
    def _hash(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()

    def get_search(self, query: str, mode: str, recency: str) -> Optional[dict[str, Any]]:
        key = self._hash(f"{mode}|{recency}|{query.lower().strip()}")
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json, fetched_at, ttl_sec FROM search_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            if not row or (now - row["fetched_at"]) > row["ttl_sec"]:
                return None
            return json.loads(row["payload_json"])

    def put_search(self, query: str, mode: str, recency: str, payload: dict[str, Any], ttl_sec: int = 600) -> None:
        key = self._hash(f"{mode}|{recency}|{query.lower().strip()}")
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO search_cache
                (cache_key, query, mode, recency, payload_json, fetched_at, ttl_sec)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (key, query, mode, recency, json.dumps(payload), time.time(), int(ttl_sec)),
            )

    def get_fetch(self, url: str) -> Optional[dict[str, Any]]:
        key = self._hash(url.strip())
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json, fetched_at, ttl_sec FROM fetch_cache WHERE url_hash = ?",
                (key,),
            ).fetchone()
            if not row or (now - row["fetched_at"]) > row["ttl_sec"]:
                return None
            return json.loads(row["payload_json"])

    def put_fetch(self, url: str, final_url: str, content_hash: str, payload: dict[str, Any], ttl_sec: int = 86400) -> None:
        key = self._hash(url.strip())
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO fetch_cache
                (url_hash, url, final_url, content_hash, payload_json, fetched_at, ttl_sec)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (key, url, final_url, content_hash, json.dumps(payload), time.time(), int(ttl_sec)),
            )

    def log_event(
        self,
        tool: str,
        target: str,
        backend: str,
        status: str,
        latency_ms: int = 0,
        num_bytes: int = 0,
        cache_hit: bool = False,
        injection_flags: Optional[list[str]] = None,
    ) -> None:
        ts = datetime.now(timezone.utc).isoformat()
        flags_str = ",".join(injection_flags or [])
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO telemetry_log
                (ts, tool, target, backend, status, latency_ms, bytes, cache_hit, injection_flags)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (ts, tool, target[:240], backend, status, int(latency_ms), int(num_bytes), int(cache_hit), flags_str),
            )

    def recent_logs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM telemetry_log ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]


_DEFAULT_CACHE = WebAccessCache()
