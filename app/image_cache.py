"""Persistent OCR/VLM result cache (Plane GRAG-97 / IMG-06; IMG-07 reuses it).

Same shape and rules as app/rerank_cache.py, for the same reasons: sqlite under the
mounted state dir so a container recreate keeps it, WAL + busy_timeout so the gateway
and the ingest worker can share the file, short transactions, and a cache that degrades
to a miss (never an exception at the caller) on any storage problem.

The key is (image sha256, engine id, version):
- sha256 is the image's own bytes, so re-ingest and repeated copies of a logo cost
  nothing, which is exactly the corpus pattern (385 placements, 59 unique images);
- engine id separates consumers and engines: the OCR row uses "ocr" (the service picks
  the actual engine and reports it inside the cached value), IMG-07's VLM will use its
  own id like "vlm-gemma-4b" — one file, no collisions;
- version is the caller's prompt/pipeline version string: bump it when the prompt or
  post-filtering changes and every old row becomes unreachable instead of quietly wrong.

Stored values are the service's JSON result (lines + text + engine used + confidence).
That is generated text about the customer's documents, so the file lives with the
gateway's other state (already owner data); nothing extra is logged from it, ever.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Callable

# Bump when something about the stored SHAPE changes in a way the key cannot see.
CACHE_VERSION = "1"

DEFAULT_MAX_ROWS = 50_000
DEFAULT_TTL_DAYS = 180          # OCR runs cost real CPU minutes; expiry is generous
_BUSY_TIMEOUT_MS = 2000
_PRUNE_EVERY_STORES = 32


def cache_key(image_sha256: str, engine_id: str, version: str) -> str:
    return hashlib.sha256(
        f"{CACHE_VERSION}|{image_sha256}|{engine_id}|{version}".encode("utf-8")
    ).hexdigest()


class ImageCache:
    """(image sha, engine id, version) -> result JSON map that never raises at the caller."""

    def __init__(
        self,
        path: str | Path,
        *,
        max_rows: int | None = DEFAULT_MAX_ROWS,
        ttl_days: int | None = DEFAULT_TTL_DAYS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path)
        self.max_rows = DEFAULT_MAX_ROWS if max_rows is None or max_rows < 0 else max_rows
        self.ttl_days = DEFAULT_TTL_DAYS if ttl_days is None or ttl_days < 0 else ttl_days
        self._clock = clock
        self._stores_since_prune = 0
        self.disabled_reason: str | None = None
        self.counters = {"hits": 0, "misses": 0, "stored": 0, "evicted": 0,
                         "expired": 0, "errors": 0}
        if self.max_rows == 0:
            self.disabled_reason = "cache disabled by configuration"
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(self._connect()) as conn, conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS image_results (
                        cache_key   TEXT PRIMARY KEY,
                        image_sha   TEXT NOT NULL,
                        engine_id   TEXT NOT NULL,
                        version     TEXT NOT NULL,
                        result_json TEXT NOT NULL,
                        updated_at  REAL NOT NULL
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS image_results_updated_at "
                             "ON image_results (updated_at)")
        except (sqlite3.Error, OSError) as exc:
            self.disabled_reason = f"cache unavailable: {exc}"

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=_BUSY_TIMEOUT_MS / 1000)
        conn.execute("PRAGMA busy_timeout = %d" % _BUSY_TIMEOUT_MS)
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def get(self, image_sha256: str, engine_id: str, version: str) -> dict | None:
        """The cached result, or None. A hit refreshes updated_at (LRU meaning)."""
        if self.disabled_reason:
            return None
        key = cache_key(image_sha256, engine_id, version)
        try:
            with closing(self._connect()) as conn, conn:
                row = conn.execute(
                    "SELECT result_json, updated_at FROM image_results "
                    "WHERE cache_key = ?", (key,)).fetchone()
                if row is None:
                    self.counters["misses"] += 1
                    return None
                if self._expired(row[1]):
                    conn.execute("DELETE FROM image_results WHERE cache_key = ?", (key,))
                    self.counters["expired"] += 1
                    self.counters["misses"] += 1
                    return None
                conn.execute("UPDATE image_results SET updated_at = ? WHERE cache_key = ?",
                             (self._clock(), key))
                self.counters["hits"] += 1
                return json.loads(row[0])
        except (sqlite3.Error, ValueError, TypeError) as exc:
            self.counters["errors"] += 1
            self._note(f"cache read failed: {type(exc).__name__}")
            return None

    def put(self, image_sha256: str, engine_id: str, version: str, result: dict) -> None:
        if self.disabled_reason:
            return
        key = cache_key(image_sha256, engine_id, version)
        try:
            payload = json.dumps(result, ensure_ascii=False)
        except (TypeError, ValueError):
            self.counters["errors"] += 1
            return
        try:
            with closing(self._connect()) as conn, conn:
                conn.execute(
                    "INSERT OR REPLACE INTO image_results (cache_key, image_sha, "
                    "engine_id, version, result_json, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (key, image_sha256, engine_id, version, payload, self._clock()))
                self.counters["stored"] += 1
                self._stores_since_prune += 1
                if self._stores_since_prune >= _PRUNE_EVERY_STORES:
                    self._stores_since_prune = 0
                    self._prune(conn)
        except sqlite3.Error as exc:
            self.counters["errors"] += 1
            self._note(f"cache store failed: {type(exc).__name__}")

    def stats(self) -> dict:
        out = dict(self.counters)
        out["disabled"] = self.disabled_reason
        try:
            with closing(self._connect()) as conn:
                out["rows"] = conn.execute("SELECT COUNT(*) FROM image_results").fetchone()[0]
        except sqlite3.Error:
            out["rows"] = None
        return out

    def prune(self) -> None:
        """Public TTL/eviction pass (IMG-08 may call it once per ingest run; stores also
        prune every _PRUNE_EVERY_STORES). Never raises."""
        if self.disabled_reason:
            return
        try:
            with closing(self._connect()) as conn, conn:
                self._prune(conn)
        except sqlite3.Error:
            self.counters["errors"] += 1

    def _expired(self, updated_at: float) -> bool:
        if not self.ttl_days:
            return False
        return (self._clock() - updated_at) > self.ttl_days * 86_400

    def _prune(self, conn: sqlite3.Connection) -> None:
        cutoff = self._clock() - self.ttl_days * 86_400 if self.ttl_days else None
        if cutoff is not None:
            cur = conn.execute("DELETE FROM image_results WHERE updated_at < ?", (cutoff,))
            self.counters["expired"] += cur.rowcount if cur.rowcount > 0 else 0
        total = conn.execute("SELECT COUNT(*) FROM image_results").fetchone()[0]
        overflow = total - self.max_rows
        if overflow > 0:
            cur = conn.execute(
                "DELETE FROM image_results WHERE cache_key IN "
                "(SELECT cache_key FROM image_results ORDER BY updated_at LIMIT ?)",
                (overflow,))
            self.counters["evicted"] += cur.rowcount if cur.rowcount > 0 else 0

    def _note(self, message: str) -> None:
        # counts only in the counters; the message is for stderr-level diagnostics that
        # IMG-08 folds into its log line — never the cached content.
        self.last_error = message
