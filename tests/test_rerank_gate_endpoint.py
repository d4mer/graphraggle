"""The gate as LightRAG sees it: one URL, one token, and no way to get a 5xx out of it.

LightRAG's rerank binding posts `{"model", "query", "documents", "return_documents"}` to
`RERANK_BINDING_HOST` and reads `{"results": [{index, relevance_score}]}`. These tests use
that exact shape - nothing here is a gateway-shaped request - because the contract that
matters is the one the library implements, and a change to it would silently turn reranking
off in production rather than fail loudly.

The auth matrix is here for the same reason the endpoint exists on a published port: an
unauthenticated rerank relay would let anything on the LAN spend macbookm1's queue.
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import app.api as api
from app.config import Settings
from app.rerank_cache import RerankCache
from app.rerank_gate import GateSettings, RerankGate

GATE_TOKEN = "gate-token-for-tests"


def _run_async(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class UpstreamStub:
    def __init__(self, script=None):
        self.script = list(script or [])
        self.requests = []

    def transport(self) -> httpx.MockTransport:
        async def handler(request: httpx.Request) -> httpx.Response:
            import json
            self.requests.append(json.loads(request.content.decode()))
            index = min(len(self.requests) - 1, len(self.script) - 1)
            if index < 0 or not self.script:
                n = len(self.requests[-1]["documents"])
                return httpx.Response(200, json={"results": [
                    {"index": i, "relevance_score": 1.0 - i / (n + 1)} for i in range(n)]})
            status, body = self.script[index]
            return httpx.Response(status, json=body if body is not None else {})

        return httpx.MockTransport(handler)


def build_gate(stub: UpstreamStub, tmp: str) -> RerankGate:
    return RerankGate(
        GateSettings(upstream_host="http://omlx.test:1234/v1", model="bge-reranker-v2-m3",
                     candidate_cap=4, max_tokens_per_doc=200, total_token_budget=800),
        cache=RerankCache(str(Path(tmp) / "scores.sqlite3"), model="bge-reranker-v2-m3"),
        transport=stub.transport(),
        sleeper=_no_sleep,
    )


async def _no_sleep(seconds: float) -> None:
    return None


class EndpointCase(unittest.TestCase):
    """Shared plumbing: real ASGI app, gate swapped for a scripted one."""

    gate_enabled = True
    configured_token = GATE_TOKEN

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.stub = UpstreamStub(getattr(self, "script", None))
        self.gate = build_gate(self.stub, self.tmp)
        patches = [
            patch.object(api.settings, "rerank_gate_enabled", self.gate_enabled),
            patch.object(api.settings, "rerank_gate_token", self.configured_token),
            patch.object(api, "_rerank_gate", self.gate),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def post(self, body: dict, *, token: str | None = GATE_TOKEN,
             path: str = "/internal/rerank") -> httpx.Response:
        headers = {"Authorization": f"Bearer {token}"} if token else {}

        async def call():
            transport = httpx.ASGITransport(app=api.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
                if path.endswith("/stats"):
                    return await client.post(path, headers=headers)
                return await client.post(path, json=body, headers=headers)

        return _run_async(call())

    def lighrag_post(self, documents: list[str], *, token: str | None = GATE_TOKEN,
                     **extra) -> httpx.Response:
        """The body LightRAG actually sends (lightrag/rerank.py:322-340).

        `token` stays a keyword argument of the helper rather than travelling in `**extra`:
        a header mistake must fail the request, never become a field in the body.
        """
        return self.post({"model": "bge-reranker-v2-m3", "query": "what is the SLA?",
                          "documents": documents, "return_documents": False, **extra},
                         token=token)


class TestAuthMatrix(EndpointCase):
    def test_no_header_is_401(self):
        response = self.lighrag_post(["a"], token=None)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.stub.requests, [])

    def test_the_wrong_token_is_401(self):
        response = self.lighrag_post(["a"], token="not-the-token")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.stub.requests, [])

    def test_a_non_bearer_header_is_401(self):
        async def call():
            transport = httpx.ASGITransport(app=api.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
                return await client.post("/internal/rerank",
                                         json={"query": "q", "documents": ["a"]},
                                         headers={"Authorization": f"Basic {GATE_TOKEN}"})

        response = _run_async(call())
        self.assertEqual(response.status_code, 401)

    def test_the_gate_users_key_is_not_the_rag_key(self):
        # RAG_API_KEY authenticates the gateway's own API; it must not open the gate.
        response = self.lighrag_post(["a"], token="test-rag-key")
        self.assertEqual(response.status_code, 401)

    def test_enabled_without_a_configured_token_refuses_everything(self):
        with patch.object(api.settings, "rerank_gate_token", None):
            response = self.lighrag_post(["a"], token=GATE_TOKEN)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.stub.requests, [])


class TestDisabledMeansAbsent(EndpointCase):
    gate_enabled = False

    def test_a_disabled_gate_does_not_answer_at_all(self):
        response = self.lighrag_post(["a"])
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.stub.requests, [])

    def test_its_stats_are_absent_too(self):
        self.assertEqual(self.post({}, path="/internal/rerank/stats").status_code, 404)


class TestScoredRequest(EndpointCase):
    def test_the_lightrag_shape_round_trips(self):
        response = self.lighrag_post(["doc a", "doc b", "doc c"])

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(sorted(body.keys()), ["gate", "model", "results"])
        self.assertEqual(body["model"], "bge-reranker-v2-m3")
        self.assertEqual([sorted(item.keys()) for item in body["results"]][0],
                         ["index", "relevance_score"])
        self.assertEqual(len(body["results"]), 3)
        scores = [item["relevance_score"] for item in body["results"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_the_upstream_sees_the_configured_model_and_the_gate_key_never_travels(self):
        self.lighrag_post(["doc a"])

        sent = self.stub.requests[0]
        self.assertEqual(sent["model"], "bge-reranker-v2-m3")
        self.assertEqual(sent["query"], "what is the SLA?")
        self.assertNotIn("return_documents", sent, "a flag the reranker does not take is not forwarded")
        self.assertNotIn("authorization", str(sent).lower())

    def test_documents_are_sent_within_the_configured_bound(self):
        long_doc = " ".join(["alpha", "bravo", "charlie", "delta"] * 2000)
        response = self.lighrag_post([long_doc] * 30)

        sent = self.stub.requests[0]["documents"]
        self.assertLessEqual(len(sent), 4)
        self.assertLessEqual(sum(len(t.split()) for t in sent), 800)
        self.assertEqual(response.json()["gate"]["candidates_dropped"], 26)

    def test_top_n_is_forwarded_to_the_response_shape(self):
        response = self.lighrag_post([f"doc {i}" for i in range(6)], top_n=2)
        self.assertEqual(len(response.json()["results"]), 2)

    def test_no_documents_is_an_empty_answer_not_an_error(self):
        response = self.lighrag_post([])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"], [])
        self.assertEqual(self.stub.requests, [])


class TestNeverFailsUpward(EndpointCase):
    script = [(409, {"error": "model busy"})]

    def test_a_busy_reranker_still_answers_200_with_the_callers_order(self):
        response = self.lighrag_post(["first", "second", "third"])

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["gate"]["status"], "neutral_upstream_failed")
        self.assertEqual([item["index"] for item in body["results"]], [0, 1, 2])
        self.assertEqual(len(self.stub.requests), 2, "exactly one pause-and-retry")

    def test_a_500_that_cannot_shrink_is_not_retried_and_still_answers_200(self):
        # One document in the request: there is nothing to drop, so a 500 is the end of it.
        self.stub.script = [(500, {"error": "document exceeds the model's maximum input length"})]
        response = self.lighrag_post(["only one"])

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["gate"]["status"], "neutral_upstream_failed")
        self.assertEqual(len(self.stub.requests), 1)
        self.assertEqual([item["index"] for item in body["results"]], [0])

    def test_a_500_that_can_shrink_resends_smaller_and_the_answer_is_still_200(self):
        # The bge upstream refuses per document. From the caller's side nothing changed:
        # 200, one entry per document it sent, and the refused one carries no opinion.
        self.stub.script = [
            (500, {"error": "document exceeds the model's maximum input length"}),
            (200, {"results": [{"index": 0, "relevance_score": 2.4}]}),
        ]
        short = "short passage about freight"
        long_doc = "alpha bravo charlie delta " * 300
        response = self.lighrag_post([short, long_doc])

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["gate"]["status"], "scored")
        self.assertTrue(body["gate"]["oversized_retry"])
        self.assertEqual(len(self.stub.requests), 2)
        self.assertNotIn(long_doc, self.stub.requests[1]["documents"])
        self.assertEqual(len(body["results"]), 2)
        self.assertEqual(body["results"][0]["index"], 0)

    def test_an_upstream_that_always_500s_answers_200_after_one_shrink(self):
        self.stub.script = [(500, {"error": "boom"})]
        response = self.lighrag_post(["a", "b", "c", "d"])

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["gate"]["status"], "neutral_upstream_failed")
        self.assertEqual(len(self.stub.requests), 2, "one shrink, then stop")
        self.assertEqual([item["index"] for item in body["results"]], [0, 1, 2, 3])

    def test_a_reranker_that_is_down_answers_200(self):
        async def refusing(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused")

        self.gate._transport = httpx.MockTransport(refusing)
        response = self.lighrag_post(["first", "second"])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["gate"]["fallback_reason"],
                         "transport_error:ConnectError")

    def test_an_internal_failure_of_any_kind_still_answers_200(self):
        # The promise is about the caller's experience, not about which failure occurred:
        # an unexpected exception anywhere between here and the reranker must not reach
        # LightRAG as a 5xx, because its retry loop turns one failure into three.
        async def exploding(request: httpx.Request) -> httpx.Response:
            raise RuntimeError("unexpected internal failure")

        self.gate._transport = httpx.MockTransport(exploding)
        response = self.lighrag_post(["first", "second"])

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["gate"]["status"], "neutral_internal_error")
        self.assertEqual([item["index"] for item in body["results"]], [0, 1])
        self.assertEqual(self.gate.counters["internal_errors"], 1)


class TestStatsEndpoint(EndpointCase):
    def test_stats_need_the_same_token_and_report_the_gate(self):
        self.lighrag_post(["a", "b"])

        denied = self.post({}, path="/internal/rerank/stats", token=None)
        self.assertEqual(denied.status_code, 401)

        body = self.post({}, path="/internal/rerank/stats").json()
        self.assertEqual(body["gate"]["requests"], 1)
        self.assertEqual(body["cache"]["enabled"], True)
        self.assertGreaterEqual(body["cache"]["rows"], 2)


class TestDefaultsAreOff(unittest.TestCase):
    """Requirement 4, stated where someone can break it by accident."""

    def test_every_gate_setting_defaults_to_off_or_conservative(self):
        fields = Settings.model_fields
        self.assertIs(fields["rerank_gate_enabled"].default, False)
        for name in ("rerank_gate_token", "rerank_gate_upstream_host",
                     "rerank_gate_upstream_api_key", "rerank_gate_model"):
            self.assertIsNone(fields[name].default,
                              f"{name} must not have a default; unset means unreachable")
        self.assertEqual(fields["rerank_gate_concurrency"].default, 1)
        self.assertEqual(fields["rerank_gate_batch_size"].default, 0,
                         "batching is a measurement, not a default")

    def test_the_budget_defaults_are_the_shipped_numbers(self):
        fields = Settings.model_fields
        self.assertEqual(fields["rerank_gate_candidate_cap"].default, 32)
        self.assertEqual(fields["rerank_gate_max_tokens_per_doc"].default, 768)
        self.assertEqual(fields["rerank_gate_total_token_budget"].default, 20000)

    def test_the_cache_lives_under_state(self):
        # state/ is already mounted into both gateway containers, so a cache that survives
        # a restart needs no new volume and no new mount in compose.
        default = Settings.model_fields["rerank_cache_path"].default
        self.assertTrue(default.startswith("state/"), default)


if __name__ == "__main__":
    unittest.main()
