"""GRAG-104: a lexical (BM25) retrieval leg fused into the bridge pool by RRF.

Why this exists
---------------
Hermes' offline measurement (scratch/bm25-offline/VERDICT.md, 2026-12-16): the stable misses
in the bridge baseline are lost at *candidate generation* — widening the context flips nothing
because the evidence chunk never enters the pool. A second candidate source is the remaining
retrieval-side lever: SQLite FTS5 ``bm25()`` over the same stored chunks LightRAG retrieves
from, fused with the dense pool by Reciprocal Rank Fusion, flipped 9 of 18 misses with zero
regressions offline (K=60, pool capped at 20).

What this module is
-------------------
Three pieces, one flag (``BRIDGE_LEXICAL_ENABLED``, default OFF — with it off nothing in here
runs and the bridge is byte-for-byte today's):

1. **The index** — an FTS5 table (``porter unicode61``) over LightRAG's text chunks, stored in
   the gateway's own state (next to the rerank cache), NEVER in LightRAG's directory. The
   source of truth is ``kv_store_text_chunks.json`` in the LightRAG working dir, read
   read-only; chunk ids are kept identical to LightRAG's so results fuse by id. The ingest
   worker rebuilds it after a document reaches ``ingested`` (re-ingest ends the same way; a
   full rescan also heals any drift, e.g. a deletion made outside the worker).
2. **The fusion** — RRF over the dense chunk list from the retrieval-only ``POST /query/data``
   and the BM25 list, pool capped at ``BRIDGE_CHUNK_TOP_K``. Rank-based, no raw scores: the
   two score scales are not comparable, the orders are.
3. **The pass** — retrieve (dense + lexical) → fuse → generate with ``mode: bypass`` and a
   grounded prompt, the pattern ``app/scoped_pass.py`` ships. Net LLM calls: one generation,
   the same as the streamed path it replaces.

Fail-safe rule (the brief's, in one sentence): **a request never fails because of the lexical
leg.** Every failure — index missing, SQL error, dense retrieval rejected, no lexical
candidates, an empty or declining generation — falls back to today's ``/query/stream`` path
with a reason in ``lexical_fallback``.

What is deliberately NOT here: no LLM keywords in the BM25 query (user/rewritten wording
only), no new LLM calls, no corpus text in any log line or report, and no company scoping —
with ``COMPANY_FROM_QUESTION`` on the lexical pass stands down rather than inventing a second
attribution path.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import tempfile
import time
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any, Optional, Sequence

import httpx

from . import image_citations
from .citation_text import CITATION_TEXT_KEYS
from .config import settings
from .document_identity import citation_path
from .scoped_pass import REFUSAL_SENTENCE, history_block
from .structure_chunker import token_count

# The file LightRAG's key-value chunk store is written as (v1.5.7 layout: one JSON object,
# chunk id -> {content, full_doc_id, chunk_order_index, tokens, file_path, ...}).
KV_CHUNKS_FILENAME = "kv_store_text_chunks.json"

# Fallback reason vocabulary for the bridge log line (`lexical_fallback`). An enum, never
# free text: a run must be able to count each failure mode separately.
LEXICAL_FALLBACK_REASONS = (
    "index_missing",          # no lexical index file (nothing built yet)
    "index_tokenizer_mismatch",  # the index was BUILT with a different LEXICAL_STEMMER than
                                  # is now configured: BM25 results would be quietly wrong,
                                  # so the leg stands down until a rebuild (the reason name
                                  # says what to do — rebuild via POST /lexical/rebuild)
    "lexical_query_failed",   # the FTS5 query raised (corrupt index, bad SQL)
    "no_lexical_candidates",  # BM25 answered with an empty list; fusion would be a no-op
    "dense_retrieval_failed", # /query/data raised
    "dense_no_chunks",        # /query/data returned no usable chunk text
    "fusion_empty",           # both lists unusable after normalization
    "context_empty",          # fused pool carried no text
    "generation_failed",      # the bypass generation call raised
    "generation_empty",       # bypass returned no text
    "generation_declined",    # bypass refused (weak-answer marker); the normal path answers
    # Two skip reasons that are decided by the caller (api.py), not inside the pass, because
    # they are about which feature owns the request rather than about a failure:
    "keyword_outage",          # the keyword step exhausted attempts on an outage: the normal
                               # path's 2026-12-15 outage handling owns this request
    "company_scoping_active",  # COMPANY_FROM_QUESTION on: the lexical pass is orthogonal to
                               # the company boundary and stands down rather than improvise
)

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
# An explicit chunk id is only trusted in these shapes; anything else (a reference ordinal
# like "1", a doc id) must never become a fusion key, so the content hash is used instead.
# Shapes: `chunk-<hex16,>` and bare `<hex32,>` from older stacks; `doc-<hex>-chunk-<digits>`
# is what this stack's /query/data actually returns (Hermes GRAG-104 validation: without it
# every dense item fell back to the content hash, which works but couples fusion to
# byte-identical whitespace).
_CHUNK_ID_RE = re.compile(r"^(?:doc-[0-9a-f]+-chunk-\d+|chunk-[0-9a-f]{16,}|[0-9a-f]{32,})$")

# Stemmer as a setting (LEXICAL_STEMMER, GRAG-105). Hermes' offline measurement: on 30
# source-avoiding paraphrases BM25 hit@20 was 14 unstemmed vs 10 stemmed (original wording
# 24 vs 23) — stemming was a net loss, so the DEFAULT is "none". The tokenizer is baked
# into the FTS5 table at CREATE time, so the index records it and the query path refuses a
# mismatch rather than mixing two tokenizations.
STEMMERS = ("none", "porter")


def normalise_stemmer(value: Optional[str]) -> str:
    """Config text -> enum value; anything unrecognised is "none" (the safe default: an
    unknown tokenizer name must not silently keep an old porter index queryable)."""
    return "porter" if str(value or "").strip().lower() == "porter" else "none"


def _fts_create_sql(stemmer: str) -> str:
    tokenizer = ("porter unicode61 remove_diacritics 2" if stemmer == "porter"
                 else "unicode61 remove_diacritics 2")
    return ("CREATE VIRTUAL TABLE chunks_fts USING fts5("
            "chunk_id UNINDEXED, file_path UNINDEXED, doc_id UNINDEXED, content,"
            f" tokenize='{tokenizer}')")


class LexicalError(RuntimeError):
    """Any lexical-leg failure the caller must degrade around. `reason` is an enum value."""

    def __init__(self, reason: str, message: str = "") -> None:
        super().__init__(message or reason)
        self.reason = reason


# ── source: LightRAG's text-chunk store ─────────────────────────────────────

def chunks_source_path(chunks_dir: Optional[str] = None) -> Path:
    return Path(chunks_dir or settings.lexical_chunks_dir) / KV_CHUNKS_FILENAME


def source_available(chunks_dir: Optional[str] = None) -> bool:
    return chunks_source_path(chunks_dir).is_file()


def read_text_chunks(chunks_dir: Optional[str] = None) -> dict[str, dict[str, str]]:
    """chunk_id -> {content, file_path, doc_id} from LightRAG's kv store, read read-only.

    Tolerant of value shapes on purpose (this file belongs to another product's version):
    a non-dict value or a missing/non-string ``content`` skips the entry and is counted;
    ``file_path``/``full_doc_id`` default to "". The counts go to the rebuild report —
    never the text.
    """
    path = chunks_source_path(chunks_dir)
    try:
        with path.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except FileNotFoundError as exc:
        raise LexicalError("index_missing", f"chunk store not found: {path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise LexicalError("index_missing", f"chunk store unreadable: {type(exc).__name__}") from exc
    if not isinstance(raw, dict):
        raise LexicalError("index_missing", "chunk store is not a JSON object")

    chunks: dict[str, dict[str, str]] = {}
    for chunk_id, value in raw.items():
        if not isinstance(chunk_id, str) or not isinstance(value, dict):
            continue
        content = value.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        file_path = value.get("file_path")
        doc_id = value.get("full_doc_id")
        chunks[chunk_id] = {
            "content": content,
            "file_path": file_path if isinstance(file_path, str) else "",
            "doc_id": doc_id if isinstance(doc_id, str) else "",
        }
    return chunks


# ── index build ──────────────────────────────────────────────────────────────

def content_hash(text: str) -> str:
    """Whitespace-normalized sha256 — the fusion identity when no LightRAG chunk id is present."""
    return sha256(" ".join(text.split()).encode("utf-8", errors="replace")).hexdigest()


def _open_index(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(db_path)


def build_index(chunks: dict[str, dict[str, str]], db_path: Optional[str] = None,
                source_path: Optional[Path] = None,
                stemmer: Optional[str] = None) -> dict[str, int]:
    """Build the FTS5 index over `chunks` into a temp file, then atomically replace the live one.

    Atomicity is the whole refresh story: the gateway reads the index on the query path while
    the worker rebuilds it in its own process, so a half-written file must never be visible
    (write a sibling, ``os.replace`` it, same directory, same filesystem as LEXICAL_INDEX_PATH).

    `stemmer` (or the LEXICAL_STEMMER setting) decides the FTS5 tokenizer at CREATE time and
    is recorded in the index meta; the query path refuses to use an index built differently.
    """
    target = Path(db_path or settings.lexical_index_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".lexical-", suffix=".sqlite3", dir=target.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        connection = _open_index(tmp)
        stem = normalise_stemmer(stemmer if stemmer is not None
                                 else settings.lexical_stemmer)
        try:
            connection.execute(_fts_create_sql(stem))
            connection.executemany(
                "INSERT INTO chunks_fts (chunk_id, file_path, doc_id, content) VALUES (?, ?, ?, ?)",
                [(chunk_id, value["file_path"], value["doc_id"], value["content"])
                 for chunk_id, value in chunks.items()],
            )
            connection.execute(
                "CREATE VIRTUAL TABLE lex_vocab USING fts5vocab(chunks_fts, 'row')")
            # fts5vocab's count column has been named `cnt`, `matches` and `occurrences`
            # across SQLite versions; read whichever this build exposes, and treat "total
            # tokens" as what it is: the number of indexed term occurrences across all chunks.
            vocab_columns = {row[1] for row in
                             connection.execute("PRAGMA table_info(lex_vocab)").fetchall()}
            count_column = next((name for name in ("cnt", "matches", "occurrences")
                                 if name in vocab_columns), None)
            if count_column is not None:
                total_tokens = connection.execute(
                    f"SELECT COALESCE(SUM({count_column}), 0) FROM lex_vocab").fetchone()[0]
            else:
                # A vocab shape we do not know: fall back to the repo's own conservative
                # counter rather than reporting 0 tokens — the count is a report field, and a
                # wrong one is worse than an estimate that says what it is.
                total_tokens = sum(token_count(value["content"]) for value in chunks.values())
            connection.execute("DROP TABLE lex_vocab")
            connection.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            connection.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?)",
                [("rebuilt_at", now),
                 ("chunks", str(len(chunks))),
                 ("documents", str(len({value["doc_id"] or value["file_path"] for value in chunks.values()}))),
                 ("tokens", str(int(total_tokens))),
                 ("stemmer", stem)],
            )
            connection.commit()
        finally:
            connection.close()
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return index_summary(db_path=str(target), chunks_dir=(str(source_path.parent)
                                                          if source_path is not None else None))


def rebuild_index(chunks_dir: Optional[str] = None, db_path: Optional[str] = None,
                  stemmer: Optional[str] = None) -> dict[str, Any]:
    """Full rescan of the chunk store into the gateway's index. Returns counts, never text."""
    chunks = read_text_chunks(chunks_dir)
    return build_index(chunks, db_path, source_path=chunks_source_path(chunks_dir),
                       stemmer=stemmer)


def index_summary(db_path: Optional[str] = None,
                  chunks_dir: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Rebuild counts (chunks/documents/tokens/rebuilt_at) plus source freshness. None if absent.

    Counts only — the route and CLI report these numbers and no chunk text.
    """
    target = Path(db_path or settings.lexical_index_path)
    if not target.is_file():
        return None
    connection = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
    try:
        meta = dict(connection.execute("SELECT key, value FROM meta").fetchall())
    except sqlite3.Error:
        meta = {}
    finally:
        connection.close()
    summary: dict[str, Any] = {
        "index_path": str(target),
        "chunks": int(meta.get("chunks", 0) or 0),
        "documents": int(meta.get("documents", 0) or 0),
        "tokens": int(meta.get("tokens", 0) or 0),
        "rebuilt_at": meta.get("rebuilt_at"),
        # An index built before GRAG-105 has no stemmer in meta and WAS porter-only.
        "stemmer": meta.get("stemmer", "porter"),
    }
    source = chunks_source_path(chunks_dir)
    summary["source_present"] = source.is_file()
    if source.is_file():
        stat = source.stat()
        summary["source_mtime"] = int(stat.st_mtime)
        summary["source_bytes"] = stat.st_size
    return summary


# ── query ────────────────────────────────────────────────────────────────────

def _fts_query(text: str, max_terms: int = 64) -> str:
    """Turn free text into a safe FTS5 MATCH expression: quoted tokens, OR-joined.

    Quoting every token neutralises FTS5 syntax (``AND``/``OR``/``NEAR``/operators), and OR
    is the right recall shape for retrieval: an AND would drop the whole query because of one
    absent word, which is exactly how a vocabulary-mismatch miss would reappear inside the
    lexical leg. With LEXICAL_STEMMER=porter the INDEX tokenizer stems these terms too
    ("running" matches "runs"); with the default none, matching is literal — which measured
    better on paraphrases and is what the index_tokenizer_mismatch check keeps consistent.
    """
    seen: set[str] = set()
    terms: list[str] = []
    for match in _TOKEN_RE.findall((text or "").lower()):
        if len(match) < 2 or match in seen:
            continue
        seen.add(match)
        terms.append('"' + match.replace('"', '""') + '"')
        if len(terms) >= max_terms:
            break
    return " OR ".join(terms)


@dataclass
class LexicalHit:
    chunk_id: str
    file_path: str
    content: str
    rank: int  # 1-based BM25 rank


def search(query: str, *, top_n: Optional[int] = None,
           db_path: Optional[str] = None, stemmer: Optional[str] = None) -> list[LexicalHit]:
    """BM25 over the gateway's index. Raises LexicalError; the caller degrades around it.

    The index tokenizer is baked in at CREATE time, so the query path checks the recorded
    stemmer against the configured one first: a porter index queried with unstemmed terms
    (or the reverse) returns quietly-wrong rankings, which is worse than no lexical leg.
    Mismatch -> LexicalError("index_tokenizer_mismatch") -> fallback with a rebuild message.
    """
    target = Path(db_path or settings.lexical_index_path)
    if not target.is_file():
        raise LexicalError("index_missing", "lexical index not built")
    expected = normalise_stemmer(stemmer if stemmer is not None
                                 else settings.lexical_stemmer)
    try:
        probe = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
        try:
            built = probe.execute("SELECT value FROM meta WHERE key = 'stemmer'").fetchone()
        except sqlite3.Error as exc:
            # "no such table: meta" = an index built before this setting existed (legacy
            # porter, handled below); anything else ("file is not a database") is the
            # corruption the main query would report anyway — reported here, same reason.
            if "no such table" not in str(exc).lower():
                raise LexicalError("lexical_query_failed", type(exc).__name__) from None
            built = None
        finally:
            probe.close()
    except sqlite3.Error as exc:
        raise LexicalError("index_missing",
                           f"lexical index unreadable: {type(exc).__name__}") from None
    built_stemmer = normalise_stemmer(built[0]) if built else "porter"
    if built_stemmer != expected:
        raise LexicalError(
            "index_tokenizer_mismatch",
            f"lexical index was built with LEXICAL_STEMMER='{built_stemmer}' but "
            f"'{expected}' is configured; rebuild it (POST /lexical/rebuild or "
            "scripts/rebuild_lexical_index.py)")
    expression = _fts_query(query)
    if not expression:
        return []
    limit = int(top_n if top_n is not None else settings.lexical_top_n)
    try:
        connection = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
        try:
            rows = connection.execute(
                "SELECT chunk_id, file_path, content, bm25(chunks_fts) AS score"
                " FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY score ASC LIMIT ?",
                (expression, max(1, limit)),
            ).fetchall()
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise LexicalError("lexical_query_failed", f"{type(exc).__name__}") from exc
    return [LexicalHit(chunk_id=row[0] or f"hashed-{content_hash(row[2])}",
                       file_path=row[1] or "", content=row[2] or "", rank=index + 1)
            for index, row in enumerate(rows)]


# ── dense side: /query/data chunk list ───────────────────────────────────────

def _explicit_chunk_id(item: dict[str, Any]) -> Optional[str]:
    for key in ("chunk_id", "id"):
        value = item.get(key)
        if isinstance(value, str) and _CHUNK_ID_RE.match(value):
            return value
    return None


def _chunk_texts(item: dict[str, Any]) -> list[str]:
    """The chunk text(s) one /query/data item carries, split per string when it is a list.

    The reference-shaped list groups chunk strings per document; the fusion works per chunk,
    so a list becomes several items in the upstream order. The keys are the shared tuple
    (``app/citation_text.py``) — the same four every other reader in the repo accepts.
    """
    for key in CITATION_TEXT_KEYS:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return [value.strip()]
        if isinstance(value, list):
            parts = [part.strip() for part in value if isinstance(part, str) and part.strip()]
            if parts:
                return parts
    return []


def dense_chunk_items(body: Any) -> list[dict[str, Any]]:
    """The dense candidate list from a /query/data body, in retrieval order, per chunk.

    ``data.chunks`` is the chunk-level ranking and is used when it carries text; only when
    it carries none is the per-document ``data.references`` view flattened in order (their
    grouping is per document, and within a document the content list is chunk order). The
    two are never merged into one pool — same rule ``app/scoped_pass.py`` learned for the
    company pass: they are two views, and mixing them would silently rank one above the
    other. Both shapes are read because the stack has seen both; this invents no third.
    Each item: {key, file_path, content}; the key is LightRAG's chunk id when the item
    carries one in a trusted shape, else the content hash — which is also how a dense chunk
    and its BM25 twin meet when only one side knows the id.
    """
    if not isinstance(body, dict):
        return []
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    items: list[dict[str, Any]] = []
    for list_key in ("chunks", "references"):
        value = data.get(list_key)
        if not isinstance(value, list) or not value:
            continue
        for entry in value:
            if not isinstance(entry, dict):
                continue
            path = citation_path(entry) or ""
            entry_id = _explicit_chunk_id(entry)
            texts = _chunk_texts(entry)
            for text in texts:
                explicit = entry_id if (entry_id and len(texts) == 1) else ""
                items.append({"key": explicit or content_hash(text),
                              "chunk_id": explicit,
                              "file_path": path,
                              "content": text})
        if items:
            break  # the chunks ranking wins; the references view never joins its pool
    # One identity, first occurrence wins: the same chunk id or the same text must not
    # occupy two pool slots.
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    # A trusted id beats the content hash for identity, whichever order the two arrive in:
    # collect the ids known for each chunk text first, then re-key id-less twins onto them so
    # the same chunk can never occupy two pool slots (GRAG-105: the real /query/data shape
    # mixes id-bearing and id-less views of the same chunk).
    id_by_hash: dict[str, str] = {}
    for item in items:
        if item["chunk_id"]:
            id_by_hash.setdefault(content_hash(item["content"]), item["chunk_id"])
    for item in items:
        if not item["chunk_id"]:
            trusted = id_by_hash.get(content_hash(item["content"]))
            if trusted:
                item = {**item, "key": trusted, "chunk_id": trusted}
        if item["key"] in seen:
            continue
        seen.add(item["key"])
        unique.append(item)
    return unique


# ── fusion ───────────────────────────────────────────────────────────────────

@dataclass
class FusionResult:
    items: list[dict[str, Any]] = field(default_factory=list)   # {key, file_path, content, in_dense, in_lexical}
    dense_count: int = 0
    lexical_count: int = 0
    lexical_only: int = 0
    dropped_by_cap: int = 0


def rrf_fuse(dense: Sequence[dict[str, Any]], hits: Sequence[LexicalHit],
             k: Optional[int] = None, cap: Optional[int] = None) -> FusionResult:
    """Reciprocal Rank Fusion over the two ranked lists: score = sum 1/(k + rank), ranks 1-based.

    Rank-based on purpose: BM25's absolute numbers and LightRAG's rerank scores are not the
    same scale and neither survives a bad day (an outage-shaped score shift), but both orders
    are meaningful on their own list. A chunk that appears in both lists is ONE item.
    Ties break toward the dense list (that is the order production's reranker produced), then
    toward whichever list ranked it sooner; the sort is total, so the fused order is stable
    and reproducible from the two input lists alone.
    """
    k_value = int(k if k is not None else settings.lexical_rrf_k)
    cap_value = int(cap if cap is not None else settings.bridge_chunk_top_k)
    merged: dict[str, dict[str, Any]] = {}

    for rank, item in enumerate(dense, start=1):
        key = item["key"]
        merged[key] = {"key": key, "file_path": item.get("file_path", ""),
                       "content": item.get("content", ""), "in_dense": True, "in_lexical": False,
                       # chunk_id must ride along: the id bridge below reads it back, and
                       # without it a dense item that DOES carry the id only ever met its
                       # BM25 twin through the content hash (GRAG-105 caught this).
                       "chunk_id": item.get("chunk_id", ""),
                       "rrf": 0.0, "dense_rank": rank, "lexical_rank": 0}
        merged[key]["rrf"] += 1.0 / (k_value + rank)

    # A BM25 hit whose chunk the dense side only knows by content hash (no chunk id there)
    # meets its twin through that hash; a dense item that DID carry LightRAG's chunk id meets
    # the hit through the id. Matching on both keeps ids identical to LightRAG's where they
    # exist without making the hash the only bridge.
    hash_to_dense_key = {content_hash(item["content"]): key for key, item in merged.items()}
    id_to_dense_key = {item["chunk_id"]: key for key, item in merged.items() if item.get("chunk_id")}

    for hit in hits:
        target = id_to_dense_key.get(hit.chunk_id) or hash_to_dense_key.get(content_hash(hit.content))
        if target is not None:
            entry = merged[target]
            entry["in_lexical"] = True
            entry["lexical_rank"] = hit.rank
            entry["rrf"] += 1.0 / (k_value + hit.rank)
            continue
        merged[hit.chunk_id] = {"key": hit.chunk_id, "file_path": hit.file_path,
                                "content": hit.content, "in_dense": False,
                                "in_lexical": True, "chunk_id": hit.chunk_id,
                                "rrf": 1.0 / (k_value + hit.rank),
                                "dense_rank": 0, "lexical_rank": hit.rank}

    ordered = sorted(merged.values(),
                     key=lambda entry: (-entry["rrf"],
                                        entry["dense_rank"] if entry["dense_rank"]
                                        else len(dense) + entry["lexical_rank"]))
    if cap_value >= 0:
        dropped = max(0, len(ordered) - cap_value)
        ordered = ordered[:cap_value]
    else:
        dropped = 0
    result = FusionResult(items=ordered, dense_count=len(dense), lexical_count=len(hits),
                          dropped_by_cap=dropped)
    result.lexical_only = sum(1 for entry in ordered if not entry["in_dense"])
    return result


# ── context + prompt ─────────────────────────────────────────────────────────

def build_lexical_context(items: Sequence[dict[str, Any]],
                          budget_tokens: int,
                          max_chars: Optional[int] = None,
                          ) -> tuple[str, list[dict[str, Any]], int]:
    """Concatenate fused chunks under the bridge's own token budget, whole chunks only.

    Same discipline as ``app/scoped_pass.py:build_scoped_context`` because the reason is the
    same: a kept set that is a prefix of the fused order keeps the answer reproducible, and a
    chunk in the prompt is whole or absent so no sentence can be quoted as half an evidence.
    The one exception is the first kept chunk: losing the top-ranked piece entirely to answer
    from nothing is the worse failure. The budget is the number the streamed path already ran
    with (BRIDGE_MAX_TOTAL_TOKENS), counted with the repo's conservative over-count — which
    errs small for prose and is exactly why including the first chunk anyway is safe here.

    GRAG-106 adds the second unit: ``max_chars`` bounds the CONTEXT's characters too, because
    a LightRAG-routed generation posts the prompt as ``/query.query`` and that request model
    caps it at 65536 characters — a 422 there is a wasted attempt, not an error. Trimming is
    strict tail order (GRAG-106 brief): the first block that does not fit stops the walk, and
    everything after it is counted as trimmed — the top-ranked evidence is never dropped to
    squeeze a smaller tail neighbour in. Empty chunks are skipped without stopping the walk
    (they cost nothing and carry nothing).
    """
    parts: list[str] = []
    kept: list[dict[str, Any]] = []
    dropped = 0
    used = 0
    used_chars = 0
    stopped = False
    for item in items:
        if stopped:
            dropped += 1 if (item.get("content") or "").strip() else 0
            continue
        text = item.get("content") or ""
        if not text.strip():
            dropped += 1
            continue
        block = f"Source: {item.get('file_path') or 'unknown'}\n{text}"
        cost = token_count(block)
        block_chars = len(block) + (2 if parts else 0)
        if kept and (used + cost > budget_tokens
                     or (max_chars is not None and used_chars + block_chars > max_chars)):
            # Tail trim: this block and everything behind it is out.
            stopped = True
            dropped += 1
            continue
        parts.append(block)
        kept.append(item)
        used += cost
        used_chars += block_chars
    return "\n\n".join(parts), kept, dropped


# One wording family for the decline, shared with the scoped pass on purpose: it is the
# sentence WEAK_ANSWER_MARKERS detects, so a lexical-pass refusal is countable in the same
# vocabulary as every other refusal in this gateway. (REFUSAL_SENTENCE and history_block are
# imported from app.scoped_pass at the top of this file.)


IMAGE_MATERIAL_RULE = (
    "6. Some material lines sit under an [Image ...] marker: that text was read from a "
    "picture by an OCR/vision model and can contain invented specifics. When you use it, "
    "say it comes from the image and name the marker's page or slide; never present it as "
    "ordinary document text.\n")


def lexical_generation_prompt(question: str, context: str, history: str = "",
                              *, image_rule: str = "", kg_context: str = "",
                              version: str = "v2") -> str:
    """The grounded instruction for the bypass generation (same discipline as the scoped pass).

    ``mode: bypass`` sends the LLM only the text we hand it, so the "answer from the material
    or refuse" contract is ours to write, exactly as ``app/scoped_pass.py`` learned on stack2.
    The company-boundary rules are not copied here — this pass is not company-scoped (the
    bridge stands the lexical leg down when COMPANY_FROM_QUESTION is on) — but the refusal
    discipline, the no-invented-identifiers rule and the attribution rule are the whole point.

    GRAG-106 versions the wording: ``v1`` is the GRAG-104 original, kept verbatim for A/B; it
    refused unless the material stated the exact fact — and Hermes measured 16 of 38 real
    generations declining with it, 6 of them WITH the evidence in context. ``v2`` (default)
    answers whenever relevant evidence is present and names precisely what is missing; the
    refusal survives only for a context with nothing relevant. Grounding is not relaxed:
    rule 3 now also covers the knowledge-graph section, so identifiers must appear in the
    material or the graph, never in the model's head. The version is a setting and is logged.
    """
    rules = (
        "You are answering from retrieved document excerpts, and from nothing else.\n"
        "The material below is the complete evidence available for this question.\n"
        "\n"
        "Rules:\n"
        "1. Use only the text between MATERIAL START and MATERIAL END"
        + (" and the KNOWLEDGE GRAPH section" if kg_context else "")
        + ". Do not use outside "
        "knowledge about the topic, the companies, or anything else.\n"
    )
    if version == "v1":
        rules += (
            "2. First decide whether the material states the specific fact being asked about. If it "
            "does not, reply with exactly this sentence and nothing else:\n"
            f"   {REFUSAL_SENTENCE}\n"
            "3. Do not guess, estimate, or supply a name, number, date, code or document title that "
            "does not appear in the material. A plausible answer that is not in the material is a "
            "wrong answer, and refusing costs less than inventing.\n"
        )
    else:
        rules += (
            "2. First decide whether the material or the graph says ANYTHING relevant to what is "
            "asked. Only if nothing does, reply with exactly this sentence and nothing else:\n"
            f"   {REFUSAL_SENTENCE}\n"
            "   If they speak to the question but not to every detail of it, do NOT refuse: answer "
            "what they state and name precisely which part they do not cover.\n"
            "3. Do not guess, estimate, or supply a name, number, date, code or document title that "
            "does not appear in the material or the graph. A plausible answer that is not in them is "
            "a wrong answer, and refusing costs less than inventing.\n"
        )
    kg_block = (
        "\nKnowledge graph retrieved for this question — supporting context for names and "
        "links, not the primary evidence:\nKNOWLEDGE GRAPH START\n" + kg_context +
        "\nKNOWLEDGE GRAPH END\n" if kg_context else "")
    return (
        rules +
        "4. Attribute every fact you state to one of the Source lines below, naming that file. "
        "Never cite a document that is not listed.\n"
        "5. If the material answers only part of the question, answer that part and then say "
        "which part is not in these excerpts.\n"
        + image_rule
        + "\n"
        + (f"Earlier questions in this conversation. They say what the question refers to; they "
           f"are NOT evidence, and you must not answer from them:\n{history}\n" if history else "")
        + f"Question: {question}\n"
        + kg_block
        + "\n"
        "MATERIAL START\n"
        f"{context}\n"
        "MATERIAL END\n"
        "\n"
        "Answer:"
    )


def declined(answer: str, weak_markers: Sequence[str]) -> bool:
    lowered = (answer or "").lower()
    return any(marker in lowered for marker in weak_markers)


# ── the pass: retrieve -> fuse -> generate ───────────────────────────────────

@dataclass
class LexicalOutcome:
    answer: str = ""
    citations: list[dict[str, Any]] = field(default_factory=list)
    fields: dict[str, Any] = field(default_factory=dict)


def default_fields(enabled: Optional[bool] = None) -> dict[str, Any]:
    """The bridge log's lexical block, all-default: counts and one reason enum, never text."""
    return {
        "lexical_enabled": (bool(settings.bridge_lexical_enabled) if enabled is None else bool(enabled)),
        "lexical_candidates": 0,
        "fused_pool_size": 0,
        "lexical_only_chunks": 0,
        "lexical_fallback": None,
        # GRAG-106: generation-route observability. Which route answered (or tried), how much
        # of the fused pool survived the budget, and which decline wording was in force.
        # Counts, enums and a version string only — never chunk text, ids or query text.
        "lexical_generation_route": None,
        "lexical_context_chunks_used": 0,
        "lexical_context_trimmed": 0,
        "lexical_prompt_version": None,
    }


def _payload_without(bridge_payload: dict[str, Any]) -> dict[str, Any]:
    """The bridge payload minus the stream-shape keys, exactly as the company-scoped branch strips it."""
    return {key: value for key, value in bridge_payload.items()
            if key not in ("query", "stream", "include_references", "include_chunk_content",
                           "response_type")}


# ── generation: direct to the answer LLM, or LightRAG-routed with a char cap ──

def resolve_lexical_endpoint() -> tuple[str, str, str]:
    """(base, model, key) for the gateway-side generation call.

    Same layering as ``app/keywords.py:_resolve_endpoint``: per-step overrides, else the
    profile's ``LLM_BINDING_HOST`` / ``LLM_MODEL`` / ``LLM_BINDING_API_KEY`` — the very
    server LightRAG would have used, so there is no profile-specific code (the fallback and
    sigma profiles are just those variables pointing elsewhere). Unresolved host or model
    means no direct route: the generation stays LightRAG-routed, char-capped.
    """
    base = (settings.lexical_llm_base_url or settings.llm_binding_host or "").rstrip("/")
    model = settings.lexical_llm_model or settings.llm_model or ""
    key = settings.lexical_llm_api_key or settings.llm_binding_api_key or ""
    return base, model, key


async def _http_post_chat(body: dict, timeout: int) -> dict:
    """One OpenAI-compatible chat call. Mirrors app/keywords.py exactly (headers, raise)."""
    base, _model, key = resolve_lexical_endpoint()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["x-api-key"] = key
        headers["Authorization"] = "Bearer " + key
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(f"{base}/chat/completions", headers=headers, json=body)
        resp.raise_for_status()
        return resp.json()


# Sentinel: the chat transport itself failed (vs "" for a model that answered nothing).
# run_lexical_pass maps it to `generation_failed` so the two failure families stay
# countable apart in `lexical_fallback`, exactly as the LightRAG route counts them.
_TRANSPORT_FAILED = object()


async def generate_direct(prompt: str, *,
                          post: Optional[Any] = None,
                          sleep: Any = asyncio.sleep) -> Any:
    """One answer generation, gateway-side. Never raises.

    Returns the answer text, "" for an empty completion, or ``_TRANSPORT_FAILED`` when the
    calls themselves failed. One successful call per question; a retry happens only after
    the transport of that same call failed (image-client discipline): an empty answer is
    NOT retried, because a model that answers nothing for a valid prompt keeps doing it,
    and a second attempt would double the cost of the leg for nothing.
    """
    _base, model, _key = resolve_lexical_endpoint()
    body: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": settings.lexical_max_tokens,
    }
    if settings.lexical_no_think:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    poster = post or _http_post_chat
    attempts = 1 + max(0, settings.lexical_llm_retries)
    for attempt in range(attempts):
        try:
            data = await poster(body, settings.lexical_llm_timeout)
            text = str(data["choices"][0]["message"]["content"]).strip()
            return text
        except Exception:  # noqa: BLE001 - the leg must never become the user's failure
            if attempt + 1 < attempts:
                await sleep(settings.lexical_llm_retry_wait)
    return _TRANSPORT_FAILED


def kg_context_section(body: Any, max_chars: int) -> str:
    """A bounded, labelled KNOWLEDGE GRAPH section from the SAME /query/data response.

    ``/query/data`` answers with ``data{entities, relationships, chunks, references}``; the
    chunk lists feed retrieval and the graph half was thrown away — the one context
    difference from the streamed mix path, and the plausible cause of the in-context
    declines Hermes counted. Line-whole under the cap (a half relationship is worse than
    none), field-shape tolerant (the stack has shown more than one spelling), and "" when
    the response carries no graph or the cap is 0. Counts of what was capped are logged by
    the caller; nothing here raises and no text is invented: line = what the entry says.
    """
    if not isinstance(body, dict) or max_chars <= 0:
        return ""
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    lines: list[str] = []
    entities = data.get("entities")
    if isinstance(entities, list):
        for entry in entities:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("entity_name") or entry.get("name") or "").strip()
            if not name:
                continue
            description = str(entry.get("description") or "").strip()
            kind = str(entry.get("entity_type") or "").strip()
            line = f"- Entity {name}" + (f" ({kind})" if kind else "")
            if description:
                line += f": {description}"
            lines.append(line)
    relationships = data.get("relationships")
    if isinstance(relationships, list):
        for entry in relationships:
            if not isinstance(entry, dict):
                continue
            source = str(entry.get("source") or entry.get("src_id") or "").strip()
            target = str(entry.get("target") or entry.get("tgt_id") or "").strip()
            if not source or not target:
                continue
            description = str(entry.get("description") or "").strip()
            line = f"- {source} -> {target}"
            if description:
                line += f": {description}"
            lines.append(line)
    kept: list[str] = []
    used = 0
    for line in lines:
        cost = len(line) + (1 if kept else 0)
        if used + cost > max_chars:
            break
        kept.append(line)
        used += cost
    return "\n".join(kept)


async def run_lexical_pass(question: str, bridge_payload: dict[str, Any], client: Any, *,
                           weak_markers: Sequence[str],
                           chat_post: Optional[Any] = None) -> LexicalOutcome:
    """BM25 + dense -> RRF -> bypass generation. NEVER raises; on any problem answer="" + reason.

    `question` is the retrieval query the bridge already computed (the rewritten one when the
    follow-up was rewritten). The LLM keywords are in the payload for the dense call only —
    the BM25 query is the user/rewritten wording, per the brief.

    GRAG-106 generation routes: `direct` (OpenAI-compatible chat to the profile's own answer
    LLM — one call, no LightRAG involvement, no 65536-char request cap) whenever the
    endpoint resolves, else `lightrag` (today's bypass /query, but the context is then built
    under a CHARACTER cap so the request can never be 422-sized). `chat_post` injects the
    chat transport for tests.
    """
    fields = default_fields(True)
    outcome = LexicalOutcome(fields=fields)

    def bail(reason: str) -> LexicalOutcome:
        fields["lexical_fallback"] = reason
        return outcome

    try:
        try:
            hits = search(question)
        except LexicalError as exc:
            return bail(exc.reason)
        fields["lexical_candidates"] = len(hits)
        if not hits:
            return bail("no_lexical_candidates")

        payload = {**_payload_without(bridge_payload),
                   "query": question,
                   "include_references": True,
                   "include_chunk_content": True}
        try:
            body = await client.post_json("/query/data", payload)
        except Exception:
            return bail("dense_retrieval_failed")
        dense = dense_chunk_items(body)
        if not dense:
            return bail("dense_no_chunks")

        fusion = rrf_fuse(dense, hits)
        fields["fused_pool_size"] = len(fusion.items)
        fields["lexical_only_chunks"] = fusion.lexical_only
        if not fusion.items:
            return bail("fusion_empty")

        # Route + prompt version, decided before the context is built because the unit of
        # the budget depends on the route (tokens for the direct call; tokens AND characters
        # for a LightRAG-routed one, whose request model caps /query.query at 65536 chars).
        base, model, _key = resolve_lexical_endpoint()
        route = "direct" if (base and model) else "lightrag"
        version = settings.lexical_prompt_version or "v2"
        fields["lexical_generation_route"] = route
        fields["lexical_prompt_version"] = version
        kg = (kg_context_section(body, settings.lexical_kg_max_chars)
              if settings.lexical_include_kg_context else "")

        history_text, _history_count = history_block(bridge_payload)
        image_rule = (IMAGE_MATERIAL_RULE
                      if settings.image_citation_notes_enabled
                      and image_citations.has_image_markers("\n".join(
                          item.get("content") or "" for item in fusion.items)) else "")
        max_chars: Optional[int] = None
        if route == "lightrag":
            # Overhead = the identical prompt built around an EMPTY context; the template
            # interpolates the context exactly once, so overhead + len(context) is the exact
            # final prompt length and the cap below cannot be wrong by construction.
            overhead = len(lexical_generation_prompt(question, "", history_text,
                                                     image_rule=image_rule,
                                                     kg_context=kg, version=version))
            max_chars = max(0, settings.lexical_max_context_chars - overhead)
        context, kept, trimmed = build_lexical_context(fusion.items,
                                                       settings.bridge_max_total_tokens,
                                                       max_chars=max_chars)
        fields["lexical_context_chunks_used"] = len(kept)
        fields["lexical_context_trimmed"] = trimmed
        if not kept or not context.strip():
            return bail("context_empty")

        prompt = lexical_generation_prompt(question, context, history_text,
                                           image_rule=image_rule, kg_context=kg,
                                           version=version)
        if route == "direct":
            answer = await generate_direct(prompt, post=chat_post)
            if answer is _TRANSPORT_FAILED:
                return bail("generation_failed")
        else:
            generation_payload: dict[str, Any] = {
                "query": prompt,
                "mode": "bypass",
                "include_references": False,
            }
            if isinstance(bridge_payload.get("conversation_history"), list) and bridge_payload["conversation_history"]:
                generation_payload["conversation_history"] = bridge_payload["conversation_history"]
            try:
                generation = await client.post_json("/query", generation_payload)
            except Exception:
                return bail("generation_failed")
            answer = str(generation.get("response", "")).strip() if isinstance(generation, dict) else ""
        if not answer:
            return bail("generation_empty")
        if declined(answer, weak_markers):
            # The fused excerpts were not enough for the model to commit. The lexical leg's
            # pool is chunk-only (no KG context), so a refusal here does NOT mean the corpus
            # has nothing — the streamed path still has its graph side to answer from. Hand
            # the question back to it and let the normal path's honesty rules apply.
            return bail("generation_declined")

        seen: set[str] = set()
        citations: list[dict[str, Any]] = []
        annotate = bool(settings.image_citation_notes_enabled)
        for item in kept:
            path = item.get("file_path") or ""
            if not path or path in seen:
                continue
            seen.add(path)
            citation: dict[str, Any] = {"file_path": path}
            if annotate:
                # Merge the image markers of EVERY kept chunk of this file, not just the
                # first: the Sources block lists the file once, and the note must say
                # what the reader may actually meet in the answer drawn from this file.
                for same_path_item in kept:
                    if same_path_item.get("file_path") != path:
                        continue
                    citation = image_citations.annotate_from_chunk(
                        citation, same_path_item.get("content"))
            citations.append(citation)
        outcome.answer = answer
        outcome.citations = citations
        return outcome
    except Exception:  # last resort; the leg must never become the user's failure
        return bail("lexical_query_failed")
