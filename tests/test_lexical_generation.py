"""GRAG-106: the lexical leg's generation — budgets in the right unit, direct route,
KG context, decline threshold. Synthetic chunks only; every transport injected.

The contracts pinned here, in the order Hermes measured them being broken:
- a LightRAG-routed generation prompt can NEVER be 422-sized (20 x ~13k-char pool);
- trimming is strict tail order — the top evidence is never dropped for a tail neighbour;
- the direct route posts one OpenAI-compatible chat call (shape pinned) and never also
  posts /query; transport failure retries only the SAME call (capped), empty is not retried,
  and every failure lands on today's streamed fallback via the existing reason enums;
- the KG section is bounded, whole-line, and A/B-able; the prompt version is selectable
  and logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import unittest
from typing import Any
from unittest.mock import patch

from app import lexical
from app.config import settings
from app.lexical import (
    LexicalHit,
    build_lexical_context,
    kg_context_section,
    lexical_generation_prompt,
    run_lexical_pass,
)
from app.scoped_pass import REFUSAL_SENTENCE

SETTING_NAMES = (
    "bridge_lexical_enabled", "bridge_max_total_tokens", "bridge_chunk_top_k",
    "lexical_rrf_k", "lexical_top_n", "lexical_max_context_chars",
    "lexical_include_kg_context", "lexical_kg_max_chars",
    "lexical_llm_base_url", "lexical_llm_model", "lexical_llm_api_key",
    "lexical_llm_timeout", "lexical_llm_retries", "lexical_llm_retry_wait",
    "lexical_max_tokens", "lexical_no_think", "lexical_prompt_version",
    "image_citation_notes_enabled",
    "llm_binding_host", "llm_model", "llm_binding_api_key",
)


@contextlib.contextmanager
def patched_settings(**overrides):
    saved = {name: getattr(settings, name) for name in overrides}
    for name, value in overrides.items():
        setattr(settings, name, value)
    try:
        yield
    finally:
        for name, value in saved.items():
            setattr(settings, name, value)


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def chunk_id(i: int) -> str:
    return f"chunk-{i:016x}"


def data_body(texts: list[str], *, entities=None, relationships=None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "chunks": [{"chunk_id": chunk_id(i), "content": text,
                    "file_path": f"docs/d{i}.pdf"} for i, text in enumerate(texts)],
        "references": [],
    }
    if entities is not None:
        data["entities"] = entities
    if relationships is not None:
        data["relationships"] = relationships
    return {"status": "success", "data": data}


class FakeClient:
    def __init__(self, body):
        self.body = body
        self.calls: list[tuple[str, dict]] = []

    async def post_json(self, path, payload):
        self.calls.append((path, payload))
        if path == "/query/data":
            return self.body
        if path == "/query":
            return {"response": ""}      # empty on purpose: the test asserts the bail
        raise AssertionError(f"unexpected call {path}")


class FakeChat:
    def __init__(self, replies):
        self.replies = list(replies)          # each: content str or Exception to raise
        self.bodies: list[dict] = []
        self.timeouts: list[int] = []

    async def __call__(self, body, timeout):
        self.bodies.append(body)
        self.timeouts.append(timeout)
        reply = self.replies.pop(0) if self.replies else self.last
        self.last = reply
        if isinstance(reply, Exception):
            raise reply
        return {"choices": [{"message": {"content": reply}}]}


def harness_pass(texts, *, chat_replies=("ANSWER 42",), entities=None, relationships=None,
                 hits=None, overrides=None, sleep=None):
    """Drive run_lexical_pass with both transports injected; returns everything."""
    body = data_body(texts, entities=entities, relationships=relationships)
    client = FakeClient(body)
    chat = FakeChat(list(chat_replies))
    if hits is None:
        hits = [LexicalHit(chunk_id=chunk_id(0), file_path="docs/d0.pdf",
                           content=texts[0], rank=1)]
    base_overrides = {
        "bridge_lexical_enabled": True, "bridge_chunk_top_k": 40, "lexical_top_n": 40,
        "image_citation_notes_enabled": False,
        "lexical_llm_base_url": "http://llm.test/v1", "lexical_llm_model": "m",
        "lexical_llm_api_key": "k", "lexical_llm_retries": 0, "lexical_llm_retry_wait": 0.0,
        "llm_binding_host": None, "llm_model": None, "llm_binding_api_key": None,
    }
    base_overrides.update(overrides or {})
    with patched_settings(**base_overrides), \
            patch.object(lexical, "search", lambda q: hits):
        outcome = run(run_lexical_pass("what number?", {"query": "what number?"}, client,
                                       weak_markers=[REFUSAL_SENTENCE.lower()],
                                       chat_post=chat))
    return outcome, client, chat


# ── context budgets: units and trim order ───────────────────────────────────


class TestContextBudgets(unittest.TestCase):
    def test_trim_is_strict_tail_order(self):
        # Costs pinned through the counter the module actually uses: the second block does
        # not fit, so the THIRD one must not sneak in behind it (GRAG-106 brief), even
        # though it would have.
        items = [{"file_path": f"d{i}", "content": c} for i, c in
                 enumerate(["x" * 100, "y" * 5000, "z" * 10])]
        with patch.object(lexical, "token_count", lambda t: len(t) // 100):
            context, kept, trimmed = build_lexical_context(items, budget_tokens=4)
        self.assertEqual([item["content"][0] for item in kept], ["x"])
        self.assertEqual(trimmed, 2)
        self.assertNotIn("z", context)

    def test_char_cap_trims_whole_blocks_and_the_first_chunk_still_survives(self):
        items = [{"file_path": f"d{i}", "content": str(i) * 1000} for i in range(5)]
        with patch.object(lexical, "token_count", lambda t: 1):     # tokens never bind
            context, kept, trimmed = build_lexical_context(items, 10_000, max_chars=2500)
        self.assertEqual(len(kept), 2)          # blocks ~1011 chars + separators
        self.assertEqual(trimmed, 3)
        self.assertLessEqual(len(context), 2500)
        with patch.object(lexical, "token_count", lambda t: 1):
            context, kept, trimmed = build_lexical_context([items[0]], 10_000, max_chars=10)
        self.assertEqual(len(kept), 1)          # the worst failure is answering from nothing

    def test_twenty_real_sized_chunks_never_build_a_422_sized_request(self):
        # Hermes' shape: 20 chunks of ~13k chars. The TOKEN budget (64000, the shipped
        # BRIDGE_MAX_TOTAL_TOKENS) lets all 20 through — they are ~2600 tokens each — so
        # this proves the CHARACTER cap is what stops the request crossing 65536.
        texts = [f"chunk{i} " + "filler " * 1850 for i in range(20)]
        self.assertTrue(all(len(t) > 12000 for t in texts))
        outcome, client, _chat = harness_pass(
            texts,
            overrides={"lexical_llm_base_url": None,   # endpoint unresolved -> lightrag
                       "lexical_llm_model": None,
                       "lexical_llm_retries": 0},
            chat_replies=())
        queries = [p for path, p in client.calls if path == "/query"]
        self.assertEqual(len(queries), 1)
        self.assertLessEqual(len(queries[0]["query"]), settings.lexical_max_context_chars)
        self.assertLess(len(queries[0]["query"]), 65536)
        fields = outcome.fields
        self.assertEqual(fields["lexical_generation_route"], "lightrag")
        self.assertLess(fields["lexical_context_chunks_used"], 20)
        self.assertEqual(fields["lexical_context_chunks_used"]
                         + fields["lexical_context_trimmed"], 20)
        self.assertEqual(fields["lexical_fallback"], "generation_empty")  # chat unused; lightrag answer mocked away


# ── the KG section ──────────────────────────────────────────────────────────


def test_kg_section_shape_and_tolerance():
    body = {"data": {
        "entities": [{"entity_name": "Northfield", "entity_type": "ORG",
                      "description": "A freight company."},
                     {"name": "NC-3617"},
                     "garbage", {"no_name": 1}],
        "relationships": [{"source": "Northfield", "target": "NC-3617",
                           "description": "filed"},
                          {"src_id": "a", "tgt_id": "b"},
                          {"source": "", "target": "x"}]}}
    section = kg_context_section(body, 8000)
    assert section == ("- Entity Northfield (ORG): A freight company.\n"
                       "- Entity NC-3617\n"
                       "- Northfield -> NC-3617: filed\n"
                       "- a -> b")
    assert kg_context_section({}, 8000) == ""
    assert kg_context_section({"data": {"entities": [], "relationships": []}}, 8000) == ""
    assert kg_context_section(body, 0) == ""


def test_kg_section_cap_is_whole_lines():
    body = {"data": {"entities": [{"entity_name": f"e{i}", "description": "d" * 40}
                                   for i in range(100)]}}
    capped = kg_context_section(body, 200).splitlines()
    assert capped and all(line.startswith("- Entity e") for line in capped)
    assert sum(len(l) + 1 for l in capped) - 1 <= 200


# ── prompt versions ─────────────────────────────────────────────────────────


def test_prompt_versions_select_decline_wording_and_kg_block():
    v1 = lexical_generation_prompt("q", "CTX", version="v1")
    v2 = lexical_generation_prompt("q", "CTX", version="v2")
    assert "states the specific fact" in v1
    assert "ANYTHING relevant" in v2 and "do NOT refuse" in v2
    assert "ANYTHING relevant" not in v1
    assert "KNOWLEDGE GRAPH" not in v2
    with_kg = lexical_generation_prompt("q", "CTX", version="v2", kg_context="- Entity A")
    assert "KNOWLEDGE GRAPH START\n- Entity A\nKNOWLEDGE GRAPH END" in with_kg
    assert "and the KNOWLEDGE GRAPH section" in with_kg
    assert REFUSAL_SENTENCE in v1 and REFUSAL_SENTENCE in v2   # both still decline sometimes


# ── the direct route ────────────────────────────────────────────────────────


def one_chunk():
    return ["Warehouse renewal NC-3617 must be filed sixty days early."]


def test_direct_route_shape_and_no_query_call():
    outcome, client, chat = harness_pass(
        one_chunk(), entities=[{"entity_name": "Northfield"}],
        relationships=[{"source": "Northfield", "target": "NC-3617", "description": "filed"}])
    assert outcome.answer == "ANSWER 42"
    assert [path for path, _ in client.calls] == ["/query/data"]      # never /query
    assert chat.bodies[0]["model"] == "m"
    assert chat.bodies[0]["max_tokens"] == settings.lexical_max_tokens
    assert chat.bodies[0]["messages"][0]["role"] == "user"
    prompt = chat.bodies[0]["messages"][0]["content"]
    assert "MATERIAL START" in prompt and "Warehouse renewal NC-3617" in prompt
    assert "KNOWLEDGE GRAPH START" in prompt and "- Entity Northfield" in prompt
    assert chat.timeouts == [settings.lexical_llm_timeout]
    assert outcome.fields["lexical_generation_route"] == "direct"
    assert outcome.fields["lexical_prompt_version"] == "v2"
    assert outcome.fields["lexical_context_chunks_used"] == 1
    assert outcome.fields["lexical_context_trimmed"] == 0


def test_kg_section_absent_when_flag_off_or_no_graph():
    outcome, _client, chat = harness_pass(one_chunk(), overrides={
        "lexical_include_kg_context": False},
        entities=[{"entity_name": "Northfield"}])
    assert "KNOWLEDGE GRAPH" not in chat.bodies[0]["messages"][0]["content"]
    assert outcome.answer == "ANSWER 42"
    _outcome, _client, chat = harness_pass(one_chunk())       # no graph in the body
    assert "KNOWLEDGE GRAPH" not in chat.bodies[0]["messages"][0]["content"]


def test_prompt_version_setting_selects_wording_and_is_logged():
    outcome, _client, chat = harness_pass(one_chunk(), overrides={
        "lexical_prompt_version": "v1"})
    assert "states the specific fact" in chat.bodies[0]["messages"][0]["content"]
    assert outcome.fields["lexical_prompt_version"] == "v1"


def test_transport_failure_retries_only_after_transport_and_then_bails():
    slept: list[float] = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    with patched_settings(lexical_llm_base_url="http://llm.test/v1",
                          lexical_llm_model="m", lexical_llm_api_key=None,
                          llm_binding_host=None, llm_model=None, llm_binding_api_key=None,
                          lexical_llm_retries=1, lexical_llm_retry_wait=7.5,
                          lexical_llm_timeout=111, lexical_max_tokens=999,
                          lexical_no_think=False):
        chat = FakeChat([RuntimeError("conn"), RuntimeError("conn")])
        answer = run(lexical.generate_direct("PROMPT", post=chat, sleep=fake_sleep))
    assert answer is lexical._TRANSPORT_FAILED
    assert slept == [7.5]                       # one retry of the SAME call, capped
    assert len(chat.bodies) == 2
    assert chat.timeouts == [111, 111]
    assert chat.bodies[0]["max_tokens"] == 999


def test_pass_bails_generation_failed_when_direct_route_exhausts():
    outcome, _client, chat = harness_pass(
        one_chunk(), chat_replies=[RuntimeError("conn")],
        overrides={"lexical_llm_retries": 0})
    assert outcome.fields["lexical_fallback"] == "generation_failed"
    assert outcome.fields["lexical_generation_route"] == "direct"
    assert len(chat.bodies) == 1                # retries=0: a single attempt


def test_retry_can_rescue_and_empty_is_never_retried():
    outcome, _client, chat = harness_pass(
        one_chunk(), chat_replies=[RuntimeError("conn"), "RESCUED 7"],
        overrides={"lexical_llm_retries": 2, "lexical_llm_retry_wait": 0.0})
    assert outcome.answer == "RESCUED 7"
    assert len(chat.bodies) == 2
    outcome, _client, chat = harness_pass(
        one_chunk(), chat_replies=["   "],
        overrides={"lexical_llm_retries": 2, "lexical_llm_retry_wait": 0.0})
    assert outcome.fields["lexical_fallback"] == "generation_empty"
    assert len(chat.bodies) == 1                # a silent model keeps being silent


def test_decline_still_falls_back_under_v2():
    outcome, _client, _chat = harness_pass(one_chunk(), chat_replies=[REFUSAL_SENTENCE])
    assert outcome.fields["lexical_fallback"] == "generation_declined"
    assert outcome.answer == ""


def test_default_log_block_carries_the_new_fields_neutral():
    fields = lexical.default_fields(False)
    assert fields["lexical_generation_route"] is None
    assert fields["lexical_context_chunks_used"] == 0
    assert fields["lexical_context_trimmed"] == 0
    assert fields["lexical_prompt_version"] is None


if __name__ == "__main__":
    unittest.main()
