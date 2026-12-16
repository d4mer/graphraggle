from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from pathlib import Path
from typing import Any

from . import document_identity
from . import processed_docs
from .config import settings
from .lightrag_client import client
from .docx_extract import DocxExtractError, extract_docx_payload
from .embed_tokenizer import EmbedTokenizerError, load_embed_tokenizer
from .image_ingest import (IMAGE_EXTENSIONS, ImageServicesDown, ImageStats, RunBudget,
                           docx_hook, pdf_backend_used_label, pdf_text_with_images,
                           plan_images, pptx_lines, standalone_image_text)
from .pdf_extract import (PDF_EXTRACT_FAILED, PdfExtractError,
                          extract_pdf_payload_with_backend)
from .pptx_extract import PptxExtractError, cap_extracted_text, extract_pptx_text
from .topic_embedder import embedder_from_settings
from .state_store import (
    build_company_attribution,
    get_document_by_path,
    get_document_by_processed_path,
    get_documents_by_sha256,
    increment_retry,
    init_db,
    normalize_company,
    upsert_document,
    update_document_state,
)
from .structure_chunker import (
    DEFAULT_MAX_PIECE_TOKENS,
    DEFAULT_MIN_PIECE_TOKENS,
    DEFAULT_HEADER_TOKENS,
    chunk_document,
    chunk_token_sizing_for_payload,
    coverage_gaps,
    lightrag_chunk_token_sizing,
    render_for_lightrag,
)
from .lightrag_text import pieces_survive
from .transcript_prep import DEFAULT_HEADER_EVERY_TOKENS, prepare_transcript
from .validation import validate_file

SUPPORTED = {".txt", ".md", ".pdf", ".docx", ".pptx", ".xlsx", ".csv", ".json", ".html", ".htm"}
TEXT_EXTENSIONS = {".txt", ".md", ".html", ".htm", ".json", ".csv"}
# packet-27: .pptx is NOT a TEXT_EXTENSION (that means "decode the bytes as
# text"). It is extracted with python-pptx into structured text and then
# submitted through the same /documents/text path.
PPTX_EXTENSIONS = {".pptx"}
# PDF and DOCX are extracted by the worker only while STRUCTURE_CHUNKING_ENABLED is on, so
# that the text reaching LightRAG is already cut at its natural boundaries. With the flag
# off they keep going to /documents/upload and LightRAG's legacy parser does what it does
# today. Both are per-type killable: a parser that chokes must not take the ingest down.
PDF_EXTENSIONS = {".pdf"}
DOCX_EXTENSIONS = {".docx"}
TERMINAL_SUCCESS = {"ingested"}
LIGHTRAG_INTERNAL_DIRS = {"__enqueued__"}

# macOS / Windows metadata sidecar files that should never be ingested.
# AppleDouble: "._" prefix on macOS preserves resource forks in non-APFS
# filesystems; they share the suffix of the real file (e.g. "._foo.txt"),
# so the extension check would otherwise let them through.
# .DS_Store and Thumbs.db are directory metadata written by Finder/Explorer.
METADATA_FILE_BASENAMES = frozenset({
    ".DS_Store",
    "._.DS_Store",
    "Thumbs.db",
    "._Thumbs.db",
    "desktop.ini",
})
METADATA_FILE_PREFIXES = ("._",)
# Suffixes that are never ingestion input whichever door they arrive through.
# /upload stages the stream inside UPLOADS_DIR as ".<document_id>.part" and only
# renames it into place once the body is complete.
INGEST_SKIP_SUFFIXES = {".part"}
# A `skipped` row is deliberately NOT in here: it carries nothing of its own
# upstream, so it must never be the row that suppresses a later document. It is
# still a real row for the company that owns the path, which is what the gateway
# join uses it for.
ACTIVE_DUPLICATE_STATUSES = {"accepted", "submitted", "processing", "ingested"}
# Rows that already have content upstream or in flight. The filename skip rule is
# not a deletion mechanism, so it never takes one of these down.
IN_FLIGHT_OR_INDEXED_STATUSES = TERMINAL_SUCCESS | {"submitted", "processing"}
# error_code written on a row the filename skip rule refused.
SKIP_RULE_ERROR_CODE = "skipped_by_name"
NON_RETRYABLE_FAILURE_CODES = {
    "decode_failed",
    "lightrag_processing_failed",
    "submit_terminal_failed",
    "track_status_failed",
}
TRANSIENT_HTTP_STATUS_CODES = {408, 429, 500, 502, 503, 504}
TRANSIENT_EXCEPTION_NAMES = {
    "ConnectError",
    "ConnectTimeout",
    "PoolTimeout",
    "ReadError",
    "ReadTimeout",
    "RemoteProtocolError",
    "RequestError",
    "TimeoutException",
    "WriteError",
    "WriteTimeout",
}
METADATA_UNSET = object()


def warn(message: str) -> None:
    import sys

    print(f"WARNING: {message}", file=sys.stderr)


def refresh_lexical_index(doc_path: str | None = None) -> None:
    """GRAG-104: rebuild the gateway's lexical (BM25) index after a document reaches ingested.

    The bridge's lexical leg reads this index; the ingest worker is the process that knows an
    ingest finished (a reindex ends the same way, and the full rescan also heals drift a
    deletion outside the worker would leave). It runs only when LightRAG's chunk store is
    visible to this process (LEXICAL_CHUNKS_DIR — the read-only mount on the host); with the
    mount absent this is a no-op, so an unprepared host loses nothing.

    A refresh failure is never an ingest failure: the row is already ingested and queryable,
    and the next ingest — or the rebuild command / POST /lexical/rebuild — repairs the index.
    """
    try:
        from . import lexical
        if not lexical.source_available():
            return
        summary = lexical.rebuild_index()
        print(f"lexical index rebuilt after ingest of {doc_path}: "
              f"{summary.get('chunks')} chunks / {summary.get('documents')} documents",
              flush=True)
    except Exception as exc:
        warn(f"lexical index refresh failed after ingest of {doc_path}: {type(exc).__name__}")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def scan_root_for(source_type: str) -> Path:
    """The folder a row's LOGICAL path is relative to.

    Needed wherever a moved file has to be traced back to the pending folder it came from:
    the company is inferred from the first directory under THAT root, and the processed
    destination is the same relative path under the processed root.
    """
    return Path(settings.uploads_dir if source_type == "upload" else settings.source_docs_dir)


def is_metadata_file(path: Path) -> bool:
    """Return True if path is a metadata sidecar that should be ignored.

    Catches macOS AppleDouble (``._`` prefix) and OS-generated junk
    (``.DS_Store``, ``Thumbs.db``, ``desktop.ini``). Used by both the
    filesystem scanner and the validation gate.
    """
    name = path.name
    if name in METADATA_FILE_BASENAMES:
        return True
    return name.startswith(METADATA_FILE_PREFIXES)


def configured_skip_basenames() -> frozenset[str]:
    """The ``INGEST_SKIP_BASENAMES`` list, parsed per call so a test can retune it.

    Comma-separated, whitespace-tolerant, lowercased for matching. An empty value
    turns the rule off entirely.
    """
    raw = str(settings.ingest_skip_basenames or "")
    return frozenset(name.strip().lower() for name in raw.split(",") if name.strip())


def skipped_basename_match(path: Path) -> str | None:
    """The configured basename this path is skipped for, or None.

    Matched on the whole basename, case-insensitively, and never on an extension:
    a genuine document named ``orders.json`` is still a document. That is the whole
    point of the rule - it names files, not types.
    """
    rules = configured_skip_basenames()
    return path.name if path.name.lower() in rules else None


def should_skip_path(path: Path, root: Path, source_type: str) -> bool:
    # Always-on rules, for both doors. An in-flight upload temp file has no
    # supported suffix, so a scan landing mid-stream used to write a `rejected`
    # row (unsupported_extension) for a path that then vanished on rename.
    # Metadata sidecars are junk whatever the door; validate_upload already
    # rejects them at the upload door, this stops the scanner inventing a row.
    if path.suffix.lower() in INGEST_SKIP_SUFFIXES:
        return True
    if is_metadata_file(path):
        return True
    if source_type != "filesystem":
        return False
    try:
        relative_parts = path.relative_to(root).parts
    except ValueError:
        return False
    return any(part in LIGHTRAG_INTERNAL_DIRS for part in relative_parts)


def infer_company_from_path(path: Path, root: Path, source_type: str) -> tuple[str | None, str, str]:
    if source_type != "filesystem":
        return build_company_attribution()
    try:
        relative_parts = path.relative_to(root).parts
    except ValueError:
        return build_company_attribution()
    inferred_company = normalize_company(relative_parts[0]) if len(relative_parts) > 1 else None
    return build_company_attribution(inferred_company=inferred_company)


async def refresh_company_attribution(path: Path, source_type: str, root: Path, existing: dict[str, Any]) -> dict[str, Any]:
    if source_type != "filesystem":
        return existing
    company, company_source, company_source_detail = infer_company_from_path(path, root, source_type)
    if (
        existing.get("company") == company
        and existing.get("company_source") == company_source
        and existing.get("company_source_detail") == company_source_detail
    ):
        return existing

    await update_document_state(
        str(path),
        company=company,
        company_source=company_source,
        company_source_detail=company_source_detail,
    )
    return await get_document_by_path(str(path)) or existing


def read_text_with_fallbacks(path: Path) -> tuple[str, str]:
    raw = path.read_bytes()
    for encoding in ("utf-8", "utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8"


def normalize_text_submission_payload(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"[ \t]+\n", "\n", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    normalized = re.sub(r"\[(?:\d{1,2}:)?\d{1,2}:\d{2}\]\s*", "", normalized)
    normalized = re.sub(r"(?:^|\n)(\d{1,2}:\d{2}(?::\d{2})?)\s*-\s*(\d{1,2}:\d{2}(?::\d{2})?)\s*", "\n", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


def prepare_transcript_payload(path: Path, text: str) -> tuple[str, dict[str, Any]]:
    """Optional transcript preparation, behind ``TRANSCRIPT_PREP_ENABLED``.

    Returns the payload to submit and the worker metadata to record on the row, so
    a later reindex can tell a prepared document from an unprepared one. Detection
    is conservative inside :mod:`app.transcript_prep`: text that is not
    transcript-shaped comes back byte-identical with ``detected=False``. The
    content hash used for dedupe is never taken from this text - it is computed
    from the file bytes before this call.
    """
    if not settings.transcript_prep_enabled:
        return text, {}
    result = prepare_transcript(
        text,
        filename=path.name,
        header_every_tokens=int(
            settings.transcript_prep_header_every_tokens or DEFAULT_HEADER_EVERY_TOKENS
        ),
    )
    if result.applied:
        return result.text, {
            "transcript_prep": "applied",
            "transcript_prep_headers": result.headers_inserted,
            "transcript_prep_turns": result.turns,
            "transcript_prep_speakers": list(result.speakers),
            "transcript_prep_reason": None,
            # Counts only, never text: how much of the file the label parser read,
            # and how much of it it could not. F3 - a skipped document used to be
            # un-diagnosable from the row alone.
            "transcript_prep_lines": result.lines_nonempty,
            "transcript_prep_labels_parsed": result.labels_parsed,
            "transcript_prep_labels_rejected": result.labels_rejected,
            "transcript_prep_labels_unparseable": result.labels_unparseable,
        }
    return text, {
        "transcript_prep": "skipped",
        "transcript_prep_headers": None,
        "transcript_prep_turns": None,
        "transcript_prep_speakers": None,
        "transcript_prep_reason": result.reason,
        "transcript_prep_lines": result.lines_nonempty,
        "transcript_prep_labels_parsed": result.labels_parsed,
        "transcript_prep_labels_rejected": result.labels_rejected,
        "transcript_prep_labels_unparseable": result.labels_unparseable,
    }


_EMBED_TOKENIZER_CACHE: dict[str, Any] = {}


# Vectors for the topic pass, kept for the life of the process. A re-ingest of an
# unchanged document embeds nothing, and the key is a hash of the text, never the text.
_TOPIC_VECTOR_CACHE: dict[str, list[float]] = {}


def topic_embedder_for_plan() -> tuple[Any | None, str | None]:
    """The topic-pass embedder, or the reason there is not one (recorded, not swallowed)."""
    return embedder_from_settings(settings, cache=_TOPIC_VECTOR_CACHE)


def topic_options_from_settings() -> dict[str, Any]:
    return {
        "threshold": float(settings.structure_chunking_topic_threshold or 0.30),
        "units_per_block": int(settings.structure_chunking_topic_units_per_window or 6),
        "max_windows": int(settings.structure_chunking_topic_max_windows or 400),
    }


def embed_tokenizer_for_check() -> tuple[Any | None, str | None]:
    """The served embedder's tokenizer, if the operator pointed at one. Never downloaded.

    Cached by path: loading a 250k-entry vocabulary per document would cost more than the
    chunking it is checking. A path that cannot be read is reported once per document as a
    note, and the check falls back to the chunker's conservative over-count.
    """
    path = str(settings.structure_chunking_embed_tokenizer_path or "").strip()
    if not path:
        return None, None
    if path in _EMBED_TOKENIZER_CACHE:
        return _EMBED_TOKENIZER_CACHE[path], None
    try:
        tokenizer = load_embed_tokenizer(path)
    except EmbedTokenizerError as exc:
        return None, f"embed tokenizer unavailable: {str(exc)[:160]}"
    _EMBED_TOKENIZER_CACHE[path] = tokenizer
    return tokenizer, None


def prepare_structure_payload(
    path: Path, text: str
) -> tuple[str, dict[str, Any] | None, dict[str, Any]]:
    """Optional structure-aware chunking, behind ``STRUCTURE_CHUNKING_ENABLED``.

    Returns ``(payload, chunking_params, worker_metadata)``. Flag off: byte-identical
    payload, no params, no metadata, so the request body is exactly what it is today.
    Flag on: :mod:`app.structure_chunker` chooses every cut and the params tell LightRAG to
    cut ONLY there (``fixed_token`` + ``split_by_character_only``).

    Three checks stand between a plan and a submission, because an unseen failure here is
    invisible downstream (truncation and re-cutting both look like "the answer is not in the
    context"):

    1. **Piece ceiling.** A piece over ``STRUCTURE_CHUNKING_MAX_PIECE_TOKENS`` (the
       embedder window less a margin) is refused: the chunker warns when it could not fit
       one, and a warning here means the document contains something uncuttable.
    2. **Fit.** ``chunk_token_size`` is set to the largest piece plus a margin - if it were
       left smaller, LightRAG would be free to re-cut our pieces - and the
       largest piece is measured against the embedder's window in the embedder's own tokens
       when tokenizer files are configured, or in the chunker's conservative over-count
       when they are not. A piece over the window would be truncated silently.
    3. **Coverage.** ``coverage_gaps`` accounts for every word of the source. A gap is
       recorded, and only falls back when ``STRUCTURE_CHUNKING_FAIL_ON_LOST_TEXT`` is set.
    4. **Survival.** The payload is replayed through an imitation of LightRAG's input
       sanitiser and split again: the segments must be exactly the planned pieces. This is
       the guard that would have caught the ``\x1e`` delimiter, which that sanitiser deletes.

    Any failure returns the ORIGINAL text with no params and a recorded reason. The dedupe
    hash comes from the file bytes before this call, so chunking can never change identity.
    Metadata is counts and names only - no piece text, no corpus words.
    """
    if not settings.structure_chunking_enabled:
        return text, None, {}
    piece_window = int(settings.structure_chunking_max_piece_tokens or DEFAULT_MAX_PIECE_TOKENS)
    floor = int(settings.structure_chunking_min_piece_tokens or DEFAULT_MIN_PIECE_TOKENS)
    embedder, embedder_note = topic_embedder_for_plan()
    try:
        plan = chunk_document(
            text,
            filename=path.name,
            max_piece_tokens=piece_window,
            min_piece_tokens=floor,
            until_merge=str(settings.structure_chunking_merge_until or "floor"),
            topic_embed=embedder,
            topic_options=topic_options_from_settings(),
            header_tokens=int(settings.structure_chunking_header_tokens or DEFAULT_HEADER_TOKENS),
            headers=bool(settings.structure_chunking_headers),
        )
        if plan.empty:
            raise ValueError("chunk plan had no pieces")
    except Exception as exc:  # the ingest must never depend on this module
        return text, None, {
            "structure_chunking": "failed",
            "structure_chunking_reason": f"{type(exc).__name__}: {str(exc)[:160]}",
        }

    largest = int(plan.stats.get("tokens_max") or 0)
    coverage = coverage_gaps(text, plan)
    updates: dict[str, Any] = {
        "structure_chunking": "applied",
        "structure_chunking_kind": plan.kind_detected,
        "structure_chunking_pieces": len(plan.pieces),
        "structure_chunking_max_piece_tokens": plan.stats.get("max_piece_tokens"),
        "structure_chunking_min_piece_tokens": plan.stats.get("min_piece_tokens"),
        "structure_chunking_pieces_merged": plan.stats.get("pieces_merged_up_to_floor", 0),
        "structure_chunking_units_whole": plan.stats.get("units_whole", 0),
        "structure_chunking_tokens_p50": plan.stats.get("tokens_p50"),
        "structure_chunking_tokens_p95": plan.stats.get("tokens_p95"),
        "structure_chunking_tokens_max": largest,
        "structure_chunking_dropped_lines": plan.stats.get("dropped_running_lines", 0),
        "structure_chunking_repeated_words": plan.stats.get("repeated_words", 0),
        "structure_chunking_tokenizer": plan.stats.get("tokenizer"),
        "structure_chunking_merge_until": plan.stats.get("merge_until"),
        "structure_chunking_topic_method": plan.stats.get("topic_method"),
        "structure_chunking_topic_blocks": plan.stats.get("topic_blocks"),
        "structure_chunking_topic_boundaries": plan.stats.get("topic_boundaries"),
        "structure_chunking_topic_embedded": plan.stats.get("topic_embedded"),
        "structure_chunking_topic_note": embedder_note,
        "structure_chunking_warnings": list(plan.warnings),
        "structure_chunking_source_word_tokens": coverage["source_word_tokens"],
        "structure_chunking_lost_word_tokens": coverage["unaccounted_word_tokens"],
        "structure_chunking_covered_pct": coverage["covered_pct"],
        "structure_chunking_reason": None,
    }

    def fallback(reason: str) -> tuple[str, None, dict[str, Any]]:
        updates["structure_chunking"] = "fallback"
        updates["structure_chunking_reason"] = reason[:200]
        return text, None, updates

    ceiling = int(settings.structure_chunking_max_piece_tokens or 0)
    if ceiling and largest > ceiling:
        return fallback(f"largest piece {largest} tokens exceeds "
                        f"STRUCTURE_CHUNKING_MAX_PIECE_TOKENS={ceiling}")

    entities = int(plan.stats.get("html_entities") or 0)
    if entities:
        # LightRAG expands HTML entities (one pass) before it splits, so the stored chunk is
        # not the text we counted. Usually harmless; it becomes a cut we did not plan when the
        # entities spell the piece marker, which is what the survival replay refuses.
        updates["structure_chunking_html_entities"] = entities
    stripped = {name.split(":", 1)[1]: count for name, count in plan.stats.items()
                if name.startswith("sanitiser_stripped:")}
    if stripped:
        # What the pipeline took out of this document, by codepoint. Invisible in the stored
        # text, and it changes where a piece reads as ending.
        updates["structure_chunking_stripped_chars"] = ", ".join(
            f"{name} x{count}" for name, count in sorted(stripped.items()))
    measured, basis = largest, f"{plan.stats.get('tokenizer')} estimate"
    tokenizer, note = embed_tokenizer_for_check()
    if note:
        updates["structure_chunking_embed_tokenizer_note"] = note
    if tokenizer is not None:
        measured = max(tokenizer.count(piece.render()) for piece in plan.pieces)
        basis = f"embedder tokens via {tokenizer.name}"
        updates["structure_chunking_embedder_tokens_max"] = measured
    embed_window = int(settings.structure_chunking_embed_window_tokens or 0)
    updates["structure_chunking_fit_basis"] = basis
    if embed_window and measured > embed_window:
        return fallback(f"largest piece {measured} {basis} exceeds the {embed_window}-token "
                        "embedder window; submitting it risks silent truncation")

    if coverage["unaccounted_word_tokens"] and bool(settings.structure_chunking_fail_on_lost_text):
        return fallback(f"chunk plan failed to account for "
                        f"{coverage['unaccounted_word_tokens']} word tokens of the source")

    margin = int(settings.structure_chunking_fit_margin_tokens or 0)
    safety = float(settings.structure_chunking_chunk_token_safety or 1.0)
    ceiling = int(settings.structure_chunking_chunk_token_ceiling or 0)
    # There is no chunk-size budget to floor this against: the pieces are whatever the
    # document's own boundaries produced, so the size we tell LightRAG is the largest one
    # scaled by the safety factor plus the margin that keeps its own cutting from ever
    # firing. It is measured in LightRAG's tokenizer family (tiktoken cl100k when installed,
    # the chunker's conservative over-count otherwise) and NEVER in the embedder's: doc08 in
    # the stack2 run carried cts 2579 against a piece LightRAG counted at 2592, and under
    # split_by_character_only that is a hard rejection, not a re-cut. The factor is there
    # because that stand-in counter under-prices table/number/punctuation-dense text; the
    # measured ratios are in STRUCTURE_CHUNKING_CHUNK_TOKEN_SAFETY in app/config.py.
    sizing = lightrag_chunk_token_sizing(plan, margin, safety=safety, ceiling=ceiling)
    size, size_basis = sizing.size, sizing.basis
    updates["structure_chunking_chunk_token_basis"] = size_basis
    try:
        payload, params = render_for_lightrag(plan, chunk_token_size=size)
    except Exception as exc:
        return fallback(f"render failed: {type(exc).__name__}: {str(exc)[:160]}")
    delimiter = params["params"]["split_by_character"]
    # The one claim the request makes about the text: every cut is marked. If the count is
    # wrong, LightRAG would re-cut somewhere we never chose, and nothing downstream could
    # tell. Cheap to assert per document, and it catches a delimiter collision, which is the
    # only way this can silently happen.
    markers = payload.count(delimiter)
    updates["structure_chunking_delimiters"] = markers
    # A join, not a wrap: N pieces carry N-1 markers, and a single-piece document carries
    # none. Markers at the payload's own edges would be stripped by the input sanitiser.
    if markers != max(0, len(plan.pieces) - 1):
        return fallback(f"rendered payload carries {markers} cut markers for "
                        f"{len(plan.pieces)} pieces: the cuts would not survive the request")
    # Then size it again from what LightRAG will actually count: the payload's own segments.
    # The plan and the payload are meant to agree, and when they do not by a whitespace's
    # worth, this is the number that decides whether the request is accepted (doc08: cts 2579
    # against a segment LightRAG counted at 2592). It can only ever raise the size.
    try:
        payload_sizing = chunk_token_sizing_for_payload(payload, delimiter, margin,
                                                        safety=safety, ceiling=ceiling)
    except Exception as exc:
        return fallback(f"sizing failed: {type(exc).__name__}: {str(exc)[:160]}")
    payload_size = payload_sizing.size
    if payload_size > params["params"]["chunk_token_size"]:
        updates["structure_chunking_chunk_token_payload_gap"] = (
            payload_size - params["params"]["chunk_token_size"])
        params["params"]["chunk_token_size"] = payload_size
    updates["structure_chunking_chunk_token_size"] = params["params"]["chunk_token_size"]
    # What a later rejection has to be read against: the factor actually applied (after
    # clamping), the largest counted segment, the number the ceiling would have allowed, and
    # whether the ceiling was the thing that bound. Counts only, never text.
    updates["structure_chunking_chunk_token_safety"] = payload_sizing.safety
    updates["structure_chunking_chunk_token_largest_piece"] = payload_sizing.largest
    if ceiling:
        updates["structure_chunking_chunk_token_ceiling"] = ceiling
        updates["structure_chunking_chunk_token_uncapped"] = payload_sizing.uncapped
        updates["structure_chunking_chunk_token_capped"] = payload_sizing.capped
    # The check the API-boundary test could not make: LightRAG sanitises the whole document
    # BEFORE splitting (sanitize_text_for_encoding -> strip_control_characters), which deletes
    # the C0 separators - the \x1e delimiter the first version of this path used. Eight of ten
    # documents in the stack2 run reached LightRAG as one segment. So replay that step here,
    # on the bytes we are about to send, and compare the segments with the plan: counts only,
    # never text. A mismatch is a fallback to the old route, not a gamble on the re-cut.
    survives, why = pieces_survive(payload, delimiter, [piece.render() for piece in plan.pieces])
    updates["structure_chunking_sanitiser_check"] = "ok" if survives else why[:200]
    if not survives:
        return fallback(f"payload would not survive LightRAG's input sanitiser: {why}")
    return payload, params, updates


def prepare_payload_chain(
    path: Path, text: str
) -> tuple[str, dict[str, Any], dict[str, Any] | None, dict[str, Any]]:
    """The one order that is correct for every route: normalise, transcript prep, chunking.

    transcript_prep labels turns and inserts its headers; the structure chunker then decides
    where the cuts fall in THAT text, so a turn header is never separated from its turn.
    """
    text, prep_updates = prepare_transcript_payload(path, text)
    text, structure_params, structure_updates = prepare_structure_payload(path, text)
    return text, prep_updates, structure_params, structure_updates


def uses_pptx_extract(path: Path) -> bool:
    """True when this file is extracted by the worker instead of uploaded."""
    return bool(settings.worker_pptx_extract_enabled) and path.suffix.lower() in PPTX_EXTENSIONS


def uses_binary_extract(path: Path) -> bool:
    """True when a PDF/DOCX is parsed by the worker instead of uploaded.

    Deliberately tied to STRUCTURE_CHUNKING_ENABLED: extracting text and then letting
    LightRAG re-cut it with fixed_token would trade one invisible cut for another, so the
    route only exists to serve the pre-chunked path. Each type has its own kill switch.
    """
    if not settings.structure_chunking_enabled:
        return False
    suffix = path.suffix.lower()
    if suffix in PDF_EXTENSIONS:
        return bool(settings.worker_pdf_extract_enabled)
    if suffix in DOCX_EXTENSIONS:
        return bool(settings.worker_docx_extract_enabled)
    return False


def extract_binary_payload_with_backend(path: Path) -> tuple[str, str | None]:
    """Byte-guarded extraction of a PDF/DOCX, plus the backend that ran (None for DOCX).

    The backend is recorded on the row because it changes the answer: ``pdftotext
    -layout`` reproduces the column positions the row reassembly reads and pypdf does not,
    so two PDFs of the same layout can chunk differently depending on which one ran.
    Without the field that difference is invisible from the database.

    Raises PdfExtractError / DocxExtractError; the caller decides the fallback (upload),
    so nothing here can lose a document.
    """
    suffix = path.suffix.lower()
    if suffix in PDF_EXTENSIONS:
        text, backend_used = extract_pdf_payload_with_backend(
            path, max_bytes=int(settings.worker_pdf_max_bytes or 0),
            max_chars=int(settings.worker_pdf_max_chars or 0),
            backend=str(settings.worker_pdf_text_backend or "auto"))
    else:
        text = extract_docx_payload(path, max_bytes=int(settings.worker_docx_max_bytes or 0),
                                    max_chars=int(settings.worker_docx_max_chars or 0))
        backend_used = None
    return normalize_text_submission_payload(text), backend_used


def extract_binary_payload(path: Path) -> str:
    """Submission-ready text only. See :func:`extract_binary_payload_with_backend`."""
    return extract_binary_payload_with_backend(path)[0]


def extract_pptx_payload(path: Path, *,
                         image_lines: dict[int, list[str]] | None = None) -> str:
    """Byte-guard, extract, normalise and cap a .pptx submission payload.

    ``image_lines`` (IMG-08, already-planned blocks keyed by slide number): the deck is
    extracted with those lines spliced into their slides, so a picture-only slide is no
    longer empty. None (flag off) keeps the extraction byte-identical to before.
    """
    limit = int(settings.worker_pptx_max_bytes or 0)
    if limit:
        size = path.stat().st_size
        if size > limit:
            raise PptxExtractError(
                f"PPTX too large to extract: {size} bytes exceeds WORKER_PPTX_MAX_BYTES={limit}",
                error_code="pptx_extract_failed",
            )
    text = normalize_text_submission_payload(extract_pptx_text(path, image_lines))
    if not text.strip():
        raise PptxExtractError(
            "PPTX extraction produced no text; nothing to submit",
            error_code="pptx_empty",
        )
    return cap_extracted_text(text, int(settings.worker_pptx_max_chars or 0) or None)


def parse_warning_metadata(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {"legacy_warning": raw}
    return parsed if isinstance(parsed, dict) else {}


# ── image ingest runtime (IMG-08, behind IMAGE_INGEST_ENABLED) ────────────────

_IMAGE_RUNTIME: dict[str, Any] = {}


def _image_runtime() -> tuple[Any, Any]:
    """One (OCR, VLM) client pair per worker process, sharing the sha256 result cache.

    Created on first flagged document; construction cannot fail the pipeline (the cache
    degrades internally, the clients never raise for service reasons). The gateway and
    this worker each hold ONE pair, so the OCR cache file is exactly the shared surface
    the IMG-06 design intends.
    """
    if not _IMAGE_RUNTIME:
        from .image_cache import ImageCache
        from .image_ocr import OcrClient
        from .image_vlm import VlmClient
        cache = ImageCache(settings.image_cache_path)
        _IMAGE_RUNTIME["ocr"] = OcrClient(cache=cache)
        _IMAGE_RUNTIME["vlm"] = VlmClient(cache=cache)
    return _IMAGE_RUNTIME["ocr"], _IMAGE_RUNTIME["vlm"]


async def _record_image_services_down(path: Path, digest: str, byte_size: int,
                                       existing: dict | None, warnings_json: str | None,
                                       stats: ImageStats) -> None:
    """Operator rule: the OCR service answered nothing for ANY image, so the document
    is NOT ingested text-only. Retryable: `image_services_unreachable` is not in
    NON_RETRYABLE_FAILURE_CODES, so the existing failure-retry path picks it up when
    the service is back."""
    await update_document_state(
        str(path),
        sha256=digest,
        status="failed",
        validation_state=existing.get("validation_state") if existing else "accept",
        error_stage="image_services",
        error_code="image_services_unreachable",
        error_message="Image reader service answered nothing; document not ingested "
                      "text-only",
        error_detail=None,
        last_error="image_services_unreachable",
        track_id=None,
        query_ready=False,
        content_hash=digest,
        byte_size=byte_size,
        ingested_at=None,
        warnings_json=merge_warning_metadata(
            warnings_json,
            duplicate_of=None,
            worker_updates=cleared_reindex_updates({
                "dedupe_action": None,
                "failure_class": "transient",
                "submission_blocked": None,
                "retryable": True,
                "image_ingest": stats.as_dict(),
            }),
        ),
    )


def merge_warning_metadata(
    raw: str | None,
    *,
    duplicate_of: dict[str, Any] | None | object = METADATA_UNSET,
    worker_updates: dict[str, Any] | None = None,
) -> str:
    meta = parse_warning_metadata(raw)
    if duplicate_of is not METADATA_UNSET:
        if duplicate_of is None:
            meta.pop("duplicate_of", None)
        else:
            meta["duplicate_of"] = duplicate_of
    if worker_updates:
        worker = meta.get("worker")
        if not isinstance(worker, dict):
            worker = {}
        for key, value in worker_updates.items():
            if value is None:
                worker.pop(key, None)
            else:
                worker[key] = value
        if worker:
            meta["worker"] = worker
        else:
            meta.pop("worker", None)
    return json.dumps(meta, sort_keys=True)


def is_reindex_requested(doc: dict[str, Any] | None) -> bool:
    if not doc:
        return False
    worker = parse_warning_metadata(doc.get("warnings_json")).get("worker")
    return isinstance(worker, dict) and bool(worker.get("reindex_requested"))


def cleared_reindex_updates(worker_updates: dict[str, Any] | None = None) -> dict[str, Any]:
    updates = {
        "reindex_requested": None,
        "reindex_force": None,
        "requested_from_status": None,
        "requested_from_validation_state": None,
    }
    if worker_updates:
        updates.update(worker_updates)
    return updates


def build_duplicate_reference(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "document_id": doc.get("document_id"),
        "path": doc.get("path"),
        "original_filename": doc.get("original_filename"),
        "company": doc.get("company"),
        "status": doc.get("status"),
        "validation_state": doc.get("validation_state"),
    }


def pick_duplicate_candidate(
    documents: list[dict[str, Any]],
    current_path: str,
    *,
    company: str | None = None,
) -> dict[str, Any] | None:
    """Pick the active row whose SHA-256 matches, or None if nothing suppresses it.

    Company scoping is applied only when ``COMPANY_AWARE_DEDUPE`` is on; with it
    off the result is exactly what it always was, whatever ``company`` says. When
    it is on, a candidate may suppress the new document only if the new document
    is unscoped (``company`` NULL - unscoped queries see every company's
    citations, so the content is still reachable) or the candidate belongs to the
    same company. A scoped new document is never suppressed by another company's
    row or by an unscoped row: its citations would be attributed to that other
    row by path (``enrich_citation`` / ``scope_query_citations`` in api.py), so
    suppressing it lost the document silently.

    The comparison is ``normalize_company(a) == normalize_company(b)`` - strip
    only, deliberately NO case folding, mirroring ``scope_query_citations``,
    which compares the raw stored company against a stripped request. "Acme Corp"
    and "acme corp" are different companies everywhere in this stack. If that
    ever changes it must change in both places in the same commit: folding case
    only here would submit documents whose citations are then filtered out at
    query time.
    """
    if settings.company_aware_dedupe:
        new_company = normalize_company(company)
        if new_company is not None:
            documents = [
                doc for doc in documents
                if normalize_company(doc.get("company")) == new_company
            ]
    rank = {"ingested": 0, "processing": 1, "submitted": 2, "accepted": 3}
    candidates = [
        doc
        for doc in documents
        if doc.get("path") != current_path
        and doc.get("status") in ACTIVE_DUPLICATE_STATUSES
        and doc.get("error_code") != "duplicate_content"
    ]
    if not candidates:
        return None
    candidates.sort(
        key=lambda doc: (
            rank.get(str(doc.get("status")), 99),
            str(doc.get("updated_at", "")),
            str(doc.get("path", "")),
            str(doc.get("document_id", "")),
        ),
        reverse=False,
    )
    duplicate_of = build_duplicate_reference(candidates[0])
    duplicate_of["match_count"] = len(candidates)
    duplicate_of["match_paths"] = sorted(str(doc.get("path", "")) for doc in candidates)
    duplicate_of["selection_basis"] = "sha256_status_updated_at_path"
    return duplicate_of


def cross_company_guard_updates(match: dict[str, Any] | None) -> dict[str, Any]:
    """worker_updates for the cross-company marker.

    Set when ``COMPANY_AWARE_DEDUPE`` let a document through that the company-blind
    picker would have suppressed (same SHA, different company). It is the guard's
    blast radius: only those rows are checked in ``poll_track``. Pass None to
    clear it.
    """
    if match is None:
        return {
            "cross_company_guard": None,
            "cross_company_duplicate_path": None,
            "cross_company_duplicate_company": None,
        }
    return {
        "cross_company_guard": "verify_file_path_on_process",
        "cross_company_duplicate_path": match.get("path"),
        "cross_company_duplicate_company": match.get("company"),
    }


def cross_company_guard_mismatch(
    raw: str | None,
    submitted_path: str,
    docs: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """For marked rows only: did upstream actually index OUR path?

    Returns None when there is no marker (every unmarked row keeps today's path
    through ``poll_track`` untouched) or when a returned ``documents[].file_path``
    matches what we submitted. Otherwise returns the evidence for a visible
    failure. A same-content second submit may be deduplicated upstream while the
    track still reports PROCESSED; that would otherwise mark our row
    ``ingested``/``query_ready`` while no chunk carries our path, i.e. a healthy
    row that can never be cited. ``file_path`` is compared exactly, and by
    basename as a fallback because ``/documents/upload`` tags the uploaded
    filename rather than the path we handed it.
    """
    worker = parse_warning_metadata(raw).get("worker")
    if not isinstance(worker, dict) or worker.get("cross_company_guard") != "verify_file_path_on_process":
        return None
    submitted = Path(submitted_path)
    returned = sorted(
        str(doc.get("file_path")) for doc in docs if isinstance(doc.get("file_path"), str)
    )
    for value in returned:
        if value == str(submitted) or Path(value).name == submitted.name:
            return None
    return {
        "expected_path": str(submitted),
        "returned_paths": returned,
        "suppressed_by_path": worker.get("cross_company_duplicate_path"),
        "suppressed_by_company": worker.get("cross_company_duplicate_company"),
    }


def stale_track_worker_updates(track_id: str, reason: str) -> dict[str, Any]:
    return {
        "failure_class": "transient",
        "retryable": True,
        "retry_reason": "stale_track_id",
        "last_polled_track_id": track_id,
        "stale_track_id": track_id,
        "stale_track_marker": True,
        "stale_track_reason": reason,
        "track_id_policy": "clear_and_resubmit",
        "track_poll_payload": None,
    }


def response_status_code(exc: Exception) -> int | None:
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None)


def is_transient_exception(exc: Exception) -> bool:
    status_code = response_status_code(exc)
    if status_code in TRANSIENT_HTTP_STATUS_CODES:
        return True
    return exc.__class__.__name__ in TRANSIENT_EXCEPTION_NAMES


def is_retryable_failure(doc: dict[str, Any]) -> bool:
    error_code = doc.get("error_code")
    return bool(error_code) and error_code not in NON_RETRYABLE_FAILURE_CODES


async def mark_skipped_by_name(path: Path, root: Path, source_type: str, matched: str) -> None:
    """Write a terminal ``skipped`` row for a file the filename rule excludes.

    Deliberately not silent. :func:`should_skip_path` writes nothing at all for a
    Finder sidecar, because there is nothing to explain. A ``manifest.json`` inside
    a company folder looks exactly like a document an operator expected to be
    searchable, and before this rule it was submitted and failed upstream on chunk
    size, so the folder showed a failing row nobody could explain. The row now says
    which rule refused it.

    It does not touch a row that already has content upstream or in flight: the
    skip list is not a deletion mechanism, and taking an ``ingested`` row down
    would make a citable document read as if it had never been ingested while its
    chunks are still in the store. Removing content from the store is a separate,
    explicit operation.
    """
    existing = await get_document_by_path(str(path))
    if existing is not None:
        status = existing.get("status")
        worker_meta = parse_warning_metadata(existing.get("warnings_json")).get("worker")
        settled = (isinstance(worker_meta, dict)
                   and worker_meta.get("skip_rule_basename") == matched)
        if status == "skipped" and settled:
            return
        if status in IN_FLIGHT_OR_INDEXED_STATUSES:
            return

    digest = sha256_of(path)
    company, company_source, company_source_detail = infer_company_from_path(path, root, source_type)
    warnings_json = merge_warning_metadata(
        existing.get("warnings_json") if existing else None,
        duplicate_of=None,
        worker_updates=cleared_reindex_updates({
            "dedupe_action": None,
            "skip_rule_basename": matched,
            "submission_blocked": "ingest_skip_basenames",
        }),
    )
    if existing is None:
        await upsert_document(
            document_id=str(uuid.uuid4()),
            path=str(path),
            source_type=source_type,
            company=company,
            company_source=company_source,
            company_source_detail=company_source_detail,
            filename=path.name,
            original_filename=path.name,
            sha256=digest,
            status="skipped",
            track_id=None,
            validation_state="warn",
            error_stage="validation",
            error_code=SKIP_RULE_ERROR_CODE,
            error_message="Filename matches INGEST_SKIP_BASENAMES; not ingested",
            error_detail=f"skipped by basename rule: {matched}",
            query_ready=False,
            content_hash=digest,
            byte_size=path.stat().st_size,
            warnings_json=warnings_json,
        )
    else:
        await update_document_state(
            str(path),
            sha256=digest,
            status="skipped",
            validation_state="warn",
            error_stage="validation",
            error_code=SKIP_RULE_ERROR_CODE,
            error_message="Filename matches INGEST_SKIP_BASENAMES; not ingested",
            error_detail=f"skipped by basename rule: {matched}",
            last_error=None,
            track_id=None,
            query_ready=False,
            content_hash=digest,
            byte_size=path.stat().st_size,
            ingested_at=None,
            warnings_json=warnings_json,
        )
    warn(f"Skipping {path}: basename matches INGEST_SKIP_BASENAMES ({matched})")


async def mark_duplicate_candidate(path: Path, digest: str, duplicate_of: dict[str, Any],
                                   existing: dict[str, Any] | None,
                                   *, read_path: Path | None = None) -> None:
    warnings_json = merge_warning_metadata(
        existing.get("warnings_json") if existing else None,
        duplicate_of=duplicate_of,
        worker_updates=cleared_reindex_updates({
            "dedupe_basis": duplicate_of.get("selection_basis"),
            "dedupe_action": "skip_duplicate_content",
            "duplicate_match_count": duplicate_of.get("match_count"),
            "duplicate_match_paths": duplicate_of.get("match_paths"),
            "duplicate_status": duplicate_of.get("status"),
            "last_submitted_track_id": None,
            "cross_company_guard": None,
            "cross_company_duplicate_path": None,
            "cross_company_duplicate_company": None,
            "stale_track_id": None,
            "stale_track_marker": None,
            "stale_track_reason": None,
            "track_id_policy": None,
            "track_poll_payload": None,
        }),
    )
    # ``skipped``, not ``accepted``. The skip happens before any submit, so there
    # is no track to poll: as ``accepted`` the row never terminated, and the GL-07/08
    # run found one parked in Northwind and two in Contoso. This is also the
    # self-healing backfill for rows written by the old build - the next scan moves
    # them, one write each, with no operator step.
    await update_document_state(
        str(path),
        sha256=digest,
        status="skipped",
        validation_state="warn",
        error_stage="validation",
        error_code="duplicate_content",
        error_message="Duplicate content already represented by another document",
        error_detail=(
            f"Duplicate content matches {duplicate_of.get('path')} "
            f"among {duplicate_of.get('match_count')} active SHA matches"
        ),
        last_error=None,
        track_id=None,
        query_ready=False,
        content_hash=digest,
        byte_size=(read_path or path).stat().st_size,
        ingested_at=None,
        retry_count=0,
        warnings_json=warnings_json,
    )
    warn(f"Skipping duplicate content for {path}: {duplicate_of.get('path')}")


async def submit_file(
    path: Path,
    source_type: str,
    digest: str,
    *,
    retry_reason: str | None = None,
    read_path: Path | None = None,
    image_budget: RunBudget | None = None,
) -> None:
    """Submit one file. ``path`` is the LOGICAL path (the state row's key, and the name the
    gateway sends upstream); ``read_path`` is where the bytes actually are when that differs,
    i.e. after the file has moved to the processed folder. Every write here is keyed on
    ``path``, every read on ``read_path or path``, and the upstream-visible name is taken from
    ``path`` so a move can never change a citation."""
    source_file = Path(read_path) if read_path is not None else path
    existing = await get_document_by_path(str(path))
    company = existing.get("company") if existing else None
    original_filename = existing.get("original_filename") if existing else None
    filename = existing.get("filename") if existing else None
    byte_size = source_file.stat().st_size

    verdict = validate_file(source_file, sha256=digest, file_size=byte_size)
    warnings_json = existing.get("warnings_json") if existing else None

    if verdict.verdict == "reject":
        await update_document_state(
            str(path),
            sha256=digest,
            status="rejected",
            validation_state="reject",
            error_stage="validation",
            error_code=verdict.meta.get("error_code"),
            error_message=verdict.meta.get("error_message"),
            error_detail=None,
            last_error=verdict.meta.get("error_message"),
            track_id=None,
            query_ready=False,
            content_hash=digest,
            byte_size=byte_size,
            ingested_at=None,
            warnings_json=merge_warning_metadata(
                warnings_json,
                worker_updates=cleared_reindex_updates(),
            ),
        )
        warn(f"Validation rejected {path}: {verdict.meta.get('error_code')}")
        return

    if verdict.verdict == "auto_split":
        await update_document_state(
            str(path),
            sha256=digest,
            status="accepted",
            validation_state="auto_split",
            error_stage="validation",
            error_code=verdict.meta.get("error_code"),
            error_message=verdict.meta.get("error_message"),
            error_detail=None,
            track_id=None,
            query_ready=False,
            content_hash=digest,
            byte_size=byte_size,
            ingested_at=None,
            warnings_json=merge_warning_metadata(
                warnings_json,
                duplicate_of=None,
                worker_updates=cleared_reindex_updates({
                    "dedupe_action": None,
                    "submission_blocked": "auto_split",
                    "duplicate_match_count": None,
                    "duplicate_match_paths": None,
                    "duplicate_status": None,
                }),
            ),
        )
        warn(f"Auto-split flagged for {path}: {verdict.meta.get('error_code')}")
        return

    detected_encoding = None
    text_payload = None
    prepared_chain = False
    prep_updates: dict[str, Any] = {}
    image_stats: ImageStats | None = None
    structure_params: dict[str, Any] | None = None
    structure_updates: dict[str, Any] = {}
    if source_file.suffix.lower() in TEXT_EXTENSIONS:
        try:
            text_payload, detected_encoding = read_text_with_fallbacks(source_file)
            text_payload = normalize_text_submission_payload(text_payload)
            # Order matters: transcript_prep labels turns and inserts its headers,
            # then the structure chunker decides where the cuts fall in that text.
            text_payload, prep_updates, structure_params, structure_updates = (
                prepare_payload_chain(path, text_payload)
            )
            prepared_chain = True
        except Exception as exc:
            await update_document_state(
                str(path),
                sha256=digest,
                status="failed",
                validation_state=existing.get("validation_state") if existing else "accept",
                error_stage="decode",
                error_code="decode_failed",
                error_message="Worker failed to decode text content",
                error_detail=str(exc),
                last_error=str(exc),
                track_id=None,
                query_ready=False,
                content_hash=digest,
                byte_size=byte_size,
                ingested_at=None,
                warnings_json=merge_warning_metadata(
                    warnings_json,
                    duplicate_of=None,
                    worker_updates=cleared_reindex_updates({
                        "dedupe_action": None,
                        "failure_class": "terminal",
                        "submission_blocked": None,
                        "retryable": False,
                    }),
                ),
            )
            return
    elif uses_pptx_extract(source_file):
        # packet-27: extract the deck (slides, tables, groups, notes) and submit
        # it as text. LightRAG's own pptx extractor drops all of that.
        try:
            if settings.image_ingest_enabled:
                image_stats = ImageStats()
                ocr_client, vlm_client = _image_runtime()
                blocks = await plan_images(source_file, ocr_client=ocr_client,
                                           vlm_client=vlm_client, cfg=settings,
                                           budget=image_budget, stats=image_stats)
                text_payload = extract_pptx_payload(
                    source_file, image_lines=pptx_lines(blocks, image_stats, settings))
            else:
                text_payload = extract_pptx_payload(source_file)
        except ImageServicesDown:
            await _record_image_services_down(path, digest, byte_size, existing,
                                              warnings_json, image_stats or ImageStats())
            warn(f"Image services unreachable for {path}: document left retryable, "
                 "not ingested text-only")
            return
        except PptxExtractError as exc:
            await update_document_state(
                str(path),
                sha256=digest,
                status="failed",
                validation_state=existing.get("validation_state") if existing else "accept",
                error_stage="extract",
                error_code=exc.error_code,
                error_message="Worker failed to extract PPTX content",
                error_detail=str(exc),
                last_error=str(exc),
                track_id=None,
                query_ready=False,
                content_hash=digest,
                byte_size=byte_size,
                ingested_at=None,
                warnings_json=merge_warning_metadata(
                    warnings_json,
                    duplicate_of=None,
                    worker_updates=cleared_reindex_updates({
                        "dedupe_action": None,
                        "failure_class": "terminal",
                        "submission_blocked": None,
                        "retryable": False,
                    }),
                ),
            )
            warn(f"PPTX extraction failed for {path}: {exc.error_code}: {exc}")
            return

    elif uses_binary_extract(source_file):
        kind = source_file.suffix.lower().lstrip(".")
        try:
            if settings.image_ingest_enabled:
                image_stats = ImageStats()
                ocr_client, vlm_client = _image_runtime()
                if kind == "pdf":
                    limit = int(settings.worker_pdf_max_bytes or 0)
                    if limit and source_file.stat().st_size > limit:
                        raise PdfExtractError(
                            f"PDF too large to extract: {source_file.stat().st_size} "
                            "bytes exceeds the configured limit",
                            error_code=PDF_EXTRACT_FAILED)
                    text = await pdf_text_with_images(
                        source_file, ocr_client=ocr_client, vlm_client=vlm_client,
                        cfg=settings, budget=image_budget, stats=image_stats)
                    if not text.strip():
                        raise PdfExtractError(
                            "PDF carries no text and no readable images "
                            "(page-wise extraction)", error_code="pdf_empty")
                    text = cap_extracted_text(
                        normalize_text_submission_payload(text),
                        int(settings.worker_pdf_max_chars or 0) or None)
                    backend_used = pdf_backend_used_label(settings)
                else:
                    blocks = await plan_images(source_file, ocr_client=ocr_client,
                                               vlm_client=vlm_client, cfg=settings,
                                               budget=image_budget, stats=image_stats)
                    text = extract_docx_payload(
                        source_file,
                        max_bytes=int(settings.worker_docx_max_bytes or 0),
                        max_chars=int(settings.worker_docx_max_chars or 0),
                        image_hook=docx_hook(blocks, image_stats, settings))
                    backend_used = None
                text_payload = text
            else:
                text_payload, backend_used = extract_binary_payload_with_backend(source_file)
        except ImageServicesDown:
            await _record_image_services_down(path, digest, byte_size, existing,
                                              warnings_json, image_stats or ImageStats())
            warn(f"Image services unreachable for {path}: document left retryable, "
                 "not ingested text-only")
            return
        except (PdfExtractError, DocxExtractError) as exc:
            # Never lose a document: the parser failed, so do what this file did before
            # the route existed and let LightRAG parse the bytes. The reason is recorded
            # on the row, because "why is this PDF chunked differently from that one" is
            # otherwise unanswerable from the database.
            text_payload = None
            structure_updates = {
                "structure_extract": "fallback_upload",
                "structure_extract_kind": kind,
                "structure_extract_error": exc.error_code,
                "structure_extract_reason": str(exc)[:200],
            }
            warn(f"{kind.upper()} extraction failed for {path}: {exc.error_code}: {exc}; "
                 "falling back to /documents/upload")
        else:
            structure_updates = {"structure_extract": "worker", "structure_extract_kind": kind}
            if backend_used:
                structure_updates["structure_extract_backend"] = backend_used

    elif settings.image_ingest_enabled and source_file.suffix.lower() in IMAGE_EXTENSIONS:
        # IMG-08: a standalone image file is a document whose whole text is one image
        # block. Accepted only while the flag is on — with it off the extension stays
        # unsupported_extension, byte-identical to before.
        try:
            image_stats = ImageStats()
            ocr_client, vlm_client = _image_runtime()
            text_payload = await standalone_image_text(
                source_file, ocr_client=ocr_client, vlm_client=vlm_client,
                cfg=settings, budget=image_budget, stats=image_stats)
        except ImageServicesDown:
            await _record_image_services_down(path, digest, byte_size, existing,
                                              warnings_json, image_stats or ImageStats())
            warn(f"Image services unreachable for {path}: document left retryable, "
                 "not ingested text-only")
            return
        else:
            if text_payload is not None and text_payload.strip():
                structure_updates = {"structure_extract": "worker",
                                     "structure_extract_kind": "image"}
            else:
                # Nothing readable and nothing failed (run budget exhausted): never lose
                # the document — the byte upload is the pre-flag behaviour for it.
                text_payload = None
                structure_updates = {
                    "structure_extract": "fallback_upload",
                    "structure_extract_kind": "image",
                    "structure_extract_error": "image_no_text",
                }

    if image_stats is not None:
        # Counts only, never text: Hermes can verify an image run from the row.
        structure_updates["image_ingest"] = image_stats.as_dict()

    if text_payload is not None and not prepared_chain:
        # Extracted text takes the same preparation order as a text file: transcript
        # shaping first, then the structure chunker, so both routes submit the same shape.
        text_payload, prep_updates, structure_params, chain_updates = (
            prepare_payload_chain(path, text_payload)
        )
        structure_updates.update(chain_updates)

    if verdict.verdict == "warn":
        warnings_json = merge_warning_metadata(
            warnings_json,
            duplicate_of=None,
            worker_updates=cleared_reindex_updates({
                "dedupe_action": None,
                "validation_warning": verdict.meta.get("error_code"),
                "detected_encoding": detected_encoding,
                "submission_blocked": None,
            }),
        )
        await update_document_state(
            str(path),
            sha256=digest,
            validation_state="warn",
            error_stage="validation",
            error_code=verdict.meta.get("error_code"),
            error_message=verdict.meta.get("error_message"),
            error_detail=None,
            query_ready=False,
            content_hash=digest,
            detected_encoding=detected_encoding,
            byte_size=byte_size,
            warnings_json=warnings_json,
        )
        warn(f"Validation warning for {path}: {verdict.meta.get('error_code')}")
    else:
        warnings_json = merge_warning_metadata(
            warnings_json,
            duplicate_of=None,
            worker_updates=cleared_reindex_updates({
                "dedupe_action": None,
                "detected_encoding": detected_encoding,
                "submission_blocked": None,
            }),
        )

    if prep_updates:
        # Recorded before the HTTP call so both the success upsert and the failure
        # write-backs carry it: "was this document submitted prepared?"
        warnings_json = merge_warning_metadata(warnings_json, worker_updates=prep_updates)
    if structure_updates:
        # Same reason, one step later: "was this document submitted pre-chunked, and
        # what did the plan look like?" Counts and names only, never text.
        warnings_json = merge_warning_metadata(warnings_json, worker_updates=structure_updates)

    # The name we send is the name the join will later have to recognise, so it is computed once, sent
    # once, and written to the row. For the upload door LightRAG keeps the uploads-directory basename
    # (already unique: "<uuid>--<name>"), which is recorded rather than invented.
    if text_payload is not None:
        # Only a document the gateway can attribute gets a company prefix: an unattributed file keeps
        # today's name rather than gaining a label no row claims.
        submitted_source = (document_identity.qualified_submitted_source(path.name, company)
                            if (settings.company_qualified_file_source and company) else str(path))
    else:
        submitted_source = path.name

    try:
        if text_payload is not None:
            body: dict[str, Any] = {
                "text": text_payload,
                # What upstream stores as the document's name. LightRAG strips directories, so an
                # absolute path here is stored as a bare basename and two companies end up sharing it;
                # with COMPANY_QUALIFIED_FILE_SOURCE on, the submitted name carries the company and the
                # join can stop guessing. Flag off: byte-identical to today.
                "file_source": submitted_source,
            }
            if structure_params is not None:
                # With the flag off this key is absent, so the request body is
                # byte-identical to what it was before the feature existed.
                body["chunking"] = structure_params
            resp = await client.post_json("/documents/text", body)
        else:
            # The upload door names the document by the multipart filename, so a file read from
            # the processed folder still has to go up under its LOGICAL name (today those names
            # are the same string; after a move they would not be without this).
            resp = await client.post_file("/documents/upload", str(source_file),
                                          filename=path.name)
    except Exception as exc:
        retryable = is_transient_exception(exc)
        error_code = "submit_transient_failed" if retryable else "submit_terminal_failed"
        error_message = (
            "Transient LightRAG submit failure; worker will retry"
            if retryable
            else "Terminal LightRAG submit failure"
        )
        # CAS: the failure verdict describes OUR attempt, which only stands while
        # the row is still the "accepted" one this scan wrote. If the API (an
        # operator reindex) moved the row in the meantime, that newer state wins
        # and this write is dropped with a log line - otherwise the stale
        # warnings_json copy here would erase the operator's reindex marker.
        await update_document_state(
            str(path),
            expect_status="accepted",
            sha256=digest,
            status="failed",
            validation_state="warn" if verdict.verdict == "warn" else "accept",
            error_stage="submit",
            error_code=error_code,
            error_message=error_message,
            error_detail=str(exc),
            last_error=str(exc),
            track_id=None,
            query_ready=False,
            content_hash=digest,
            detected_encoding=detected_encoding,
            byte_size=byte_size,
            ingested_at=None,
            warnings_json=merge_warning_metadata(
                warnings_json,
                duplicate_of=None,
                worker_updates=cleared_reindex_updates({
                    "dedupe_action": None,
                    "failure_class": "transient" if retryable else "terminal",
                    "retryable": retryable,
                    "retry_reason": retry_reason,
                    "submission_blocked": None,
                }),
            ),
        )
        return

    track_id = resp.get("track_id") or None
    if not track_id:
        # CAS for the same reason as the submit-failure write above.
        await update_document_state(
            str(path),
            expect_status="accepted",
            sha256=digest,
            status="failed",
            validation_state="warn" if verdict.verdict == "warn" else "accept",
            error_stage="submit",
            error_code="submit_missing_track_id",
            error_message="LightRAG submit response missing track_id; worker will retry",
            error_detail=json.dumps(resp, sort_keys=True),
            last_error="missing track_id",
            track_id=None,
            query_ready=False,
            content_hash=digest,
            detected_encoding=detected_encoding,
            byte_size=byte_size,
            ingested_at=None,
            warnings_json=merge_warning_metadata(
                warnings_json,
                duplicate_of=None,
                worker_updates=cleared_reindex_updates({
                    "dedupe_action": None,
                    "failure_class": "transient",
                    "retryable": True,
                    "retry_reason": retry_reason,
                    "submission_blocked": None,
                }),
            ),
        )
        return

    warnings_json = merge_warning_metadata(
        warnings_json,
        duplicate_of=None,
        worker_updates=cleared_reindex_updates({
            "dedupe_action": None,
            "duplicate_match_count": None,
            "duplicate_match_paths": None,
            "duplicate_status": None,
            "last_submitted_track_id": track_id,
            "last_polled_track_id": track_id,
            "retry_reason": retry_reason,
            "submission_blocked": None,
            "stale_track_id": None,
            "stale_track_marker": None,
            "stale_track_reason": None,
            "track_id_policy": None,
            "track_poll_payload": None,
        }),
    )
    # No CAS here on purpose: this is the write that records a live upstream
    # track. Nothing else can know the track_id yet (it exists only in this
    # local until this write), so no newer submission can be corrupted by it -
    # and dropping it would strand a LightRAG track with no row pointing at it,
    # which is worse than the stale-warning overwrite it does still carry
    # (warnings_json is rewritten from this snapshot; see hand-back).
    await upsert_document(
        document_id=str(uuid.uuid4()),
        path=str(path),
        source_type=source_type,
        company=company,
        company_source=existing.get("company_source") if existing else "unscoped",
        company_source_detail=existing.get("company_source_detail") if existing else None,
        filename=filename or path.name,
        original_filename=original_filename or path.name,
        submitted_source=submitted_source,
        sha256=digest,
        status="submitted",
        track_id=track_id,
        last_error=None,
        validation_state=verdict.verdict if verdict.verdict in ("accept", "warn") else "accept",
        error_stage="validation" if verdict.verdict == "warn" else None,
        error_code=verdict.meta.get("error_code") if verdict.verdict == "warn" else None,
        error_message=verdict.meta.get("error_message") if verdict.verdict == "warn" else None,
        error_detail=None,
        query_ready=False,
        content_hash=digest,
        detected_encoding=detected_encoding,
        byte_size=byte_size,
        warnings_json=warnings_json,
    )
    await update_document_state(str(path), retry_count=0)


async def poll_track(doc: dict[str, Any]) -> None:
    """Apply one LightRAG track poll to the row.

    ``doc`` is the snapshot the scan read before this HTTP call, so the row may
    have moved on by the time the result arrives. Every write-back here is
    compare-and-set on the track_id and status that snapshot carried: if the
    document was resubmitted meanwhile (new track_id) a result for the old
    track matches no row and is dropped with a log line, instead of overwriting
    the new submission with a stale verdict or ``track_id=None``. The same guard
    makes a replayed stale event a no-op rather than a second downgrade, and it
    does not touch retry bookkeeping.
    """
    track_id = doc.get("track_id")
    if not track_id:
        return
    warnings_json = doc.get("warnings_json")
    try:
        result = await client.get(f"/documents/track_status/{track_id}")
        docs = result.get("documents", [])
        statuses = {str(d.get("status", "")).upper() for d in docs if d.get("status")}
        if not docs:
            await update_document_state(
                doc["path"],
                expect_track_id=track_id,
                expect_status=doc.get("status"),
                status="failed",
                error_stage="track_poll",
                error_code="stale_track_id",
                error_message="LightRAG track_id no longer resolves; worker will resubmit",
                error_detail=f"Track {track_id} returned no documents",
                last_error="stale track_id",
                track_id=None,
                query_ready=False,
                ingested_at=None,
                warnings_json=merge_warning_metadata(
                    warnings_json,
                    worker_updates=stale_track_worker_updates(track_id, "empty_documents"),
                ),
            )
            return
        if not statuses:
            await update_document_state(
                doc["path"],
                expect_track_id=track_id,
                expect_status=doc.get("status"),
                status="failed",
                error_stage="track_poll",
                error_code="track_status_transient",
                error_message="Transient LightRAG track poll failure; worker will retry",
                error_detail=f"Track {track_id} returned documents without statuses",
                last_error="track status missing",
                query_ready=False,
                warnings_json=merge_warning_metadata(
                    warnings_json,
                    worker_updates={
                        "failure_class": "transient",
                        "retryable": True,
                        "retry_reason": "track_status_transient",
                        "last_polled_track_id": track_id,
                        "stale_track_id": None,
                        "stale_track_marker": None,
                        "stale_track_reason": None,
                        "track_id_policy": None,
                        "track_poll_payload": "missing_status",
                    },
                ),
            )
            return
        if "FAILED" in statuses:
            await update_document_state(
                doc["path"],
                expect_track_id=track_id,
                expect_status=doc.get("status"),
                status="failed",
                error_stage="track_poll",
                error_code="lightrag_processing_failed",
                error_message="LightRAG reported failure",
                error_detail=f"Track {track_id} reported FAILED",
                last_error="LightRAG reported failure",
                query_ready=False,
                warnings_json=merge_warning_metadata(
                    warnings_json,
                    worker_updates={
                        "failure_class": "terminal",
                        "last_polled_track_id": track_id,
                        "retryable": False,
                        "stale_track_id": None,
                        "stale_track_marker": None,
                        "stale_track_reason": None,
                        "track_id_policy": None,
                        "track_poll_payload": None,
                    },
                ),
            )
        elif "PROCESSED" in statuses:
            # Cross-company guard. Only rows that COMPANY_AWARE_DEDUPE released
            # past a SHA match in another company are checked; every other row
            # takes exactly the path it takes today. A deduplicated second submit
            # can report PROCESSED without ever tagging a chunk with our path, so
            # writing ingested/query_ready there would replace a visible
            # duplicate_content row with a healthy row that can never be cited.
            mismatch = cross_company_guard_mismatch(warnings_json, str(doc["path"]), docs)
            if mismatch is not None:
                await update_document_state(
                    doc["path"],
                    expect_track_id=track_id,
                    expect_status=doc.get("status"),
                    status="failed",
                    error_stage="track_poll",
                    error_code="cross_company_not_indexed",
                    error_message=(
                        "LightRAG reported the track processed but no indexed "
                        "document carries this path; the content is indexed under "
                        "another company's document"
                    ),
                    error_detail=json.dumps(mismatch, sort_keys=True),
                    last_error="cross-company content not indexed under this path",
                    query_ready=False,
                    ingested_at=None,
                    warnings_json=merge_warning_metadata(
                        warnings_json,
                        worker_updates={
                            "last_polled_track_id": track_id,
                            "last_track_status": "PROCESSED",
                            "cross_company_guard": "path_mismatch",
                            "failure_class": "terminal",
                            "retryable": False,
                            "stale_track_id": None,
                            "stale_track_marker": None,
                            "stale_track_reason": None,
                            "track_id_policy": None,
                            "track_poll_payload": "cross_company_path_mismatch",
                        },
                    ),
                )
                warn(
                    f"Track {track_id} processed without our path for {doc['path']}: "
                    f"indexed under {mismatch['suppressed_by_path']}"
                )
                return
            ingested_written = await update_document_state(
                doc["path"],
                expect_track_id=track_id,
                expect_status=doc.get("status"),
                status="ingested",
                error_stage=None,
                error_code=None,
                error_message=None,
                error_detail=None,
                last_error=None,
                query_ready=True,
                retry_count=0,
                ingested_at="datetime('now')",
                warnings_json=merge_warning_metadata(
                    warnings_json,
                    worker_updates={
                        "last_polled_track_id": track_id,
                        "last_track_status": "PROCESSED",
                        "cross_company_guard": None,
                        "cross_company_duplicate_path": None,
                        "cross_company_duplicate_company": None,
                        "stale_track_id": None,
                        "stale_track_marker": None,
                        "stale_track_reason": None,
                        "track_id_policy": None,
                        "track_poll_payload": None,
                    },
                ),
            )
            if ingested_written:
                # Final success is the trigger for the processed-folder move, and it is
                # deliberately on this side of the write: if the move fails the row is still
                # ingested and queryable, the file is still in the pending folder, and the next
                # run of scripts/move_processed.py can redo it. Moving BEFORE the write would
                # strand a row whose file had already left the scanned folder.
                await move_processed_file(doc)
                # GRAG-104: same trigger for the lexical index — the chunk store changed the
                # moment this row became ingested, and this is the only process that knows it.
                refresh_lexical_index(doc.get("path"))
        else:
            await update_document_state(
                doc["path"],
                expect_track_id=track_id,
                expect_status=doc.get("status"),
                status="processing",
                error_stage=None,
                error_code=None,
                error_message=None,
                error_detail=None,
                last_error=None,
                query_ready=False,
                warnings_json=merge_warning_metadata(
                    warnings_json,
                    worker_updates={
                        "last_polled_track_id": track_id,
                        "last_track_status": sorted(statuses),
                        "track_poll_payload": None,
                    },
                ),
            )
    except Exception as exc:
        status_code = response_status_code(exc)
        if status_code == 404:
            await update_document_state(
                doc["path"],
                expect_track_id=track_id,
                expect_status=doc.get("status"),
                status="failed",
                error_stage="track_poll",
                error_code="stale_track_id",
                error_message="LightRAG track_id no longer resolves; worker will resubmit",
                error_detail=str(exc),
                last_error=str(exc),
                track_id=None,
                query_ready=False,
                ingested_at=None,
                warnings_json=merge_warning_metadata(
                    warnings_json,
                    worker_updates=stale_track_worker_updates(track_id, "http_404"),
                ),
            )
        elif is_transient_exception(exc):
            await update_document_state(
                doc["path"],
                expect_track_id=track_id,
                expect_status=doc.get("status"),
                status="failed",
                error_stage="track_poll",
                error_code="track_status_transient",
                error_message="Transient LightRAG track poll failure; worker will retry",
                error_detail=str(exc),
                last_error=str(exc),
                query_ready=False,
                warnings_json=merge_warning_metadata(
                    warnings_json,
                    worker_updates={
                        "failure_class": "transient",
                        "last_polled_track_id": track_id,
                        "retryable": True,
                        "retry_reason": "track_status_transient",
                        "stale_track_id": None,
                        "stale_track_marker": None,
                        "stale_track_reason": None,
                        "track_id_policy": None,
                    },
                ),
            )
        else:
            await update_document_state(
                doc["path"],
                expect_track_id=track_id,
                expect_status=doc.get("status"),
                status="failed",
                error_stage="track_poll",
                error_code="track_status_failed",
                error_message="Failed to poll LightRAG track status",
                error_detail=str(exc),
                last_error=str(exc),
                query_ready=False,
                warnings_json=merge_warning_metadata(
                    warnings_json,
                    worker_updates={
                        "failure_class": "terminal",
                        "last_polled_track_id": track_id,
                        "retryable": False,
                        "stale_track_id": None,
                        "stale_track_marker": None,
                        "stale_track_reason": None,
                        "track_id_policy": None,
                    },
                ),
            )


def configured_processed_root() -> Path | None:
    """The processed folder, or None when it is configured somewhere it cannot live.

    A processed folder that IS a scanned folder, or contains one, would hide the pending files
    from the scan (the scan excludes it) - so ingestion would stop, silently, on a typo in .env.
    Treated as off for that scan and said out loud instead.
    """
    processed = processed_docs.processed_root()
    if processed is None:
        return None
    for base in (Path(settings.source_docs_dir), Path(settings.uploads_dir)):
        if processed == base or processed_docs.under_root(base, processed):
            warn(f"PROCESSED_DOCS_DIR={processed} is or contains the scanned folder {base}:"
                 " the processed folder is disabled for this scan")
            return None
    return processed


async def move_processed_file(doc: dict[str, Any]) -> dict[str, Any]:
    """Move a just-ingested file to the processed folder and record it on the row.

    A no-op when ``PROCESSED_DOCS_DIR`` is unset (the shipped default), and never raises:
    the document reached final success and that verdict is not revisited here. The row keeps
    ``path`` as its key and gains ``processed_path``, which is how a later reindex finds the
    bytes again. Idempotent: a row already pointing at a processed file reports
    ``already_in_place`` rather than copying anything.
    """
    dest_root = configured_processed_root()
    if dest_root is None:
        return {"status": "off", "destination": None, "reason": None}

    logical = Path(str(doc.get("path") or ""))
    if not logical.is_absolute() or not str(logical):
        return {"status": processed_docs.OUTSIDE_ROOT, "destination": None,
                "reason": "row path is not absolute"}
    root = scan_root_for(str(doc.get("source_type") or ""))
    row = await get_document_by_path(str(logical))
    read_path = None
    if row and row.get("processed_path"):
        read_path = Path(str(row["processed_path"]))

    report = processed_docs.move_into_processed(logical, root, dest_root, read_path=read_path)
    worker_updates: dict[str, Any] = {
        "processed_move": report["status"],
        "processed_move_reason": report["reason"],
        "processed_move_collision": report["collision"],
    }
    # Record the outcome either way: "why is this finished file still in source_docs?" is
    # otherwise unanswerable from the database. A failed move never clears an existing
    # processed_path - the file may well still be at it, and dropping the pointer would make an
    # ingestable document unfindable.
    updates: dict[str, Any] = {
        "warnings_json": merge_warning_metadata(
            (row or {}).get("warnings_json"),
            worker_updates=worker_updates,
        ),
    }
    if report["destination"] is not None:
        updates["processed_path"] = report["destination"]
    await update_document_state(str(logical), **updates)
    if report["collision"] == "collision_sha_suffix":
        warn(f"Processed folder already held {report['destination']}; kept both as "
             f"{Path(str(report['destination'])).name} for {logical}")
    if report["status"] not in (processed_docs.MOVED, processed_docs.ALREADY_IN_PLACE):
        warn(f"Not moved to the processed folder ({logical}): {report['status']}: "
             f"{report['reason']}")
    return report


async def handle_candidate(path: Path, source_type: str, root: Path,
                           *, read_path: Path | None = None,
                           image_budget: RunBudget | None = None) -> None:
    """One scanned file. ``path`` is the logical path (row key, upstream name);
    ``read_path`` is where its bytes are when that is not ``path`` - a document already moved
    to the processed folder and sent back to work by a reindex. Every state write below is
    keyed on ``path``; every read of bytes uses ``read_path or path``.
    """
    source_file = Path(read_path) if read_path is not None else path
    if should_skip_path(path, root, source_type):
        return

    if str(path).startswith("rejected/"):
        return

    existing = await get_document_by_path(str(path))
    if not existing:
        company, company_source, company_source_detail = infer_company_from_path(path, root, source_type)
        await upsert_document(
            document_id=str(uuid.uuid4()),
            path=str(path),
            source_type=source_type,
            company=company,
            company_source=company_source,
            company_source_detail=company_source_detail,
            filename=path.name,
            original_filename=path.name,
            sha256="pending",
            status="validating",
            track_id=None,
            validation_state="not_run",
            query_ready=False,
            byte_size=source_file.stat().st_size,
        )

    digest = sha256_of(source_file)
    existing = await get_document_by_path(str(path))
    if existing is None:
        return
    existing = await refresh_company_attribution(path, source_type, root, existing)

    status = existing.get("status")
    reindex_requested = is_reindex_requested(existing)
    current_sha256 = existing.get("sha256")
    same_content = current_sha256 == digest
    content_changed = current_sha256 not in {None, "", "pending", "error"} and current_sha256 != digest

    if same_content and status in TERMINAL_SUCCESS and not reindex_requested:
        return
    if same_content and status == "rejected" and not reindex_requested:
        return
    if same_content and existing.get("validation_state") == "auto_split" and not reindex_requested:
        return
    duplicate_row = bool(
        same_content
        and existing.get("error_code") == "duplicate_content"
        and not existing.get("track_id")
        and not reindex_requested
    )

    if content_changed:
        await update_document_state(
            str(path),
            sha256=digest,
            status="validating",
            error_stage=None,
            error_code=None,
            error_message=None,
            error_detail=None,
            last_error=None,
            track_id=None,
            query_ready=False,
            content_hash=digest,
            byte_size=source_file.stat().st_size,
            retry_count=0,
            ingested_at=None,
            warnings_json=merge_warning_metadata(
                existing.get("warnings_json"),
                duplicate_of=None,
                worker_updates={
                    "dedupe_action": None,
                    "duplicate_match_count": None,
                    "duplicate_match_paths": None,
                    "duplicate_status": None,
                    "previous_sha256": current_sha256,
                    "previous_track_id": existing.get("track_id"),
                    "retry_reason": "content_changed",
                    "stale_track_id": None,
                    "stale_track_marker": None,
                    "stale_track_reason": None,
                    "submission_blocked": None,
                    "track_id_policy": "replace_on_content_change",
                    "track_poll_payload": None,
                },
            ),
        )
        existing = await get_document_by_path(str(path)) or existing
        status = existing.get("status")
        reindex_requested = is_reindex_requested(existing)

    sha_matches = await get_documents_by_sha256(digest)
    duplicate_of = pick_duplicate_candidate(
        sha_matches, str(path), company=(existing or {}).get("company")
    )
    # The marker is what the company-blind picker WOULD have suppressed us by.
    # Only rows COMPANY_AWARE_DEDUPE released past another company's SHA match
    # carry it, and poll_track's file_path check runs for those rows and no
    # others - so the guard cannot touch ordinary ingestion.
    cross_company_match: dict[str, Any] | None = None
    if settings.company_aware_dedupe and duplicate_of is None:
        blind_match = pick_duplicate_candidate(sha_matches, str(path))
        if blind_match is not None:
            cross_company_match = {
                "path": blind_match.get("path"),
                "company": blind_match.get("company"),
            }
    if duplicate_of is not None:
        if duplicate_row and status == "skipped":
            # Already settled at the terminal status: no write, no re-pointing,
            # no submit. This is the idempotence the dedupe tests guard.
            return
        # Either this is a new duplicate, or it is a row the OLD build parked at
        # ``accepted`` (scan door) or left at ``pending`` (upload door, which
        # flags the duplicate but never submits it). Both get the terminal status
        # here, once.
        await mark_duplicate_candidate(path, digest, duplicate_of, existing, read_path=source_file)
        return

    orphaned_duplicate = False
    if duplicate_row:
        await update_document_state(
            str(path),
            sha256=digest,
            status="validating",
            error_stage=None,
            error_code=None,
            error_message=None,
            error_detail=None,
            last_error=None,
            track_id=None,
            query_ready=False,
            content_hash=digest,
            byte_size=source_file.stat().st_size,
            retry_count=0,
            ingested_at=None,
            warnings_json=merge_warning_metadata(
                existing.get("warnings_json"),
                duplicate_of=None,
                worker_updates=cleared_reindex_updates({
                    "dedupe_action": None,
                    "dedupe_basis": None,
                    "duplicate_match_count": None,
                    "duplicate_match_paths": None,
                    "duplicate_status": None,
                    "previous_duplicate_status": existing.get("status"),
                    "retry_reason": "duplicate_original_removed",
                    "stale_track_id": None,
                    "stale_track_marker": None,
                    "stale_track_reason": None,
                    "submission_blocked": None,
                    "track_id_policy": None,
                    "track_poll_payload": None,
                }),
            ),
        )
        existing = await get_document_by_path(str(path)) or existing
        status = existing.get("status")
        orphaned_duplicate = True

    if status in {"submitted", "processing"} and existing.get("track_id") and not reindex_requested:
        await poll_track(existing)
        refreshed = await get_document_by_path(str(path))
        if refreshed and refreshed.get("status") in TERMINAL_SUCCESS:
            return
        if refreshed and refreshed.get("status") in {"submitted", "processing"}:
            return
        existing = refreshed or existing
        status = existing.get("status")

    if status == "failed" and existing.get("track_id") and existing.get("error_code") == "track_status_transient" and not reindex_requested:
        await poll_track(existing)
        refreshed = await get_document_by_path(str(path))
        if refreshed and refreshed.get("status") in TERMINAL_SUCCESS:
            return
        if refreshed and refreshed.get("status") in {"submitted", "processing"}:
            return
        existing = refreshed or existing
        status = existing.get("status")

    if status == "failed" and not reindex_requested:
        if not is_retryable_failure(existing):
            return
        if int(existing.get("retry_count") or 0) >= settings.ingest_max_retries:
            return
        if existing.get("track_id") and existing.get("error_code") == "track_status_transient":
            # CAS: this retry counts only against the row this scan read. If a
            # newer submission or an operator reindex moved it on (new track_id,
            # different status), the retry belongs to a submission that no longer
            # exists and must not burn one of ingest_max_retries.
            await increment_retry(
                str(path),
                expect_track_id=existing.get("track_id"),
                expect_status=existing.get("status"),
            )
            return
        await increment_retry(
            str(path),
            expect_track_id=existing.get("track_id"),
            expect_status=existing.get("status"),
        )
        existing = await get_document_by_path(str(path)) or existing

    retry_reason = None
    if content_changed:
        retry_reason = "content_changed"
    elif reindex_requested:
        retry_reason = "operator_reindex"
    elif orphaned_duplicate:
        retry_reason = "duplicate_original_removed"
    elif status == "failed":
        retry_reason = str(existing.get("error_code") or "retry")

    await update_document_state(
        str(path),
        sha256=digest,
        status="accepted",
        query_ready=False,
        content_hash=digest,
        byte_size=source_file.stat().st_size,
        ingested_at=None,
        warnings_json=merge_warning_metadata(
            existing.get("warnings_json"),
            worker_updates=cleared_reindex_updates(cross_company_guard_updates(cross_company_match)),
        ),
    )
    await submit_file(path, source_type, digest, retry_reason=retry_reason,
                    read_path=source_file, image_budget=image_budget)


async def scan_once() -> None:
    processed = configured_processed_root()
    # One image budget per scan (IMAGE_MAX_IMAGES_PER_RUN across every document the
    # scan touches); 0 or empty means unlimited.
    image_budget = RunBudget(int(settings.image_max_images_per_run or 0) or None)
    for base, source_type in ((Path(settings.source_docs_dir), "filesystem"), (Path(settings.uploads_dir), "upload")):
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            # A processed folder configured INSIDE a scanned folder (the brief allows a
            # subfolder) must never be walked as pending material: the moved file would look
            # like a new document and be ingested a second time.
            if processed is not None and processed_docs.under_root(path, processed):
                continue
            # Before the unsupported-extension branch: a staged upload temp file
            # must produce no row at all, not a `rejected` one.
            if should_skip_path(path, base, source_type):
                continue
            # After it, on purpose: a skipped basename is a decision about a real
            # file, and it gets a row that says so. Before the SUPPORTED check so
            # a skipped name can never collect an `unsupported_extension` row
            # either, and before handle_candidate so it is never submitted.
            matched = skipped_basename_match(path)
            if matched is not None:
                await mark_skipped_by_name(path, base, source_type, matched)
                continue
            company, company_source, company_source_detail = infer_company_from_path(path, base, source_type)
            if path.suffix.lower() not in SUPPORTED and not (
                    settings.image_ingest_enabled
                    and path.suffix.lower() in IMAGE_EXTENSIONS):
                await upsert_document(
                    document_id=str(uuid.uuid4()),
                    path=str(path),
                    source_type=source_type,
                    company=company,
                    company_source=company_source,
                    company_source_detail=company_source_detail,
                    filename=path.name,
                    original_filename=path.name,
                    sha256="pending",
                    status="rejected",
                    track_id=None,
                    validation_state="reject",
                    error_stage="validation",
                    error_code="unsupported_extension",
                    error_message="File extension is not supported",
                    error_detail=None,
                    query_ready=False,
                )
                continue
            try:
                await handle_candidate(path, source_type, base, image_budget=image_budget)
            except Exception as exc:
                existing = await get_document_by_path(str(path))
                if existing:
                    await update_document_state(
                        str(path),
                        status="failed",
                        error_stage="submit",
                        error_code="ingest_execution_failed",
                        error_message="Worker failed while handling candidate",
                        error_detail=str(exc),
                        last_error=str(exc),
                        query_ready=False,
                        warnings_json=merge_warning_metadata(
                            existing.get("warnings_json"),
                            worker_updates={
                                "failure_class": "transient",
                                "retryable": True,
                            },
                        ),
                    )
                else:
                    await upsert_document(
                        document_id=str(uuid.uuid4()),
                        path=str(path),
                        source_type=source_type,
                        company=company,
                        company_source=company_source,
                        company_source_detail=company_source_detail,
                        filename=path.name,
                        original_filename=path.name,
                        sha256="error",
                        status="failed",
                        track_id=None,
                        validation_state="not_run",
                        error_stage="submit",
                        error_code="ingest_execution_failed",
                        error_message="Worker failed while handling candidate",
                        error_detail=str(exc),
                        query_ready=False,
                        last_error=str(exc),
                        warnings_json=merge_warning_metadata(
                            None,
                            worker_updates={
                                "failure_class": "transient",
                                "retryable": True,
                            },
                        ),
                    )

    if processed is not None:
        await scan_processed_once(processed)


async def resolve_processed_file(path: Path, processed: Path) -> dict[str, Any] | None:
    """The state row a file in the processed folder belongs to, or None.

    Two keys, in order of trust: the row that recorded this exact destination
    (``processed_path``), then the row whose LOGICAL path this relative path would have come
    from - which is what makes a move whose row write was lost self-healing, and what lets a
    collision-suffixed archive copy be recognised as not-source-material instead of guessing.
    """
    row = await get_document_by_processed_path(str(path))
    if row is not None:
        return row
    relative = processed_docs.relative_under(path, processed)
    if relative is None:
        return None
    for source_type in ("filesystem", "upload"):
        row = await get_document_by_path(str(scan_root_for(source_type) / relative))
        if row is not None:
            return row
    return None


async def scan_processed_once(processed: Path) -> None:
    image_budget = RunBudget(int(settings.image_max_images_per_run or 0) or None)
    """Second pass: files already moved, and the rows that still need work on them.

    This pass never creates a row. A file here belongs to a row that is already ``ingested``;
    the only reasons it can need the scan again are an operator reindex (the row went to
    ``pending`` with a reindex marker, and there is no file left in the pending folder to
    trigger the ordinary pass) or content that changed under the processed copy. Anything with
    no row is not source material - a hand-dropped file, or the archive copy a destination
    collision kept - and is counted and left alone rather than ingested.

    A row whose file is ALSO back in the pending folder is left to the ordinary pass: handling
    both copies in one scan would re-submit the old bytes after the new ones.
    """
    if not processed.exists():
        return
    unmapped = 0
    for path in processed.rglob("*"):
        if not path.is_file():
            continue
        if should_skip_path(path, processed, "filesystem"):
            continue
        row = await resolve_processed_file(path, processed)
        if row is None:
            unmapped += 1
            continue
        logical = Path(str(row.get("path") or ""))
        if logical.exists():
            continue
        source_type = str(row.get("source_type") or "filesystem")
        try:
            await handle_candidate(logical, source_type, scan_root_for(source_type),
                           read_path=path, image_budget=image_budget)
        except Exception as exc:
            # The row exists by construction here, so this reports against it; it never
            # invents one.
            existing = await get_document_by_path(str(logical))
            if existing is None:
                continue
            await update_document_state(
                str(logical),
                status="failed",
                error_stage="submit",
                error_code="ingest_execution_failed",
                error_message="Worker failed while handling candidate",
                error_detail=str(exc),
                last_error=str(exc),
                query_ready=False,
                warnings_json=merge_warning_metadata(
                    existing.get("warnings_json"),
                    worker_updates={"failure_class": "transient", "retryable": True},
                ),
            )
    if unmapped:
        warn(f"{processed}: {unmapped} file(s) with no state row are not ingested from the "
             "processed folder; put pending files in the source folder")


async def main() -> None:
    await init_db()
    while True:
        await scan_once()
        await asyncio.sleep(settings.ingest_scan_interval_seconds)


if __name__ == "__main__":
    asyncio.run(main())
