"""2계층 TTL 캐시 (In-Memory TTLCache + SQLite 영속 캐시).

동일 지역·항목·ykiho 반복 호출 시 외부 API 지연(1.5~12초)을 1ms 미만으로 단축하고,
심평원 간헐적 장애(code=99) 시에도 최신 캐시 스냅샷으로 안정적 응답을 보장합니다.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from cachetools import TTLCache

from medipass.config import DATA_DIR


class TwoTierCache:
    """In-Memory LRU TTL + SQLite 영속 TTL 캐시 (WAL + 쓰기 락 적용)."""

    def __init__(
        self,
        db_path: Path | None = None,
        ttl_seconds: int = 86_400,
        mem_maxsize: int = 1024,
    ) -> None:
        self.db_path = db_path or (DATA_DIR / "cache.sqlite")
        self.ttl_seconds = ttl_seconds
        self._mem: TTLCache[str, Any] = TTLCache(maxsize=mem_maxsize, ttl=ttl_seconds)
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS api_cache (
                    cache_key TEXT PRIMARY KEY,
                    namespace TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_api_cache_exp ON api_cache(expires_at)"
            )

    @staticmethod
    def make_key(namespace: str, params: dict[str, Any]) -> str:
        raw = json.dumps({"ns": namespace, "p": params}, sort_keys=True, ensure_ascii=False)
        return f"{namespace}:{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]}"

    def get(self, key: str, *, allow_stale: bool = False) -> tuple[Any | None, bool]:
        """캐시 조회. (payload, is_stale) 튜플을 반환한다."""
        if key in self._mem:
            return self._mem[key], False

        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json, expires_at FROM api_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
        if not row:
            return None, False

        payload_json, expires_at = row
        is_expired = now > float(expires_at)
        if is_expired and not allow_stale:
            return None, False

        data = json.loads(payload_json)
        if not is_expired:
            self._mem[key] = data
        return data, is_expired

    def set(self, key: str, namespace: str, value: Any, ttl_seconds: int | None = None) -> None:
        ttl = ttl_seconds or self.ttl_seconds
        now = time.time()
        expires_at = now + ttl
        self._mem[key] = value
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO api_cache (cache_key, namespace, payload_json, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (key, namespace, json.dumps(value, ensure_ascii=False), now, expires_at),
            )


_SHARED_CACHE: TwoTierCache | None = None


def get_shared_cache(ttl_seconds: int = 86_400) -> TwoTierCache:
    """프로세스 전역 단일 2계층 캐시 인스턴스를 반환한다."""
    global _SHARED_CACHE
    if _SHARED_CACHE is None:
        _SHARED_CACHE = TwoTierCache(ttl_seconds=ttl_seconds)
    return _SHARED_CACHE
