"""The rerank gate: one bounded, cached, single-file caller for the reranker.

Why a gate instead of a smaller prompt
--------------------------------------
Production's rerank cost is not under our control where it is incurred. LightRAG's
`apply_rerank_if_enabled` (`lightrag/utils.py:6164`) hands the binding the full text of
every retrieved candidate in ONE POST (`lightrag/rerank.py:348`), with no per-document and
no per-request limit on the jina path (`api/lightrag_server.py:2377-2423`), and
`generic_rerank_api` retries three times on any `ClientError`/`ClientResponseError`
(`lightrag/rerank.py:232-238`) - so an oMLX 409 "model busy" turned one question into up
to three identical 400-700 s reranks on a box that also serves embeddings, rerank and
now the LLM.

`RERANK_BINDING_HOST` is only a URL to LightRAG (`api/config.py:894`), so the fix is to
point it at this module's HTTP endpoint (`POST /internal/rerank`) and put the bound here:
plan it in `app/rerank_plan.py`, cache it in `app/rerank_cache.py`, and make exactly one
call at a time to the real reranker. Nothing in LightRAG is patched, and every door that
asks LightRAG a question is covered, because every door goes through that binding.

The three rules this module exists to enforce
---------------------------------------------
1. **Never fail upward.** Any upstream problem - 409, 5xx, timeout, unparseable body,
   internal bug - returns HTTP 200 with neutral scores that keep the caller's incoming
   order (`rerank_plan.assemble_results`). LightRAG's retry loop then has nothing to
   retry, which is the whole point: the previous behaviour amplified load exactly when the
   box was least able to take it.
2. **One call at a time, and never abandon one.** A semaphore (default 1) serialises the
   upstream calls, and each call runs as its own task that is `asyncio.shield`ed from the
   waiting request, because LightRAG gives up at `RERANK_TIMEOUT` while macbookm1 keeps
   ranking. A shielded call finishes, writes its scores to the cache, and the next attempt
   - LightRAG's retry, or the user asking again - is then a cache hit instead of a second
   400 s ranking. A caller that arrives while more than `RERANK_GATE_QUEUE_LIMIT` are
   already waiting gets neutral scores immediately rather than joining the queue.
3. **At most two kinds of retry, one of each, never the same payload into a refusal.**
   A 409 buys one pause and one identical resend (the documents were fine, the box was
   not). A 500 buys one *smaller* resend with the batch's largest document dropped, because
   the upstreams we actually have refuse per document, not per request - and the dropped
   document then sits in the neutral tail in the caller's order instead of costing the
   question its whole ranking. Everything else is a single attempt.
4. **Speak the upstream's units.** A rerank endpoint owes an ordering, not a scale:
   jina-shaped servers return 0..1, llama.cpp's bge-reranker-v2-m3 server returns a raw
   logit (measured about -11 .. +12). `RERANK_GATE_UPSTREAM_SCORE_TRANSFORM` says which,
   `sigmoid` maps logits into (0, 1) strictly monotonically so LightRAG's
   `MIN_RERANK_SCORE` comparison keeps meaning something, and the cache keeps the
   upstream's own number so the expression can change without invalidating it.
   `RERANK_GATE_UPSTREAM_MAX_DOC_TOKENS` states the per-document input limit the upstream
   will actually accept and clamps the cost policy to it.

Nothing here is enabled by default: `RERANK_GATE_ENABLED` is false and with it off no
endpoint is served, so an unconfigured host behaves exactly as it did before.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

import httpx

from .observability import emit_rerank_gate_log
from .rerank import build_rerank_url
from .rerank_cache import RerankCache, document_key, query_key
from .rerank_plan import (
    DEFAULT_CANDIDATE_CAP,
    DEFAULT_MAX_TOKENS_PER_DOC,
    DEFAULT_TOTAL_TOKEN_BUDGET,
    TRANSFORM_NONE,
    assemble_results,
    merge_batch_scores,
    plan_rerank,
    plan_stats,
    transform_scores,
)
from .rerank import build_rerank_url

# Request statuses. Enums in a response and a log line, never free text.
STATUS_SCORED = "scored"
STATUS_SCORED_PARTIAL = "scored_partial"
STATUS_CACHE_ONLY = "cache_only"
STATUS_NEUTRAL_UPSTREAM = "neutral_upstream_failed"
STATUS_NEUTRAL_QUEUE = "neutral_queue_full"
STATUS_NEUTRAL_MISCONFIGURED = "neutral_misconfigured"
# An unexpected failure inside the gate itself. It exists so that a bug here cannot
# become a 5xx in LightRAG's face, which its retry loop would multiply.
STATUS_NEUTRAL_INTERNAL = "neutral_internal_error"
STATUS_EMPTY = "empty_input"

# Used when neither the request nor the configuration names a model. It is a distinct
# cache-key label on purpose: a score produced under it can never be read as a score for
# a named reranker.
DEFAULT_MODEL_LABEL = "unspecified-model"

# llama.cpp's bge-reranker-v2-m3 server refuses (HTTP 500) any single document longer than
# 8192 tokens, and that limit is per document, not per request - total request tokens are
# not limited there at all. 7500 is the shipped clamp: it leaves 692 tokens of headroom
# under the hard limit, which is what the counter's uncertainty has to live in.
DEFAULT_UPSTREAM_MAX_DOC_TOKENS = 7500


@dataclass
class GateOutcome:
    results: list[dict[str, float]]
    stats: dict[str, Any]


@dataclass
class GateSettings:
    """The slice of Settings the gate needs, so the gate is testable without a .env."""

    upstream_host: str | None = None
    upstream_api_key: str | None = None
    model: str | None = None
    candidate_cap: int = DEFAULT_CANDIDATE_CAP
    max_tokens_per_doc: int = DEFAULT_MAX_TOKENS_PER_DOC
    total_token_budget: int = DEFAULT_TOTAL_TOKEN_BUDGET
    batch_size: int = 0
    upstream_timeout: float = 900.0
    retry_pause_seconds: float = 15.0
    concurrency: int = 1
    queue_limit: int = 8
    # A fact about the upstream, not a cost policy: llama.cpp's bge-reranker-v2-m3 server
    # answers HTTP 500 for a single document over 8192 tokens. It clamps
    # `max_tokens_per_doc` (the smaller wins) instead of competing with it.
    upstream_max_doc_tokens: int = DEFAULT_UPSTREAM_MAX_DOC_TOKENS
    # How the upstream expresses relevance: `none` for a jina-shaped 0..1 score, `sigmoid`
    # for a raw logit (bge on llama.cpp: about -11 .. +12). Applied on the way out, so the
    # cache keeps the upstream's own number.
    score_transform: str = TRANSFORM_NONE
    # One smaller retry when a whole batch is refused with 500, dropping the document most
    # likely to have caused it. Off means today's behaviour: the batch fails open.
    shrink_retry_on_500: bool = True
    cache_path: str | None = None
    cache_max_rows: int = 20000
    cache_ttl_days: int = 30


class RerankGate:
    """Serialising, budgeting, caching client for the real reranker."""

    def __init__(
        self,
        settings: GateSettings,
        *,
        cache: RerankCache | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleeper: Callable[[float], Any] = asyncio.sleep,
    ) -> None:
        self.settings = settings
        self._sleeper = sleeper
        self._transport = transport
        self._semaphore = asyncio.Semaphore(max(settings.concurrency, 1))
        self._waiting = 0
        self._inflight: set[asyncio.Task] = set()   # keep shielded tasks referenced
        self.counters = {
            "requests": 0,
            "upstream_calls": 0,
            "upstream_failures": 0,
            "http_409": 0,
            "retries_409": 0,
            "neutral_responses": 0,
            "queue_rejects": 0,
            "internal_errors": 0,
            "http_500": 0,
            "retries_500_shrink": 0,
            "documents_dropped_oversized": 0,
            # Responses whose reported scores are outside [0, 1]. A rerank score is meant to
            # be a probability-like number, and LightRAG compares it against
            # `MIN_RERANK_SCORE`. Almost always this counter moving means the upstream is
            # reporting raw logits while `RERANK_GATE_UPSTREAM_SCORE_TRANSFORM` is still
            # `none` - i.e. someone swapped the reranker and not the config.
            "scores_out_of_band": 0,
        }
        if cache is not None:
            self.cache: RerankCache | None = cache
        elif settings.cache_path:
            self.cache = RerankCache(
                settings.cache_path,
                model=settings.model or "unknown-model",
                max_rows=settings.cache_max_rows,
                ttl_days=settings.cache_ttl_days,
            )
        else:
            self.cache = None

    # ── the one entry point ────────────────────────────────────────────────

    async def rerank(self, query: str, documents: Sequence[str],
                     *, top_n: int | None = None,
                     model: str | None = None) -> GateOutcome:
        """Score `documents` for `query` within the configured bound, or say nothing.

        Nothing inside raises. A bug in the planner, the cache or the cache keys is still
        a reason to answer with the caller's own order, because the failure this module
        exists to remove was an error at the rerank boundary being turned into three more
        requests against an already busy box. `status=neutral_internal_error` and the
        `internal_errors` counter are where such a bug announces itself instead.
        """
        try:
            return await self._rerank(query, documents, top_n=top_n, model=model)
        except Exception as exc:                       # noqa: BLE001 - deliberate last line
            self.counters["internal_errors"] += 1
            stats = {"candidates_in": len(documents or [])}
            return self._neutral(stats, len(documents or []), [], top_n,
                                 f"internal_error:{type(exc).__name__}",
                                 STATUS_NEUTRAL_INTERNAL)

    async def _rerank(self, query: str, documents: Sequence[str],
                      *, top_n: int | None, model: str | None) -> GateOutcome:
        self.counters["requests"] += 1
        model = model or self.settings.model or DEFAULT_MODEL_LABEL
        self.counters["models"] = self.counters.get("models", set()) | {model}
        total = len(documents)
        per_doc, doc_limit = self._doc_token_limit()
        plan = plan_rerank(
            documents,
            candidate_cap=self.settings.candidate_cap,
            max_tokens_per_doc=per_doc,
            total_token_budget=self.settings.total_token_budget,
            batch_size=self.settings.batch_size,
        )
        stats = plan_stats(plan, total_documents=total, top_n=top_n)
        stats.update({
            "upstream_calls": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "batches_called": 0,
            "status": None,
            "fallback_reason": None,
            # Both numbers, always: an operator who set 768 and got 768 needs to see that,
            # and an operator who set 0 ("no per-document policy") against a bge upstream
            # needs to see the 7500 clamp that saved the request from an HTTP 500.
            "max_tokens_per_doc": self.settings.max_tokens_per_doc,
            "max_tokens_per_doc_applied": per_doc,
            "upstream_max_doc_tokens": doc_limit,
            "score_transform": self.settings.score_transform,
            "oversized_retry": False,
        })

        if total == 0:
            stats["status"] = STATUS_EMPTY
            self._log(stats)
            return GateOutcome(results=[], stats=stats)

        if not self.settings.upstream_host:
            # Fail closed on configuration, never on the caller: no bound upstream means
            # no opinion, and an opinion-free 200 keeps LightRAG's own order.
            stats["status"] = STATUS_NEUTRAL_MISCONFIGURED
            stats["fallback_reason"] = "no_upstream_host"
            return self._neutral(stats, total, plan.indices, top_n,
                                 "no_upstream_host", STATUS_NEUTRAL_MISCONFIGURED)

        if len(plan.docs) == 0:
            return self._neutral(stats, total, plan.indices, top_n,
                                 "nothing_planned", STATUS_NEUTRAL_MISCONFIGURED)

        # 1. Cache first, so the bound applies to the model too, not only to one request.
        qkey = query_key(query)
        keys = [document_key(doc.text, model=model) for doc in plan.docs]
        hits: dict[str, float] = {}
        if self.cache is not None:
            hits = self.cache.lookup(qkey, keys)
        stats["cache_hits"] = len(hits)
        stats["cache_misses"] = len(keys) - len(hits)

        scores: dict[int, float] = {}
        misses: list[tuple[int, str]] = []      # (plan position, document key)
        for position, (doc, key) in enumerate(zip(plan.docs, keys)):
            if key in hits:
                scores[doc.index] = hits[key]
            else:
                misses.append((position, key))

        if not misses:
            stats["status"] = STATUS_CACHE_ONLY
            return self._finish(stats, scores, plan, total, top_n)

        # 2. Queue discipline: a bounded number of waiters, then say nothing.
        if self._waiting >= self.settings.queue_limit:
            self.counters["queue_rejects"] += 1
            return self._neutral(stats, total, plan.indices, top_n,
                                 "queue_full", STATUS_NEUTRAL_QUEUE)

        self._waiting += 1
        try:
            stats = await self._call_batches(plan, misses, scores, stats, qkey, model, query)
        finally:
            self._waiting -= 1

        return self._finish(stats, scores, plan, total, top_n)

    # ── upstream ───────────────────────────────────────────────────────────

    def _doc_token_limit(self) -> tuple[int, int]:
        """(per-document bound actually applied, upstream's hard limit).

        `upstream_max_doc_tokens` is a fact about what the upstream tolerates, so it clamps
        the cost policy rather than competing with it: the smaller of the two wins, and a 0
        on either side means "not configured". With the shipped defaults and the shipped
        768-token policy, the clamp is invisible; set the policy to 0 ("send whole
        documents", which is what the bge-full arm of the parity run did) and 7500 is what
        keeps a 7 500-token chunk from becoming an HTTP 500.
        """
        policy = self.settings.max_tokens_per_doc or 0
        limit = self.settings.upstream_max_doc_tokens or 0
        if limit <= 0:
            return policy, 0
        if policy <= 0:
            return limit, limit
        return min(policy, limit), limit

    async def _call_batches(self, plan, misses, scores: dict[int, float], stats,
                            qkey: str, model: str, query: str):
        # Map plan positions to batch-local positions, because that is what the rerank
        # endpoint's `index` refers to: the batch it was given.
        by_batch: dict[int, list[tuple[int, int, str]]] = {}
        for position, key in misses:
            batch_number, local = self._locate(plan, position)
            by_batch.setdefault(batch_number, []).append((local, position, key))

        for batch_number in sorted(by_batch):
            members = by_batch[batch_number]
            batch_docs = plan.batches[batch_number]
            try:
                batch_scores = await self._call_one(query, batch_docs, members, stats,
                                                    model, qkey)
            except _UpstreamFailed as exc:
                stats["fallback_reason"] = stats["fallback_reason"] or exc.reason
                continue          # the rest of the batches are still worth trying

            for position, score in batch_scores:
                scores[plan.docs[position].index] = score

        # Returning rather than falling through is deliberate: the caller finishes the
        # response so the shielded tasks it did not wait for still land in the cache.
        stats["status"] = (STATUS_SCORED_PARTIAL if stats["fallback_reason"]
                           else STATUS_SCORED)
        return stats

    def _locate(self, plan, position: int) -> tuple[int, int]:
        """Which batch holds plan position `position`, and at which local index."""
        offset = 0
        for batch_number, batch in enumerate(plan.batches):
            if position < offset + len(batch):
                return batch_number, position - offset
            offset += len(batch)
        return len(plan.batches) - 1, 0

    async def _call_one(self, query: str, batch_docs, members, stats,
                        model: str, qkey: str) -> list[tuple[int, float]]:
        """Run one batch upstream, shielded, returning (plan position, score) pairs.

        The work lives in its own task rather than in this coroutine on purpose: the
        scores are written to the cache *by that task*, so a caller that stops waiting
        (LightRAG gives up at `RERANK_TIMEOUT`) cannot cancel a ranking that is already
        running. The reranker finishes it once, the next attempt reads it from the cache.
        """
        task = asyncio.ensure_future(
            self._attempt(query, batch_docs, members, stats, model, qkey)
        )
        self._inflight.add(task)
        task.add_done_callback(self._inflight.discard)
        return await asyncio.shield(task)

    async def _attempt(self, query: str, batch_docs, members, stats,
                       model: str, qkey: str) -> list[tuple[int, float]]:
        """One batch upstream, serialised, at most three requests.

        Two kinds of retry exist here and each happens at most once, so the worst case for
        a batch is three requests - and never a retry of an identical payload into a box
        that is refusing work:

        * **409** (busy): pause, then send the same thing once. The documents are fine, the
          box was not.
        * **500** (a document the upstream would not accept): drop the largest document in
          the batch and send the rest, which is smaller than what was just refused. The
          dropped document gets no score, so it lands in the neutral tail in the caller's
          own order rather than poisoning the question.
        """
        async with self._semaphore:
            url = build_rerank_url(self.settings.upstream_host or "")
            headers = {"Content-Type": "application/json"}
            if self.settings.upstream_api_key:
                headers["Authorization"] = f"Bearer {self.settings.upstream_api_key}"

            # `current` IS the request: (local index in this request, plan position,
            # document key). A shrink rebuilds it and renumbers, because the endpoint's
            # `index` refers to the list it was just handed.
            current = list(members)
            paused_on_409 = False
            shrank = False
            # Counted once per batch of the plan, whatever the retries below do: the pair
            # `batches_called` / `upstream_calls` is how an operator tells "one batch, sent
            # twice" apart from "two batches", and both look like work to a lone counter.
            stats["batches_called"] += 1
            while True:
                payload: dict[str, Any] = {
                    "query": query,
                    "documents": [batch_docs[local].text for local, _, _ in current],
                }
                if model != DEFAULT_MODEL_LABEL:
                    payload["model"] = model
                try:
                    status, body = await self._post(url, payload, headers)
                except httpx.HTTPError as exc:
                    self.counters["upstream_calls"] += 1
                    self.counters["upstream_failures"] += 1
                    stats["upstream_calls"] += 1
                    raise _UpstreamFailed(f"transport_error:{type(exc).__name__}")

                self.counters["upstream_calls"] += 1
                stats["upstream_calls"] += 1
                self._note_usage(body, stats)

                if status == 409 and not paused_on_409:
                    # One pause, one retry, then we say nothing. The alternative -
                    # re-submitting into a busy box - is the failure mode this whole
                    # change exists to remove.
                    paused_on_409 = True
                    self.counters["http_409"] += 1
                    self.counters["retries_409"] += 1
                    await self._sleeper(self.settings.retry_pause_seconds)
                    continue
                if (status == 500 and self.settings.shrink_retry_on_500
                        and not shrank and len(current) > 1):
                    # Counted as the refusal it was, even though the batch recovered: an
                    # operator reading `retries_500_shrink` alone cannot tell a refusal that
                    # was recovered from one that was never attempted.
                    self.counters["http_500"] += 1
                    stats["http_500_responses"] = stats.get("http_500_responses", 0) + 1
                    shrank = True
                    current = self._drop_largest(current, batch_docs, stats)
                    continue
                if status != 200:
                    self.counters["upstream_failures"] += 1
                    if status == 409:
                        self.counters["http_409"] += 1
                        raise _UpstreamFailed("http_409_after_retry")
                    if status == 500:
                        self.counters["http_500"] += 1
                    raise _UpstreamFailed(f"http_{status}")

                parsed = _parse_scores(body)
                if not parsed:
                    raise _UpstreamFailed("empty_or_unparseable_results")
                # `index` in a rerank response is a position in the list we just sent, so
                # it is read positionally out of `current` - not matched against a stored
                # local index. That distinction only bites after a shrink, where the payload
                # is shorter than the batch, and getting it wrong would score the wrong
                # documents rather than failing: a wrong score is the worst outcome here.
                scored: dict[str, float] = {}
                out: list[tuple[int, float]] = []
                for local_out, score in parsed:
                    if 0 <= local_out < len(current):
                        _batch_local, position, key = current[local_out]
                        out.append((position, score))
                        scored[key] = score
                if self.cache is not None and scored:
                    # Stored as the UPSTREAM expressed them. A score is a fact about a
                    # (query, document, model) triple; the transform is how we choose to
                    # report it, and changing that must not require flushing the cache.
                    self.cache.store(qkey, scored)
                return out

    def _drop_largest(self, current, batch_docs, stats):
        """Remove the batch's largest document from the resend list.

        No renumbering: `current` is kept in payload order and the response is read
        positionally, so removing an entry cannot misattribute a later score.
        """
        worst = max(range(len(current)), key=lambda i: batch_docs[current[i][0]].tokens)
        dropped_local, _ = current[worst][0], current[worst][1]
        del current[worst]
        self.counters["retries_500_shrink"] += 1
        self.counters["documents_dropped_oversized"] += 1
        stats["oversized_retry"] = True
        stats["oversized_dropped_tokens"] = batch_docs[dropped_local].tokens
        stats.setdefault("oversized_dropped_indices", []).append(
            batch_docs[dropped_local].index
        )
        return current

    @staticmethod
    def _note_usage(body: Any, stats) -> None:
        """Record the upstream's own token accounting, when it reports any.

        This is the only number in the log that comes from the reranker's tokenizer rather
        than ours, and it is what turns "our counter is conservative" from an assertion
        into something an operator can read off one request: compare `tokens_planned` with
        `upstream_total_tokens` on the same line.
        """
        if not isinstance(body, dict):
            return
        usage = body.get("usage")
        if not isinstance(usage, dict):
            return
        for source, target in (("total_tokens", "upstream_total_tokens"),
                               ("prompt_tokens", "upstream_prompt_tokens")):
            value = usage.get(source)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            stats[target] = int(stats.get(target, 0) + int(value))

    async def _post(self, url: str, payload: dict, headers: dict):
        async with httpx.AsyncClient(timeout=self.settings.upstream_timeout,
                                     transport=self._transport) as client:
            response = await client.post(url, json=payload, headers=headers)
            try:
                body = response.json()
            except Exception:               # noqa: BLE001 - a non-JSON error body is still a status
                body = None
            return response.status_code, body

    # ── outcomes ───────────────────────────────────────────────────────────

    def _finish(self, stats, scores: dict[int, float], plan, total: int, top_n):
        if not scores:
            return self._neutral(stats, total, plan.indices, top_n,
                                 stats.get("fallback_reason") or "no_scores",
                                 STATUS_NEUTRAL_UPSTREAM)
        # The transform is the last thing that touches a score, and it happens here rather
        # than when the response was parsed so that the cache keeps the upstream's own
        # units: a score is a fact about (query, document, model), and how we express it is
        # ours to change without invalidating it. The neutral tail is then built BELOW the
        # lowest reported score, which is what keeps a document the reranker never saw from
        # overtaking one it scored - in the units the caller is actually reading.
        reported = transform_scores(scores, self.settings.score_transform)
        stats["scored"] = len(reported)
        outside = sum(1 for score in reported.values() if not 0.0 <= score <= 1.0)
        if outside:
            stats["scores_out_of_band"] = outside
            self.counters["scores_out_of_band"] += 1
        results = assemble_results(total, reported, plan.indices, top_n=top_n)
        stats["results_out"] = len(results)
        stats["neutral_tail"] = len(results) - len(reported)
        self._log(stats)
        return GateOutcome(results=results, stats=stats)

    def _neutral(self, stats, total: int, planned_indices, top_n, reason, status):
        """A 200 with no opinion: the caller's own order, scored strictly descending."""
        stats["status"] = status
        stats["fallback_reason"] = reason
        self.counters["neutral_responses"] += 1
        results = assemble_results(total, {}, [], top_n=top_n)
        stats["results_out"] = len(results)
        stats["neutral_tail"] = len(results)
        self._log(stats)
        return GateOutcome(results=results, stats=stats)

    def _log(self, stats: dict[str, Any]) -> None:
        """One structured line per request. Cannot raise (observability._emit swallows)."""
        emit_rerank_gate_log(stats)

    def snapshot(self) -> dict:
        cache = self.cache.stats() if self.cache is not None else {"enabled": False}
        return {"gate": dict(self.counters), "queue_waiting": self._waiting, "cache": cache}


class _UpstreamFailed(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _parse_scores(body: Any) -> list[tuple[int, float]]:
    """`{"results": [{"index": i, "relevance_score": s}]}` -> [(i, s)], unusable entries dropped."""
    if not isinstance(body, dict):
        return []
    results = body.get("results")
    if not isinstance(results, list):
        return []
    out: list[tuple[int, float]] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        index = item.get("index")
        score = item.get("relevance_score", item.get("score"))
        if isinstance(index, bool) or not isinstance(index, int):
            continue
        try:
            out.append((index, float(score)))
        except (TypeError, ValueError):
            continue
    return out
