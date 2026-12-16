"""GRAG-104: bridge integration of the lexical leg. Synthetic chunks only, every upstream
call mocked, and the flag-off case pinned to the byte-identical stream path.

The contract under test is the fail-safe rule: with the flag off nothing runs; with the flag
on, a lexical failure NEVER changes what the user gets — it changes only the logged reason.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import app.api as api

CHUNK_LEX = "chunk-" + "1" * 32       # the vocabulary-mismatch chunk only BM25 finds
CHUNK_DENSE = "chunk-" + "2" * 32     # the chunk both sides know


def _run_async(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class _Resp:
    def __init__(self, content: bytes):
        self.content = content


def _stream_body(chunks: list[dict]) -> bytes:
    return "\n".join(json.dumps(c) for c in chunks).encode("utf-8")


LEXICAL_CHUNK_TEXT = "Warehouse renewal notice NC-3617 must be filed sixty days early."
DENSE_CHUNK_TEXT = "The eCommit dashboard consolidates freight exceptions nightly."


class LexicalBridgeCase(unittest.TestCase):
    """Shared rig: a real FTS5 index over two synthetic chunks + mocked LightRAG calls."""

    def setUp(self):
        from app import lexical

        self.lexical = lexical
        self.dir = Path(tempfile.mkdtemp(prefix="lexical-bridge-"))
        self.db = str(self.dir / "lexical_index.sqlite3")
        store = {
            CHUNK_LEX: {"content": LEXICAL_CHUNK_TEXT, "file_path": "docs/renewal.txt",
                        "full_doc_id": "doc-lex"},
            CHUNK_DENSE: {"content": DENSE_CHUNK_TEXT, "file_path": "docs/ecommit.pdf",
                          "full_doc_id": "doc-dense"},
        }
        (self.dir / lexical.KV_CHUNKS_FILENAME).write_text(json.dumps(store), encoding="utf-8")
        lexical.rebuild_index(chunks_dir=str(self.dir), db_path=self.db)

        self.settings = api.settings
        saved_names = ("bridge_lexical_enabled", "lexical_index_path", "lexical_top_n",
                       "lexical_rrf_k", "bridge_sources_enabled", "bridge_keyword_supply",
                       "bridge_rewrite_enabled", "bridge_task_shortcircuit",
                       "company_from_question", "company_scope_enforcement",
                       "bridge_history_turns", "bridge_empty_retries")
        self._saved = {name: getattr(self.settings, name) for name in saved_names}
        for name in saved_names:
            setattr(self.settings, name, {
                "bridge_lexical_enabled": False,
                "lexical_index_path": self.db,
                "lexical_top_n": 40,
                "lexical_rrf_k": 60,
                "bridge_sources_enabled": True,
                "bridge_keyword_supply": False,
                "bridge_rewrite_enabled": False,
                "bridge_task_shortcircuit": False,
                "company_from_question": False,
                "company_scope_enforcement": "citations",
                "bridge_history_turns": 0,
                "bridge_empty_retries": 0,
            }.get(name))

    def tearDown(self):
        for name, value in self._saved.items():
            setattr(self.settings, name, value)

    def _payload(self, content="What identifier governs the warehouse renewal notice?"):
        return {"model": "lightrag:latest",
                "messages": [{"role": "user", "content": content}]}

    def _data_body(self):
        return {"data": {"chunks": [{"chunk_id": CHUNK_DENSE,
                                      "content": DENSE_CHUNK_TEXT,
                                      "file_path": "docs/ecommit.pdf"}],
                         "references": []}}

    def _run(self, *, enabled=True, data_result=None, data_raises=False,
             generation_result=None, generation_raises=False, index_path=None):
        """Drive the direct bridge with everything upstream mocked; log lines captured."""
        if index_path is not None:
            self.settings.lexical_index_path = index_path
            self.settings.bridge_lexical_enabled = enabled
        self.settings.bridge_lexical_enabled = enabled

        proxy = AsyncMock(return_value=_Resp(_stream_body(
            [{"references": [{"file_path": "docs/ecommit.pdf"}]},
             {"response": "streamed answer from today's path"}])))

        async def post_json(path, payload):
            if path == "/query/data":
                if data_raises:
                    raise RuntimeError("data boom")
                return data_result if data_result is not None else self._data_body()
            if path == "/query":
                if generation_raises:
                    raise RuntimeError("gen boom")
                return generation_result if generation_result is not None else \
                    {"response": "NC-3617 governs it. (Source: docs/renewal.txt)"}
            raise AssertionError(f"unexpected post_json {path}")

        captured: list[dict] = []
        with patch.object(api, "client") as client, \
             patch.object(api, "emit_bridge_log") as emit:
            client.proxy = proxy
            client.post_json = AsyncMock(side_effect=post_json)
            emit.side_effect = lambda fields, **kw: captured.append(kw)
            answer = _run_async(api.answer_ollama_bridge_direct(self._payload()))
        return answer, proxy, client, captured

    # ── flag off: today, exactly ────────────────────────────────────────────

    def test_flag_off_sends_the_stream_call_and_no_retrieval_call(self):
        answer, proxy, client, captured = self._run(enabled=False)
        proxy.assert_awaited()
        client.post_json.assert_not_awaited()
        self.assertIn("streamed answer", answer)
        line = captured[-1]
        self.assertFalse(line["lexical_enabled"])
        self.assertIsNone(line["lexical_fallback"])
        self.assertEqual(line["lexical_candidates"], 0)

    def test_flag_off_uses_existing_module_default(self):
        self.assertFalse(api.settings.bridge_lexical_enabled)

    # ── flag on: the fused pass answers ─────────────────────────────────────

    def test_lexical_pass_answers_without_the_stream_call(self):
        answer, proxy, client, captured = self._run()
        proxy.assert_not_awaited()
        self.assertIn("NC-3617 governs it", answer)
        self.assertIn(api.SOURCES_MARKER, answer)
        line = captured[-1]
        self.assertEqual(line["status"], "lexical_pass")
        self.assertTrue(line["lexical_enabled"])
        self.assertGreaterEqual(line["lexical_candidates"], 1)
        self.assertGreaterEqual(line["fused_pool_size"], 1)
        self.assertIsNone(line["lexical_fallback"])

    def test_dense_payload_keeps_bridge_params_and_asks_for_chunk_text(self):
        _answer, _proxy, client, _captured = self._run()
        data_call = client.post_json.await_args_list[0]
        self.assertEqual(data_call.args[0], "/query/data")
        payload = data_call.args[1]
        self.assertEqual(payload["mode"], "mix")
        self.assertTrue(payload["include_chunk_content"])
        self.assertNotIn("stream", payload)
        self.assertNotIn("response_type", payload)

    def test_bm25_query_is_the_user_wording_and_bring_the_vocabulary_miss(self):
        # The whole point of the feature: the dense pool carries no renewal/NC-3617 text;
        # BM25 finds it and the fused material reaches the generation prompt.
        _answer, _proxy, client, _captured = self._run()
        generation_call = client.post_json.await_args_list[1]
        self.assertEqual(generation_call.args[0], "/query")
        payload = generation_call.args[1]
        self.assertEqual(payload["mode"], "bypass")
        self.assertIn("NC-3617", payload["query"])          # the lexical chunk reached the prompt
        self.assertIn(DENSE_CHUNK_TEXT, payload["query"])   # and the dense chunk stayed
        self.assertIn("MATERIAL START", payload["query"])

    def test_citation_sink_gets_the_files_of_chunks_used(self):
        sink: list[dict] = []
        self.settings.bridge_lexical_enabled = True
        with patch.object(api, "client") as client:
            client.proxy = AsyncMock()
            client.post_json = AsyncMock(side_effect=lambda path, payload:
                                         self._data_body() if path == "/query/data"
                                         else {"response": "grounded"})
            answer = _run_async(api.answer_ollama_bridge_direct(self._payload(),
                                                                 citation_sink=sink))
        client.proxy.assert_not_awaited()
        self.assertIn("grounded", answer)
        self.assertEqual({c["file_path"] for c in sink},
                         {"docs/renewal.txt", "docs/ecommit.pdf"})

    # ── fail-open: every failure keeps today's answer ───────────────────────

    def _assert_fell_back(self, captured, reason):
        line = captured[-1]
        self.assertTrue(line["lexical_enabled"])
        self.assertEqual(line["lexical_fallback"], reason)

    def test_missing_index_falls_back(self):
        answer, proxy, client, captured = self._run(
            index_path=str(self.dir / "nowhere.sqlite3"))
        proxy.assert_awaited()
        client.post_json.assert_not_awaited()
        self.assertIn("streamed answer", answer)
        self._assert_fell_back(captured, "index_missing")

    def test_dense_retrieval_failure_falls_back(self):
        answer, proxy, _client, captured = self._run(data_raises=True)
        proxy.assert_awaited()
        self.assertIn("streamed answer", answer)
        self._assert_fell_back(captured, "dense_retrieval_failed")

    def test_dense_without_chunks_falls_back(self):
        answer, proxy, _client, captured = self._run(data_result={"data": {"chunks": []}})
        proxy.assert_awaited()
        self._assert_fell_back(captured, "dense_no_chunks")

    def test_unmatched_query_skips_the_leg(self):
        self.settings.bridge_lexical_enabled = True
        proxy = AsyncMock(return_value=_Resp(_stream_body([{"response": "normal"}])))

        async def post_json(path, payload):
            raise AssertionError("no upstream call may happen when BM25 found nothing")

        captured: list[dict] = []
        with patch.object(api, "client") as client, \
             patch.object(api, "emit_bridge_log") as emit:
            client.proxy = proxy
            client.post_json = AsyncMock(side_effect=post_json)
            emit.side_effect = lambda fields, **kw: captured.append(kw)
            answer = _run_async(api.answer_ollama_bridge_direct(
                self._payload("how tall are zeppelin submarines")))
        proxy.assert_awaited()
        self.assertIn("normal", answer)
        self._assert_fell_back(captured, "no_lexical_candidates")

    def test_empty_generation_falls_back(self):
        answer, proxy, _client, captured = self._run(generation_result={"response": "   "})
        proxy.assert_awaited()
        self.assertIn("streamed answer", answer)
        self._assert_fell_back(captured, "generation_empty")

    def test_refusal_generation_falls_back_to_the_full_path(self):
        answer, proxy, _client, captured = self._run(
            generation_result={"response": "I do not have enough information in these "
                                           "documents to answer that."})
        proxy.assert_awaited()
        self.assertIn("streamed answer", answer)
        self._assert_fell_back(captured, "generation_declined")

    def test_generation_failure_falls_back(self):
        answer, proxy, _client, captured = self._run(generation_raises=True)
        proxy.assert_awaited()
        self._assert_fell_back(captured, "generation_failed")

    def test_keyword_outage_owns_the_request(self):
        from app.keywords import KeywordResult
        self.settings.bridge_lexical_enabled = True
        self.settings.bridge_keyword_supply = True
        kw = KeywordResult(["cmo"], ["scope"], "fallback", 3, ["http_error"])
        proxy = AsyncMock(return_value=_Resp(_stream_body(
            [{"response": "No relevant context found for the query."}])))
        captured: list[dict] = []
        with patch.object(api, "client") as client, \
             patch.object(api, "extract_keywords", AsyncMock(return_value=kw)), \
             patch.object(api, "emit_bridge_log") as emit:
            client.proxy = proxy
            client.post_json = AsyncMock(side_effect=AssertionError("must not retrieve"))
            emit.side_effect = lambda fields, **kw2: captured.append(kw2)
            answer = _run_async(api.answer_ollama_bridge_direct(self._payload()))
        proxy.assert_awaited()
        client.post_json.assert_not_awaited()
        # the 2026-12-15 outage handling answered, not the lexical leg
        self.assertIn("answer service is unavailable", answer)
        line = captured[-1]
        self.assertTrue(line["llm_unavailable"])
        self.assertEqual(line["failure_stage"], "keyword")
        self.assertEqual(line["lexical_fallback"], "keyword_outage")

    def test_company_scoping_owns_the_request(self):
        from app.api import resolve_company_scope
        self.settings.bridge_lexical_enabled = True
        self.settings.company_from_question = True
        proxy = AsyncMock(return_value=_Resp(_stream_body([{"response": "scoped-era answer"}])))
        captured: list[dict] = []
        with patch.object(api, "client") as client, \
             patch.object(api, "resolve_company_scope",
                          AsyncMock(return_value={"company_mode": "unscoped", "companies": []})), \
             patch.object(api, "emit_bridge_log") as emit:
            client.proxy = proxy
            client.post_json = AsyncMock(side_effect=AssertionError("must not retrieve"))
            emit.side_effect = lambda fields, **kw: captured.append(kw)
            answer = _run_async(api.answer_ollama_bridge_direct(self._payload()))
        proxy.assert_awaited()
        client.post_json.assert_not_awaited()
        self.assertIn("scoped-era answer", answer)
        self.assertEqual(captured[-1]["lexical_fallback"], "company_scoping_active")

    # ── the log line carries counts, never content ─────────────────────────

    def test_log_line_has_lexical_counts_and_no_chunk_text(self):
        _answer, _proxy, _client, captured = self._run()
        line = captured[-1]
        for field in ("lexical_enabled", "lexical_candidates", "fused_pool_size",
                      "lexical_only_chunks", "lexical_fallback"):
            self.assertIn(field, line)
        dumped = json.dumps(line)
        self.assertNotIn("NC-3617", dumped)
        self.assertNotIn("eCommit", dumped)
        self.assertNotIn(CHUNK_LEX, dumped)

    def test_admin_routes_are_registered(self):
        paths = {route.path for route in api.app.routes}
        self.assertIn("/lexical/rebuild", paths)
        self.assertIn("/lexical/status", paths)


if __name__ == "__main__":
    unittest.main()
