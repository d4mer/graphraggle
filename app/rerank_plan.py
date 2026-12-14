"""Bounded-cost planning for one reranker call (pure: no I/O, no settings import).

Why this exists
---------------
LightRAG hands the reranker every candidate's FULL text in ONE request
(`lightrag/utils.py:6196-6214` -> `lightrag/rerank.py:348`), and on the jina binding
`enable_chunking` is never enabled (`api/lightrag_server.py:2377-2423`), so there is no
per-document limit and no per-request limit anywhere in the path. Measured on production
(macbookm1, jina-reranker-v3-mlx): 68-100 passages and 78K-249K tokens per question,
136-677 s of a shared box each. The candidate count comes from retrieval settings
(`TOP_K` x `RELATED_CHUNK_NUMBER` merged with `chunk_top_k`, `operate.py:6216-6244`,
`operate.py:5119`), and `chunk_top_k` is applied AFTER the rerank
(`utils.py:6363`), so it bounds the answer's context, never the reranker's input.

This module is the bound. It decides, before any network call:

* how many candidates go (`candidate_cap`), in the caller's incoming order, which IS that
  caller's retrieval ranking;
* how much of each candidate goes (`max_tokens_per_doc`), by cutting to a token budget
  rather than a character count, using `app.structure_chunker.token_count` - the same
  ruler the ingest chunker prices its own budgets with, and which self-reports whether
  it is a real tokenizer or the conservative overcount (`tokenizer_name()`);
* when the request is finished (`total_token_budget`), a hard per-query ceiling that holds
  whatever the corpus, the retrieval settings or a future LightRAG version do;
* how the survivors are grouped (`batch_size`, default one group = today's single call).

Nothing here re-orders anything: an unscored document keeps its incoming position, so a
caller that wants "no opinion" gets exactly the order it sent.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Mapping, Sequence

from .structure_chunker import token_count, tokenizer_name

# Recommended defaults; the reasoning is in docs/ops/rerank-cost-runbook.md.
DEFAULT_CANDIDATE_CAP = 32
DEFAULT_MAX_TOKENS_PER_DOC = 768
DEFAULT_TOTAL_TOKEN_BUDGET = 20000

# A document truncated below this is not worth sending: the reranker is being asked to
# judge a stub. When the remaining budget is this small the request is finished.
MIN_FILL_TOKENS = 64

# Neutral (no-opinion) score band. Strictly descending so that any caller which sorts by
# score, or keeps the order it was given, still sees the incoming retrieval order.
NEUTRAL_CEILING = 1.0
NEUTRAL_FLOOR = 0.5

# Why a candidate did not go. Recorded per request so the cost decision is auditable.
DROP_CANDIDATE_CAP = "candidate_cap"
DROP_TOKEN_BUDGET = "token_budget"

# ── upstream score transforms ────────────────────────────────────────────
# A rerank endpoint is not obliged to return a calibrated 0..1 relevance score. The jina
# binding production used returns something in [0, 1]; llama.cpp's `--reranking` server for
# bge-reranker-v2-m3 returns the model's RAW LOGIT (measured range about -11 .. +12), and
# LightRAG feeds `relevance_score` straight into `MIN_RERANK_SCORE` comparisons and into
# its sort. So the transform is part of the contract with the upstream, not a display
# setting: `none` keeps today's jina-shaped behaviour, `sigmoid` maps logits to (0, 1)
# strictly monotonically, which is what makes a threshold like 0.0 keep working.
TRANSFORM_NONE = "none"
TRANSFORM_SIGMOID = "sigmoid"
SCORE_TRANSFORMS = (TRANSFORM_NONE, TRANSFORM_SIGMOID)


def sigmoid(value: float) -> float:
    """Logistic function, written so neither tail overflows.

    Strictly increasing over the whole real line, so it re-expresses an ordering without
    changing it - which is the only property the caller depends on. bge's measured logits
    (-11 .. +12) land in (1.7e-5, 1.0): distinct, positive, and inside the range a rerank
    score is expected to be in.
    """
    if value >= 0.0:
        return 1.0 / (1.0 + math.exp(-value))
    below = math.exp(value)
    return below / (1.0 + below)


def transform_scores(scores: Mapping[int, float], transform: str) -> dict[int, float]:
    """Apply a named transform to a {caller index: upstream score} map.

    The cache stores the UPSTREAM's number and the transform is applied here, on the way
    out, for two reasons: a score is a fact about a (query, document, model) triple and
    stays true whichever way we choose to express it, and changing the transform on a
    running host must not require flushing a cache that would otherwise be quietly re-read
    in the wrong units.
    """
    if transform == TRANSFORM_SIGMOID:
        return {index: sigmoid(score) for index, score in scores.items()}
    return dict(scores)


@dataclass(frozen=True)
class PlannedDoc:
    """One document as it will be sent."""

    index: int              # its index in the CALLER's list - the contract-critical field
    text: str               # possibly truncated
    tokens: int             # token_count(text) as sent
    original_tokens: int    # token_count(full text)
    truncated: bool

    @property
    def shortened(self) -> int:
        return self.original_tokens - self.tokens


@dataclass(frozen=True)
class RerankPlan:
    docs: tuple[PlannedDoc, ...]
    batches: tuple[tuple[PlannedDoc, ...], ...]
    dropped: tuple[tuple[int, str], ...]      # (caller index, reason)
    tokens_planned: int
    tokens_dropped: int
    token_counter: str

    @property
    def indices(self) -> tuple[int, ...]:
        return tuple(doc.index for doc in self.docs)

    def dropped_indices(self, reason: str | None = None) -> tuple[int, ...]:
        return tuple(index for index, why in self.dropped
                     if reason is None or why == reason)


def truncate_to_tokens(text: str, max_tokens: int) -> str:
    """The longest prefix of `text` whose token_count() is <= max_tokens.

    Binary search on the character axis, judged with the repo's own counter, so the bound
    is stated in the unit the budget is configured in and holds for whatever counter that
    turns out to be (tiktoken cl100k_base when installed, the documented conservative
    overcount otherwise - `tokenizer_name()` says which one is in force).
    """
    if not text:
        return ""
    if max_tokens <= 0:
        return ""
    if token_count(text) <= max_tokens:
        return text

    low, high = 0, len(text)          # invariant: prefix[:low] fits, prefix[high:] may not
    while low + 1 < high:
        mid = (low + high) // 2
        if token_count(text[:mid]) <= max_tokens:
            low = mid
        else:
            high = mid
    return text[:low]


def plan_rerank(
    documents: Sequence[str],
    *,
    candidate_cap: int = DEFAULT_CANDIDATE_CAP,
    max_tokens_per_doc: int = DEFAULT_MAX_TOKENS_PER_DOC,
    total_token_budget: int = DEFAULT_TOTAL_TOKEN_BUDGET,
    batch_size: int = 0,
) -> RerankPlan:
    """Plan one bounded reranker call over `documents`, in the caller's order.

    `candidate_cap` <= 0 or `total_token_budget` <= 0 means "unbounded" for that dimension
    (the shipped config never does this; it exists so a test can state the bound's effect).
    `batch_size` <= 0 means one batch.
    """
    cap = candidate_cap if candidate_cap and candidate_cap > 0 else len(documents)
    budget = total_token_budget if total_token_budget and total_token_budget > 0 else None

    planned: list[PlannedDoc] = []
    dropped: list[tuple[int, str]] = []
    tokens_planned = 0
    tokens_dropped = 0
    budget_closed = False

    for index, text in enumerate(documents):
        if budget_closed:
            dropped.append((index, DROP_TOKEN_BUDGET))
            tokens_dropped += token_count(text)
            continue
        if index >= cap:
            dropped.append((index, DROP_CANDIDATE_CAP))
            tokens_dropped += token_count(text)
            continue

        original_tokens = token_count(text)
        remaining = None if budget is None else budget - tokens_planned

        if remaining is not None and remaining < MIN_FILL_TOKENS:
            # Nothing meaningful fits; close the request rather than send stubs.
            budget_closed = True
            dropped.append((index, DROP_TOKEN_BUDGET))
            tokens_dropped += original_tokens
            continue

        allowed = original_tokens if remaining is None else min(original_tokens, remaining)
        if max_tokens_per_doc and max_tokens_per_doc > 0:
            allowed = min(allowed, max_tokens_per_doc)

        sent_text = truncate_to_tokens(text, allowed) if original_tokens > allowed else text
        sent_tokens = token_count(sent_text) if sent_text else 0

        planned.append(PlannedDoc(
            index=index,
            text=sent_text,
            tokens=sent_tokens,
            original_tokens=original_tokens,
            truncated=sent_tokens < original_tokens,
        ))
        tokens_planned += sent_tokens

    batches: tuple[tuple[PlannedDoc, ...], ...]
    if batch_size and batch_size > 0:
        batches = tuple(
            tuple(planned[start:start + batch_size])
            for start in range(0, len(planned), batch_size)
        )
    else:
        batches = (tuple(planned),) if planned else ()

    return RerankPlan(
        docs=tuple(planned),
        batches=batches,
        dropped=tuple(dropped),
        tokens_planned=tokens_planned,
        tokens_dropped=tokens_dropped,
        token_counter=tokenizer_name(),
    )


def _neutral_tail(remainder: Sequence[int], scores: Mapping[int, float],
                  lowest: float) -> list[float]:
    """Scores for the documents the reranker never scored, placed below every score it did.

    Two regimes, because "below the lowest real score" and "never negative" are not both
    achievable once the upstream reports negative numbers:

    * **Lowest real score > 0** (jina-shaped 0..1, and everything a sigmoid transform
      produces): the tail is squeezed into `(0, lowest)`. Strictly descending, strictly
      positive, so `MIN_RERANK_SCORE=0.0` - the shipped and required value - cannot filter
      away the very documents the gate refused to have an opinion about.
    * **Lowest real score <= 0** (only reachable when the upstream reports raw logits while
      the transform is configured as `none`): honesty wins over tidiness. The tail goes
      strictly below the lowest score and is allowed to go negative, because the alternative
      - tying the whole tail at 0.0 - would let an unscored document outrank one the
      reranker actively disliked. A caller running `MIN_RERANK_SCORE=0.0` then drops them,
      which is the visible cost of that misconfiguration; the gate also counts it
      (`scores_out_of_band`) so it is visible in the stats too.
    """
    count = len(remainder)
    if count <= 0:
        return []
    if lowest > 0:
        head = lowest * 0.99
        return [head * (1.0 - (position + 1) / (count + 1)) for position in range(count)]
    highest = max(scores.values())
    span = max(highest - lowest, 1.0)
    return [lowest - span * (position + 1) / (count + 1) for position in range(count)]


def neutral_scores(count: int, *, ceiling: float = NEUTRAL_CEILING,
                   floor: float = NEUTRAL_FLOOR) -> list[float]:
    """`count` strictly descending scores that express no preference.

    Bounded by [floor, ceiling] so a caller configured with a minimum rerank score inside
    that band does not silently lose the documents the gate had no opinion about.
    """
    if count <= 0:
        return []
    if count == 1:
        return [ceiling]
    step = (ceiling - floor) / (count - 1)
    return [ceiling - step * position for position in range(count)]


def merge_batch_scores(
    batches: Sequence[Sequence[PlannedDoc]],
    batch_scores: Sequence[Sequence[tuple[int, float]]],
) -> dict[int, float]:
    """Merge per-batch scores into one {caller index: score} map.

    `batch_scores[i]` holds `(index within batch i, score)` pairs - what a rerank endpoint
    returns for that batch. Comparability ACROSS batches is assumed, not proven: it holds
    for a cross-encoder that scores each (query, document) pair independently, and that is
    the first thing to measure on stack2 before `batch_size` is set above one. Within one
    batch the scores are the model's own, so merging is exact.
    """
    merged: dict[int, float] = {}
    for batch, scores in zip(batches, batch_scores):
        for local_index, score in scores:
            if not 0 <= local_index < len(batch):
                continue          # a bogus index is dropped, never reinterpreted
            merged[batch[local_index].index] = float(score)
    return merged


def assemble_results(
    total_documents: int,
    scores: dict[int, float],
    planned_indices: Sequence[int],
    *,
    top_n: int | None = None,
) -> list[dict[str, float]]:
    """Build the response list for the caller's ORIGINAL document indices.

    Scored documents come first, by score descending (ties in the caller's order).
    Everything else - unscored planned documents and documents the plan dropped - follows
    in the caller's order with strictly descending neutral scores, so the caller keeps its
    own ranking for the part the reranker never saw. `top_n` limits the list the way the
    rerank API's own `top_n` does, so honouring it is parity, not a new policy.
    """
    if total_documents <= 0:
        return []

    planned = set(planned_indices)
    scored = sorted(
        ((index, score) for index, score in scores.items() if 0 <= index < total_documents),
        key=lambda pair: (-pair[1], pair[0]),
    )
    scored_indices = [index for index, _ in scored]
    lowest = min((score for _, score in scored), default=None)

    remainder = [index for index in range(total_documents) if index not in scores]
    if lowest is None:
        tail = neutral_scores(len(remainder))
    else:
        tail = _neutral_tail(remainder, scores, lowest)

    results = [{"index": index, "relevance_score": score}
               for index, score in scored]
    results += [{"index": index, "relevance_score": score}
                for index, score in zip(remainder, tail)]

    if top_n is not None and 0 < top_n < len(results):
        results = results[:top_n]
    return results


def plan_stats(plan: RerankPlan, *, total_documents: int, top_n: int | None = None) -> dict:
    """The cost decision of a plan, in the shape the log and the response carry.

    Counts and enums only - no wall time, so anything embedding this stays diffable
    between two identical requests (see tests/test_grounding_gate.py).
    """
    return {
        "candidates_in": total_documents,
        "candidates_planned": len(plan.docs),
        "candidates_dropped": len(plan.dropped),
        "dropped_by_cap": len(plan.dropped_indices(DROP_CANDIDATE_CAP)),
        "dropped_by_budget": len(plan.dropped_indices(DROP_TOKEN_BUDGET)),
        "documents_truncated": sum(1 for doc in plan.docs if doc.truncated),
        "tokens_planned": plan.tokens_planned,
        "tokens_dropped": plan.tokens_dropped,
        "batches": len(plan.batches),
        "token_counter": plan.token_counter,
        "top_n": top_n,
    }
