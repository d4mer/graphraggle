from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

import aiofiles
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import StreamingResponse

from . import grounding
from .auth import require_bearer, require_gate_token
from . import document_identity
from .config import settings
from .generation import generate_document
from .lightrag_client import client
from .models import (
    Envelope,
    GenerateDocumentRequest,
    QueryRequest,
    ReindexRequest,
    RerankGateRequest,
)
from .multi_query import (
    build_multi_query_metadata,
    generate_rewrites_via_bypass,
    has_weak_answer_signal,
    merge_and_dedupe_citations,
    parse_keywords_csv,
    should_trigger_multi_query,
)
from .graphrag import (
    build_graph_metadata,
    compute_adaptive_hops,
    expand_graph_neighbors,
    extract_entities_via_llm,
    filter_graph_neighbors_for_query,
    merge_graph_expansion,
)
from .graph_native import build_graph_native_metadata, fetch_graph_native_evidence
from .graph_fusion import fuse_graph_and_vector_evidence
from .graph_synthesis import is_graph_synthesis_answer_usable, synthesize_graph_aware_answer
from .observability import (
    StageTimer,
    emit_bridge_log,
    emit_openai_bridge_log,
    emit_query_log,
    is_canned_failure,
    new_request_id,
    start_bridge_log,
)
from .keywords import (
    KeywordResult,
    attach_keywords,
    extract_keywords,
    is_infrastructure_failure,
    mode_uses_keyword_extraction,
    prepare_keywords,
)
from .openai_bridge import (
    OPENAI_BRIDGE_MODEL,
    chat_completion_body,
    chat_completion_chunk,
    citation_annotations,
    new_completion_id,
    openai_models_payload,
    openai_request_invalid_reason,
    sse_event,
)
from .rewrite import RewriteResult, rewrite_query
from . import lexical as lexical_leg
from .rerank import rerank_citations, truncate_citations
from .rerank_gate import GateSettings, RerankGate
from .company_scope import detect_companies, parse_alias_map, validate_aliases
from .scoped_pass import (ScopedPass, company_scoped_pass,
                          no_scoped_material_message)
from . import image_citations
from .citation_text import citation_content
from .state_store import (
    build_company_attribution,
    derive_readiness,
    get_documents_by_paths,
    list_distinct_companies,
    get_documents_by_sha256,
    get_summary,
    init_db,
    list_documents,
    normalize_company,
    select_documents_for_reindex,
    update_document_state,
    upsert_document,
)
from .validation import validate_upload
from .worker import pick_duplicate_candidate

app = FastAPI(title="RAG Gateway", version="0.1.0")

FILENAME_SANITIZE_RE = re.compile(r"[^A-Za-z0-9._-]+")
TRANSCRIPT_QUERY_KEYWORDS = ("transcript", "workshop", "speaker", "meeting minutes", "recording")
GRAPH_QUERY_KEYWORDS = (
    "process",
    "shipment",
    "code orange",
    "ecommit",
    "firm horizon",
    "dashboard",
    "exception",
    "logistics",
    "cmo",
    "consolidation",
    "transport",
    "freight",
    "policy",
)
WEAK_ANSWER_MARKERS = ("not enough information", "do not have enough information")
OLLAMA_BRIDGE_MODEL = "lightrag:latest"
# Marker separating an answer body from the appended Sources block. Defined
# once; used by build_sources_block and by history extraction so prior-turn
# Sources blocks are stripped before being sent back upstream.
SOURCES_MARKER = "\n\n---\n\n**Sources**\n\n"
OPENWEBUI_TASK_PREFIX = "### Task:"
# Honest failure (issue-08 keyword fix): shown only when the keyword step fell
# back AND retrieval still produced the canned no-context answer (or nothing).
# A request whose keywords came from the LLM never sees this message.
KEYWORD_HONEST_FAILURE_MESSAGE = (
    "I couldn't retrieve context for that question (the keyword step failed). "
    "Please try rephrasing or ask again."
)

# Visible infrastructure failure (2026-12-15). Between 04:33 and 05:42 CET the production
# answer LLM returned HTTP 409 "unavailable after a previous load failure", and for ~35
# minutes every OpenWebUI answer was LightRAG's 40-character no-context literal at HTTP 200
# with reference_count=0 — indistinguishable from "nothing relevant in the corpus", and
# nobody noticed. One fixed sentence, no internals: the user needs to know the question was
# not answered and that waiting helps. Diagnostics stay in the log line
# (`llm_unavailable`, `failure_stage`, `keyword_failure_reasons`).
ANSWER_SERVICE_UNAVAILABLE_MESSAGE = (
    "The answer service is unavailable right now, so this question was not answered. "
    "Please try again in a few minutes."
)

# Recognized reasoning boundary pairs (opening, closing). Built by
# concatenation so the literal ChatML control tokens do not appear verbatim
# in this source file. The strip rule is strict: a region is removed ONLY
# when a complete, recognized pair is present. An isolated opening marker
# with no matching close is left alone — guessing where reasoning ends
# risks cutting real answer text.
_REASONING_OPEN = "<" + "think" + ">"
_REASONING_CLOSE = "<" + "/think" + ">"
REASONING_BOUNDARY_PAIRS: tuple[tuple[str, str], ...] = (
    (_REASONING_OPEN, _REASONING_CLOSE),
)
MAX_HISTORY_MESSAGE_CHARS = 2000


def normalize_ollama_stream_response(raw_body: bytes, *, response_key: str) -> bytes:
    text = raw_body.decode("utf-8", errors="replace")
    chunks: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            return raw_body
        if isinstance(parsed, dict):
            chunks.append(parsed)
    if not chunks:
        return raw_body

    final_chunk = dict(chunks[-1])
    aggregated = ""
    if response_key == "message":
        for chunk in chunks:
            message = chunk.get("message")
            if isinstance(message, dict):
                aggregated += str(message.get("content", ""))
        final_message = dict(final_chunk.get("message") or {})
        final_message["content"] = aggregated
        final_chunk["message"] = final_message
    else:
        for chunk in chunks:
            aggregated += str(chunk.get(response_key, ""))
        final_chunk[response_key] = aggregated
    final_chunk["done"] = True
    return (json.dumps(final_chunk) + "\n").encode("utf-8")


def request_wants_stream(raw_body: bytes) -> bool:
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception:
        return False
    return bool(payload.get("stream")) if isinstance(payload, dict) else False


def parse_json_body(raw_body: bytes) -> dict[str, Any] | None:
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def extract_ollama_prompt(payload: dict[str, Any]) -> str:
    prompt = payload.get("prompt")
    if isinstance(prompt, str) and prompt.strip():
        return prompt.strip()

    messages = payload.get("messages")
    if isinstance(messages, list):
        for message in reversed(messages):
            if not isinstance(message, dict):
                continue
            if message.get("role") != "user":
                continue
            content = message.get("content")
            if isinstance(content, str) and content.strip():
                return content.strip()
    return ""


async def annotate_citations_with_document_notes(
        citations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """IMG-09 document-level notes for paths whose references carry only file paths
    (the streamed bridge path): join the citation path to the state row and say, from
    the IMG-08 counters, that its stored text contains image blocks. Exact-path join
    only — a path the store does not know gets NO note (we never claim image text we
    cannot attribute). Chunk-position notes are impossible here: the streamed
    references payload carries no chunk text (GRAG-100 investigation).
    """
    if not settings.image_citation_notes_enabled or not citations:
        return citations
    paths = [extract_citation_path(c) or "" for c in citations if isinstance(c, dict)]
    rows = await get_documents_by_paths([p for p in paths if p])
    by_path = {row.get("path"): row for row in rows if isinstance(row, dict)}
    return [image_citations.annotate_from_document(
        citation, by_path.get(extract_citation_path(citation) or ""))
        for citation in citations]


def build_sources_block(citations: list[dict[str, Any]]) -> str:
    """Render citations as a markdown Sources block for the OpenWebUI bridge.

    The bridge returns a plain string, so citations are appended to the answer
    body. Returns "" when there is nothing to show.
    """
    seen: set[str] = set()
    lines: list[str] = []
    for citation in citations:
        if not isinstance(citation, dict):
            continue
        path = extract_citation_path(citation)
        if not path:
            continue
        label = path.rsplit("/", 1)[-1]
        if label in seen:
            continue
        seen.add(label)
        company = citation.get("company")
        suffix = f" — {company}" if isinstance(company, str) and company.strip() else ""
        # IMG-09: where the flag attached image evidence, say so on the line. The field
        # only ever exists with IMAGE_CITATION_NOTES_ENABLED on, so flag-off output is
        # byte-identical without the builder needing to know about the setting.
        suffix += image_citations.note_text(citation.get("image_source"))
        lines.append(f"{len(lines) + 1}. {label}{suffix}")
    if not lines:
        return ""
    return SOURCES_MARKER + "\n".join(lines)


# ── Direct LightRAG bridge (production hot-patch, now settings-driven) ───
# Production has run this variant of the bridge since a direct hot-patch; it
# was imported verbatim in the previous commit. Its parameters are now
# settings, with defaults equal to the hot-patch values so the deployed
# payload is byte-for-byte what production sends today, plus three opt-out
# additions: task short-circuit (GRAG-12), conversation history (GRAG-11),
# and an appended Sources block. Each is behind its own setting.

def build_ollama_bridge_query_payload(prompt: str, history: list[dict[str, str]] | None = None) -> dict[str, Any]:
    return {
        "query": prompt,
        "mode": "mix",
        "top_k": settings.bridge_top_k,
        "chunk_top_k": settings.bridge_chunk_top_k,
        "max_entity_tokens": settings.bridge_max_entity_tokens,
        "max_relation_tokens": settings.bridge_max_relation_tokens,
        "max_total_tokens": settings.bridge_max_total_tokens,
        "response_type": "Multiple Paragraphs",
        "only_need_context": False,
        "only_need_prompt": False,
        "stream": True,
        # Filled from prior Open WebUI turns when BRIDGE_HISTORY_TURNS > 0.
        # LightRAG sends history to the LLM only; it does not affect retrieval.
        "conversation_history": history or [],
        "user_prompt": "",
        "enable_rerank": settings.bridge_enable_rerank,
        "include_references": True,
        "include_chunk_content": False,
    }


def strip_reasoning_regions(text: str) -> str:
    """Remove complete reasoning regions from aggregated stream text.

    Only removes a span delimited by a complete, recognized boundary pair
    (see REASONING_BOUNDARY_PAIRS). Orphan markers are left untouched: an
    isolated opening marker is not sufficient evidence of a reasoning
    region, and stripping from it could delete real answer text.
    """
    changed = True
    while changed:
        changed = False
        for open_marker, close_marker in REASONING_BOUNDARY_PAIRS:
            start = text.find(open_marker)
            if start == -1:
                continue
            end = text.find(close_marker, start + len(open_marker))
            if end == -1:
                continue
            text = text[:start] + text[end + len(close_marker):]
            changed = True
            break
    # only trim outer whitespace the markers themselves introduced
    return text.strip()


def aggregate_stream_response_text(raw_body: bytes) -> str:
    """Join the ``response`` chunks of a /query/stream NDJSON body, unstripped."""
    text = raw_body.decode("utf-8", errors="replace")
    parts: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            chunk = parsed.get("response")
            if isinstance(chunk, str):
                parts.append(chunk)
    return "".join(parts).strip()


def extract_stream_response_parts(raw_body: bytes) -> tuple[str, str]:
    """Return (aggregated text, text after the reasoning strip).

    When BRIDGE_STRIP_REASONING is off both values are identical, so the
    observability layer can report reasoning_chars_removed as 0.
    """
    raw_text = aggregate_stream_response_text(raw_body)
    if settings.bridge_strip_reasoning:
        return raw_text, strip_reasoning_regions(raw_text)
    return raw_text, raw_text


def extract_stream_response_text(raw_body: bytes) -> str:
    return extract_stream_response_parts(raw_body)[1]


def extract_stream_references(raw_body: bytes) -> list[dict[str, Any]]:
    """Pull the references list from a /query/stream NDJSON body.

    LightRAG emits references once, as the first line, when
    include_references=True. Returns [] when absent or malformed.
    """
    text = raw_body.decode("utf-8", errors="replace")
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and isinstance(parsed.get("references"), list):
            return [r for r in parsed["references"] if isinstance(r, dict)]
    return []


def is_openwebui_task_prompt(prompt: str) -> bool:
    """True only for OpenWebUI task prompts, which begin with '### Task:'."""
    return prompt.lstrip().startswith(OPENWEBUI_TASK_PREFIX)


# Inserted between the kept head and tail of a capped task prompt.
TASK_PROMPT_TRUNCATION_MARKER = "\n[...truncated...]\n"


def cap_task_prompt(prompt: str, max_chars: int) -> str:
    """Shorten an OpenWebUI task prompt to at most ``max_chars`` (pure, no I/O).

    A task prompt embeds the whole chat, and it goes upstream in mode=bypass
    where no retrieval truncation runs, so the only bound is this one. The task
    header and instructions sit at the start while the most recent chat turns
    and the closing instruction sit at the end, so the budget is split 25% head
    / 75% tail joined by a marker line. ``max_chars <= 0`` disables capping and
    a prompt already within budget is returned unchanged. The result is never
    longer than ``max_chars``.
    """
    if max_chars <= 0 or len(prompt) <= max_chars:
        return prompt
    head_len = max_chars // 4
    tail_len = max_chars - head_len - len(TASK_PROMPT_TRUNCATION_MARKER)
    if tail_len <= 0:
        # Budget too small to hold both parts plus the marker: hard cut.
        return prompt[:max_chars]
    return prompt[:head_len] + TASK_PROMPT_TRUNCATION_MARKER + prompt[-tail_len:]


def extract_ollama_history(payload: dict[str, Any], turns: int) -> list[dict[str, str]]:
    """Previous user/assistant turns for LightRAG conversation_history.

    Excludes the final user message (used as the prompt), drops system
    messages and empty/non-string content, keeps the most recent turns*2
    messages, strips appended Sources blocks from assistant turns, and caps
    each message at MAX_HISTORY_MESSAGE_CHARS.
    """
    if turns <= 0:
        return []
    messages = payload.get("messages")
    if not isinstance(messages, list):
        return []
    # Drop the final user message that extract_ollama_prompt used as the prompt.
    trimmed = list(messages)
    for i in range(len(trimmed) - 1, -1, -1):
        msg = trimmed[i]
        if isinstance(msg, dict) and msg.get("role") == "user" and isinstance(msg.get("content"), str) and msg["content"].strip():
            del trimmed[i]
            break
    history: list[dict[str, str]] = []
    for msg in trimmed:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        if role not in ("user", "assistant"):
            continue
        if not isinstance(content, str) or not content.strip():
            continue
        if SOURCES_MARKER in content:
            content = content.split(SOURCES_MARKER, 1)[0]
        content = content[:MAX_HISTORY_MESSAGE_CHARS]
        if not content.strip():
            continue
        history.append({"role": role, "content": content})
    return history[-(turns * 2):]


def _safe_emit_bridge(log_fields: dict[str, Any], **kwargs: Any) -> None:
    """Emit a bridge log line, swallowing any logging failure.

    GRAG-14 requirement: logging must never break a query. emit_bridge_log
    already guards internally; this second guard covers a patched or broken
    emit itself.
    """
    try:
        emit_bridge_log(log_fields, **kwargs)
    except Exception:
        pass


def _keyword_log_fields(kw: Any, kw_step_ms: int) -> dict[str, Any]:
    """Keyword-step observability for the bridge log line (issue-08 fix).

    Counts and enum strings only - keyword lists are query-text derivatives
    and are never logged.
    """
    if kw is None:
        return {
            "keyword_source": "off",
            "keyword_attempts": 0,
            "keyword_failure_reasons": [],
            "keyword_hl_count": 0,
            "keyword_ll_count": 0,
            "keyword_step_ms": 0,
            "keyword_seeded": False,
        }
    return {
        "keyword_source": kw.source,
        "keyword_attempts": kw.attempts,
        "keyword_failure_reasons": list(kw.failure_reasons),
        "keyword_hl_count": len(kw.hl),
        "keyword_ll_count": len(kw.ll),
        "keyword_step_ms": kw_step_ms,
        "keyword_seeded": bool(kw.seeded),
    }


def _keyword_infra_failure(kw: Any) -> bool:
    """True when the gateway's keyword step exhausted every attempt on an outage.

    Deliberately narrow, because this drives a user-visible claim:

    * `source == "fallback"` means every attempt failed, so a single bad completion that a
      retry recovered is not it;
    * `is_infrastructure_failure` means at least one failure was http_error/timeout — a
      409 storm or a dead model endpoint, not a model that answered badly;
    * `both_lists_empty`/`empty_text` are not in that set at all, so a content-free prompt
      like "say hello" stays exactly as silent as it is today.
    """
    return (kw is not None and getattr(kw, "source", None) == "fallback"
            and is_infrastructure_failure(getattr(kw, "failure_reasons", [])))


def _lexical_log_fields(outcome: Any) -> dict[str, Any]:
    """GRAG-104 lexical-leg observability for the bridge log line: counts and one enum only.

    With the flag off this returns the all-defaults block (lexical_enabled=false), so every
    bridge line carries the fields and a run can tell "flag off" from "flag on, fell back"
    without any new logging shape. Chunk text, chunk ids and query text are never logged.
    """
    fields = lexical_leg.default_fields()
    if outcome is not None:
        fields.update(getattr(outcome, "fields", {}) or {})
    return fields


def _rewrite_log_fields(rw: Any, rw_step_ms: int) -> dict[str, Any]:
    """Rewrite-step observability for the bridge log line (GRAG-41).

    Counts, enum strings and a length ratio only - the rewritten query,
    the conversation and the prompt are never logged.
    """
    if rw is None:
        return {
            "rewrite_source": "off",
            "rewrite_attempts": 0,
            "rewrite_failure_reasons": [],
            "rewrite_step_ms": 0,
            "rewrite_len_ratio": None,
            "rewrite_changed": False,
        }
    return {
        "rewrite_source": rw.source,
        "rewrite_attempts": rw.attempts,
        "rewrite_failure_reasons": list(rw.failure_reasons),
        "rewrite_step_ms": rw_step_ms,
        "rewrite_len_ratio": rw.length_ratio,
        "rewrite_changed": rw.source == "rewritten",
    }


async def answer_ollama_bridge_direct(payload: dict[str, Any], request_id: str | None = None,
                                     citation_sink: list[dict[str, Any]] | None = None) -> str:
    prompt = extract_ollama_prompt(payload)
    if not prompt.strip():
        return ""

    request_id = request_id or new_request_id()

    # Task short-circuit (GRAG-12): one bypass call, no retrieval pipeline.
    # A task prompt embeds the chat history OpenWebUI wants summarised, so
    # no conversation history is extracted or attached here. A failing
    # bypass call returns "" and must never fall through to retrieval.
    if settings.bridge_task_shortcircuit and is_openwebui_task_prompt(prompt):
        # packet-24: bound the forwarded prompt. The log keeps the ORIGINAL
        # prompt for prompt_sha256 (same identity as before) and records both
        # lengths so the cap's effect is visible without logging any text.
        forwarded_prompt = cap_task_prompt(prompt, settings.bridge_task_max_chars)
        log_fields = start_bridge_log(
            request_id,
            prompt=prompt,
            task_prompt=True,
            history_count=0,
            payload_params={"mode": "bypass", "include_references": False},
            forwarded_chars=len(forwarded_prompt),
        )
        try:
            resp = await client.proxy(
                "POST",
                "/query/stream",
                body=json.dumps({
                    "query": forwarded_prompt,
                    "mode": "bypass",
                    "stream": True,
                    "include_references": False,
                }).encode("utf-8"),
                content_type="application/json",
            )
        except Exception as exc:
            _safe_emit_bridge(log_fields, exception=exc)
            return ""
        raw_text, stripped = extract_stream_response_parts(resp.content)
        answer = stripped
        _safe_emit_bridge(
            log_fields,
            status=getattr(resp, "status_code", None),
            answer_chars_raw=len(raw_text),
            reasoning_chars_removed=max(0, len(raw_text) - len(stripped)),
            answer_chars_final=len(answer),
            answer_words_final=len(answer.split()),
            reference_count=0,
            canned_failure=is_canned_failure(answer),
            **_keyword_log_fields(None, 0),
            **_rewrite_log_fields(None, 0),
        )
        return answer

    history = extract_ollama_history(payload, settings.bridge_history_turns)

    # GRAG-41: rewrite a context-dependent follow-up into one standalone
    # question before the keyword step, so retrieval runs on a self-contained
    # query (LightRAG uses history only when writing the answer, never when
    # retrieving). The rewrite call goes only to the local model. Any
    # failure keeps today's behaviour (retrieve on the literal message):
    # the bridge must never become less available. Task prompts never
    # reach here.
    rw = None
    rw_step_ms = 0
    retrieval_query = prompt
    if settings.bridge_rewrite_enabled:
        rw_t0 = time.perf_counter()
        try:
            rw = await rewrite_query(prompt, payload.get("messages"))
        except Exception:
            # rewrite_query is designed never to raise; last resort.
            rw = RewriteResult(prompt, "error", 0, ["unexpected_error"])
        rw_step_ms = int(round((time.perf_counter() - rw_t0) * 1000))
        if rw.source == "rewritten":
            retrieval_query = rw.query
    bridge_payload = build_ollama_bridge_query_payload(retrieval_query, history)
    if rw is not None and rw.source == "rewritten":
        # A0 decision (operate.py:4712 `user_query = query`; the only other
        # slot in the rag_response template is the "Additional Instructions"
        # {user_prompt} placeholder, prompt.py:380): the rewritten text must
        # be the retrieval query, and the user's actual wording rides along
        # in user_prompt so the answer step still sees what the user typed.
        bridge_payload["user_prompt"] = prompt

    # Issue-08 keyword fix: the bridge produces validated keywords itself and
    # passes them upstream, so LightRAG skips its fragile own extraction
    # (operate.py ~4865-4866). Task prompts never reach here. The step must
    # never make the bridge less available: any unexpected error falls back to
    # today's behaviour (no supplied keywords).
    kw = None
    kw_step_ms = 0
    if settings.bridge_keyword_supply:
        kw_t0 = time.perf_counter()
        try:
            kw = await extract_keywords(retrieval_query)
        except Exception:
            # extract_keywords is designed never to raise; this is a last
            # resort: log the failure (keyword_source=error) and send the
            # request without supplied keywords - today's behaviour.
            kw = KeywordResult([], [], "error", 0, ["unexpected_error"])
        kw_step_ms = int(round((time.perf_counter() - kw_t0) * 1000))
        # attach_keywords is the same rule the /query door uses (2026-12-03): one
        # place decides what is usable, and a result whose lists are both empty
        # cannot get here because extract_keywords seeds the query into ll.
        attach_keywords(bridge_payload, kw)

    log_fields = start_bridge_log(
        request_id,
        prompt=prompt,
        task_prompt=False,
        history_count=len(history),
        payload_params=bridge_payload,
    )
    kw_log = _keyword_log_fields(kw, kw_step_ms)
    rw_log = _rewrite_log_fields(rw, rw_step_ms)

    # GL-10 part 3 on the path the operator actually uses. With COMPANY_SCOPE_ENFORCEMENT=retrieval
    # and a company named, the bridge stops streaming: retrieve with chunk content, keep only the
    # named companies' documents, answer from those. The trade (a second model call, no token
    # stream) is written out in app/scoped_pass.py, and it is why the setting defaults to
    # `citations` and this branch does not run by default.
    if settings.company_from_question and settings.company_scope_enforcement == "retrieval":
        company_meta = await resolve_company_scope(retrieval_query, None)
        log_fields["company_scope"] = company_meta
        if company_meta["company_mode"] != "unscoped":
            scoped_base = {key: value for key, value in bridge_payload.items()
                           if key not in ("query", "stream", "include_references",
                                          "include_chunk_content", "response_type")}
            scoped = await company_scoped_pass(
                retrieval_query, list(company_meta["companies"]),
                payload_base=scoped_base, client=client)
            if not scoped.used and scoped.meta:
                # Both retrieval routes were rejected: this request continues on the stream (the
                # citations-only behaviour) and the log records that strict scoping did not run.
                log_fields["scoped_pass"] = scoped.meta
            if scoped.used:
                citations, _bridge_scope = await scope_query_citations(
                    scoped.citations, requested_company=None,
                    allowed_companies=list(company_meta["companies"]))
                if settings.image_citation_notes_enabled:
                    # This path holds the chunk text (it built the answer from it): the
                    # strong annotation — positions parsed from the markers themselves.
                    citations = [image_citations.annotate_from_chunk(
                        citation, citation_content(citation)) for citation in citations]
                answer = scoped.answer
                if citation_sink is not None:
                    citation_sink.extend(citations)
                if settings.bridge_sources_enabled:
                    answer += build_sources_block(citations)
                log_fields["scoped_pass"] = scoped.meta
                _safe_emit_bridge(
                    log_fields, status="scoped_pass", answer_chars_raw=0,
                    reasoning_chars_removed=0, answer_chars_final=len(answer),
                    answer_words_final=len(answer.split()), reference_count=len(citations),
                    canned_failure=False,
                    honest_failure=scoped.meta.get("declined_reason") is not None,
                    empty_retries_used=0, **kw_log, **rw_log)
                return answer

    empty_retries_used = 0

    # ── GRAG-104: the lexical (BM25) leg, OFF by default ─────────────────────
    # With BRIDGE_LEXICAL_ENABLED on, the question gets a second candidate source before
    # generation: BM25 over the gateway's FTS5 index of LightRAG's own chunks, fused by RRF
    # with the dense pool from the retrieval-only /query/data, answered by the gateway's
    # existing bypass-generation pattern. One generation either way — the streamed call below
    # is REPLACED, never doubled. Any failure in that leg is a logged fallback: the request
    # then continues on exactly the path it was on a second ago. The two skip reasons the
    # caller owns: a keyword-step outage belongs to the 2026-12-15 outage handling below, and
    # a company-scoped request belongs to the scoping rules; neither gets a third path here.
    lex_outcome = None
    if settings.bridge_lexical_enabled:
        if _keyword_infra_failure(kw):
            lex_outcome = lexical_leg.LexicalOutcome(
                fields={**lexical_leg.default_fields(True), "lexical_fallback": "keyword_outage"})
        elif settings.company_from_question:
            lex_outcome = lexical_leg.LexicalOutcome(
                fields={**lexical_leg.default_fields(True),
                        "lexical_fallback": "company_scoping_active"})
        else:
            lex_outcome = await lexical_leg.run_lexical_pass(
                retrieval_query, bridge_payload, client, weak_markers=WEAK_ANSWER_MARKERS)
        lex_log = _lexical_log_fields(lex_outcome)
        if lex_outcome.answer:
            citations = lex_outcome.citations
            if citation_sink is not None:
                # The citations exactly as the Sources block sees them, for the OpenAI door's
                # annotations — same contract as the normal path's sink.
                citation_sink.extend(citations)
            answer = lex_outcome.answer
            if settings.bridge_sources_enabled:
                answer += build_sources_block(citations)
            _safe_emit_bridge(
                log_fields, status="lexical_pass", answer_chars_raw=len(lex_outcome.answer),
                reasoning_chars_removed=0, answer_chars_final=len(answer),
                answer_words_final=len(answer.split()), reference_count=len(citations),
                image_cited=image_citations.count_annotated(citations),
                canned_failure=False, empty_retries_used=0,
                **kw_log, **rw_log, **lex_log)
            return answer
    else:
        lex_log = _lexical_log_fields(None)

    try:
        resp = await client.proxy(
            "POST",
            "/query/stream",
            body=json.dumps(bridge_payload).encode("utf-8"),
            content_type="application/json",
        )
    except Exception as exc:
        # The answer/answer-generation call itself failed — LightRAG raises for any 4xx/5xx
        # from its own LLM (which is exactly what a 409 from oMLX looks like). Since
        # 2026-12-15 the user is told so instead of receiving a blank reply, and the log
        # says why: `failure_stage="answer"` plus the exception class.
        # A raised request is never retried - only a 200 with no answer text.
        _safe_emit_bridge(log_fields, exception=exc, empty_retries_used=empty_retries_used,
                          llm_unavailable=True, failure_stage="answer",
                          **kw_log, **rw_log, **lex_log)
        return ANSWER_SERVICE_UNAVAILABLE_MESSAGE
    raw_text, stripped = extract_stream_response_parts(resp.content)
    # oMLX on the production host sometimes ends the answer stream early:
    # HTTP 200, zero answer words (seen once in 40 requests, after 641 s), and
    # OpenWebUI shows a blank reply. A second attempt with the identical
    # payload almost always completes (the re-run returned 523 words), so
    # re-send the same request sequentially before deciding the answer is
    # empty. A canned (non-empty) answer is never retried, and neither is a
    # raised request. The last response wins for everything downstream.
    while not stripped and empty_retries_used < settings.bridge_empty_retries:
        empty_retries_used += 1
        try:
            resp = await client.proxy(
                "POST",
                "/query/stream",
                body=json.dumps(bridge_payload).encode("utf-8"),
                content_type="application/json",
            )
        except Exception:
            # A retry that raises keeps the last good (empty) response: same
            # outcome as today, and no exception line for a request that did
            # return 200.
            break
        raw_text, stripped = extract_stream_response_parts(resp.content)
    answer = stripped
    honest_failure = False
    llm_unavailable = False
    failure_stage = None
    if not answer:
        # Three different no-answer outcomes, and the user used to get the same blank
        # reply for all of them.
        if _keyword_infra_failure(kw):
            # Our keyword step exhausted every attempt on an outage, and retrieval then had
            # nothing to work with. The honest explanation is the outage, not the corpus.
            llm_unavailable = True
            failure_stage = "keyword"
            answer = ANSWER_SERVICE_UNAVAILABLE_MESSAGE
        elif kw is not None and kw.source == "fallback":
            # The keyword step fell back for a quality reason (bad completion, not an
            # outage): today's honest message, unchanged.
            honest_failure = True
            answer = KEYWORD_HONEST_FAILURE_MESSAGE
        else:
            # 2026-12-15: a 200 with zero answer words, after the empty-retry pass, is the
            # answer model failing to answer — a blank bubble is how that hid. Keywords were
            # fine, so there is no "rephrase" advice to give; the only honest sentence is the
            # outage one. A genuine "nothing relevant" is NOT this: it comes back as one of
            # LightRAG's no-context literals, below, and stays untouched.
            llm_unavailable = True
            failure_stage = "answer"
            answer = ANSWER_SERVICE_UNAVAILABLE_MESSAGE
        _safe_emit_bridge(
            log_fields,
            status=getattr(resp, "status_code", None),
            answer_chars_raw=len(raw_text),
            reasoning_chars_removed=max(0, len(raw_text) - len(stripped)),
            # These two count the answer the MODEL produced, which is empty here — that is
            # what `answer_empty_after_strip` / `reasoning_only` are for (G3 category 4).
            # The substituted sentence is reported by `llm_unavailable` and `failure_stage`,
            # so keeping these honest about the model costs nothing.
            answer_chars_final=len(stripped),
            answer_words_final=0,
            reference_count=0,
            canned_failure=False,
            honest_failure=honest_failure,
            llm_unavailable=llm_unavailable,
            failure_stage=failure_stage,
            empty_retries_used=empty_retries_used,
            **kw_log,
            **rw_log,
            **lex_log,
        )
        return answer
    canned = is_canned_failure(stripped)
    citations = [{"file_path": ref.get("file_path")} for ref in extract_stream_references(resp.content)]
    citations = await annotate_citations_with_document_notes(citations)
    # GL-10 on the path the operator actually uses. With the flag off this block does not run.
    # Part 2 scope of honesty: the answer has already been generated by LightRAG from whatever it
    # retrieved, so what this restricts is the evidence the packet returns and the Sources block
    # the user sees; COMPANY_SCOPE_ENFORCEMENT=retrieval (part 3) is what restricts what the model
    # was shown.
    if settings.company_from_question:
        company_meta = await resolve_company_scope(retrieval_query, None)
        log_fields["company_scope"] = company_meta
        if company_meta["company_mode"] != "unscoped":
            citations, _bridge_scope = await scope_query_citations(
                citations, requested_company=None,
                allowed_companies=list(company_meta["companies"]),
            )
    if citation_sink is not None:
        # The citations exactly as the Sources block sees them, for the
        # OpenAI-compatible door's annotations. A sink never changes this answer.
        citation_sink.extend(citations)
    if canned and _keyword_infra_failure(kw):
        # The 2026-12-15 incident, in one branch: 409s in the keyword step, empty keyword
        # lists, retrieval found nothing, LightRAG returned its no-context literal at HTTP
        # 200. "No relevant context found for the query" was not a statement about the
        # corpus, and the user is not told that any more.
        llm_unavailable = True
        failure_stage = "keyword"
        answer = ANSWER_SERVICE_UNAVAILABLE_MESSAGE
        canned = False
    elif canned and kw is not None and kw.source == "fallback":
        # Honest failure: fallback keywords and still the canned no-context
        # text. A successful LLM-keyword request never gets this message.
        honest_failure = True
        answer = KEYWORD_HONEST_FAILURE_MESSAGE
        canned = False
    elif settings.bridge_sources_enabled:
        answer += build_sources_block(citations)
    _safe_emit_bridge(
        log_fields,
        status=getattr(resp, "status_code", None),
        answer_chars_raw=len(raw_text),
        reasoning_chars_removed=max(0, len(raw_text) - len(stripped)),
        answer_chars_final=len(answer),
        answer_words_final=len(answer.split()),
        reference_count=len(citations),
        image_cited=image_citations.count_annotated(citations),
        canned_failure=canned,
        honest_failure=honest_failure,
        llm_unavailable=llm_unavailable,
        failure_stage=failure_stage,
        empty_retries_used=empty_retries_used,
        **kw_log,
        **rw_log,
        **lex_log,
    )
    return answer


async def answer_ollama_bridge_pipeline(prompt: str, history: list[dict[str, str]] | None = None,
                                        citation_sink: list[dict[str, Any]] | None = None) -> str:
    """Stage 0 bridge: the full gateway /query pipeline (kept for comparison)."""
    if not prompt.strip():
        return ""
    envelope = await query(
        QueryRequest(
            query=prompt,
            top_k=settings.bridge_top_k,
            conversation_history=history or None,
        )
    )
    data = envelope.data if isinstance(envelope.data, dict) else {}
    answer = data.get("answer") if isinstance(data, dict) else None
    answer = answer.strip() if isinstance(answer, str) else ""
    # The gateway door already records its own keyword step in the envelope, and this path
    # writes no bridge log line of its own — the door writes the query line with the reasons.
    # So the outage is read from the envelope, and only the user-visible sentence changes here.
    query_scope = data.get("query_scope") if isinstance(data.get("query_scope"), dict) else {}
    keyword_step = (query_scope.get("keyword_step")
                    if isinstance(query_scope.get("keyword_step"), dict) else {})
    keyword_outage = ("fallback" in list(keyword_step.get("sources") or [])
                      and is_infrastructure_failure(keyword_step.get("failure_reasons") or []))
    if not answer:
        # The door ran its own naive fallback pass and still produced no answer text. A blank
        # bubble is how this hid on the direct path too (2026-12-15); same rule, same sentence.
        return ANSWER_SERVICE_UNAVAILABLE_MESSAGE
    if is_canned_failure(answer) and keyword_outage:
        # The incident, arriving through the door instead of directly from LightRAG.
        return ANSWER_SERVICE_UNAVAILABLE_MESSAGE
    citations = data.get("citations") if isinstance(data, dict) else None
    if isinstance(citations, list):
        citations = await annotate_citations_with_document_notes(citations)
        if citation_sink is not None:
            citation_sink.extend(citations)
        answer += build_sources_block(citations)
    return answer


async def answer_ollama_bridge_prompt(payload: dict[str, Any], request_id: str | None = None,
                                      citation_sink: list[dict[str, Any]] | None = None) -> str:
    if settings.bridge_backend == "gateway_pipeline":
        prompt = extract_ollama_prompt(payload)
        history = extract_ollama_history(payload, settings.bridge_history_turns)
        return await answer_ollama_bridge_pipeline(prompt, history, citation_sink=citation_sink)
    return await answer_ollama_bridge_direct(payload, request_id=request_id,
                                             citation_sink=citation_sink)


def build_ollama_chat_response(model: str, content: str) -> dict[str, Any]:
    return {
        "model": model,
        "created_at": "2024-01-15T00:00:00Z",
        "message": {
            "role": "assistant",
            "content": content,
            "images": None,
        },
        "done_reason": "stop",
        "done": True,
        "total_duration": 0,
        "load_duration": 0,
        "prompt_eval_count": 0,
        "prompt_eval_duration": 0,
        "eval_count": 0,
        "eval_duration": 0,
    }


def build_ollama_generate_response(model: str, content: str) -> dict[str, Any]:
    return {
        "model": model,
        "created_at": "2024-01-15T00:00:00Z",
        "response": content,
        "done": True,
        "done_reason": "stop",
        "context": [],
        "total_duration": 0,
        "load_duration": 0,
        "prompt_eval_count": 0,
        "prompt_eval_duration": 0,
        "eval_count": 0,
        "eval_duration": 0,
    }


async def maybe_handle_ollama_bridge(raw_body: bytes, *, response_kind: str) -> Response | None:
    payload = parse_json_body(raw_body)
    if not payload:
        return None
    model = payload.get("model")
    if model != OLLAMA_BRIDGE_MODEL:
        return None

    # The bridge answer goes to OpenWebUI, whose response schema has no meta
    # field, so the request id is carried in the log line only.
    answer = await answer_ollama_bridge_prompt(payload, request_id=new_request_id())
    if response_kind == "chat":
        body = build_ollama_chat_response(str(model), answer)
    else:
        body = build_ollama_generate_response(str(model), answer)

    media_type = "application/json"
    if request_wants_stream(raw_body):
        media_type = "application/x-ndjson"
        return Response(content=(json.dumps(body) + "\n").encode("utf-8"), media_type=media_type)
    return Response(content=json.dumps(body), media_type=media_type)


@app.on_event("startup")
async def startup() -> None:
    await init_db()


def ok(data):
    return Envelope(ok=True, data=data, meta={"request_id": str(uuid.uuid4())}, error=None)


def sanitize_original_name(filename: str) -> str:
    original = Path(filename).name
    stem = Path(original).stem or "upload"
    sanitized = FILENAME_SANITIZE_RE.sub("-", stem).strip(".-_")
    return sanitized or "upload"


def build_stored_filename(document_id: str, original_filename: str) -> str:
    suffix = Path(original_filename).suffix.lower()
    return f"{document_id}--{sanitize_original_name(original_filename)}{suffix}"


def build_upload_payload(
    *,
    document_id: str,
    source_type: str,
    company: str | None,
    company_source: str,
    company_source_detail: str | None,
    filename: str,
    original_filename: str,
    path: str,
    status: str,
    validation_state: str,
    query_ready: bool,
    validation: dict,
    content_hash: str,
    byte_size: int,
    duplicate_of: dict | None = None,
) -> dict:
    payload = {
        "document_id": document_id,
        "source_type": source_type,
        "company": company,
        "company_source": company_source,
        "company_source_detail": company_source_detail,
        "filename": filename,
        "original_filename": original_filename,
        "path": path,
        "status": status,
        "validation_state": validation_state,
        "query_ready": query_ready,
        "validation": validation,
        "content_hash": content_hash,
        "sha256": content_hash,
        "byte_size": byte_size,
        "duplicate_of": duplicate_of,
        "warnings_json": None,
        "detected_mime": None,
        "detected_encoding": None,
        "page_count": None,
        "source_uri": None,
        "supersedes_document_id": None,
        "ingested_at": None,
    }
    payload["query_ready"], payload["readiness_reason"] = derive_readiness(payload)
    return payload


def extract_citation_path(citation: dict[str, Any]) -> str | None:
    for key in ("file_source", "path", "source", "file_path"):
        value = citation.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def enrich_citation(citation: dict[str, Any], document: dict[str, Any] | None) -> dict[str, Any]:
    enriched = dict(citation)
    citation_path = extract_citation_path(citation)
    enriched["document_id"] = document.get("document_id") if document else None
    enriched["path"] = citation_path or (document.get("path") if document else None)
    enriched["company"] = document.get("company") if document else None
    enriched["company_source"] = document.get("company_source") if document else None
    enriched["company_source_detail"] = document.get("company_source_detail") if document else None
    enriched["source_type"] = document.get("source_type") if document else None
    enriched["query_ready"] = document.get("query_ready") if document else None
    enriched["readiness_reason"] = document.get("readiness_reason") if document else None
    return enriched


def _primary_row(entry: "document_identity.Ownership | None",
                 allowed: list[str] | None) -> dict[str, Any] | None:
    """The row that stands for this citation, chosen without guessing across companies.

    Preference follows the join order, then a deterministic tie-break. A row owned by one of the
    companies being answered for wins a tie, because that is the row the citation is being shown for -
    and only among rows that are otherwise equally good matches (identical bytes under a shared name).
    """
    if entry is None or not entry.rows:
        return None

    def rank(row: dict[str, Any]) -> tuple[int, int, str, str]:
        key = {"submitted_source": 0, "path": 1, "filename": 2, "original_filename": 3,
               "basename": 4}.get(entry.via, 5)
        return (key, 0 if (allowed and row.get("company") in allowed) else 1,
                str(row.get("company") or ""), str(row.get("path") or ""))

    return sorted(entry.rows, key=rank)[0]


def company_alias_settings() -> dict[str, list[str]]:
    """`COMPANY_ALIASES` as written (validation against the store's names happens per query)."""
    return parse_alias_map(settings.company_aliases)


async def resolve_company_scope(question: str, requested_company: str | None) -> dict[str, Any]:
    """Which companies this question names, and where that came from.

    Returns a dict that is safe to drop into `query_scope` and the query log. It never raises and
    never refuses: a question that names nothing the store knows is today's unscoped query, with
    the capitalised runs it did match recorded so the operator can see what to alias.

    An explicit `company` request field always wins over detection — the detection exists to fill
    the gap for callers that send no field (Open WebUI's bridge, and any operator who just asks).
    """
    known = await list_distinct_companies()
    parsed_aliases = company_alias_settings()
    aliases, rejected = validate_aliases(parsed_aliases, known)
    if requested_company is not None:
        # The request field is compared exactly, as it is today (scope_query_citations matches the
        # stored name); say whether the store has rows for it rather than quietly case-folding or
        # rejecting a caller's scope.
        return {
            "companies": [requested_company],
            "company_mode": "single",
            "company_detected_from": "request",
            "company_known_in_store": requested_company in known,
            "company_candidates": [],
            "company_aliases_rejected": rejected,
        }
    detection = detect_companies(question, known, aliases=aliases)
    return {
        "companies": detection.companies,
        "company_mode": detection.mode,
        "company_detected_from": "question" if detection.companies else "none",
        "company_matched_by_alias": detection.aliased_by,
        "company_candidates": detection.candidates,
        "company_aliases_rejected": rejected,
        "company_known_names": len(known),
    }


async def scope_query_citations(
    citations: list[dict[str, Any]],
    *,
    requested_company: str | None,
    allowed_companies: list[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Keep the citations the question's company scope allows.

    `requested_company` is today's single-company comparison and stays byte-identical when it is
    the only thing supplied. `allowed_companies` is the GL-10 set: a question that names two or
    three companies must draw on every one of them, so membership is what counts. A citation whose
    document row is missing is excluded either way - an unattributable citation cannot be shown to
    belong to the company the caller asked about, and inventing that attribution is how a
    cross-company answer gets silently attributed to one company.
    """
    citation_paths = [path for citation in citations if (path := extract_citation_path(citation))]
    # One join for every door. LightRAG returns a bare basename while `documents.path` is absolute, so
    # the previous exact-path lookup attributed nothing on the filesystem door - 815 citations in
    # stack2 R0, company set on 0 of them. See app/document_identity.py for the order and the rule.
    ownership = await document_identity.ownership_for_paths(citation_paths)

    included: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    ambiguous_citations: list[dict[str, Any]] = []

    for citation in citations:
        if allowed_companies is not None:
            allowed = allowed_companies
        elif requested_company is not None:
            allowed = [requested_company]
        else:
            allowed = None

        citation_path = extract_citation_path(citation)
        entry = ownership.get(citation_path) if citation_path else None
        if entry is not None and entry.ambiguous:
            # Same stored name, different bytes, different companies: it cannot be shown to belong to
            # the company asked about, so it is not shown - and it is counted apart from a citation
            # that simply has no row.
            ambiguous_citations.append(enrich_citation(citation, None))
            continue
        document = _primary_row(entry, allowed)
        enriched = enrich_citation(citation, document)
        if allowed_companies is not None and entry is not None and len(entry.companies) > 1:
            # A shared document: honest about both owners rather than silently picking one. Added only
            # on the GL-10 path, so the older single-company envelope keeps its exact shape.
            enriched["companies"] = sorted(entry.companies)

        company_of_row = document.get("company") if document else None
        if allowed is None or company_of_row in allowed:
            included.append(enriched)
        else:
            excluded.append(enriched)

    scope = {
        "company": requested_company,
        "companies": allowed_companies if allowed_companies is not None else (
            [requested_company] if requested_company is not None else []),
        "mode": ("company_set" if allowed_companies is not None and len(allowed_companies) > 1
                 else "company" if (requested_company is not None or allowed_companies)
                 else "unscoped"),
        "policy": {
            "scoped_query_behavior": "exact_company_match_only" if requested_company is not None else "include_all_upstream_citations",
            "unscoped_docs_in_scoped_queries": False,
            "unscoped_docs_in_unscoped_queries": True,
            "enforcement": "gateway_citation_filter" if requested_company is not None else "none",
            "hard_multi_tenant_isolation": False,
        },
        "included_citation_count": len(included),
        "excluded_citation_count": len(excluded),
        "excluded_citations": excluded,
        "ambiguous_citation_count": len(ambiguous_citations),
        "ambiguous_citations": ambiguous_citations,
    }
    if requested_company is not None:
        scope["warning"] = "Company scoping is enforced on gateway-returned citations only; this packet does not claim hard isolation inside LightRAG itself"
    return included, scope


def parse_metadata(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {"legacy_warning": raw}
    return parsed if isinstance(parsed, dict) else {}


def build_reindex_warnings_json(raw: str | None, *, force: bool, scope: dict, doc: dict) -> str:
    meta = parse_metadata(raw)
    worker_meta = meta.get("worker")
    if not isinstance(worker_meta, dict):
        worker_meta = {}
    worker_meta.update(
        {
            "reindex_requested": True,
            "reindex_force": force,
            "requested_from_status": doc.get("status"),
            "requested_from_validation_state": doc.get("validation_state"),
        }
    )
    meta["worker"] = worker_meta
    meta["reindex"] = {
        "force": force,
        "scope": scope,
        "requested_from_status": doc.get("status"),
        "requested_from_validation_state": doc.get("validation_state"),
    }
    return json.dumps(meta, sort_keys=True)


def reindex_block_reason(doc: dict, *, force: bool) -> tuple[str, str] | None:
    if force:
        return None
    if doc.get("query_ready"):
        return "ingested", "Document is already query-ready; use force=true to resubmit intentionally"
    if doc.get("status") in {"submitted", "processing"}:
        return "processing_upstream", "Document is already in the upstream ingestion workflow; use force=true to replace that submission"
    if doc.get("status") == "rejected" or doc.get("validation_state") == "reject":
        return "validation_rejected", "Document is validation-rejected; use force=true to send it back through worker validation"
    if doc.get("validation_state") == "auto_split":
        return "split_required", "Document is blocked for manual splitting; use force=true only if you want the worker to re-evaluate the same file"
    return None


def is_transcript_like_query(query: str) -> bool:
    lowered = query.lower()
    return any(keyword in lowered for keyword in TRANSCRIPT_QUERY_KEYWORDS)


def is_graph_expansion_target(query: str) -> bool:
    lowered = query.lower()
    return is_transcript_like_query(query) or any(keyword in lowered for keyword in GRAPH_QUERY_KEYWORDS)


def is_graph_native_target(query: str) -> bool:
    return is_graph_expansion_target(query)


def classify_graph_route(query: str) -> str:
    return "graph" if is_graph_native_target(query) else "standard"


def has_weak_answer_signal(answer: str) -> bool:
    lowered = answer.lower()
    return any(marker in lowered for marker in WEAK_ANSWER_MARKERS)


def get_top_retrieval_confidence(citations: list[dict[str, Any]]) -> float:
    best = 0.0
    for citation in citations:
        for key in ("relevance_score", "score", "similarity"):
            value = citation.get(key)
            if isinstance(value, (int, float)):
                best = max(best, float(value))
                break
    return best


@app.get("/health", response_model=Envelope)
async def health():
    try:
        data = await client.get("/health")
        return ok({"status": "ok", "lightrag": data})
    except Exception as exc:
        return Envelope(
            ok=False,
            data=None,
            meta={"request_id": str(uuid.uuid4())},
            error={"code": "upstream_error", "message": str(exc)},
        )


# ── The rerank gate (2026-12-14) ──────────────────────────────────────────
# `RERANK_BINDING_HOST` is only a URL to LightRAG (api/config.py:894), so pointing it at
# this endpoint puts the per-question reranker cost under a configured number instead of
# "every candidate, whole, in one POST". LightRAG posts the Jina/Cohere rerank contract
# (lightrag/rerank.py:322-340) and reads `{"results": [{index, relevance_score}]}`
# (rerank.py:381-392), so this answers in that shape and in that shape only - it is not
# the gateway Envelope, and the `gate` block beside `results` is extra information a
# caller is free to ignore.
#
# It never reports an upstream problem as an HTTP status (see app/rerank_gate.py): a 5xx
# here would be retried three times by LightRAG (rerank.py:232-238) against a box that is
# already busy, which is the failure this change exists to remove.

_rerank_gate: RerankGate | None = None


def get_rerank_gate() -> RerankGate:
    """The process-wide gate: one cache file and one upstream semaphore per process."""
    global _rerank_gate
    if _rerank_gate is None:
        _rerank_gate = RerankGate(GateSettings(
            upstream_host=settings.rerank_gate_upstream_host,
            upstream_api_key=settings.rerank_gate_upstream_api_key,
            model=settings.rerank_gate_model or settings.rerank_model,
            candidate_cap=settings.rerank_gate_candidate_cap,
            max_tokens_per_doc=settings.rerank_gate_max_tokens_per_doc,
            total_token_budget=settings.rerank_gate_total_token_budget,
            batch_size=settings.rerank_gate_batch_size,
            upstream_max_doc_tokens=settings.rerank_gate_upstream_max_doc_tokens,
            score_transform=settings.rerank_gate_upstream_score_transform,
            shrink_retry_on_500=settings.rerank_gate_shrink_retry_on_500,
            upstream_timeout=settings.rerank_gate_upstream_timeout,
            retry_pause_seconds=settings.rerank_gate_retry_pause_seconds,
            concurrency=settings.rerank_gate_concurrency,
            queue_limit=settings.rerank_gate_queue_limit,
            cache_path=settings.rerank_cache_path,
            cache_max_rows=settings.rerank_cache_max_rows,
            cache_ttl_days=settings.rerank_cache_ttl_days,
        ))
    return _rerank_gate


@app.post("/internal/rerank")
async def internal_rerank(payload: RerankGateRequest,
                          _: None = Depends(require_gate_token)) -> dict:
    """Bounded, cached rerank on behalf of LightRAG's rerank binding."""
    outcome = await get_rerank_gate().rerank(
        payload.query,
        payload.documents,
        top_n=payload.top_n,
        model=payload.model,
    )
    body: dict[str, Any] = {"results": outcome.results}
    if payload.model:
        body["model"] = payload.model
    body["gate"] = outcome.stats
    return body


@app.post("/internal/rerank/stats", dependencies=[Depends(require_gate_token)])
async def internal_rerank_stats() -> dict:
    """Counters and cache size for the gate - the numbers the cost runbook reads."""
    return get_rerank_gate().snapshot()


@app.get("/ingest/status", response_model=Envelope, dependencies=[Depends(require_bearer)])
async def ingest_status():
    return ok({"summary": await get_summary(), "documents": await list_documents()})


@app.get("/documents", response_model=Envelope, dependencies=[Depends(require_bearer)])
async def documents():
    return ok({"documents": await list_documents()})


@app.get("/documents/{document_id}", response_model=Envelope, dependencies=[Depends(require_bearer)])
async def document_detail(document_id: str):
    docs = await list_documents()
    for doc in docs:
        if doc["document_id"] == document_id:
            return ok({"document": doc})
    raise HTTPException(status_code=404, detail="Document not found")


@app.post("/upload", response_model=Envelope, dependencies=[Depends(require_bearer)])
async def upload(file: UploadFile = File(...), company: str | None = Form(default=None)):
    original_filename = file.filename or "unknown"
    document_id = str(uuid.uuid4())
    stored_filename = build_stored_filename(document_id, original_filename)
    filename = stored_filename
    normalized_company, company_source, company_source_detail = build_company_attribution(explicit_company=company)

    # Use the actual file size from the UploadFile so that
    # validate_upload can distinguish empty from non-empty uploads.
    preflight_size = file.size if file.size is not None else 1
    verdict = validate_upload(original_filename, preflight_size)
    rejected_path = f"rejected/{stored_filename}"

    if verdict.verdict == "reject":
        payload = build_upload_payload(
            document_id=document_id,
            source_type="upload",
            company=normalized_company,
            company_source=company_source,
            company_source_detail=company_source_detail,
            filename=filename,
            original_filename=original_filename,
            path=rejected_path,
            status="rejected",
            validation_state="reject",
            query_ready=False,
            validation=verdict.meta,
            content_hash="pending",
            byte_size=file.size if file.size is not None else 0,
        )
        await upsert_document(
            document_id=document_id,
            path=rejected_path,
            source_type="upload",
            company=normalized_company,
            company_source=company_source,
            company_source_detail=company_source_detail,
            filename=filename,
            original_filename=original_filename,
            sha256="pending",
            status="rejected",
            track_id=None,
            validation_state="reject",
            error_stage="validation",
            error_code=verdict.meta.get("error_code"),
            error_message=verdict.meta.get("error_message"),
            error_detail=None,
            query_ready=False,
        )
        return Envelope(
            ok=False,
            data=payload,
            meta={"request_id": str(uuid.uuid4())},
            error={
                "code": verdict.meta.get("error_code", "validation_error"),
                "message": verdict.meta.get("error_message", "Validation failed"),
            },
        )

    upload_dir = Path(settings.uploads_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)
    dest = upload_dir / stored_filename
    temp_dest = upload_dir / f".{document_id}.part"
    digest = hashlib.sha256()
    async with aiofiles.open(temp_dest, "wb") as f:
        while chunk := await file.read(1024 * 1024):
            digest.update(chunk)
            await f.write(chunk)

    file_size = temp_dest.stat().st_size
    verdict = validate_upload(original_filename, file_size)
    sha256 = digest.hexdigest()

    if verdict.verdict == "reject":
        temp_dest.unlink(missing_ok=True)
        payload = build_upload_payload(
            document_id=document_id,
            source_type="upload",
            company=normalized_company,
            company_source=company_source,
            company_source_detail=company_source_detail,
            filename=filename,
            original_filename=original_filename,
            path=rejected_path,
            status="rejected",
            validation_state="reject",
            query_ready=False,
            validation=verdict.meta,
            content_hash=sha256,
            byte_size=file_size,
        )
        await upsert_document(
            document_id=document_id,
            path=rejected_path,
            source_type="upload",
            company=normalized_company,
            company_source=company_source,
            company_source_detail=company_source_detail,
            filename=filename,
            original_filename=original_filename,
            sha256=sha256,
            status="rejected",
            track_id=None,
            validation_state="reject",
            error_stage="validation",
            error_code=verdict.meta.get("error_code"),
            error_message=verdict.meta.get("error_message"),
            error_detail=None,
            query_ready=False,
            byte_size=file_size,
            content_hash=sha256,
        )
        return Envelope(
            ok=False,
            data=payload,
            meta={"request_id": str(uuid.uuid4())},
            error={
                "code": verdict.meta.get("error_code", "validation_error"),
                "message": verdict.meta.get("error_message", "Validation failed"),
            },
        )

    temp_dest.replace(dest)

    # One duplicate rule for both doors: the same active-candidate ranking the
    # worker applies at scan time (ACTIVE statuses only, never a row that is
    # itself flagged duplicate_content, deterministic order). The old
    # get_document_by_sha256 lookup took the newest row of ANY status, so an
    # upload could be called a duplicate of a rejected, superseded or already-
    # duplicate row - and the worker would then decide differently seconds later.
    duplicate_doc = pick_duplicate_candidate(
        await get_documents_by_sha256(sha256), str(dest), company=normalized_company
    )
    duplicate_of = None
    warnings_json = None

    if duplicate_doc:
        duplicate_of = {
            "document_id": duplicate_doc.get("document_id"),
            "path": duplicate_doc.get("path"),
            "original_filename": duplicate_doc.get("original_filename"),
            "company": duplicate_doc.get("company"),
        }
        verdict.meta = {
            **verdict.meta,
            "duplicate_of": duplicate_of,
        }
        warnings_json = json.dumps({"duplicate_of": duplicate_of}, sort_keys=True)
        if verdict.verdict in {"accept", "warn"}:
            verdict = type(verdict)("warn", {
                **verdict.meta,
                "error_code": verdict.meta.get("error_code", "duplicate_content"),
                "error_message": verdict.meta.get(
                    "error_message",
                    "Duplicate content detected at upload time",
                ),
            })

    if verdict.verdict == "auto_split":
        payload = build_upload_payload(
            document_id=document_id,
            source_type="upload",
            company=normalized_company,
            company_source=company_source,
            company_source_detail=company_source_detail,
            filename=filename,
            original_filename=original_filename,
            path=str(dest),
            status="pending",
            validation_state="auto_split",
            query_ready=False,
            validation=verdict.meta,
            content_hash=sha256,
            byte_size=file_size,
            duplicate_of=duplicate_of,
        )
        payload["warnings_json"] = warnings_json
        await upsert_document(
            document_id=document_id,
            path=str(dest),
            source_type="upload",
            company=normalized_company,
            company_source=company_source,
            company_source_detail=company_source_detail,
            filename=filename,
            original_filename=original_filename,
            sha256=sha256,
            status="pending",
            track_id=None,
            validation_state="auto_split",
            error_stage="validation",
            error_code=verdict.meta.get("error_code"),
            error_message=verdict.meta.get("error_message"),
            error_detail=None,
            query_ready=False,
            byte_size=file_size,
            content_hash=sha256,
            warnings_json=warnings_json,
        )
        return ok(payload)

    validation_state = "warn" if verdict.verdict == "warn" else "accept"
    payload = build_upload_payload(
        document_id=document_id,
        source_type="upload",
        company=normalized_company,
        company_source=company_source,
        company_source_detail=company_source_detail,
        filename=filename,
        original_filename=original_filename,
        path=str(dest),
        status="pending",
        validation_state=validation_state,
        query_ready=False,
        validation=verdict.meta,
        content_hash=sha256,
        byte_size=file_size,
        duplicate_of=duplicate_of,
    )
    payload["warnings_json"] = warnings_json
    await upsert_document(
        document_id=document_id,
        path=str(dest),
        source_type="upload",
        company=normalized_company,
        company_source=company_source,
        company_source_detail=company_source_detail,
        filename=filename,
        original_filename=original_filename,
        sha256=sha256,
        status="pending",
        track_id=None,
        validation_state=validation_state,
        error_stage="validation" if verdict.verdict == "warn" else None,
        error_code=verdict.meta.get("error_code") if verdict.verdict == "warn" else None,
        error_message=verdict.meta.get("error_message") if verdict.verdict == "warn" else None,
        error_detail=None,
        query_ready=False,
        byte_size=file_size,
        content_hash=sha256,
        warnings_json=warnings_json,
    )
    return ok(payload)


@app.post("/query", response_model=Envelope, dependencies=[Depends(require_bearer)])
async def query(req: QueryRequest):
    """Gateway query route. GRAG-14: exactly one structured log line per call.

    The id is generated here so a failing upstream call can still be logged
    with the same handle the caller would have received.
    """
    request_id = new_request_id()
    timer = StageTimer()
    t_start = time.perf_counter()
    try:
        return await _query_core(req, request_id=request_id, timer=timer, t_start=t_start)
    except Exception as exc:
        try:
            emit_query_log(
                request_id=request_id,
                query=req.query,
                company=normalize_company(req.company),
                mode_requested=req.mode,
                mode_used=req.mode or settings.retrieval_mode_default,
                top_k=req.top_k,
                chunk_top_k=req.chunk_top_k or settings.chunk_top_k,
                query_scope={},
                citations_raw=0,
                citations_merged=0,
                citations_final=0,
                answer="",
                timer=timer,
                started=t_start,
                exception=exc,
            )
        except Exception:
            pass
        raise


async def _query_core(req: QueryRequest, *, request_id: str, timer: StageTimer, t_start: float):
    requested_company = normalize_company(req.company)
    # GL-10: with COMPANY_FROM_QUESTION on, a company named in the question text scopes the query
    # exactly as the explicit `company` field does - and the explicit field still wins. With the
    # flag off nothing below even looks at the question text, so the request is handled exactly as
    # it is today.
    company_scope_meta: dict[str, Any] | None = None
    allowed_companies: list[str] | None = None
    if settings.company_from_question:
        company_scope_meta = await resolve_company_scope(req.query, requested_company)
        if company_scope_meta["company_mode"] != "unscoped":
            allowed_companies = list(company_scope_meta["companies"])
    explicit_mode = req.mode is not None
    retrieval_mode = req.mode or settings.retrieval_mode_default
    transcript_like = is_transcript_like_query(req.query)
    top_k = max(req.top_k, 24) if transcript_like else req.top_k
    chunk_top_k = req.chunk_top_k or settings.chunk_top_k

    # Parse transcript keywords for multi-query trigger
    mq_transcript_keywords = parse_keywords_csv(settings.multi_query_transcript_keywords)

    # ── Issue-08 keyword fix, extended to this door (2026-12-03) ────────────
    # The gateway-side keyword step used to run on the Ollama bridge only, so every
    # request through this door let LightRAG extract its own keywords again - and on
    # an oMLX-served LLM about 2% of those calls come back as a JSON list, which
    # LightRAG logs and drops (operate.py:4958-4965), emptying both keyword sets and
    # degrading the answer (operate.py:4652-4660). That is the whole -4 of the
    # 2026-12-02 qwen3.6-35b A/B. The keyword step is the same one call per retrieval
    # pass that needs it, and only for the modes where LightRAG would extract
    # (naive/bypass passes are left byte-for-byte as they were). Counts and enums go
    # into query_scope['keyword_step']; keyword lists are never logged.
    keyword_step: dict[str, Any] = {
        "mode": retrieval_mode,
        "extraction_expected": mode_uses_keyword_extraction(retrieval_mode),
        "passes": 0,
        "supplied_passes": 0,
        "sources": [],
        "attempts": 0,
        "failure_reasons": [],
        "seeded": False,
    }

    async def keywords_for(query_text: str) -> KeywordResult | None:
        """One keyword step for one retrieval query. None when it must not run."""
        started = time.perf_counter()
        kw = await prepare_keywords(query_text, mode=retrieval_mode)
        # Wall time goes to the stage timer, not to query_scope: the envelope must
        # stay comparable between two identical requests (tests/test_grounding_gate.py
        # diffs it key by key), and the cost of the step belongs in the log line.
        timer.add("keyword_step", (time.perf_counter() - started) * 1000)
        if kw is None:
            return None
        keyword_step["passes"] += 1
        keyword_step["sources"].append(kw.source)
        keyword_step["attempts"] += kw.attempts
        keyword_step["failure_reasons"].extend(kw.failure_reasons)
        keyword_step["seeded"] = keyword_step["seeded"] or bool(kw.seeded)
        return kw

    async def execute_query_pass(
        mode: str,
        query_text: str,
        keywords: KeywordResult | None = None,
    ) -> tuple[str, list[dict[str, Any]], dict[str, Any], dict[str, Any], str | None]:
        """Execute a single retrieval pass and return (answer, citations, query_scope, rerank_meta, weak_reason)."""
        payload: dict[str, Any] = {
            "query": query_text,
            "mode": mode,
            "top_k": top_k,
            "chunk_top_k": chunk_top_k,
            "include_references": True,
            "include_chunk_content": True,
        }
        if keywords is not None and mode_uses_keyword_extraction(mode) \
                and attach_keywords(payload, keywords):
            keyword_step["supplied_passes"] += 1
        # History keys are added only when present so the payload stays
        # byte-for-byte identical when no history is threaded. LightRAG
        # (v1.4.15 and v1.5.7) has no history_turns field; turn capping is
        # gateway-side in extract_ollama_history.
        if req.conversation_history:
            payload["conversation_history"] = req.conversation_history
        result = await client.post_json("/query", payload)
        answer = str(result.get("response", ""))
        # For multi-query, scope is applied after merge, so we return raw references
        # The scope_flag indicates whether to scope now or later
        citations_raw = result.get("references", [])
        # Return raw citations without scoping for multi-query merge
        # The caller will decide whether to scope
        answer_only = answer

        rerank_meta: dict[str, Any] = {
            "rerank_enabled": settings.rerank_enabled and settings.rerank_binding_host is not None,
            "rerank_applied": False,
            "rerank_error": None,
            "rerank_input_count": 0,
            "rerank_output_count": 0,
        }

        # Compute weak signal for trigger decision
        weak_reason = None
        if len(citations_raw) < 2:
            weak_reason = "citations_below_threshold"
        elif has_weak_answer_signal(answer):
            weak_reason = "weak_answer_signal"

        return answer_only, citations_raw, {}, rerank_meta, weak_reason

    async def apply_scope_rerank_truncate(
        citations: list[dict[str, Any]],
        query_text: str,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Apply company scope filter, rerank, and top-5 truncation."""
        scoped_citations, query_scope = await scope_query_citations(
            citations, requested_company=requested_company, allowed_companies=allowed_companies
        )

        rerank_meta: dict[str, Any] = {
            "rerank_enabled": settings.rerank_enabled and settings.rerank_binding_host is not None,
            "rerank_applied": False,
            "rerank_error": None,
            "rerank_input_count": len(scoped_citations),
            "rerank_output_count": 0,
        }
        if settings.rerank_enabled and settings.rerank_binding_host:
            reranked_citations, rerank_meta = await rerank_citations(
                query_text,
                scoped_citations,
                settings.rerank_binding_host,
                rerank_api_key=settings.rerank_binding_api_key,
                rerank_model=settings.rerank_model,
            )
            if rerank_meta.get("rerank_applied"):
                scoped_citations = reranked_citations

        scoped_citations = truncate_citations(scoped_citations, top_k=settings.citation_top_k)
        return scoped_citations, rerank_meta

    fallback_used = False
    fallback_reason = None
    fallback_answer_used = False
    all_citations_fallback: list[dict[str, Any]] = []

    # ── First pass: original query, or the company-scoped pass ──────────
    # COMPANY_SCOPE_ENFORCEMENT=retrieval replaces the pass when the question named companies: an
    # unscoped retrieval would put the other companies' material straight back into the answer this
    # exists to keep out. The stages that ADD evidence (multi-query, naive fallback, graph
    # expansion) are skipped for the same reason, and say so in the log.
    # One keyword step for the caller's own query, shared by whichever retrieval runs
    # first: the company-scoped pass and the ordinary first pass ask the same query in
    # the same mode, and the scoped pass degrades to the first pass when it declines.
    retrieval_keywords = await keywords_for(req.query)

    scoped: ScopedPass | None = None
    if allowed_companies and settings.company_scope_enforcement == "retrieval":
        scoped_payload: dict[str, Any] = {"mode": retrieval_mode, "top_k": top_k,
                                          "chunk_top_k": chunk_top_k}
        if req.conversation_history:
            scoped_payload["conversation_history"] = req.conversation_history
        # The scoped retrieval asks in `retrieval_mode`, so it needs the same
        # protection; scoped_pass's own COMPANY_KEYWORD_HINT then appends the company
        # names to these lists rather than starting from nothing.
        attach_keywords(scoped_payload, retrieval_keywords)
        timer.start("scoped_pass")
        scoped = await company_scoped_pass(req.query, allowed_companies,
                                           payload_base=scoped_payload, client=client)
        timer.stop("scoped_pass")

    scoped_used = scoped is not None and scoped.used
    if scoped_used:
        assert scoped is not None
        answer, all_citations = scoped.answer, scoped.citations
        first_weak_reason = None
    else:
        timer.start("first_pass")
        try:
            answer, all_citations, _, _, first_weak_reason = await execute_query_pass(
                retrieval_mode, req.query, retrieval_keywords)
        except Exception as exc:
            # A scoped pass that could not generate has already degraded to this path. If THIS path fails
            # too, the caller still gets a served request with the honest decline, not a 500 - but only for
            # a request the scoped pass actually attempted. Every other request re-raises exactly as it did
            # before this branch existed, so the flag-off envelope and status are untouched.
            if scoped is None or not scoped.meta.get("generation_error"):
                raise
            scoped.meta["fallback_error"] = f"fallback_pass_failed:{type(exc).__name__}"
            answer = no_scoped_material_message(list(scoped.meta.get("companies") or []))
            # No weak-signal reason: a decline must not trigger the evidence-adding stages, which would
            # search unscoped again and could put another company's text back into the answer.
            all_citations, first_weak_reason = [], None
        timer.stop("first_pass")
    citations_raw = len(all_citations)

    # Compute weak signal from first pass
    first_weak_signal = first_weak_reason is not None

    # ── Multi-query trigger decision ────────────────────────────────────
    mq_enabled = settings.multi_query_enabled
    mq_triggered = False
    mq_trigger_reason = "none"
    mq_error = None
    mq_rewrite_count = 0

    if mq_enabled and not scoped_used:
        mq_triggered, mq_trigger_reason = should_trigger_multi_query(
            req.query,
            transcript_keywords=mq_transcript_keywords,
            long_query_words=settings.multi_query_long_query_words,
            weak_signal=first_weak_signal,
        )

    if scoped_used:
        mq_trigger_reason = "skipped_company_scoped_pass"

    # ── Multi-query expansion (if triggered and enabled) ────────────────
    merged_citations = all_citations  # default: single-query path

    if mq_triggered:
        timer.start("multi_query")
        groups = [all_citations]
        total_before_dedupe = len(all_citations)
        total_after_dedupe = len(all_citations)

        # Generate rewrites via bypass mode
        rewrites = await generate_rewrites_via_bypass(
            client,
            req.query,
            settings.multi_query_rewrite_count,
        )
        mq_rewrite_count = len(rewrites)

        if rewrites:
            # Retrieve citations for each rewrite
            for rw_query in rewrites:
                try:
                    # A rewrite is a different query, so it gets its own keyword step:
                    # keywords extracted from the original question would retrieve for
                    # the wrong text.
                    _, rw_citations, _, _, _ = await execute_query_pass(
                        retrieval_mode, rw_query, await keywords_for(rw_query))
                    groups.append(rw_citations)
                except Exception:
                    mq_error = "rewrite_retrieval_failed"
                    break
            if mq_error:
                # Fail open to original single-query path
                merged_citations = all_citations
                total_before_dedupe = len(all_citations)
                total_after_dedupe = len(all_citations)
            else:
                # Merge and dedupe citations (stable order: original -> rewrite1 -> rewrite2)
                total_before_dedupe = sum(len(g) for g in groups)
                merged_citations = merge_and_dedupe_citations(groups)
                total_after_dedupe = len(merged_citations)
        else:
            mq_error = "rewrite_generation_failed"
            # Fail open to original single-query path
            merged_citations = all_citations
            total_before_dedupe = len(all_citations)
            total_after_dedupe = len(all_citations)
        timer.stop("multi_query")
    else:
        total_before_dedupe = len(all_citations)
        total_after_dedupe = len(all_citations)

    # ── Fallback (additive) ─────────────────────────────────────────────
    # A weak primary pass ADDS evidence; it does not replace a good answer.
    # A precise answer citing a single document is not a failure, so the
    # naive-mode answer is only used when the primary answer is empty.
    weak_reason = None
    if first_weak_reason and retrieval_mode != "bypass" and not scoped_used:
        fallback_used = True
        fallback_reason = first_weak_reason
        fallback_mode = "naive"
        primary_answer = answer

        fallback_answer, all_citations_fallback, _, _, _ = await execute_query_pass(
            fallback_mode, req.query
        )

        # Primary citations stay first; fallback evidence is appended.
        groups_fallback = [merged_citations, all_citations_fallback]
        if mq_triggered and not mq_error:
            for rw_query in (rewrites if rewrites else []):
                try:
                    _, rw_citations, _, _, _ = await execute_query_pass(fallback_mode, rw_query)
                    groups_fallback.append(rw_citations)
                except Exception:
                    mq_error = "rewrite_retrieval_failed"
                    break
        merged_citations = merge_and_dedupe_citations(groups_fallback)

        if not primary_answer.strip():
            answer = fallback_answer
            fallback_answer_used = True

    # ── M1: asked-identifier grounding (FLAG ONLY, GL-08) ─────────────────
    # 8 of 12 unanswerable synthetic probes were answered with an outcome for a code that
    # exists in no document. This records whether the identifier the caller named is present
    # in the evidence; it changes nothing else - not the answer, not the citations, not the
    # status code. Off by default, and when off nothing here even touches query_scope, so the
    # shipped envelope is byte-identical to before.
    #
    # The evidence is the reference list of the pass that produced the answer, NOT the
    # citation list the caller receives: that one is company-scoped and truncated to
    # CITATION_TOP_K, while the model saw everything the pass returned.
    grounding_result: dict[str, Any] | None = None
    if settings.grounding_check_asked_identifier:
        grounding_evidence = all_citations_fallback if fallback_answer_used else all_citations
        grounding_result = grounding.asked_identifier_grounding(req.query, answer, grounding_evidence)
        # Which pass the verdict was computed from, so a later run can tell a retrieval miss
        # from a grounding miss.
        grounding_result["evidence_pass"] = "fallback_naive" if fallback_answer_used else "primary"
        grounding_result["check_enabled"] = True

    # ── GraphRAG adaptive expansion (after merge, before scope filter) ───
    graph_enabled = settings.graph_expansion_enabled
    graph_error = None
    graph_applied = False
    graph_seed_count = 0
    graph_neighbor_count = 0
    graph_hops_used = 0

    if graph_enabled and not scoped_used:
        try:
            if not is_graph_expansion_target(req.query):
                graph_error = "graph_query_family_skipped"
            else:
            # Extract entities from top seed citations
                seed_count_cfg = settings.graph_seed_citation_count
                seed_citations = merged_citations[:seed_count_cfg]
                entities = await extract_entities_via_llm(
                    client, seed_citations, seed_count=seed_count_cfg, query=req.query
                )
                graph_seed_count = len(entities)

                if entities:
                    max_neighbors_cfg = min(settings.graph_expansion_max_neighbors, 3)
                    neighbors_1hop, err_1hop, hops_1 = await expand_graph_neighbors(
                        client, entities, max_neighbors=max_neighbors_cfg, hops=1
                    )
                    graph_error = err_1hop
                    graph_hops_used = 1 if neighbors_1hop else 0

                    if not err_1hop:
                        filtered_neighbors = filter_graph_neighbors_for_query(req.query, neighbors_1hop)
                        graph_neighbor_count = len(filtered_neighbors)

                        # no-improvement-no-merge guard
                        query_terms = {t for t in re.findall(r"[A-Za-z0-9_]+", req.query.lower()) if len(t) > 2}

                        def term_overlaps(items: list[dict[str, Any]]) -> set[str]:
                            overlaps: set[str] = set()
                            for item in items:
                                text = (str(item.get("content", "")) + " " + str(item.get("path", ""))).lower()
                                overlaps.update(term for term in query_terms if term in text)
                            return overlaps

                        base_overlaps = term_overlaps(merged_citations)
                        graph_overlaps: set[str] = set()
                        for item in filtered_neighbors:
                            text = f"{item.get('seed_entity','')} {item.get('related_entity','')} {item.get('relationship','')} {item.get('context','')}".lower()
                            graph_overlaps.update(term for term in query_terms if term in text)

                        if filtered_neighbors and graph_overlaps.issubset(base_overlaps):
                            graph_error = "graph_no_improvement"
                        elif filtered_neighbors:
                            merged_citations = merge_graph_expansion(merged_citations, filtered_neighbors)
                            graph_applied = True
                        else:
                            graph_error = graph_error or "graph_no_improvement"

        except Exception as exc:
            graph_error = str(exc)
            # Fail-open: merged_citations unchanged

    # Build graph metadata (always populated)
    graph_meta = build_graph_metadata(
        enabled=graph_enabled,
        applied=graph_applied,
        error=graph_error,
        seed_count=graph_seed_count,
        neighbor_count=graph_neighbor_count,
        hops_used=graph_hops_used,
    )

    graph_native_enabled = settings.graph_native_enabled
    graph_native_route = classify_graph_route(req.query)
    graph_native_applied = False
    graph_native_error = None
    graph_native_seed_labels: list[str] = []
    graph_native_result_count = 0
    graph_evidence: list[dict[str, Any]] = []

    if graph_native_enabled and graph_native_route == "graph":
        timer.start("graph_native")
        graph_evidence, graph_native_error, graph_native_seed_labels = await fetch_graph_native_evidence(
            client,
            req.query,
            max_seeds=settings.graph_native_max_seeds,
            max_depth=settings.graph_native_max_depth,
            max_nodes=settings.graph_native_max_nodes,
        )
        timer.stop("graph_native")
        graph_native_result_count = len(graph_evidence)
        graph_native_applied = graph_native_result_count > 0 and graph_native_error is None
    elif graph_native_enabled:
        graph_native_error = "graph_native_query_family_skipped"

    # ── Apply scope filter, rerank, truncate on merged citations ────────
    citations_merged = len(merged_citations)
    timer.start("rerank")
    final_citations, rerank_meta = await apply_scope_rerank_truncate(merged_citations, req.query)
    timer.stop("rerank")

    # ── Build query_scope metadata ──────────────────────────────────────
    query_scope: dict[str, Any] = {
        "company": requested_company,
        "mode": "company" if requested_company is not None else "unscoped",
        "policy": {
            "scoped_query_behavior": "exact_company_match_only" if requested_company is not None else "include_all_upstream_citations",
            "unscoped_docs_in_scoped_queries": False,
            "unscoped_docs_in_unscoped_queries": True,
            "enforcement": "gateway_citation_filter" if requested_company is not None else "none",
            "hard_multi_tenant_isolation": False,
        },
        "retrieval_mode_used": retrieval_mode,
        "fallback_used": fallback_used,
        "fallback_reason": fallback_reason,
        "fallback_answer_used": fallback_answer_used,
        "explicit_mode": explicit_mode,
        "transcript_like_query": transcript_like,
        "top_k_used": top_k,
        "chunk_top_k_used": chunk_top_k,
        "rerank_enabled": rerank_meta["rerank_enabled"],
        "rerank_applied": rerank_meta["rerank_applied"],
        "rerank_error": rerank_meta["rerank_error"],
        "rerank_input_count": rerank_meta["rerank_input_count"],
        "rerank_output_count": rerank_meta["rerank_output_count"],
    }

    # Add multi-query metadata
    mq_meta = build_multi_query_metadata(
        enabled=mq_enabled,
        triggered=mq_triggered,
        trigger_reason=mq_trigger_reason,
        rewrite_count=mq_rewrite_count,
        error=mq_error,
        candidate_count_before_dedupe=total_before_dedupe,
        candidate_count_after_dedupe=total_after_dedupe,
    )
    query_scope.update(mq_meta)

    # Add graph expansion metadata
    query_scope.update(graph_meta)
    query_scope.update(
        build_graph_native_metadata(
            enabled=graph_native_enabled,
            applied=graph_native_applied,
            error=graph_native_error,
            seed_labels=graph_native_seed_labels,
            result_count=graph_native_result_count,
        )
    )
    query_scope["graph_native_route"] = graph_native_route

    if mode_uses_keyword_extraction(retrieval_mode):
        # Only for the modes where LightRAG would extract keywords itself, so a
        # naive/bypass envelope keeps the keys it had. `supplied_passes` < `passes`
        # means a keyword step ran but its result was not usable, and that pass went
        # upstream with LightRAG extracting its own keywords - the failure mode this
        # block exists to make visible.
        query_scope["keyword_step"] = keyword_step

    combined_evidence = fuse_graph_and_vector_evidence(final_citations, graph_evidence)

    graph_synthesis_applied = False
    graph_synthesis_error = None
    timer.start("synthesis")
    if not settings.graph_synthesis_replace_answer:
        graph_synthesis_error = "graph_synthesis_replacement_disabled"
    elif graph_native_applied and combined_evidence:
        synthesized_answer, graph_synthesis_error = await synthesize_graph_aware_answer(client, req.query, combined_evidence)
        if is_graph_synthesis_answer_usable(synthesized_answer):
            answer = synthesized_answer
            graph_synthesis_applied = True
        elif synthesized_answer:
            graph_synthesis_error = "weak_graph_synthesis_answer"
    timer.stop("synthesis")

    query_scope.update({
        "graph_synthesis_applied": graph_synthesis_applied,
        "graph_synthesis_error": graph_synthesis_error,
    })

    if grounding_result is not None:
        # Added only when the flag is on: with the flag off this key does not exist, which is
        # what keeps the shipped response byte-for-byte what it was.
        query_scope["grounding"] = grounding_result

    if scoped is not None and scoped.meta:
        # Logged even when the pass did not run (used=False): a scoped pass whose retrieval routes were
        # both rejected degrades to citation filtering, and the request must still say why in the log
        # rather than look like an ordinary unscoped answer.
        query_scope["scoped_pass"] = scoped.meta
    if scoped_used and scoped is not None:
        query_scope["stages_skipped_for_scope"] = [
            "multi_query", "naive_fallback", "graph_expansion"]
    if company_scope_meta is not None:
        # Added only with the flag on, so an off-flag envelope is byte-identical. `company` and
        # `mode` above keep their existing meaning (what the CALLER asked for); this block is what
        # the question itself named, including the names it almost named.
        query_scope["company_scope"] = company_scope_meta
        if allowed_companies:
            query_scope["mode"] = company_scope_meta["company_mode"]
            if len(allowed_companies) == 1:
                query_scope["company"] = allowed_companies[0]
            query_scope["companies"] = allowed_companies

    if requested_company is not None or allowed_companies:
        if settings.company_scope_enforcement == "retrieval":
            if scoped is not None and scoped.meta.get("generation_error"):
                query_scope["warning"] = ("The company-scoped generation failed, so this answer is the "
                                          "gateway's decline or the citation-filtered fallback, not a "
                                          "regenerated scoped answer")
            else:
                query_scope["warning"] = ("The answer was regenerated from the retrieved references that "
                                          "join a named company's documents; the rest of LightRAG's index "
                                          "was still searched, and references the gateway cannot attribute "
                                          "to any company were dropped")
        else:
            query_scope["warning"] = "Company scoping is enforced on gateway-returned citations only; this packet does not claim hard isolation inside LightRAG itself"

    emit_query_log(
        request_id=request_id,
        query=req.query,
        company=requested_company,
        mode_requested=req.mode,
        mode_used=retrieval_mode,
        top_k=top_k,
        chunk_top_k=chunk_top_k,
        query_scope=query_scope,
        citations_raw=citations_raw,
        citations_merged=citations_merged,
        citations_final=len(final_citations),
        answer=answer if isinstance(answer, str) else "",
        timer=timer,
        started=t_start,
    )

    envelope = ok({"answer": answer, "citations": final_citations, "graph_evidence": graph_evidence, "combined_evidence": combined_evidence, "query_scope": query_scope})
    # The caller needs the same handle the log line carries.
    envelope.meta["request_id"] = request_id
    return envelope


@app.post("/generate-document", response_model=Envelope, dependencies=[Depends(require_bearer)])
async def generate(req: GenerateDocumentRequest):
    return ok(await generate_document(req.query, req.document_type))


@app.post("/ingest/reindex", response_model=Envelope, dependencies=[Depends(require_bearer)])
async def reindex(req: ReindexRequest):
    scope = req.model_dump(exclude_none=True)
    selectors = {key: value for key, value in scope.items() if key != "force"}
    if not selectors:
        raise HTTPException(status_code=400, detail="Reindex requires at least one selector")

    documents = await select_documents_for_reindex(
        document_id=req.document_id,
        path=req.path,
        status=req.status,
        validation_state=req.validation_state,
        company=req.company,
        source_type=req.source_type,
    )
    if not documents:
        raise HTTPException(status_code=404, detail="No documents matched the reindex scope")

    queued: list[dict] = []
    blocked: list[dict] = []

    for doc in documents:
        block = reindex_block_reason(doc, force=req.force)
        if block is not None:
            reason, message = block
            blocked.append(
                {
                    "document_id": doc.get("document_id"),
                    "path": doc.get("path"),
                    "status": doc.get("status"),
                    "validation_state": doc.get("validation_state"),
                    "query_ready": doc.get("query_ready"),
                    "readiness_reason": reason,
                    "message": message,
                }
            )
            continue

        await update_document_state(
            str(doc.get("path")),
            status="pending",
            error_stage="reindex",
            error_code="reindex_requested",
            error_message="Operator requested reindex; worker will resubmit through normal flow",
            error_detail=json.dumps({"force": req.force, "scope": selectors}, sort_keys=True),
            last_error=None,
            track_id=None,
            query_ready=False,
            retry_count=0,
            ingested_at=None,
            warnings_json=build_reindex_warnings_json(doc.get("warnings_json"), force=req.force, scope=selectors, doc=doc),
        )
        queued.append(
            {
                "document_id": doc.get("document_id"),
                "path": doc.get("path"),
                "previous_status": doc.get("status"),
                "previous_validation_state": doc.get("validation_state"),
                "previous_readiness_reason": doc.get("readiness_reason"),
                "queued_status": "pending",
                "worker_action": "rescan_and_resubmit",
            }
        )

    return ok(
        {
            "queued": bool(queued),
            "scope": selectors,
            "force": req.force,
            "selection_count": len(documents),
            "queued_count": len(queued),
            "blocked_count": len(blocked),
            "queued_documents": queued,
            "blocked_documents": blocked,
        }
    )


@app.post("/lexical/rebuild", response_model=Envelope, dependencies=[Depends(require_bearer)])
async def lexical_rebuild():
    """GRAG-104: rebuild the gateway's lexical (BM25) index from LightRAG's chunk store.

    The report is counts only — chunks, documents, tokens, when it was rebuilt, how fresh the
    source file is — never chunk text. The rebuild is atomic (a sibling file, then rename), so
    this is safe to run while queries are in flight. Reads the LightRAG directory read-only by
    configuration (LEXICAL_CHUNKS_DIR); nothing here writes to it.
    """
    try:
        summary = await asyncio.to_thread(lexical_leg.rebuild_index)
    except lexical_leg.LexicalError as exc:
        raise HTTPException(status_code=503, detail=exc.reason)
    return ok({"lexical": summary})


@app.get("/lexical/status", response_model=Envelope, dependencies=[Depends(require_bearer)])
async def lexical_status():
    """Index counts and source freshness (or null when nothing is built yet). Counts only."""
    try:
        summary = await asyncio.to_thread(lexical_leg.index_summary)
    except Exception as exc:  # a corrupt index must answer, not 500 the operator
        return ok({"lexical": None, "lexical_error": type(exc).__name__})
    return ok({"lexical": summary})


@app.get("/api/version")
async def api_version():
    resp = await client.proxy("GET", "/api/version")
    return Response(content=resp.content, media_type=resp.headers.get("content-type", "application/json"))


@app.get("/api/tags")
async def api_tags():
    resp = await client.proxy("GET", "/api/tags")
    return Response(content=resp.content, media_type=resp.headers.get("content-type", "application/json"))


@app.get("/api/ps")
async def api_ps():
    resp = await client.proxy("GET", "/api/ps")
    return Response(content=resp.content, media_type=resp.headers.get("content-type", "application/json"))


@app.post("/api/generate")
async def api_generate(request: Request):
    body = await request.body()
    bridged = await maybe_handle_ollama_bridge(body, response_kind="generate")
    if bridged is not None:
        return bridged
    resp = await client.proxy("POST", "/api/generate", body=body, content_type=request.headers.get("content-type"))
    content = resp.content
    media_type = resp.headers.get("content-type", "application/json")
    if request_wants_stream(body):
        content = normalize_ollama_stream_response(resp.content, response_key="response")
        media_type = "application/x-ndjson"
    return Response(content=content, media_type=media_type)


@app.post("/api/chat")
async def api_chat(request: Request):
    body = await request.body()
    bridged = await maybe_handle_ollama_bridge(body, response_kind="chat")
    if bridged is not None:
        return bridged
    resp = await client.proxy("POST", "/api/chat", body=body, content_type=request.headers.get("content-type"))
    content = resp.content
    media_type = resp.headers.get("content-type", "application/json")
    if request_wants_stream(body):
        content = normalize_ollama_stream_response(resp.content, response_key="message")
        media_type = "application/x-ndjson"
    return Response(content=content, media_type=media_type)


# ── OpenAI-compatible door: the only Open WebUI path that can carry citations ──
# The Ollama door stays exactly as it is. This door re-runs the same bridge
# answer (same prompt extraction, same history extraction, same keyword and
# rewrite steps, same upstream payload) and only re-packages it as an OpenAI
# chat completion, because Open WebUI 0.12.0 drops every extra key on an
# Ollama-native response and reads citations only from
# choices[0].delta.annotations[].url_citation on a STREAMING chat completion
# (see app/openai_bridge.py for the file:line evidence).
#
# Bearer-authed, unlike the Ollama door: this door exposes the same corpus, so
# it carries the key the gateway's other corpus doors require (RAG_API_KEY).

def citation_entries(citations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """(label, company) per reference, in Sources-block order, deduped by label.

    Uses the same path keys and the same company rule as build_sources_block, so
    the chip labels and the text block cannot drift apart.
    """
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for citation in citations:
        if not isinstance(citation, dict):
            continue
        path = extract_citation_path(citation)
        if not path:
            continue
        label = path.rsplit("/", 1)[-1]
        if not label or label in seen:
            continue
        seen.add(label)
        company = citation.get("company")
        entry = {
            "label": label,
            "company": company if isinstance(company, str) and company.strip() else None,
        }
        # IMG-09: the same evidence string the Sources line shows, for the annotation
        # title. The KEY itself only exists when the flag attached image evidence, so
        # flag-off entries (and their pinned tests) are byte-identical.
        note = image_citations.note_text(citation.get("image_source"))
        if note:
            entry["image_note"] = note.strip()
        entries.append(entry)
    return entries


def build_door_citations(citations: list[dict[str, Any]]
                         ) -> tuple[list[dict[str, Any]], str | None]:
    """Annotations for one door answer, plus the reason there are none."""
    return citation_annotations(
        citation_entries(citations),
        base_url=settings.bridge_citation_base_url,
        limit=settings.bridge_citation_limit,
        enabled=settings.bridge_citations_enabled,
    )


@app.get("/v1/models")
async def v1_models(_: None = Depends(require_bearer)):
    """OpenAI model listing for an Open WebUI OpenAI connection."""
    return Response(content=json.dumps(openai_models_payload()), media_type="application/json")


@app.post("/v1/chat/completions")
async def v1_chat_completions(request: Request, _: None = Depends(require_bearer)):
    payload = parse_json_body(await request.body())
    invalid = openai_request_invalid_reason(payload)
    if invalid:
        raise HTTPException(status_code=422, detail=invalid)

    model = str(payload.get("model") or OPENAI_BRIDGE_MODEL)
    wants_stream = bool(payload.get("stream"))
    request_id = new_request_id()
    citations: list[dict[str, Any]] = []
    answer = await answer_ollama_bridge_prompt(payload, request_id=request_id, citation_sink=citations)

    annotations, skipped_reason = build_door_citations(citations)
    text = answer
    if annotations and wants_stream and SOURCES_MARKER in text:
        # On the streaming path the annotations replace the text block, so the
        # operator gets one source list rather than a chip row plus a duplicate
        # block in the answer body. The strip is the same split the
        # conversation-history path already uses.
        #
        # On the NON-streaming path the block stays: Open WebUI 0.12.0 has no
        # annotation handler there, so stripping would leave that answer with no
        # sources at all. The annotations are still attached to the message
        # because that is where the OpenAI schema puts them.
        text = text.split(SOURCES_MARKER, 1)[0]
    emit_openai_bridge_log(
        request_id=request_id,
        model=model,
        stream=wants_stream,
        answer_chars=len(text),
        reference_count=len(citations),
        citations_emitted=len(annotations),
        citations_skipped_reason=skipped_reason,
        sources_block_included=SOURCES_MARKER in text,
    )

    completion_id = new_completion_id()
    created = int(time.time())
    if not wants_stream:
        body = chat_completion_body(model, completion_id=completion_id, created=created,
                                   content=text, annotations=annotations or None)
        return Response(content=json.dumps(body), media_type="application/json")

    async def events():
        # One event per yielded chunk: Open WebUI iterates the body iterator and
        # parses each item whole, so two events in one chunk fail to parse.
        yield sse_event(chat_completion_chunk(
            model, completion_id=completion_id, created=created, role="assistant", content=text))
        yield sse_event(chat_completion_chunk(
            model, completion_id=completion_id, created=created,
            annotations=annotations or None, finish_reason="stop"))
        yield "data: [DONE]\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")
