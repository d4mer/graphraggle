"""The gate's three promises, with a fake reranker and synthetic payloads.

1. it never fails upward - a 409, a 500, a dead socket and a missing configuration all
   produce HTTP-shaped success carrying the caller's own order, because a 5xx here is
   retried three times by LightRAG (`lightrag/rerank.py:232-238`) against a box that is
   already busy;
2. it makes at most one call at a time upstream, and at most two per batch (one
   pause-and-retry, on 409 only);
3. a call it has started is never abandoned - if the caller gives up, the ranking still
   completes and lands in the cache, so the retry that follows is a hit, not a second
   400-second job on macbookm1.

The fake reranker is an `httpx.MockTransport`: it sees exactly the bytes the real oMLX
would, including the document array, so the budget assertions are made on the wire.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from dataclasses import replace

from app.rerank_cache import RerankCache
from app.rerank_gate import (
    STATUS_CACHE_ONLY,
    STATUS_NEUTRAL_MISCONFIGURED,
    STATUS_NEUTRAL_QUEUE,
    STATUS_NEUTRAL_UPSTREAM,
    STATUS_SCORED,
    STATUS_SCORED_PARTIAL,
    GateSettings,
    RerankGate,
)
from app.structure_chunker import token_count

def _run_async(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def filler(tokens: int, marker: str) -> str:
    return f"[{marker}] " + " ".join(["alpha", "bravo", "charlie", "delta"] * max(tokens, 1))


def docs(count: int, tokens: int) -> list[str]:
    return [filler(tokens, f"d{i}") for i in range(count)]


class FakeReranker:
    """Records every request; answers with a scripted list of (status, body) or exceptions."""

    def __init__(self, script=None, *, delay: float = 0.0):
        self.requests: list[dict] = []
        self.concurrent = 0
        self.max_concurrent = 0
        self.script = list(script or [])
        self.delay = delay
        self.sleeps: list[float] = []

    def respond(self, request: httpx.Request):
        self.requests.append(json.loads(request.content.decode()))
        index = len(self.requests) - 1
        if index < len(self.script):
            item = self.script[index]
        elif self.script:
            item = self.script[-1]           # keep the scripted failure sticky
        else:
            item = None
        if isinstance(item, httpx.HTTPError):
            raise item
        if item is None:
            payload = json.loads(request.content.decode())
            n = len(payload["documents"])
            return 200, {"results": [{"index": i, "relevance_score": 1.0 - i / (n + 1)}
                                     for i in range(n)]}
        status, body = item
        return status, body

    def transport(self) -> httpx.MockTransport:
        async def handler(request: httpx.Request) -> httpx.Response:
            self.concurrent += 1
            self.max_concurrent = max(self.max_concurrent, self.concurrent)
            try:
                if self.delay:
                    await asyncio.sleep(self.delay)
                status, body = self.respond(request)
                if body is None:
                    return httpx.Response(status)
                return httpx.Response(status, json=body)
            finally:
                self.concurrent -= 1

        return httpx.MockTransport(handler)


def make_gate(fake: FakeReranker, *, cache: bool = True, **overrides) -> RerankGate:
    settings = GateSettings(
        upstream_host="http://omlx.test:1234/v1",
        upstream_api_key="omlx-key",
        model="bge-reranker-v2-m3",
        candidate_cap=overrides.pop("candidate_cap", 32),
        max_tokens_per_doc=overrides.pop("max_tokens_per_doc", 768),
        total_token_budget=overrides.pop("total_token_budget", 20000),
        batch_size=overrides.pop("batch_size", 0),
        retry_pause_seconds=overrides.pop("retry_pause_seconds", 15.0),
        concurrency=overrides.pop("concurrency", 1),
        queue_limit=overrides.pop("queue_limit", 8),
        cache_path=None,
    )
    for key, value in overrides.items():
        setattr(settings, key, value)
    cache_obj = RerankCache(str(Path(tempfile.mkdtemp()) / "c.sqlite3"),
                            model=settings.model) if cache else None
    return RerankGate(settings, cache=cache_obj, transport=fake.transport(),
                      sleeper=fake_sleep(fake))


_SLEEP_LOG: list[float] = []


def fake_sleep(fake: FakeReranker):
    async def sleep(seconds: float) -> None:
        fake.sleeps.append(seconds)

    return sleep


class TestScoredPath(unittest.TestCase):
    def test_one_call_within_the_budget_and_scores_come_back_in_api_shape(self):
        fake = FakeReranker()
        gate = make_gate(fake, candidate_cap=8, max_tokens_per_doc=100, total_token_budget=600)
        outcome = _run_async(gate.rerank("what is the SLA?", docs(40, 900)))

        self.assertEqual(outcome.stats["status"], STATUS_SCORED)
        self.assertEqual(len(fake.requests), 1)
        sent = fake.requests[0]["documents"]
        self.assertLessEqual(len(sent), 8, "the candidate cap is a bound, not a target")
        for text in sent:
            self.assertLessEqual(token_count(text), 100)
        self.assertLessEqual(sum(token_count(t) for t in sent), 600)

        self.assertEqual(len(outcome.results), 40, "every candidate gets an entry")
        self.assertEqual({item["index"] for item in outcome.results}, set(range(40)))
        scores = [item["relevance_score"] for item in outcome.results]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_the_second_identical_question_never_reaches_the_reranker(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = GateSettings(upstream_host="http://omlx.test:1234/v1",
                                    model="bge-reranker-v2-m3",
                                    cache_path=str(Path(tmp) / "c.sqlite3"))
            fake = FakeReranker()
            gate = RerankGate(settings, transport=fake.transport())
            first = _run_async(gate.rerank("what is the SLA?", docs(3, 50)))
            second = _run_async(gate.rerank("what is the SLA?", docs(3, 50)))

            self.assertEqual(first.stats["status"], STATUS_SCORED)
            self.assertEqual(second.stats["status"], STATUS_CACHE_ONLY)
            self.assertEqual(len(fake.requests), 1)
            self.assertEqual([r["relevance_score"] for r in first.results],
                             [r["relevance_score"] for r in second.results])
            self.assertEqual(second.stats["cache_hits"], 3)

    def test_batching_merges_scores_across_batches(self):
        # Scores are scripted so the merged order is a fact rather than an artefact of the
        # fake's default ramp: batch 1 ranks documents 0-3, batch 2 ranks 4-5, and only a
        # correct batch-local -> document mapping puts document 4 second overall.
        fake = FakeReranker([
            (200, {"results": [{"index": 0, "relevance_score": 0.10},
                               {"index": 1, "relevance_score": 0.90},
                               {"index": 2, "relevance_score": 0.30},
                               {"index": 3, "relevance_score": 0.70}]}),
            (200, {"results": [{"index": 0, "relevance_score": 0.80},
                               {"index": 1, "relevance_score": 0.20}]}),
        ])
        gate = make_gate(fake, candidate_cap=6, max_tokens_per_doc=1000,
                         total_token_budget=100000, batch_size=4)
        outcome = _run_async(gate.rerank("q", docs(6, 30)))

        self.assertEqual([len(r["documents"]) for r in fake.requests], [4, 2])
        self.assertEqual(outcome.stats["status"], STATUS_SCORED)
        self.assertEqual([item["index"] for item in outcome.results[:6]],
                         [1, 4, 3, 2, 5, 0])


class TestFailOpen(unittest.TestCase):
    def _assert_neutral(self, outcome, expected_status):
        self.assertEqual(outcome.stats["status"], expected_status)
        scores = [item["relevance_score"] for item in outcome.results]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual(len(outcome.results), 12)

    def test_http_409_gets_one_pause_and_one_retry_then_silence(self):
        fake = FakeReranker([(409, {"error": "model busy"}), (409, {"error": "model busy"})])
        gate = make_gate(fake)
        outcome = _run_async(gate.rerank("q", docs(12, 40)))

        self._assert_neutral(outcome, STATUS_NEUTRAL_UPSTREAM)
        self.assertEqual(len(fake.requests), 2, "exactly one retry - no retry storm")
        self.assertEqual(fake.sleeps, [15.0])
        self.assertEqual(gate.counters["retries_409"], 1)
        self.assertEqual(outcome.stats["fallback_reason"], "http_409_after_retry")

    def test_http_500_with_a_single_document_is_not_retried(self):
        # One document in the batch: the smaller-resend trick has nothing left to drop, so
        # a 500 is simply the end of the attempt. This is the shape that used to be the
        # whole policy, and it is still the policy for a batch that cannot shrink.
        fake = FakeReranker([(500, {"error": "document too long"})])
        gate = make_gate(fake)
        outcome = _run_async(gate.rerank("q", [filler(40, "only")]))

        self.assertEqual(outcome.stats["status"], STATUS_NEUTRAL_UPSTREAM)
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(outcome.stats["fallback_reason"], "http_500")
        self.assertEqual(gate.counters["retries_500_shrink"], 0)

    def test_a_dead_reranker_is_not_retried_either(self):
        fake = FakeReranker([httpx.ConnectError("connection refused")])
        gate = make_gate(fake)
        outcome = _run_async(gate.rerank("q", docs(12, 40)))

        self._assert_neutral(outcome, STATUS_NEUTRAL_UPSTREAM)
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(outcome.stats["fallback_reason"], "transport_error:ConnectError")

    def test_a_malformed_body_is_treated_as_no_opinion(self):
        fake = FakeReranker([(200, {"results": "not a list"})])
        gate = make_gate(fake)
        outcome = _run_async(gate.rerank("q", docs(12, 40)))

        self._assert_neutral(outcome, STATUS_NEUTRAL_UPSTREAM)
        self.assertEqual(outcome.stats["fallback_reason"], "empty_or_unparseable_results")

    def test_neutral_results_preserve_the_callers_own_order(self):
        # The reranker is asked for 3 documents; only document 2 comes back scored.
        fake = FakeReranker([(200, {"results": [{"index": 2, "relevance_score": 0.42}]})])
        gate = make_gate(fake, total_token_budget=100000, max_tokens_per_doc=1000)
        outcome = _run_async(gate.rerank("q", docs(3, 20)))

        self.assertEqual(outcome.stats["status"], STATUS_SCORED)
        by_index = {item["index"]: item["relevance_score"] for item in outcome.results}
        self.assertEqual(by_index[2], 0.42)
        self.assertLess(by_index[0], 0.42)
        self.assertLess(by_index[1], 0.42)
        self.assertGreater(by_index[0], by_index[1], "unscored keep their order in the tail")

    def test_partial_failure_reports_itself_without_raising(self):
        fake = FakeReranker([(200, {"results": [{"index": 0, "relevance_score": 0.9}]}),
                             (503, None)])
        gate = make_gate(fake, candidate_cap=6, max_tokens_per_doc=1000,
                         total_token_budget=100000, batch_size=3)
        outcome = _run_async(gate.rerank("q", docs(6, 20)))

        self.assertEqual(outcome.stats["status"], STATUS_SCORED_PARTIAL)
        self.assertEqual(outcome.stats["fallback_reason"], "http_503")
        self.assertEqual(len(outcome.results), 6)
        self.assertEqual(outcome.results[0]["index"], 0)

    def test_no_upstream_configured_means_no_opinion(self):
        fake = FakeReranker()
        gate = make_gate(fake, upstream_host=None)
        outcome = _run_async(gate.rerank("q", docs(12, 40)))

        self._assert_neutral(outcome, STATUS_NEUTRAL_MISCONFIGURED)
        self.assertEqual(fake.requests, [])


class TestOversizedDocument(unittest.TestCase):
    """A document the upstream refuses must cost one ranking, not one question.

    llama.cpp's bge server answers HTTP 500 per DOCUMENT over 8192 tokens, so the useful
    resend is a smaller one, and the document that caused it should be answered with no
    opinion rather than taking the rest of the pool with it.
    """

    def _sizes(self):
        return [filler(50, "d0"), filler(60, "d1"), filler(400, "d2"), filler(70, "d3")]

    def test_the_resend_drops_the_largest_document_and_keeps_the_rest(self):
        fake = FakeReranker([
            (500, {"error": "document exceeds the model's maximum input length"}),
            (200, {"results": [{"index": 0, "relevance_score": 1.7},
                               {"index": 1, "relevance_score": -0.4},
                               {"index": 2, "relevance_score": 3.1}]}),
        ])
        gate = make_gate(fake, max_tokens_per_doc=0, upstream_max_doc_tokens=0)
        documents = self._sizes()
        outcome = _run_async(gate.rerank("q", documents))

        self.assertEqual(len(fake.requests), 2)
        resent = fake.requests[1]["documents"]
        self.assertEqual(len(resent), 3)
        self.assertNotIn(documents[2], resent, "the resend must not contain what was refused")
        self.assertIn(documents[0], resent)          # indices 0,1,3 survive, renumbered
        self.assertIn(documents[3], resent)

        self.assertEqual(outcome.stats["status"], STATUS_SCORED)
        self.assertTrue(outcome.stats["oversized_retry"])
        self.assertEqual(outcome.stats["oversized_dropped_indices"], [2])
        by_index = {item["index"]: item["relevance_score"] for item in outcome.results}
        self.assertEqual(by_index[3], 3.1)
        self.assertLess(by_index[2], min(by_index[0], by_index[1], by_index[3]),
                        "the refused document sits in the neutral tail, below every real score")
        self.assertEqual(gate.counters["retries_500_shrink"], 1)
        self.assertEqual(gate.counters["documents_dropped_oversized"], 1)
        self.assertEqual(gate.counters["http_500"], 1,
                         "the refusal is counted even though the batch recovered")
        # Two requests, one batch: an operator must be able to tell "one batch, sent twice"
        # from "two batches", because both look like the same amount of work in one number.
        self.assertEqual(outcome.stats["batches_called"], 1)
        self.assertEqual(outcome.stats["upstream_calls"], 2)
        self.assertEqual(outcome.stats["http_500_responses"], 1)

    def test_a_second_500_fails_the_batch_open_instead_of_searching_for_the_culprit(self):
        # One shrink, one extra request, full stop. Hunting the offender with repeated
        # resends is how a misconfiguration turns into a retry storm.
        fake = FakeReranker([(500, {"error": "boom"}), (500, {"error": "boom"})])
        gate = make_gate(fake)
        outcome = _run_async(gate.rerank("q", self._sizes()))

        self.assertEqual(len(fake.requests), 2)
        self.assertEqual(outcome.stats["status"], STATUS_NEUTRAL_UPSTREAM)
        self.assertEqual(outcome.stats["fallback_reason"], "http_500")
        self.assertEqual(len(outcome.results), 4, "the caller still gets its own order")
        self.assertEqual(gate.counters["http_500"], 2,
                         "both refusals counted: the counter counts what the upstream did, "
                         "not what we made of it")
        self.assertEqual(outcome.stats["batches_called"], 1)
        self.assertEqual(outcome.stats["upstream_calls"], 2)

    def test_the_shrink_retry_can_be_turned_off(self):
        fake = FakeReranker([(500, {"error": "boom"}), (200, {"results": []})])
        gate = make_gate(fake, shrink_retry_on_500=False)
        outcome = _run_async(gate.rerank("q", self._sizes()))

        self.assertEqual(len(fake.requests), 1, "flag off = one attempt, as before")
        self.assertEqual(outcome.stats["status"], STATUS_NEUTRAL_UPSTREAM)
        self.assertFalse(outcome.stats["oversized_retry"])


class TestUpstreamTokenLimit(unittest.TestCase):
    """The clamp that keeps a document inside what the upstream will accept."""

    def test_the_upstream_limit_clamps_a_larger_cost_policy(self):
        fake = FakeReranker()
        gate = make_gate(fake, max_tokens_per_doc=100_000, upstream_max_doc_tokens=900,
                         total_token_budget=0, candidate_cap=10)
        outcome = _run_async(gate.rerank("q", docs(4, 3000)))

        sent = fake.requests[0]["documents"]
        for text in sent:
            self.assertLessEqual(token_count(text), 900)
        self.assertEqual(outcome.stats["max_tokens_per_doc"], 100_000)
        self.assertEqual(outcome.stats["max_tokens_per_doc_applied"], 900)
        self.assertEqual(outcome.stats["upstream_max_doc_tokens"], 900)

    def test_no_policy_at_all_still_respects_the_upstream_limit(self):
        # `max_tokens_per_doc=0` means "send whole documents", which is what the bge-full
        # arm of the parity run did. It must not mean "send whatever the corpus contains".
        fake = FakeReranker()
        gate = make_gate(fake, max_tokens_per_doc=0, upstream_max_doc_tokens=1200,
                         total_token_budget=0, candidate_cap=10)
        _run_async(gate.rerank("q", docs(3, 3000)))

        for text in fake.requests[0]["documents"]:
            self.assertLessEqual(token_count(text), 1200)

    def test_the_limit_can_be_turned_off_for_an_upstream_without_one(self):
        fake = FakeReranker()
        gate = make_gate(fake, max_tokens_per_doc=0, upstream_max_doc_tokens=0,
                         total_token_budget=0, candidate_cap=10)
        _run_async(gate.rerank("q", docs(2, 3000)))

        for text in fake.requests[0]["documents"]:
            self.assertGreater(token_count(text), 2000, "whole documents, as configured")


class TestScoreTransform(unittest.TestCase):
    """bge returns logits; LightRAG compares them to MIN_RERANK_SCORE."""

    def _logit_batch(self):
        # Caller order d0, d1, d2 with true strengths 3.1 > -0.4 > -11.0, so the expected
        # reported index order is [0, 1, 2] under any correctness-preserving transform.
        return [filler(40, "d0"), filler(60, "d1"), filler(70, "d2")]

    @staticmethod
    def _logit_results():
        """A bge response body: raw logits, and with response position disagreeing with
        `index`.

        A real llama.cpp answer is sorted best-first; what matters for the gate is that
        position and index are not the same thing, so an implementation that read the
        response order instead of each entry's `index` would put d2 second. d0 is the strong
        yes, d2 the confident no.
        """
        return [{"index": 0, "relevance_score": 3.1},
                {"index": 2, "relevance_score": -11.0},
                {"index": 1, "relevance_score": -0.4}]

    def test_sigmoid_keeps_the_order_and_lands_in_zero_one(self):
        fake = FakeReranker([(200, {"results": self._logit_results()})])
        gate = make_gate(fake, score_transform="sigmoid")
        outcome = _run_async(gate.rerank("q", self._logit_batch()))

        reported = [item["relevance_score"] for item in outcome.results]
        self.assertEqual(reported, sorted(reported, reverse=True))
        self.assertEqual([item["index"] for item in outcome.results[:3]], [0, 1, 2])
        for score in reported:
            self.assertGreater(score, 0.0)
            self.assertLess(score, 1.0)
        self.assertAlmostEqual(reported[0], 0.9569, places=3)
        self.assertLess(reported[2], 1e-4, "a logit of -11 is a confident no, and stays one")
        self.assertEqual(outcome.stats["score_transform"], "sigmoid")

    def test_an_unscored_document_never_outranks_a_scored_one_after_the_transform(self):
        # The cap sends two of three documents, so d2 comes back with no opinion. This is
        # the ordering guarantee the brief asked for, checked end to end: the transform runs
        # BEFORE the neutral tail is placed, so the tail must sit under sigmoid(-0.4) ~ 0.40.
        # Getting this wrong (placing the tail against the raw logits, then transforming)
        # would push unscored documents to ~0.50 and above a document the reranker scored.
        fake = FakeReranker([(200, {"results": [{"index": 0, "relevance_score": 3.1},
                                                 {"index": 1, "relevance_score": -0.4}]})])
        gate = make_gate(fake, score_transform="sigmoid", candidate_cap=2)
        outcome = _run_async(gate.rerank("q", self._logit_batch()))

        scores = [item["relevance_score"] for item in outcome.results]
        self.assertEqual([item["index"] for item in outcome.results], [0, 1, 2])
        self.assertGreater(scores[1], scores[2],
                           "a document the reranker disliked still beats one it never saw")
        self.assertGreater(scores[2], 0.0, "and the tail stays inside the reported range")
        self.assertLess(scores[2], 0.40)
        self.assertEqual(gate.counters["scores_out_of_band"], 0)

    def test_none_leaves_the_upstream_number_untouched(self):
        fake = FakeReranker([(200, {"results": self._logit_results()})])
        gate = make_gate(fake)                      # default transform: none
        outcome = _run_async(gate.rerank("q", self._logit_batch()))

        self.assertEqual(outcome.results[0]["relevance_score"], 3.1)
        self.assertEqual(outcome.results[2]["relevance_score"], -11.0)

    def test_the_cache_holds_the_upstream_number_not_the_reported_one(self):
        # Same cache file, two transforms: the score is a fact about (query, document,
        # model); how it is expressed is ours to change without invalidating it.
        with tempfile.TemporaryDirectory() as tmp:
            from app.rerank_cache import RerankCache
            cache = RerankCache(str(Path(tmp) / "c.sqlite3"), model="bge-reranker-v2-m3")
            settings = GateSettings(upstream_host="http://bge.test:8083/v1/rerank",
                                    model="bge-reranker-v2-m3")
            fake = FakeReranker([(200, {"results": self._logit_results()})])

            # Two gates, two settings objects: the transform is configuration, and sharing
            # one mutable settings object between gates would test the wrong thing.
            sigmoid_gate = RerankGate(replace(settings, score_transform="sigmoid"),
                                      cache=cache, transport=fake.transport(),
                                      sleeper=fake_sleep(fake))
            first = _run_async(sigmoid_gate.rerank("q", self._logit_batch()))
            self.assertAlmostEqual(first.results[0]["relevance_score"], 0.9569, places=3)
            self.assertEqual(len(fake.requests), 1)

            none_gate = RerankGate(replace(settings, score_transform="none"),
                                   cache=cache, transport=fake.transport(),
                                   sleeper=fake_sleep(fake))
            second = _run_async(none_gate.rerank("q", self._logit_batch()))
            self.assertEqual(len(fake.requests), 1, "read from the cache, not re-ranked")
            self.assertEqual(second.stats["status"], STATUS_CACHE_ONLY)
            self.assertEqual(second.results[0]["relevance_score"], 3.1)


class TestUsageAccounting(unittest.TestCase):
    def test_the_upstreams_own_token_count_is_logged_next_to_ours(self):
        fake = FakeReranker([(200, {"results": [{"index": 0, "relevance_score": 0.9}],
                                    "usage": {"prompt_tokens": 18340, "total_tokens": 18340}})])
        gate = make_gate(fake)
        outcome = _run_async(gate.rerank("q", docs(1, 30)))

        self.assertEqual(outcome.stats["upstream_total_tokens"], 18340)
        self.assertEqual(outcome.stats["upstream_prompt_tokens"], 18340)
        self.assertIn("tokens_planned", outcome.stats,
                      "our estimate and the server's count must be comparable on one line")

    def test_a_server_that_reports_nothing_does_not_break_the_line(self):
        fake = FakeReranker()
        gate = make_gate(fake)
        outcome = _run_async(gate.rerank("q", docs(2, 30)))

        self.assertNotIn("upstream_total_tokens", outcome.stats)
        self.assertEqual(outcome.stats["status"], STATUS_SCORED)


class TestUpstreamTimeout(unittest.TestCase):
    """sigma's GPU box accepting the connection and never answering.

    A hung upstream is where "do not abandon a running ranking" and "do not send it again"
    could conflict, so it is pinned explicitly. These tests deliver the timeout as the real
    transport delivers it (`httpx.ReadTimeout`, which is an `httpx.HTTPError`): what is under
    test is what the gate DOES with it - one attempt, no resubmission, caller's order back,
    and the serialised queue keeps moving - not httpx's own timer. `RERANK_GATE_UPSTREAM_TIMEOUT`
    is the knob, and the runbook pairs it with LightRAG's `RERANK_TIMEOUT`.
    """

    @staticmethod
    def _failing(first: Exception | None, rest: Exception | None = None):
        calls: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            error = first if len(calls) == 1 else rest
            if error is not None:
                raise error
            return httpx.Response(200, json={"results": [{"index": 0,
                                                          "relevance_score": 0.7}]})

        return calls, httpx.MockTransport(handler)

    def _gate(self, calls, transport) -> RerankGate:
        settings = GateSettings(upstream_host="http://bge.test:8083/v1/rerank",
                                model="bge-reranker-v2-m3", upstream_timeout=0.05)
        return RerankGate(settings, transport=transport)

    def test_a_read_timeout_fails_open_and_is_never_resubmitted(self):
        calls, transport = self._failing(httpx.ReadTimeout("timed out"))
        gate = self._gate(calls, transport)
        outcome = _run_async(gate.rerank("q", docs(12, 40)))

        self.assertEqual(outcome.stats["status"], STATUS_NEUTRAL_UPSTREAM)
        self.assertEqual(outcome.stats["fallback_reason"], "transport_error:ReadTimeout")
        self.assertEqual(len(calls), 1,
                         "one attempt only: a timed-out ranking may still be running on the "
                         "GPU, and resending the same documents is the duplicate-work "
                         "pattern this component exists to remove")
        self.assertEqual(len(outcome.results), 12, "the caller still gets its own order")

    def test_a_connect_timeout_is_the_same_failure_with_a_different_name(self):
        calls, transport = self._failing(httpx.ConnectTimeout("connect timed out"))
        gate = self._gate(calls, transport)
        outcome = _run_async(gate.rerank("q", docs(4, 40)))

        self.assertEqual(outcome.stats["status"], STATUS_NEUTRAL_UPSTREAM)
        self.assertEqual(outcome.stats["fallback_reason"], "transport_error:ConnectTimeout")
        self.assertEqual(len(calls), 1)

    def test_one_timeout_does_not_stall_the_serialised_queue(self):
        # If a timeout leaked its semaphore permit, one hung question would block every
        # later one behind a request that has already been answered with "no opinion".
        calls, transport = self._failing(httpx.ReadTimeout("timed out"), rest=None)
        gate = self._gate(calls, transport)

        async def two_questions():
            first = await gate.rerank("hung question", docs(1, 20))
            second = await gate.rerank("next question", docs(1, 20))
            return first, second

        first, second = _run_async(two_questions())
        self.assertEqual(first.stats["status"], STATUS_NEUTRAL_UPSTREAM)
        self.assertEqual(second.stats["status"], STATUS_SCORED, "the queue kept moving")

    def test_the_shrink_retry_does_not_apply_to_a_timeout(self):
        # A 500 means "this document is too big, send a smaller batch". A timeout says
        # nothing about the documents, so the smaller resend would only add load.
        calls, transport = self._failing(httpx.ReadTimeout("timed out"))
        gate = self._gate(calls, transport)
        _run_async(gate.rerank("q", docs(6, 40)))

        self.assertEqual(len(calls), 1)
        self.assertEqual(gate.counters["retries_500_shrink"], 0)


class TestQueueDiscipline(unittest.TestCase):
    def test_one_call_at_a_time_upstream(self):
        fake = FakeReranker(delay=0.01)
        gate = make_gate(fake, cache=False)

        async def many():
            return await asyncio.gather(*[gate.rerank(f"q{i}", docs(3, 20)) for i in range(6)])

        outcomes = _run_async(many())
        self.assertEqual(fake.max_concurrent, 1,
                         "two questions must never overlap on macbookm1")
        self.assertEqual(len(fake.requests), 6)
        for outcome in outcomes:
            self.assertEqual(outcome.stats["status"], STATUS_SCORED)

    def test_a_bounded_queue_answers_with_silence_instead_of_waiting(self):
        fake = FakeReranker(delay=0.02)
        gate = make_gate(fake, cache=False, queue_limit=1)

        async def many():
            return await asyncio.gather(*[gate.rerank(f"q{i}", docs(3, 20)) for i in range(6)])

        outcomes = _run_async(many())
        statuses = [outcome.stats["status"] for outcome in outcomes]
        self.assertIn(STATUS_NEUTRAL_QUEUE, statuses)
        self.assertLess(len(fake.requests), 6, "rejected callers never reach the reranker")
        self.assertEqual(gate.counters["queue_rejects"], statuses.count(STATUS_NEUTRAL_QUEUE))


class TestShieldedCalls(unittest.TestCase):
    def test_a_caller_that_gives_up_does_not_cancel_the_work(self):
        """LightRAG gives up at RERANK_TIMEOUT; the ranking must still complete and cache."""
        with tempfile.TemporaryDirectory() as tmp:
            cache = RerankCache(str(Path(tmp) / "c.sqlite3"), model="bge-reranker-v2-m3")
            settings = GateSettings(upstream_host="http://omlx.test:1234/v1",
                                    model="bge-reranker-v2-m3")
            fake = FakeReranker(delay=0.05)
            gate = RerankGate(settings, cache=cache, transport=fake.transport())

            async def scenario():
                task = asyncio.ensure_future(gate.rerank("what happens on timeout?", docs(3, 20)))
                await asyncio.sleep(0.005)
                task.cancel()                       # the caller walked away
                with self.assertRaises(asyncio.CancelledError):
                    await task
                # The shielded upstream call keeps running: give it a moment to finish.
                for _ in range(200):
                    if cache.stats()["rows"] >= 3:
                        break
                    await asyncio.sleep(0.005)
                # Same question again: now it is a hit, and the reranker is not asked twice.
                return await gate.rerank("what happens on timeout?", docs(3, 20))

            second = _run_async(scenario())
            self.assertEqual(len(fake.requests), 1,
                             "an abandoned ranking must not become two rankings")
            self.assertEqual(second.stats["status"], STATUS_CACHE_ONLY)
            self.assertEqual(second.stats["cache_hits"], 3)


class TestCounters(unittest.TestCase):
    def test_snapshot_reports_the_gate_and_the_cache(self):
        fake = FakeReranker([(500, None)])
        gate = make_gate(fake)
        _run_async(gate.rerank("q", docs(50, 900)))

        snap = gate.snapshot()
        self.assertEqual(snap["gate"]["requests"], 1)
        self.assertEqual(snap["gate"]["upstream_failures"], 1)
        self.assertEqual(snap["gate"]["neutral_responses"], 1)
        self.assertEqual(snap["queue_waiting"], 0)
        self.assertTrue(snap["cache"]["enabled"])

    def test_a_huge_request_is_planned_not_forwarded(self):
        # The incident shape: 64 candidates, several thousand tokens each.
        fake = FakeReranker()
        gate = make_gate(fake)
        outcome = _run_async(gate.rerank("q", docs(64, 6000)))

        sent = fake.requests[0]["documents"]
        self.assertLessEqual(len(sent), 32, "the candidate cap is a ceiling")
        self.assertLessEqual(sum(token_count(t) for t in sent), 20000,
                             "and the token budget is what actually stops it")
        dropped = outcome.stats["dropped_by_budget"] + outcome.stats["dropped_by_cap"]
        self.assertEqual(dropped, 64 - len(sent))
        self.assertGreater(outcome.stats["dropped_by_budget"], 0,
                           "the log must show the budget, not only the cap, did the work")
        self.assertEqual(outcome.stats["dropped_by_cap"], 0)


if __name__ == "__main__":
    unittest.main()
