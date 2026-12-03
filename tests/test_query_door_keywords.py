"""The gateway's own doors supply validated keywords, so LightRAG never extracts its own.

Why this exists
---------------
The issue-08 keyword fix was wired into ONE function
(``answer_ollama_bridge_direct``), so it protected ``/api/chat``, ``/api/generate``
and ``/v1/chat/completions`` and nothing else. Every request through the bearer
``/query`` door - the door ``scripts/eval_run.sh`` and the GL-10 stack2 runbook use -
went out without ``hl_keywords``/``ll_keywords``, which means LightRAG 1.5.7 ran its
own keyword extraction (``operate.py:4866`` skips it only when a supplied list is
non-empty). On an oMLX-served LLM about 2% of those calls answer with a JSON list,
LightRAG logs ``Keyword extraction payload is not a JSON object: list``
(``operate.py:4958-4965``), both keyword sets come back empty, and the answer
degrades or turns into the canned no-context text (``operate.py:4652-4660``). That is
the -4 of the 2026-12-02 qwen3.6-35b A/B.

These tests pin the widened rule: the same mechanism, at every door, and no door
left relying on LightRAG's own extraction in a mode that uses it.

Synthetic payloads only; nothing here reads the corpus or reaches the network.
"""

from __future__ import annotations

import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tempfile

import app.api as api
import app.generation as generation
import app.keywords as keyword_module
import app.state_store as state_store
from app.config import Settings
from app.keywords import KeywordResult
from app.models import QueryRequest

ANSWER = "Lead times rose by four days in Q3."


def _run(coro):
    return asyncio.run(coro)


class FakeLightRAG:
    """Answers /query once per call with one reference; records every payload."""

    def __init__(self, *, weak: bool = False) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.weak = weak

    async def post_json(self, path: str, payload: dict) -> dict:
        self.calls.append((path, payload))
        references = [] if self.weak else [{"file_path": "doc.pdf", "content": ["a chunk"]}]
        return {"response": "" if self.weak else ANSWER, "references": references}

    def payloads(self, path: str = "/query") -> list[dict]:
        return [payload for called, payload in self.calls if called == path]


def _stub(result: KeywordResult | None, seen: list | None = None):
    """Stand in for the gateway keyword step with a fixed result."""

    async def _prepare(query_text: str, *, mode: str, post=None):
        if seen is not None:
            seen.append((query_text, mode))
        return result

    return _prepare


def _boom():
    async def _prepare(query_text: str, *, mode: str, post=None):
        raise AssertionError(f"the keyword step must not run for mode={mode}")

    return _prepare


def _boom_extract():
    """A keyword LLM call that fails loudly if a gate above it lets it through."""

    async def _extract(query, *, post=None):
        raise AssertionError("the keyword LLM call must not run here")

    return _extract


GOOD = KeywordResult(["lead times"], ["q3"], "llm", 1, [])
REJECTED = KeywordResult([], [], "rejected", 3, ["array_multi_element"])

OFF_STAGES = {
    "multi_query_enabled": False,
    "graph_native_enabled": False,
    "graph_expansion_enabled": False,
    "graph_synthesis_replace_answer": False,
    "grounding_check_asked_identifier": False,
    "rerank_enabled": False,
    "rerank_binding_host": None,
    "company_from_question": False,
}


class _Door(unittest.TestCase):
    def setUp(self) -> None:
        # An empty state store: the door joins citation paths against it, and the
        # tests here are about the retrieval payloads, not about company scoping.
        self._tmp = tempfile.TemporaryDirectory(prefix="grg-kwd-")
        self.addCleanup(self._tmp.cleanup)
        saved = (state_store.settings.state_db_path, state_store.settings.source_docs_dir,
                 state_store.settings.uploads_dir)
        self.addCleanup(lambda: [setattr(state_store.settings, name, value)
                                 for name, value in zip(("state_db_path", "source_docs_dir",
                                                         "uploads_dir"), saved)])
        state_store.settings.state_db_path = str(Path(self._tmp.name) / "state.db")
        state_store.settings.source_docs_dir = str(Path(self._tmp.name) / "source_docs")
        state_store.settings.uploads_dir = str(Path(self._tmp.name) / "uploads")
        (Path(self._tmp.name) / "source_docs").mkdir()
        (Path(self._tmp.name) / "uploads").mkdir()
        _run(state_store.init_db())
        for name, value in OFF_STAGES.items():
            patcher = patch.object(api.settings, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, client, *, query="what did lead times do in q3?", mode=None,
            keywords=GOOD, keyword_step=None, supply=True):
        seen: list = keyword_step if keyword_step is not None else []
        with patch.object(api, "client", client), \
                patch.object(api.settings, "bridge_keyword_supply", supply), \
                patch.object(api, "prepare_keywords",
                             _boom() if keywords is None else _stub(keywords, seen)):
            envelope = _run(api._query_core(
                QueryRequest(query=query, mode=mode),
                request_id="req-key-1", timer=api.StageTimer(), t_start=0.0))
        data = envelope.data if isinstance(envelope.data, dict) else envelope.data.model_dump()
        return data, seen


class TestQueryDoorSuppliesKeywords(_Door):
    def test_the_mix_pass_carries_the_keywords(self):
        client = FakeLightRAG()
        data, seen = self.ask(client)
        payload = client.payloads()[0]
        self.assertEqual(payload["hl_keywords"], ["lead times"])
        self.assertEqual(payload["ll_keywords"], ["q3"])
        self.assertEqual(seen, [("what did lead times do in q3?", "mix")])
        step = data["query_scope"]["keyword_step"]
        self.assertEqual(step["passes"], 1)
        self.assertEqual(step["supplied_passes"], 1)
        self.assertEqual(step["sources"], ["llm"])
        self.assertFalse(step["seeded"])

    def test_the_step_is_recorded_even_when_it_supplied_nothing(self):
        client = FakeLightRAG()
        data, _seen = self.ask(client, keywords=REJECTED)
        payload = client.payloads()[0]
        self.assertNotIn("hl_keywords", payload,
                         "an unusable keyword result leaves the payload as it was")
        step = data["query_scope"]["keyword_step"]
        self.assertEqual(step["passes"], 1)
        self.assertEqual(step["supplied_passes"], 0)
        self.assertEqual(step["failure_reasons"], ["array_multi_element"],
                         "and the log can say why this pass let LightRAG extract again")

    def test_off_setting_runs_no_keyword_step_but_still_reports(self):
        """With the switch off, the real gate is what stops the call - not a stub.

        So an old production .env that only knows BRIDGE_KEYWORD_SUPPLY cannot end up
        half on: one setting decides it for every door.
        """
        client = FakeLightRAG()
        with patch.object(api, "client", client), \
                patch.object(keyword_module._settings(), "bridge_keyword_supply", False), \
                patch.object(keyword_module, "extract_keywords", _boom_extract()):
            envelope = _run(api._query_core(
                QueryRequest(query="what did lead times do in q3?"),
                request_id="req-key-off", timer=api.StageTimer(), t_start=0.0))
        data = envelope.data if isinstance(envelope.data, dict) else envelope.data.model_dump()
        self.assertEqual(client.payloads()[0].get("hl_keywords"), None)
        step = data["query_scope"]["keyword_step"]
        self.assertEqual(step["passes"], 0)
        self.assertTrue(step["extraction_expected"],
                        "the mode expects extraction and nothing was supplied: visible in the log")

    def test_naive_mode_never_runs_the_step_and_its_envelope_is_unchanged(self):
        """Naive retrieval never extracts keywords, so it must not pay for a step."""
        client = FakeLightRAG()
        with patch.object(api, "client", client), \
                patch.object(keyword_module, "extract_keywords", _boom_extract()):
            envelope = _run(api._query_core(
                QueryRequest(query="what did lead times do in q3?", mode="naive"),
                request_id="req-key-naive", timer=api.StageTimer(), t_start=0.0))
        data = envelope.data if isinstance(envelope.data, dict) else envelope.data.model_dump()
        payload = client.payloads()[0]
        self.assertEqual(payload["mode"], "naive")
        self.assertNotIn("hl_keywords", payload)
        self.assertNotIn("keyword_step", data["query_scope"],
                         "naive retrieval has no keyword extraction to suppress")


class TestEveryPassOfTheDoor(_Door):
    def test_the_naive_fallback_pass_gets_no_keywords(self):
        """A weak first pass adds a naive pass; naive retrieval never extracts keywords."""
        client = FakeLightRAG(weak=True)
        seen: list = []
        with patch.object(api, "client", client), \
                patch.object(api, "prepare_keywords", _stub(GOOD, seen)):
            _run(api._query_core(
                QueryRequest(query="what did lead times do in q3?"),
                request_id="req-key-2", timer=api.StageTimer(), t_start=0.0))
        modes = [payload["mode"] for payload in client.payloads()]
        self.assertEqual(modes, ["mix", "naive"])
        self.assertIn("hl_keywords", client.payloads()[0])
        self.assertNotIn("hl_keywords", client.payloads()[1])
        self.assertEqual(seen, [("what did lead times do in q3?", "mix")],
                         "one keyword step, not one per pass")

    def test_each_rewrite_gets_its_own_keyword_step(self):
        client = FakeLightRAG(weak=False)
        seen: list = []
        with patch.object(api, "client", client), \
                patch.object(api.settings, "multi_query_enabled", True), \
                patch.object(api, "should_trigger_multi_query", lambda *a, **k: (True, "weak")), \
                patch.object(api, "generate_rewrites_via_bypass",
                             lambda *a, **k: _async_value(["rewrite one", "rewrite two"])), \
                patch.object(api, "prepare_keywords", _stub(GOOD, seen)):
            _run(api._query_core(
                QueryRequest(query="what did lead times do in q3?"),
                request_id="req-key-3", timer=api.StageTimer(), t_start=0.0))
        self.assertEqual([text for text, _mode in seen],
                         ["what did lead times do in q3?", "rewrite one", "rewrite two"],
                         "keywords follow the query of the pass, not the caller's text")
        for payload in client.payloads():
            if payload["mode"] == "naive":
                continue     # the weak-signal fallback adds evidence without keywords
            self.assertIn("hl_keywords", payload, "every KG pass is protected")
        self.assertGreaterEqual(
            sum(1 for payload in client.payloads() if "hl_keywords" in payload), 3)

    def test_the_scoped_pass_retrieval_carries_them_too(self):
        client = FakeLightRAG()
        with patch.object(api, "client", client), \
                patch.object(api.settings, "company_from_question", True), \
                patch.object(api.settings, "company_scope_enforcement", "retrieval"), \
                patch.object(api, "resolve_company_scope",
                             lambda *a, **k: _async_value({
                                 "company_mode": "single", "companies": ["Northwind Chemicals"],
                                 "company_detected_from": "question", "company_candidates": []})), \
                patch.object(api, "prepare_keywords", _stub(GOOD, [])):
            _run(api._query_core(
                QueryRequest(query="what did Northwind Chemicals report?"),
                request_id="req-key-4", timer=api.StageTimer(), t_start=0.0))
        retrieval = [payload for path, payload in client.calls if path in ("/query/data", "/query")]
        self.assertTrue(retrieval)
        for payload in retrieval:
            self.assertEqual(payload["hl_keywords"], ["lead times"],
                             "the company-scoped retrieval is a KG pass as well")


    def test_the_company_keyword_hint_appends_to_them_instead_of_replacing(self):
        """COMPANY_KEYWORD_HINT and the keyword supply now share one pair of keys.

        The hint always wrote these keys on the bridge; with this change the /query
        door's scoped pass carries question keywords too, and the documented rule is
        that the hint appends and never replaces.
        """
        client = FakeLightRAG()
        with patch.object(api, "client", client), \
                patch.object(api.settings, "company_from_question", True), \
                patch.object(api.settings, "company_scope_enforcement", "retrieval"), \
                patch.object(api.settings, "company_keyword_hint", True), \
                patch.object(api, "resolve_company_scope",
                             lambda *a, **k: _async_value({
                                 "company_mode": "single", "companies": ["Northwind Chemicals"],
                                 "company_detected_from": "question", "company_candidates": []})), \
                patch.object(api, "prepare_keywords", _stub(GOOD, [])):
            _run(api._query_core(
                QueryRequest(query="what did Northwind Chemicals report?"),
                request_id="req-key-5", timer=api.StageTimer(), t_start=0.0))
        retrieval = [payload for path, payload in client.calls if path == "/query/data"]
        self.assertTrue(retrieval, "the scoped retrieval should have run")
        self.assertEqual(retrieval[0]["hl_keywords"], ["lead times", "Northwind Chemicals"])


class TestGenerationDoor(unittest.TestCase):
    def test_hybrid_retrieval_is_protected_and_the_bypass_call_is_not(self):
        client = FakeLightRAG()
        with patch.object(generation, "client", client), \
                patch.object(generation, "prepare_keywords", _stub(GOOD, [])):
            _run(generation.generate_document("what did lead times do in q3?", "memo"))
        payloads = [payload for _path, payload in client.calls]
        self.assertEqual(payloads[0]["mode"], "hybrid")
        self.assertEqual(payloads[0]["hl_keywords"], ["lead times"])
        self.assertEqual(payloads[1]["mode"], "bypass")
        self.assertNotIn("hl_keywords", payloads[1])


class TestOneSwitchForEveryDoor(unittest.TestCase):
    """One setting, two names: the door supply cannot be left off by an old .env."""

    def _settings(self, env: dict) -> Settings:
        base = {key: value for key, value in os.environ.items()
                if not key.startswith(("BRIDGE_KEYWORD_SUPPLY", "KEYWORD_SUPPLY"))}
        base.update(env)
        with patch.dict(os.environ, base, clear=True):
            return Settings()

    def test_the_shipped_default_is_on(self):
        self.assertTrue(self._settings({}).bridge_keyword_supply)

    def test_the_old_name_still_works(self):
        self.assertFalse(self._settings({"BRIDGE_KEYWORD_SUPPLY": "false"}).bridge_keyword_supply)

    def test_the_new_name_works(self):
        self.assertFalse(self._settings({"KEYWORD_SUPPLY": "false"}).bridge_keyword_supply)

    def test_the_new_name_wins_when_both_are_set(self):
        """Documented precedence: the AliasChoices order decides (KEYWORD_SUPPLY first)."""
        self.assertFalse(
            self._settings({"BRIDGE_KEYWORD_SUPPLY": "true",
                            "KEYWORD_SUPPLY": "false"}).bridge_keyword_supply,
            "the newer, door-neutral name is the one an operator sees in docs/05")


def _async_value(value):
    """A ready coroutine carrying ``value``, for patching an awaited call site."""

    async def _coro():
        return value

    return _coro()


if __name__ == "__main__":
    unittest.main()
