"""Structured per-request logging for the gateway (GRAG-14, Stage 1 adapted).

Two log paths, one JSON line per request, written to stdout so it lands in
container logs, and additionally appended to ``QUERY_LOG_PATH`` when set:

* ``endpoint="bridge"`` — the Ollama-compatible direct bridge
  (``/api/chat`` / ``/api/generate`` for model ``lightrag:latest``). The
  bridge forwards operator-corpus prompts typed by end users, so **the prompt
  text is never logged** — only a short SHA-256 hash of it.
* ``endpoint="query"`` — the gateway ``/query`` pipeline. Per issue-07 the
  query text itself is logged (it is the operator's own corpus), alongside
  the ``query_scope`` metadata the pipeline already computes.

Logging must never break a query: every emit is wrapped and swallowed.

Bridge field meanings:

``prompt_sha256``      first 16 hex chars of sha256(prompt); never the prompt
``prompt_chars``       characters in the prompt the bridge received (never the text)
``forwarded_chars``    characters actually forwarded after the task-prompt cap
                       (packet-24); present only when the caller passed it, i.e.
                       on the ``### Task:`` short-circuit path
``task_prompt``        True when the prompt is an OpenWebUI ``### Task:`` call
``history_messages``   conversation_history entries actually sent upstream
``payload_params``     retrieval parameters sent to LightRAG (never the query)
``duration_ms``        whole bridge call, entry to answer ready
``status``             upstream HTTP status, or ``"exception"``
``exception_class``    exception class name when the upstream call failed
``answer_chars_raw``   aggregated stream characters before the reasoning strip
``reasoning_chars_removed``  characters removed by the reasoning strip
``answer_chars_final`` final answer characters (post-strip, incl. Sources)
``answer_words_final`` final answer word count
``reference_count``    LightRAG references returned
``canned_failure``     answer equals LightRAG's canned no-context response
``keyword_source``     keyword step outcome: llm | llm_unwrapped | fallback |
                       rejected | error | off (issue-08 keyword fix)
``keyword_attempts``   keyword LLM attempts made (1 + retries used)
``keyword_failure_reasons``  enum strings only, never payload or query text
``keyword_hl_count`` / ``keyword_ll_count``  supplied keyword list sizes
``keyword_step_ms``    wall time of the whole keyword step
``keyword_seeded``     the origin query had to be seeded into the low-level list to
                       make the payload suppress LightRAG's own keyword extraction
``honest_failure``     user saw the explicit keyword-failure message instead
                       of a canned or blank answer
``rewrite_source``     standalone-query rewrite outcome: rewritten |
                       unchanged | fallback | skipped_no_history | off |
                       error (GRAG-41)
``rewrite_attempts``   rewrite LLM attempts made (1 + retries used)
``rewrite_failure_reasons``  enum strings only, never prompt/history/query text
``rewrite_step_ms``    wall time of the whole rewrite step
``rewrite_len_ratio``  rewritten length / original length, or null
``rewrite_changed``    True when retrieval ran on a rewritten query
``empty_retries_used`` extra /query/stream attempts made because the answer
                       stream came back empty (0 when none were needed)

A third line type, ``endpoint="openai_bridge"``, records what the
OpenAI-compatible door handed the client for the SAME request id as its bridge
line (the bridge line says how the answer was produced; this one says what the
client was given):

``model``              the model id the client asked for (never a prompt)
``stream``             whether the client asked for a streamed completion
``answer_chars``       characters of answer text the client received
``reference_count``    LightRAG references behind that answer
``citations_emitted``  url_citation annotations attached (0 with the door off)
``citations_skipped_reason`` citations_off | base_url_unset | no_references,
                       or null when annotations were emitted
``sources_block_included`` True when the text Sources block is in the body the
                       client received (it is replaced by annotations only on a
                       streaming request whose annotations were emitted)
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

# LightRAG's canned no-context answer, taken from PROMPTS["fail_response"] in
# the installed LightRAG v1.5.7 source (/app/lightrag/prompt.py). Kept as a
# module constant so canned_failure detection is exact, not a guess.
CANNED_FAILURE_RESPONSE = (
    "Sorry, I'm not able to provide an answer to that question.[no-context]"
)

# A second no-context literal, and the one the 2026-12-15 incident actually returned.
# LightRAG's chat route answers "nothing retrieved" with this 40-character sentence at
# HTTP 200 — `app/api/routers/query_routes.py` in the v1.5.7 image, its no-context early
# returns near :616 and :721 (read off the incident's stack of evidence in
# agents/lead/briefs/worker-visible-llm-failure.md, not out of the image itself). It is a
# different string from PROMPTS["fail_response"] above. Only one of the two was recognised
# here, so an unavailable answer LLM looked like an ordinary `canned_failure=false` answer in
# the log and in the UI. Both literals are now detected; a genuine "nothing relevant in the
# corpus" still reads the same to the user and is still distinguished in the log by whether the
# gateway's own steps failed.
NO_CONTEXT_CHAT_RESPONSE = "No relevant context found for the query."

CANNED_FAILURE_RESPONSES = (CANNED_FAILURE_RESPONSE, NO_CONTEXT_CHAT_RESPONSE)


def new_request_id() -> str:
    """Short request id, also returned in the response envelope ``meta``."""
    return uuid.uuid4().hex[:12]


def prompt_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]


def is_canned_failure(answer: str) -> bool:
    """True when the answer is one of LightRAG's canned no-context responses.

    Two literals, because the image has two (see `CANNED_FAILURE_RESPONSES`). Matching both
    is what makes an infrastructure failure countable: before this, the chat-route literal
    passed through as a normal answer and as `canned_failure=false`.
    """
    if not isinstance(answer, str):
        return False
    stripped = answer.strip()
    return any(literal in answer or stripped == literal
               for literal in CANNED_FAILURE_RESPONSES)


class StageTimer:
    """Accumulate per-stage wall time for the /query pipeline."""

    def __init__(self) -> None:
        self._started: dict[str, float] = {}
        self.elapsed_ms: dict[str, int] = {}

    def start(self, name: str) -> None:
        self._started[name] = time.perf_counter()

    def stop(self, name: str) -> None:
        t0 = self._started.pop(name, None)
        if t0 is not None:
            self.elapsed_ms[name] = int(round((time.perf_counter() - t0) * 1000))

    def add(self, name: str, elapsed_ms: int) -> None:
        """Accumulate time for a stage that runs several times in one request.

        The keyword step runs once per retrieval pass, so a start/stop pair would
        report only the last one (2026-12-03, keyword supply on the /query door).
        """
        self.elapsed_ms[name] = int(self.elapsed_ms.get(name, 0)) + int(round(elapsed_ms))

    def total_ms(self, started: float) -> int:
        return int(round((time.perf_counter() - started) * 1000))


def _emit(line: dict[str, Any]) -> None:
    """Write one JSON line to stdout and, when configured, to QUERY_LOG_PATH.

    Never raises: a failure to log is not a failure to answer.
    """
    try:
        text = json.dumps(line, ensure_ascii=False, default=str)
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
        path = os.environ.get("QUERY_LOG_PATH")
        if path:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(text + "\n")
    except Exception:
        pass


def emit_rerank_gate_log(stats: dict[str, Any], *, request_id: str | None = None) -> None:
    """One JSON line per rerank-gate request: the whole cost decision, no text.

    Counts, enums and token numbers only - no query, no document, no score. That is what
    makes the line safe to keep on in production and safe to grep during an incident:
    `status` says whether the reranker was asked at all, and the `dropped_*` / `tokens_*`
    fields say what the bound cost. `docs/ops/rerank-cost-runbook.md` reads these.
    """
    line = {"event": "rerank_gate"}
    if request_id:
        line["request_id"] = request_id
    line.update({key: value for key, value in stats.items() if value is not None})
    _emit(line)


def start_bridge_log(
    request_id: str,
    *,
    prompt: str,
    task_prompt: bool,
    history_count: int,
    payload_params: dict[str, Any],
    backend: str = "lightrag_direct",
    forwarded_chars: Optional[int] = None,
) -> dict[str, Any]:
    """Open a bridge log record. Call emit_bridge_log to finish it.

    Only lengths are recorded, never prompt text. ``forwarded_chars`` is the
    length actually sent upstream after capping; it is omitted unless the
    caller supplies it (the task short-circuit path does).
    """
    record: dict[str, Any] = {
        "request_id": request_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "endpoint": "bridge",
        "backend": backend,
        "task_prompt": task_prompt,
        "history_messages": history_count,
        "prompt_sha256": prompt_sha256(prompt),
        "prompt_chars": len(prompt or ""),
        "payload_params": {
            k: v
            for k, v in payload_params.items()
            if k in ("mode", "top_k", "chunk_top_k", "max_entity_tokens",
                     "max_relation_tokens", "max_total_tokens", "enable_rerank",
                     "response_type", "include_references")
        },
        "_t0": time.perf_counter(),
    }
    if forwarded_chars is not None:
        record["forwarded_chars"] = forwarded_chars
    return record


def emit_bridge_log(
    fields: dict[str, Any],
    *,
    status: Any = None,
    exception: BaseException | None = None,
    answer_chars_raw: int = 0,
    reasoning_chars_removed: int = 0,
    answer_chars_final: int = 0,
    answer_words_final: int = 0,
    reference_count: int = 0,
    canned_failure: bool = False,
    honest_failure: bool = False,
    llm_unavailable: bool = False,
    failure_stage: Optional[str] = None,
    keyword_source: str = "off",
    keyword_attempts: int = 0,
    keyword_failure_reasons: Optional[list] = None,
    keyword_hl_count: int = 0,
    keyword_ll_count: int = 0,
    keyword_step_ms: int = 0,
    keyword_seeded: bool = False,
    rewrite_source: str = "off",
    rewrite_attempts: int = 0,
    rewrite_failure_reasons: Optional[list] = None,
    rewrite_step_ms: int = 0,
    rewrite_len_ratio: Optional[float] = None,
    rewrite_changed: bool = False,
    empty_retries_used: int = 0,
    lexical_enabled: bool = False,
    lexical_candidates: int = 0,
    fused_pool_size: int = 0,
    lexical_only_chunks: int = 0,
    lexical_fallback: Optional[str] = None,
    lexical_generation_route: Optional[str] = None,
    lexical_context_chunks_used: int = 0,
    lexical_context_trimmed: int = 0,
    lexical_prompt_version: Optional[str] = None,
    image_cited: int = 0,
) -> None:
    """Finish and write a bridge log line. Swallows all logging errors."""
    try:
        line = {k: v for k, v in fields.items() if not k.startswith("_")}
        line["duration_ms"] = int(round((time.perf_counter() - fields.get("_t0", time.perf_counter())) * 1000))
        if exception is not None:
            line["status"] = "exception"
            line["exception_class"] = type(exception).__name__
        else:
            line["status"] = status
        line.update(
            {
                "answer_chars_raw": answer_chars_raw,
                "reasoning_chars_removed": reasoning_chars_removed,
                "answer_chars_final": answer_chars_final,
                "answer_words_final": answer_words_final,
                "reference_count": reference_count,
                "image_cited": image_cited,
                "canned_failure": bool(canned_failure),
                # Reasoning-only completion (G3 category 4): the raw stream had
                # text but the stripped answer is empty. ``reasoning_only`` is
                # the stricter case where the strip removed (almost) all of it.
                "answer_empty_after_strip": bool(
                    answer_chars_raw > 0 and answer_chars_final == 0
                ),
                "reasoning_only": bool(
                    answer_chars_raw > 0
                    and answer_chars_final == 0
                    and reasoning_chars_removed > 0
                ),
                # Issue-08 keyword fix. Counts and enum strings only: keyword
                # lists are query-text derivatives and are never logged.
                "honest_failure": bool(honest_failure),
                # Visible-failure rule (2026-12-15): `llm_unavailable` is true exactly when
                # the user was told the answer service is unavailable, and `failure_stage`
                # names which of our two LLM dependencies failed — "keyword" (the gateway's
                # own keyword step exhausted its attempts on an infrastructure reason) or
                # "answer" (the retrieval/answer call itself raised, or came back with no
                # answer text at all). A genuine no-context result sets neither.
                "llm_unavailable": bool(llm_unavailable),
                "failure_stage": failure_stage,
                "keyword_source": keyword_source,
                "keyword_attempts": keyword_attempts,
                "keyword_failure_reasons": list(keyword_failure_reasons or []),
                "keyword_hl_count": keyword_hl_count,
                "keyword_ll_count": keyword_ll_count,
                "keyword_step_ms": keyword_step_ms,
                "keyword_seeded": bool(keyword_seeded),
                # GRAG-41 rewrite step: counts/enums/ratio only - the
                # rewritten query, conversation and prompt are never logged.
                "rewrite_source": rewrite_source,
                "rewrite_attempts": rewrite_attempts,
                "rewrite_failure_reasons": list(rewrite_failure_reasons or []),
                "rewrite_step_ms": rewrite_step_ms,
                "rewrite_len_ratio": rewrite_len_ratio,
                "rewrite_changed": bool(rewrite_changed),
                # Count only: the retried request body and the empty stream
                # content are never logged.
                "empty_retries_used": int(empty_retries_used),
                # GRAG-104 lexical leg: counts and one fallback-reason enum only. With
                # BRIDGE_LEXICAL_ENABLED off these read as an all-zero block; a run tells
                # "flag off" (lexical_enabled false) from "flag on, fell back"
                # (lexical_enabled true + lexical_fallback set) without ever logging chunk
                # text, chunk ids or query text.
                "lexical_enabled": bool(lexical_enabled),
                "lexical_candidates": int(lexical_candidates),
                "fused_pool_size": int(fused_pool_size),
                "lexical_only_chunks": int(lexical_only_chunks),
                "lexical_fallback": lexical_fallback,
                # GRAG-106: how the lexical generation was built and routed. Counts, enums
                # and a version string only.
                "lexical_generation_route": lexical_generation_route,
                "lexical_context_chunks_used": int(lexical_context_chunks_used),
                "lexical_context_trimmed": int(lexical_context_trimmed),
                "lexical_prompt_version": lexical_prompt_version,
            }
        )
        _emit(line)
    except Exception:
        pass


def emit_openai_bridge_log(
    *,
    request_id: str,
    model: str,
    stream: bool,
    answer_chars: int,
    reference_count: int,
    citations_emitted: int,
    citations_skipped_reason: Optional[str],
    sources_block_included: bool,
) -> None:
    """One line per OpenAI-compatible door request. Counts and ids only.

    The door shares the bridge line's request_id, so a run can join the two:
    the bridge line says how the answer was produced, this one says what the
    client was actually given. Prompt text is never logged here either.
    """
    try:
        _emit({
            "request_id": request_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "endpoint": "openai_bridge",
            "model": model,
            "stream": bool(stream),
            "answer_chars": int(answer_chars),
            "reference_count": int(reference_count),
            "citations_emitted": int(citations_emitted),
            "citations_skipped_reason": citations_skipped_reason,
            "sources_block_included": bool(sources_block_included),
        })
    except Exception:
        pass


def emit_query_log(
    *,
    request_id: str,
    query: str,
    company: str | None,
    mode_requested: str | None,
    mode_used: str,
    top_k: int,
    chunk_top_k: int,
    query_scope: dict[str, Any],
    citations_raw: int,
    citations_merged: int,
    citations_final: int,
    answer: str,
    timer: StageTimer,
    started: float,
    status: Any = 200,
    exception: BaseException | None = None,
) -> None:
    """Write one /query log line from the query_scope metadata already built."""
    try:
        grounding = query_scope.get("grounding") or {}
        scoped = query_scope.get("scoped_pass") or {}
        company_scope = query_scope.get("company_scope") or {}
        keywords = query_scope.get("keyword_step") or {}
        line = {
            "request_id": request_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "endpoint": "query",
            "query": query,
            "company": company,
            "mode_requested": mode_requested,
            "mode_used": mode_used,
            "top_k": top_k,
            "chunk_top_k": chunk_top_k,
            "citations_raw": citations_raw,
            "citations_merged": citations_merged,
            "citations_scoped": query_scope.get("rerank_input_count"),
            "citations_final": citations_final,
            "fallback_used": query_scope.get("fallback_used"),
            "fallback_reason": query_scope.get("fallback_reason"),
            "fallback_answer_used": query_scope.get("fallback_answer_used"),
            "mq_triggered": query_scope.get("mq_triggered"),
            "mq_trigger_reason": query_scope.get("mq_trigger_reason"),
            "mq_rewrite_count": query_scope.get("mq_rewrite_count"),
            "mq_error": query_scope.get("mq_error"),
            "graph_native_route": query_scope.get("graph_native_route"),
            "graph_native_applied": query_scope.get("graph_native_applied"),
            "graph_native_error": query_scope.get("graph_native_error"),
            "graph_seed_labels": query_scope.get("graph_native_seed_labels"),
            "graph_synthesis_applied": query_scope.get("graph_synthesis_applied"),
            "graph_synthesis_error": query_scope.get("graph_synthesis_error"),
            # Issue-08 keyword supply on this door (2026-12-03). Counts and enum strings
            # only, never keyword text: `keyword_supplied_passes` below `keyword_passes`
            # is the number that says a pass went upstream and let LightRAG extract its own
            # keywords, which is the failure the 2026-12-02 A/B measured.
            "keyword_passes": keywords.get("passes"),
            "keyword_supplied_passes": keywords.get("supplied_passes"),
            "keyword_sources": keywords.get("sources"),
            "keyword_failure_reasons": keywords.get("failure_reasons"),
            "keyword_seeded": keywords.get("seeded"),
            "rerank_applied": query_scope.get("rerank_applied"),
            "rerank_error": query_scope.get("rerank_error"),
            "rerank_input_count": query_scope.get("rerank_input_count"),
            "answer_chars": len(answer or ""),
            "canned_failure": is_canned_failure(answer or ""),
            # M1 asked-identifier grounding (GL-08). Counts and the caller's own identifiers,
            # never reference text: a later probe run can compute discrimination per shape
            # (how often a named identifier was unsupported) straight off this line.
            "grounding_checked": bool(query_scope.get("grounding")),
            "grounding_verdict": grounding.get("verdict"),
            "grounding_asked": grounding.get("asked"),
            "grounding_unsupported": grounding.get("unsupported"),
            "grounding_evidence_pass": grounding.get("evidence_pass"),
            "grounding_references_without_content": grounding.get("evidence_references_without_content"),
            # What the evidence LOOKED like, counts only. Without these two a run cannot say which
            # of the two failure stories it is: the store held the text and the answer invented an
            # identifier, or the response carried no chunk text at all and the verdict was decided
            # by an empty string. `..._content_shapes` counts string / list / empty / absent
            # references, so a shape change upstream shows up here before anyone scores a run.
            "grounding_references_with_content": grounding.get("references_with_content"),
            "grounding_references_content_shapes": grounding.get("references_content_shapes"),
            # The exact guard metric for enforcement. `grounding_unsupported` above is
            # asked-OR-asserted, so on its own it cannot answer "would enforcement have refused
            # this row?" without counting rows where only the answer added an extra code.
            "grounding_supported": grounding.get("supported"),
            "grounding_asked_unsupported": grounding.get("asked_unsupported"),
            # GL-10: what the question named and what the scoped pass did with it. Counts and
            # company names only - never reference text. `..._unattributable` is the number that
            # tells the operator how much of the corpus the scoped answer cannot see at all
            # (upload-door citations), so a scoped run can be read without guessing.
            "companies_detected": company_scope.get("companies"),
            "company_detected_from": company_scope.get("company_detected_from"),
            "company_candidates": company_scope.get("company_candidates"),
            "scoped_pass": bool(scoped),
            "scoped_pass_references_kept": scoped.get("references_kept"),
            "scoped_pass_references_dropped_other_company": scoped.get(
                "references_dropped_other_company"),
            "scoped_pass_references_unattributable": scoped.get("references_unattributable"),
            # One stored name, different bytes, different companies: the citation cannot be decided
            # from. Counted apart from a missing join so an operator can tell "the join is broken" from
            # "the corpus has colliding names" - the first is a bug, the second is an ingest problem.
            "scoped_pass_references_ambiguous": scoped.get("references_ambiguous"),
            "scoped_pass_dropped_by_context_cap": scoped.get("references_dropped_by_context_cap"),
            # `second_model_call` means a SECOND generation ran (the /query retrieval fallback). The
            # scoped generation itself is `scoped_pass_generated`; `model_calls` is the total. Hermes
            # flagged the old reading: the flag was true on 70/70 rows while every row cost one call.
            "scoped_pass_second_model_call": scoped.get("second_model_call"),
            "scoped_pass_generated": scoped.get("generated"),
            # A scoped question should cost one generation. `model_calls` counts every model call the
            # pass made (0 when it declined before generating, 2 when the /query retrieval fallback
            # forced a discarded answer), and the route keys say which retrieval ran and why.
            "scoped_pass_model_calls": scoped.get("model_calls"),
            "scoped_pass_retrieval_route": scoped.get("retrieval_route"),
            "scoped_pass_retrieval_fallback_reason": scoped.get("retrieval_fallback_reason"),
            # Status code and validation message from a rejected retrieval body (never chunk text): the
            # difference between "scoping found nothing" and "scoping never reached LightRAG".
            "scoped_pass_retrieval_errors": scoped.get("retrieval_errors"),
            "scoped_pass_keyword_hint_applied": scoped.get("keyword_hint_applied"),
            # Counts of what the retrieval-only endpoint returned (references, chunks, how many carried
            # text, how many had no path). Counts only - never chunk text.
            "scoped_pass_retrieval_shape": scoped.get("retrieval_shape"),
            # Retrieval sizing. The company filter throws most of what retrieval returns away, so a row
            # must say what was ASKED as well as what was kept: without these, "we asked for 20 chunks
            # out of a five-company index and 11 belonged to other companies" is indistinguishable from
            # "this company has no such document". `retrieval_rounds_detail` is the same numbers per
            # round, which is the only way to see whether the over-fetch and the widening paid for
            # themselves. Counts and settings only - never chunk text.
            "scoped_pass_retrieval_rounds": scoped.get("retrieval_rounds"),
            "scoped_pass_retrieval_calls": scoped.get("retrieval_calls"),
            "scoped_pass_retrieval_multiplier": scoped.get("retrieval_multiplier"),
            "scoped_pass_retrieval_top_k_requested": scoped.get("retrieval_top_k_requested"),
            "scoped_pass_retrieval_chunk_top_k_requested": scoped.get("retrieval_chunk_top_k_requested"),
            "scoped_pass_retrieval_not_scaled_reason": scoped.get("retrieval_not_scaled_reason"),
            "scoped_pass_retrieval_floor": scoped.get("retrieval_floor"),
            "scoped_pass_retrieval_ceiling": scoped.get("retrieval_ceiling"),
            "scoped_pass_retrieval_widened": scoped.get("retrieval_widened"),
            "scoped_pass_retrieval_widening_kept": scoped.get("retrieval_widening_kept"),
            "scoped_pass_retrieval_widen_skipped_reason": scoped.get(
                "retrieval_widen_skipped_reason"),
            "scoped_pass_references_returned": scoped.get("references_returned"),
            "scoped_pass_retrieval_rounds_detail": scoped.get("retrieval_rounds_detail"),
            # What the context cap did: the budget, what survived it, whether the highest-ranked block
            # had to be cut, and the index at which the ranked list stopped being kept. A binding cap
            # (stack2: 100 references dropped) is otherwise indistinguishable from bad retrieval.
            "scoped_pass_context_chars": scoped.get("context_chars"),
            "scoped_pass_context_max_chars": scoped.get("context_max_chars"),
            "scoped_pass_context_blocks_kept": scoped.get("context_blocks_kept"),
            "scoped_pass_context_truncated_blocks": scoped.get("context_truncated_blocks"),
            "scoped_pass_context_unused_chars": scoped.get("context_unused_chars"),
            "scoped_pass_context_first_dropped_index": scoped.get("context_first_dropped_index"),
            # Set only with COMPANY_SCOPED_HARD_REFUSAL on: the classifier's verdict, never the codes it
            # matched or any document text.
            "scoped_pass_hard_refusal_verdict": scoped.get("hard_refusal_verdict"),
            # The scoped GENERATION call failed (class + status only, never the response body's text or
            # any document content). `used=False` then means the caller's normal path served the request,
            # which must be visible: otherwise a degraded run reads as a set of ordinary unscoped answers.
            "scoped_pass_generation_error": scoped.get("generation_error"),
            # ...and if even that fallback path raised, the request was served with the honest decline.
            "scoped_pass_fallback_error": scoped.get("fallback_error"),
            # How many earlier turns the scoped prompt carried, so a follow-up row can be read without
            # guessing whether history reached the generation call.
            "scoped_pass_history_messages": scoped.get("history_messages"),
            "scoped_pass_declined_reason": scoped.get("declined_reason"),
            "latency_ms_total": timer.total_ms(started),
            "latency_ms_by_stage": timer.elapsed_ms,
        }
        if exception is not None:
            line["status"] = "exception"
            line["exception_class"] = type(exception).__name__
        else:
            line["status"] = status
        _emit(line)
    except Exception:
        pass
