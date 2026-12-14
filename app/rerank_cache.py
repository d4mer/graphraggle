"""Persistent score cache for the rerank gate (sqlite, bounded, no query text).

Why this exists
---------------
The reranker's cost is per question, but several of our question shapes are not new:
a regenerate, the same question asked twice, a multi-query rewrite that reuses passages,
and - since 2026-12-14 - LightRAG's own retry of a rerank call that timed out
(`lightrag/rerank.py:232-238` retries three times). A score is a pure function of
(query, document, model), so it can be reused, and reuse is the only saving that also
removes the load from macbookm1 instead of merely capping one request.

What it does NOT do: it does not help a novel question. Anyone reading a cost report
after this ships must expect ~0% hit rate on first-pass traffic; the hit rate belongs to
repeats, retries and the multi-query fan-out, and that is what should be measured.

Keys, and what is stored
------------------------
`query_key` = sha256 over (version, query text). **The query text is never stored.**
`document_key` = sha256 over (version, model, the exact text sent to the model). Keying on
the text that was actually sent is what makes truncation and model changes self-invalidating:
change `RERANK_GATE_MAX_TOKENS_PER_DOC` or `RERANK_MODEL` and every previous row becomes
unreachable instead of quietly wrong. `CACHE_VERSION` is for the cases the key cannot see -
a different truncation ruler, or a fixed merge rule.

Bound
-----
Row-capped with LRU eviction (`max_rows`) and a TTL (`ttl_days`); a hit refreshes
`updated_at`, which is what "least recently used" means here. The file lives under the
mounted state directory (same volume as the gateway's sqlite state), so a container
recreate keeps it and `du` on one path shows what the cache is worth.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Callable, Mapping, Sequence

# Bump when something that changes a score changes in a way the keys cannot see.
CACHE_VERSION = "1"

DEFAULT_MAX_ROWS = 20000
DEFAULT_TTL_DAYS = 30
_PRUNE_EVERY_STORES = 32
_BUSY_TIMEOUT_MS = 2000


def query_key(query: str) -> str:
    return hashlib.sha256(f"{CACHE_VERSION}|q|{query}".encode("utf-8")).hexdigest()


def document_key(sent_text: str, *, model: str) -> str:
    return hashlib.sha256(
        f"{CACHE_VERSION}|d|{model}|{sent_text}".encode("utf-8")
    ).hexdigest()


class RerankCache:
    """A sqlite-backed (query, document, model) -> score map that never raises at the caller.

    Every method degrades to a miss or a no-op on any storage problem: a cache that can
    break a question is worse than no cache. `stats()["errors"]` is where those problems
    surface, and `disabled_reason` says if construction itself failed.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        model: str,
        max_rows: int | None = DEFAULT_MAX_ROWS,
        ttl_days: int | None = DEFAULT_TTL_DAYS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path)
        self.model = model
        # `max_rows=0` is the documented way to turn the cache off; None/negative means
        # "not configured" and falls back to the default rather than silently disabling.
        self.max_rows = DEFAULT_MAX_ROWS if max_rows is None or max_rows < 0 else max_rows
        self.ttl_days = DEFAULT_TTL_DAYS if ttl_days is None or ttl_days < 0 else ttl_days
        # Injectable so the TTL boundary is testable without waiting a month.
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
                    CREATE TABLE IF NOT EXISTS rerank_scores (
                        query_key    TEXT NOT NULL,
                        document_key TEXT NOT NULL,
                        score        REAL NOT NULL,
                        updated_at   REAL NOT NULL,
                        PRIMARY KEY (query_key, document_key)
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS rerank_scores_updated_at "
                    "ON rerank_scores (updated_at)"
                )
        except (sqlite3.Error, OSError) as exc:
            # A read-only mount, a missing parent, a full disk: all of them mean "no cache
            # today", none of them mean "no answer today".
            self.disabled_reason = f"cache unavailable: {exc}"

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=_BUSY_TIMEOUT_MS / 1000)
        conn.execute("PRAGMA busy_timeout = %d" % _BUSY_TIMEOUT_MS)
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    # ── reads ──────────────────────────────────────────────────────────────

    def lookup(self, qkey: str, doc_keys: Sequence[str]) -> dict[str, float]:
        """Return the cached scores among `doc_keys`; a hit refreshes updated_at."""
        if self.disabled_reason or not doc_keys:
            return {}
        found: dict[str, float] = {}
        now = self._clock()
        try:
            with closing(self._connect()) as conn, conn:
                for key in doc_keys:
                    row = conn.execute(
                        "SELECT score, updated_at FROM rerank_scores "
                        "WHERE query_key = ? AND document_key = ?",
                        (qkey, key),
                    ).fetchone()
                    if row is None:
                        self.counters["misses"] += 1
                        continue
                    if now - float(row[1]) > self.ttl_days * 86400:
                        conn.execute(
                            "DELETE FROM rerank_scores "
                            "WHERE query_key = ? AND document_key = ?",
                            (qkey, key),
                        )
                        self.counters["expired"] += 1
                        self.counters["misses"] += 1
                        continue
                    found[key] = float(row[0])
                    conn.execute(
                        "UPDATE rerank_scores SET updated_at = ? "
                        "WHERE query_key = ? AND document_key = ?",
                        (now, qkey, key),
                    )
                    self.counters["hits"] += 1
        except (sqlite3.Error, OSError) as exc:
            self.counters["errors"] += 1
            self.disabled_reason = f"cache read failed: {exc}"
            return {}
        return found

    # ── writes ─────────────────────────────────────────────────────────────

    def store(self, qkey: str, scores: Mapping[str, float]) -> None:
        if self.disabled_reason or not scores:
            return
        now = self._clock()
        try:
            with closing(self._connect()) as conn, conn:
                conn.executemany(
                    "INSERT INTO rerank_scores (query_key, document_key, score, updated_at) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(query_key, document_key) "
                    "DO UPDATE SET score = excluded.score, updated_at = excluded.updated_at",
                    [(qkey, key, float(score), now) for key, score in scores.items()],
                )
                self.counters["stored"] += len(scores)
                # The row cap is enforced on every write rather than on a schedule: a cache
                # pruned every N stores is really bounded by max_rows + N, which is not a
                # bound worth explaining at 3 a.m. The TTL sweep, which has to scan, stays
                # on the interval.
                self._evict_overflow(conn)
                self._stores_since_prune += 1
                if self._stores_since_prune >= _PRUNE_EVERY_STORES:
                    self._stores_since_prune = 0
                    self._sweep_expired(conn, now=now)
        except (sqlite3.Error, OSError) as exc:
            self.counters["errors"] += 1
            self.disabled_reason = f"cache write failed: {exc}"

    def _evict_overflow(self, conn: sqlite3.Connection) -> None:
        """Evict least recently used rows until `max_rows` fits."""
        total = conn.execute("SELECT COUNT(*) FROM rerank_scores").fetchone()[0]
        overflow = int(total) - self.max_rows
        if overflow > 0:
            cur = conn.execute(
                "DELETE FROM rerank_scores WHERE rowid IN ("
                "  SELECT rowid FROM rerank_scores ORDER BY updated_at ASC LIMIT ?)",
                (overflow,),
            )
            self.counters["evicted"] += max(cur.rowcount, 0)

    def _sweep_expired(self, conn: sqlite3.Connection, *, now: float) -> None:
        """Drop rows older than the TTL. Reads refresh `updated_at`, so a score that is
        still being asked for is never aged out underneath a live question."""
        cutoff = now - self.ttl_days * 86400
        cur = conn.execute("DELETE FROM rerank_scores WHERE updated_at < ?", (cutoff,))
        self.counters["expired"] += max(cur.rowcount, 0)

    def _prune(self, conn: sqlite3.Connection, *, now: float | None = None) -> None:
        """Both passes at once: the maintenance entry point, and what the tests call."""
        now = self._clock() if now is None else now
        self._sweep_expired(conn, now=now)
        self._evict_overflow(conn)

    # ── reporting ──────────────────────────────────────────────────────────

    def stats(self) -> dict:
        rows: int | None = None
        size_bytes: int | None = None
        if not self.disabled_reason:
            try:
                with closing(self._connect()) as conn:
                    rows = int(conn.execute("SELECT COUNT(*) FROM rerank_scores").fetchone()[0])
            except (sqlite3.Error, OSError):
                self.counters["errors"] += 1
            try:
                if self.path.exists():
                    size_bytes = self.path.stat().st_size
            except OSError:
                size_bytes = None
        out = {
            "enabled": self.disabled_reason is None,
            "path": str(self.path),
            "rows": rows,   # None = never read, because the cache is disabled 
            "size_bytes": size_bytes,
            "max_rows": self.max_rows,
            "ttl_days": self.ttl_days,
            "cache_version": CACHE_VERSION,
            **self.counters,
        }
        if self.disabled_reason:
            out["disabled_reason"] = self.disabled_reason
        return out
