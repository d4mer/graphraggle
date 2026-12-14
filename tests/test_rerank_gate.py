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

    def test_http_500_is_not_retried(self):
        fake = FakeReranker([(500, {"error": "boom"})])
        gate = make_gate(fake)
        outcome = _run_async(gate.rerank("q", docs(12, 40)))

        self._assert_neutral(outcome, STATUS_NEUTRAL_UPSTREAM)
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(outcome.stats["fallback_reason"], "http_500")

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
