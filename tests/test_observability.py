from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import AsyncMock, patch

import app.api as api
from app.observability import (
    CANNED_FAILURE_RESPONSE,
    NO_CONTEXT_CHAT_RESPONSE,
    is_canned_failure,
    new_request_id,
    prompt_sha256,
)

# Existing test files importlib.reload(app.config), which replaces the
# module-level settings object. Always reach settings through app.api.


def _run_async(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _stream_body(chunks: list[dict]) -> bytes:
    return "\n".join(json.dumps(c) for c in chunks).encode("utf-8")


class _Resp:
    def __init__(self, content: bytes, status_code: int = 200):
        self.content = content
        self.status_code = status_code


class SettingsBackupMixin(unittest.TestCase):
    def setUp(self):
        self.settings = api.settings
        self._saved = {
            name: getattr(self.settings, name)
            for name in (
                "bridge_backend",
                "bridge_task_shortcircuit",
                "bridge_history_turns",
                "bridge_sources_enabled",
                "bridge_strip_reasoning",
                "bridge_top_k",
                "bridge_chunk_top_k",
                "bridge_max_entity_tokens",
                "bridge_max_relation_tokens",
                "bridge_max_total_tokens",
                "bridge_enable_rerank",
                "retrieval_mode_default",
                "chunk_top_k",
                "multi_query_enabled",
                "rerank_enabled",
                "graph_expansion_enabled",
                "graph_native_enabled",
                "bridge_keyword_supply",
                "bridge_keyword_retries",
                "bridge_rewrite_enabled",
                "bridge_rewrite_turns",
                "bridge_rewrite_retries",
                "bridge_empty_retries",
            )
        }
        # Pin the keyword-supply step off so existing observability tests
        # exercise the pre-fix path with no network call. New keyword tests
        # opt in with a mocked extract_keywords. Same for the GRAG-41
        # rewrite step, and for the empty-answer retry (new tests opt in).
        self.settings.bridge_keyword_supply = False
        self.settings.bridge_rewrite_enabled = False
        self.settings.bridge_empty_retries = 0

    def tearDown(self):
        for name, value in self._saved.items():
            setattr(self.settings, name, value)


class _LogCapture:
    """Capture observability stdout lines and QUERY_LOG_PATH appends."""

    def __enter__(self):
        self.buffer = io.StringIO()
        self._redirect = redirect_stdout(self.buffer)
        self._redirect.__enter__()
        self._tmp = tempfile.NamedTemporaryFile("r+", suffix=".jsonl", delete=False)
        self._tmp.close()
        self._saved_env = os.environ.get("QUERY_LOG_PATH")
        os.environ["QUERY_LOG_PATH"] = self._tmp.name
        return self

    def __exit__(self, *exc):
        self._redirect.__exit__(*exc)
        if self._saved_env is None:
            os.environ.pop("QUERY_LOG_PATH", None)
        else:
            os.environ["QUERY_LOG_PATH"] = self._saved_env
        with open(self._tmp.name, "r", encoding="utf-8") as handle:
            self.file_lines = [line for line in handle.read().splitlines() if line.strip()]
        os.unlink(self._tmp.name)
        return False

    def lines(self) -> list[dict]:
        return [json.loads(line) for line in self.buffer.getvalue().splitlines() if line.strip()]


class CannedFailureDetectionTests(unittest.TestCase):
    def test_exact_canned_string_detected(self):
        self.assertTrue(is_canned_failure(CANNED_FAILURE_RESPONSE))
        self.assertTrue(is_canned_failure("  " + CANNED_FAILURE_RESPONSE + " "))

    def test_canned_string_inside_longer_answer_detected(self):
        self.assertTrue(is_canned_failure("prefix " + CANNED_FAILURE_RESPONSE + " suffix"))

    def test_normal_answer_not_detected(self):
        self.assertFalse(is_canned_failure("eCommit is a manual trigger."))
        self.assertFalse(is_canned_failure(""))
        self.assertFalse(is_canned_failure(None))

    def test_canned_constant_matches_lightrag_source_string(self):
        # The exact string from PROMPTS["fail_response"] in LightRAG v1.5.7.
        self.assertEqual(
            CANNED_FAILURE_RESPONSE,
            "Sorry, I'm not able to provide an answer to that question.[no-context]",
        )

    def test_chat_route_no_context_literal_matches_the_image_and_is_detected(self):
        # The literal the 2026-12-15 incident actually returned, at HTTP 200: LightRAG's
        # chat-route no-context early return (app/api/routers/query_routes.py in the image)
        # is a DIFFERENT string from PROMPTS["fail_response"] above. Only one of the two was
        # recognised here, so an unavailable answer LLM passed as `canned_failure=false`.
        self.assertEqual(NO_CONTEXT_CHAT_RESPONSE, "No relevant context found for the query.")
        self.assertTrue(is_canned_failure(NO_CONTEXT_CHAT_RESPONSE))
        self.assertTrue(is_canned_failure("  " + NO_CONTEXT_CHAT_RESPONSE + " "))
        self.assertTrue(is_canned_failure("prefix " + NO_CONTEXT_CHAT_RESPONSE + " suffix"))
        self.assertFalse(is_canned_failure("The demurrage rate is USD 2,500/day."))


class PromptHashTests(unittest.TestCase):
    def test_hash_is_short_and_stable(self):
        h1 = prompt_sha256("What is eCommit?")
        h2 = prompt_sha256("What is eCommit?")
        self.assertEqual(h1, h2)
        self.assertEqual(len(h1), 16)
        self.assertNotEqual(h1, prompt_sha256("What is firm horizon?"))

    def test_request_id_shape(self):
        rid = new_request_id()
        self.assertEqual(len(rid), 12)
        self.assertNotEqual(rid, new_request_id())


class BridgeLoggingTests(SettingsBackupMixin):
    def _chat_payload(self, content: str):
        return {"model": "lightrag:latest", "messages": [{"role": "user", "content": content}]}

    def test_one_json_line_per_bridge_request_with_required_fields(self):
        self.settings.bridge_task_shortcircuit = True
        proxy = AsyncMock(return_value=_Resp(_stream_body([{"response": "The answer is 42."}])))
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.proxy = proxy
            answer = _run_async(api.answer_ollama_bridge_direct(self._chat_payload("what is 42?"), request_id="abc123def456"))
        self.assertEqual(answer, "The answer is 42.")
        lines = cap.lines()
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual(line["request_id"], "abc123def456")
        self.assertEqual(line["endpoint"], "bridge")
        self.assertEqual(line["status"], 200)
        for field in ("timestamp", "task_prompt", "history_messages", "prompt_sha256",
                      "payload_params", "duration_ms", "answer_chars_raw",
                      "reasoning_chars_removed", "answer_chars_final",
                      "answer_words_final", "reference_count", "canned_failure"):
            self.assertIn(field, line)
        self.assertFalse(line["task_prompt"])
        self.assertFalse(line["canned_failure"])
        self.assertEqual(line["answer_chars_final"], len("The answer is 42."))
        # stdout and QUERY_LOG_PATH must carry the same line
        self.assertEqual(len(cap.file_lines), 1)
        self.assertEqual(json.loads(cap.file_lines[0]), line)

    def test_prompt_text_never_logged(self):
        secret_prompt = "What does the AcmeCorp merger clause say about indemnity?"
        proxy = AsyncMock(return_value=_Resp(_stream_body([{"response": "answer body"}])))
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.proxy = proxy
            _run_async(api.answer_ollama_bridge_direct(self._chat_payload(secret_prompt)))
        lines = cap.lines()
        self.assertEqual(len(lines), 1)
        dumped = json.dumps(lines[0])
        self.assertNotIn("merger clause", dumped)
        self.assertNotIn("indemnity", dumped)
        self.assertNotIn("AcmeCorp", dumped)
        self.assertEqual(lines[0]["prompt_sha256"], prompt_sha256(secret_prompt))
        # payload_params must not smuggle the query either
        self.assertNotIn("query", lines[0]["payload_params"])

    def test_reasoning_strip_chars_reported(self):
        self.settings.bridge_strip_reasoning = True
        open_t = "<" + "think" + ">"
        close_t = "<" + "/think" + ">"
        raw_answer = open_t + "long reasoning here" + close_t + " real answer"
        proxy = AsyncMock(return_value=_Resp(_stream_body([{"response": raw_answer}])))
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.proxy = proxy
            answer = _run_async(api.answer_ollama_bridge_direct(self._chat_payload("q")))
        self.assertEqual(answer, " real answer".strip())
        line = cap.lines()[0]
        self.assertEqual(line["answer_chars_raw"], len(raw_answer))
        self.assertEqual(line["reasoning_chars_removed"], len(raw_answer) - len(answer))
        self.assertEqual(line["answer_chars_final"], len(answer))

    def test_canned_failure_flagged_in_bridge_log(self):
        proxy = AsyncMock(return_value=_Resp(_stream_body([{"response": CANNED_FAILURE_RESPONSE}])))
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.proxy = proxy
            answer = _run_async(api.answer_ollama_bridge_direct(self._chat_payload("q")))
        self.assertEqual(answer, CANNED_FAILURE_RESPONSE)
        line = cap.lines()[0]
        self.assertTrue(line["canned_failure"])

    def test_upstream_exception_logs_error_line_and_returns_a_visible_failure(self):
        # 2026-12-15: this used to return "" — a blank bubble for a failed answer call. The
        # error line is unchanged; the user now also gets a sentence and the line says why.
        import app.api as api
        proxy = AsyncMock(side_effect=RuntimeError("upstream down"))
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.proxy = proxy
            answer = _run_async(api.answer_ollama_bridge_direct(self._chat_payload("q")))
        self.assertEqual(answer, api.ANSWER_SERVICE_UNAVAILABLE_MESSAGE)
        lines = cap.lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["status"], "exception")
        self.assertEqual(lines[0]["exception_class"], "RuntimeError")
        self.assertTrue(lines[0]["llm_unavailable"])
        self.assertEqual(lines[0]["failure_stage"], "answer")

    def test_answer_empty_after_strip_and_reasoning_only_fields(self):
        # G3 category 4: the whole completion is one reasoning region, so the
        # stripped answer is empty. Both new fields must be true — and since
        # 2026-12-15 the user is told the service is unavailable rather than
        # seeing nothing, without losing the strip diagnostic.
        import app.api as api
        self.settings.bridge_strip_reasoning = True
        open_t = "<" + "think" + ">"
        close_t = "<" + "/think" + ">"
        raw_answer = open_t + "all of this is reasoning and nothing else" + close_t
        proxy = AsyncMock(return_value=_Resp(_stream_body([{"response": raw_answer}])))
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.proxy = proxy
            answer = _run_async(api.answer_ollama_bridge_direct(self._chat_payload("q")))
        self.assertEqual(answer, api.ANSWER_SERVICE_UNAVAILABLE_MESSAGE)
        line = cap.lines()[0]
        self.assertGreater(line["answer_chars_raw"], 0)
        self.assertEqual(line["answer_chars_final"], 0)  # the model's answer, not our sentence
        self.assertTrue(line["answer_empty_after_strip"])
        self.assertTrue(line["reasoning_only"])
        self.assertTrue(line["llm_unavailable"])
        self.assertEqual(line["failure_stage"], "answer")

    def test_normal_answer_has_empty_after_strip_false(self):
        self.settings.bridge_strip_reasoning = True
        open_t = "<" + "think" + ">"
        close_t = "<" + "/think" + ">"
        raw_answer = open_t + "reasoning" + close_t + " real answer body"
        proxy = AsyncMock(return_value=_Resp(_stream_body([{"response": raw_answer}])))
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.proxy = proxy
            answer = _run_async(api.answer_ollama_bridge_direct(self._chat_payload("q")))
        self.assertEqual(answer, "real answer body")
        line = cap.lines()[0]
        self.assertFalse(line["answer_empty_after_strip"])
        self.assertFalse(line["reasoning_only"])

    def test_task_prompt_short_circuit_logged_as_task(self):
        self.settings.bridge_task_shortcircuit = True
        proxy = AsyncMock(return_value=_Resp(_stream_body([{"response": "Title: eCommit Chat"}])))
        payload = {
            "model": "lightrag:latest",
            "messages": [{"role": "user", "content": "### Task:\nGenerate a concise title.\n### Chat History:\n<chat_history>\nUSER: hi\n</chat_history>"}],
        }
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.proxy = proxy
            _run_async(api.answer_ollama_bridge_direct(payload))
        line = cap.lines()[0]
        self.assertTrue(line["task_prompt"])
        self.assertEqual(line["payload_params"]["mode"], "bypass")
        self.assertEqual(line["history_messages"], 0)

    def test_broken_logger_still_returns_answer(self):
        proxy = AsyncMock(return_value=_Resp(_stream_body([{"response": "answer survives"}])))
        with patch.object(api, "client") as client, patch.object(api, "emit_bridge_log", side_effect=RuntimeError("logger exploded")):
            client.proxy = proxy
            answer = _run_async(api.answer_ollama_bridge_direct(self._chat_payload("q")))
        self.assertEqual(answer, "answer survives")

    def test_emit_swallows_internal_failures(self):
        from app.observability import emit_bridge_log, start_bridge_log

        fields = start_bridge_log("rid", prompt="p", task_prompt=False, history_count=0, payload_params={})
        with patch("app.observability._emit", side_effect=RuntimeError("boom")):
            emit_bridge_log(fields, status=200)  # must not raise

    def test_bridge_request_id_generated_when_absent(self):
        proxy = AsyncMock(return_value=_Resp(_stream_body([{"response": "x"}])))
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.proxy = proxy
            _run_async(api.answer_ollama_bridge_direct(self._chat_payload("q")))
        self.assertEqual(len(cap.lines()[0]["request_id"]), 12)


class QueryLoggingTests(SettingsBackupMixin):
    """The /query route emits exactly one line, id in meta, even on failure."""

    def setUp(self):
        super().setUp()
        self.settings.multi_query_enabled = False
        self.settings.rerank_enabled = False
        self.settings.graph_expansion_enabled = False
        self.settings.graph_native_enabled = False

    def _payload(self, references=None):
        body = {"response": "an answer"}
        if references is not None:
            body["references"] = references
        return {"ok": True, "data": body, "meta": {}, "error": None}

    def test_query_route_logs_one_line_and_meta_carries_request_id(self):
        from app.models import QueryRequest

        post_json = AsyncMock(return_value={"response": "an answer", "references": [{"file_path": "docs/a.pdf"}]})
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.post_json = post_json
            client.proxy = AsyncMock(return_value=_Resp(b'{"documents": []}'))
            with patch.object(api.document_identity, "ownership_for_paths", new=AsyncMock(return_value={})):
                envelope = _run_async(api.query(QueryRequest(query="what is eCommit", top_k=12)))
        lines = cap.lines()
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual(line["endpoint"], "query")
        self.assertEqual(line["query"], "what is eCommit")
        self.assertEqual(line["status"], 200)
        self.assertEqual(line["citations_raw"], 1)
        self.assertEqual(line["citations_final"], 1)
        self.assertFalse(line["canned_failure"])
        self.assertIn("latency_ms_by_stage", line)
        self.assertIn("first_pass", line["latency_ms_by_stage"])
        self.assertEqual(envelope.meta["request_id"], line["request_id"])
        self.assertEqual(len(line["request_id"]), 12)

    def test_query_route_logs_failure_line_then_reraises(self):
        from app.models import QueryRequest

        post_json = AsyncMock(side_effect=RuntimeError("lightrag unreachable"))
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.post_json = post_json
            with self.assertRaises(RuntimeError):
                _run_async(api.query(QueryRequest(query="boom", top_k=12)))
        lines = cap.lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["status"], "exception")
        self.assertEqual(lines[0]["exception_class"], "RuntimeError")
        self.assertEqual(lines[0]["query"], "boom")

    def test_query_canned_failure_flagged(self):
        from app.models import QueryRequest

        post_json = AsyncMock(return_value={"response": CANNED_FAILURE_RESPONSE, "references": []})
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.post_json = post_json
            with patch.object(api.document_identity, "ownership_for_paths", new=AsyncMock(return_value={})):
                _run_async(api.query(QueryRequest(query="q", top_k=12)))
        line = cap.lines()[0]
        self.assertTrue(line["canned_failure"])


class LogStagesScriptTests(unittest.TestCase):
    """scripts/lightrag_log_stages.py — real production lines as fixtures."""

    SAMPLE = [
        '2026-10-05T06:54:25.945989790Z INFO:  == LLM cache == saving: mix:keywords:8e43ec2a17989a7b4fb1db61a85ee4f3',
        '2026-10-05T06:54:26.295581094Z INFO: Query nodes: logistics workshop transcripts, firm horizon (top_k:40, cosine:0.2)',
        '2026-10-05T06:54:26.513000721Z INFO: Local query: 40 entites, 269 relations',
        '2026-10-05T06:54:26.513638060Z INFO: Query edges: key points, firm horizon (top_k:40, cosine:0.2)',
        '2026-10-05T06:54:26.545315868Z INFO: Global query: 49 entites, 40 relations',
        '2026-10-05T06:54:26.549407646Z INFO: Naive query: 20 chunks (chunk_top_k:20 cosine:0.2)',
        '2026-10-05T06:54:26.551411647Z INFO: Raw search results: 83 entities, 303 relations, 20 vector chunks',
        '2026-10-05T06:54:27.010059690Z INFO: After truncation: 55 entities, 223 relations',
        '2026-10-05T06:54:27.411567741Z INFO: Round-robin merged chunks: 245 -> 225 (deduplicated 20)',
        '2026-10-05T06:55:27.510350448Z WARNING: Rerank func: Worker timeout for task 140616318417792_907885.433148487 after 60s',
        '2026-10-05T06:55:27.510408401Z ERROR: Error during reranking: Rerank func: Worker execution timeout after 60s, using original chunks',
        '2026-10-05T06:55:28.394542532Z INFO: Final context: 55 entities, 223 relations, 11 chunks',
        '2026-10-05T06:55:31.947042944Z INFO: 172.18.0.1:48726 - "POST /query/stream HTTP/1.1" 200',
    ]

    RERANK_OK_SAMPLE = [
        '2026-10-04T19:05:52.311732500Z INFO: Round-robin merged chunks: 173 -> 158 (deduplicated 15)',
        '2026-10-04T19:06:47.727359487Z INFO: Successfully reranked: 20 chunks from 158 original chunks',
        '2026-10-04T19:06:48.309457557Z INFO: Final context: 41 entities, 105 relations, 15 chunks',
        '2026-10-04T19:06:48.313102101Z INFO:  == LLM cache == Query cache hit, using cached response as query result',
        '2026-10-04T19:06:48.314864230Z INFO: 172.18.0.1:54978 - "POST /query HTTP/1.1" 200',
    ]

    EMPTY_KEYWORD_SAMPLE = [
        '2026-10-04T18:00:00.000000000Z WARNING: low_level_keywords is empty',
        '2026-10-04T18:00:00.001000000Z WARNING: high_level_keywords is empty',
        '2026-10-04T18:00:00.002000000Z INFO: Forced low_level_keywords to origin query: What did the workshop say about CMOs being in or out of scope?',
        '2026-10-04T18:00:00.003000000Z INFO: 172.18.0.1:1 - "POST /query/stream HTTP/1.1" 200',
    ]

    def _script(self):
        import importlib.util
        path = os.path.join(os.path.dirname(__file__), "..", "scripts", "lightrag_log_stages.py")
        spec = importlib.util.spec_from_file_location("lightrag_log_stages", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_parse_ts_handles_nanosecond_fractions_on_any_version(self):
        # Docker emits nine fractional digits; datetime.fromisoformat only
        # accepts them from Python 3.11 on. parse_ts must normalise them so
        # results are identical on 3.8-3.14.
        from datetime import datetime, timezone
        mod = self._script()
        cases = [
            ("2026-10-04T19:05:52.311732500Z", 311732),   # 9 digits, Z
            ("2026-10-04T19:05:52.311732Z", 311732),      # 6 digits, Z
            ("2026-10-04T19:05:52Z", 0),                  # no fraction, Z
            ("2026-10-04T19:05:52.311732500+00:00", 311732),  # 9 digits, offset
            ("2026-10-04T19:05:52.3Z", 300000),           # 1 digit
        ]
        for text, expected_micro in cases:
            got = mod.parse_ts(text)
            self.assertIsNotNone(got, text)
            self.assertEqual(got.tzinfo, timezone.utc, text)
            self.assertEqual(got.microsecond, expected_micro, text)
        # nine-digit and six-digit spellings of the same instant agree
        nine = mod.parse_ts("2026-10-04T19:05:52.311732500Z")
        six = mod.parse_ts("2026-10-04T19:05:52.311732Z")
        self.assertEqual(nine, six)
        self.assertIsNone(mod.parse_ts("not a timestamp"))
        # and a full block with nanosecond stamps still yields durations
        blocks = mod.parse_lines(self.SAMPLE)
        self.assertEqual(len(blocks), 1)
        self.assertNotEqual(blocks[0]["rerank_duration_ms"], "not in log")

    def test_timeout_block_parsed_with_candidates_and_duration(self):
        mod = self._script()
        blocks = mod.parse_lines(self.SAMPLE)
        self.assertEqual(len(blocks), 1)
        b = blocks[0]
        self.assertEqual(b["access_status"], "200")
        self.assertEqual(b["candidates_before_rerank"], 225)
        self.assertIn("timeout after 60s", b["rerank"])
        self.assertEqual(b["rerank_duration_ms"], 60000)
        self.assertEqual(b["chunks_after_rerank"], 11)
        self.assertFalse(b["answer_cache_hit"])
        self.assertIn("non-empty", b["keyword_extraction"])
        # stages the log cannot show must be reported, not guessed
        self.assertEqual(b["embedding_duration_ms"], "not in log")
        self.assertEqual(b["answer_generation_duration_ms"], "not in log")
        self.assertEqual(b["keyword_extraction_duration_ms"], "not in log")

    def test_rerank_ok_and_cache_hit_parsed(self):
        mod = self._script()
        blocks = mod.parse_lines(self.RERANK_OK_SAMPLE)
        self.assertEqual(len(blocks), 1)
        b = blocks[0]
        self.assertEqual(b["candidates_before_rerank"], 158)
        self.assertEqual(b["rerank"], "ok: 158 -> 20 chunks")
        self.assertEqual(b["rerank_duration_ms"], 55416)
        self.assertTrue(b["answer_cache_hit"])
        self.assertEqual(b["chunks_after_rerank"], 15)

    def test_empty_keywords_reported(self):
        mod = self._script()
        blocks = mod.parse_lines(self.EMPTY_KEYWORD_SAMPLE)
        self.assertEqual(len(blocks), 1)
        b = blocks[0]
        self.assertIn("low_level_keywords empty", b["keyword_extraction"])
        self.assertIn("high_level_keywords empty", b["keyword_extraction"])
        self.assertIn("forced to origin query", b["keyword_extraction"])

    def test_main_reads_file_and_prints_table(self):
        mod = self._script()
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as handle:
            handle.write("\n".join(self.SAMPLE) + "\n")
            path = handle.name
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = mod.main([path])
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("query 1", out)
            self.assertIn("not in log", out)
        finally:
            os.unlink(path)


class KeywordFieldLoggingTests(SettingsBackupMixin):
    """Issue-08 keyword fix: the bridge log line carries the keyword fields."""

    def _chat_payload(self, content: str):
        return {"model": "lightrag:latest", "messages": [{"role": "user", "content": content}]}

    def test_keyword_fields_present_and_no_keyword_text(self):
        from app.keywords import KeywordResult
        self.settings.bridge_keyword_supply = True
        kw = KeywordResult(["eCommit workflow"], ["eCommit"], "llm", 2,
                           ["array_non_dict_element"])
        proxy = AsyncMock(return_value=_Resp(
            _stream_body([{"response": "answer body"}])))
        with patch.object(api, "client") as client, \
             patch.object(api, "extract_keywords", AsyncMock(return_value=kw)), \
             _LogCapture() as cap:
            client.proxy = proxy
            _run_async(api.answer_ollama_bridge_direct(
                self._chat_payload("What is eCommit?")))
        lines = cap.lines()
        self.assertEqual(len(lines), 1)
        line = lines[0]
        for field in ("keyword_source", "keyword_attempts", "keyword_failure_reasons",
                      "keyword_hl_count", "keyword_ll_count", "keyword_step_ms",
                      "honest_failure"):
            self.assertIn(field, line)
        self.assertEqual(line["keyword_source"], "llm")
        self.assertEqual(line["keyword_attempts"], 2)
        self.assertEqual(line["keyword_failure_reasons"], ["array_non_dict_element"])
        self.assertEqual(line["keyword_hl_count"], 1)
        self.assertEqual(line["keyword_ll_count"], 1)
        dumped = json.dumps(line)
        self.assertNotIn("eCommit", dumped)

    def test_supply_off_logs_keyword_source_off(self):
        proxy = AsyncMock(return_value=_Resp(_stream_body([{"response": "answer"}])))
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.proxy = proxy
            _run_async(api.answer_ollama_bridge_direct(self._chat_payload("what is 42?")))
        line = cap.lines()[0]
        self.assertEqual(line["keyword_source"], "off")
        self.assertEqual(line["keyword_attempts"], 0)
        self.assertFalse(line["honest_failure"])

    def test_honest_failure_flag_logged(self):
        from app.keywords import KeywordResult
        self.settings.bridge_keyword_supply = True
        kw = KeywordResult(["cmo"], ["scope"], "fallback", 3, ["array_non_dict_element"])
        proxy = AsyncMock(return_value=_Resp(_stream_body(
            [{"response": CANNED_FAILURE_RESPONSE}])))
        with patch.object(api, "client") as client, \
             patch.object(api, "extract_keywords", AsyncMock(return_value=kw)), \
             _LogCapture() as cap:
            client.proxy = proxy
            answer = _run_async(api.answer_ollama_bridge_direct(
                self._chat_payload("What did the workshop say about CMO scope?")))
        line = cap.lines()[0]
        self.assertIn("keyword step failed", answer)
        self.assertTrue(line["honest_failure"])
        self.assertEqual(line["keyword_source"], "fallback")



class RewriteFieldLoggingTests(SettingsBackupMixin):
    """GRAG-41: the bridge log line carries the rewrite fields, never text."""

    def _multi_turn_payload(self):
        return {"model": "lightrag:latest", "messages": [
            {"role": "user", "content": "what was said about forecast accuracy?"},
            {"role": "assistant", "content": "Forecast accuracy reached 92% at the workshop."},
            {"role": "user", "content": "and for the other site?"},
        ]}

    def test_rewrite_fields_present_and_no_text_leak(self):
        from app.rewrite import RewriteResult
        self.settings.bridge_rewrite_enabled = True
        rw = RewriteResult(
            "What was said about forecast accuracy at the consolidation hub site?",
            "rewritten", 2, ["multi_line"], 2.4)
        proxy = AsyncMock(return_value=_Resp(
            _stream_body([{"response": "answer body"}])))
        with patch.object(api, "client") as client, \
             patch.object(api, "rewrite_query", AsyncMock(return_value=rw)), \
             _LogCapture() as cap:
            client.proxy = proxy
            _run_async(api.answer_ollama_bridge_direct(self._multi_turn_payload()))
        line = cap.lines()[0]
        for field in ("rewrite_source", "rewrite_attempts", "rewrite_failure_reasons",
                      "rewrite_step_ms", "rewrite_len_ratio", "rewrite_changed"):
            self.assertIn(field, line)
        self.assertEqual(line["rewrite_source"], "rewritten")
        self.assertEqual(line["rewrite_attempts"], 2)
        self.assertEqual(line["rewrite_failure_reasons"], ["multi_line"])
        self.assertTrue(line["rewrite_changed"])
        self.assertAlmostEqual(line["rewrite_len_ratio"], 2.4)
        dumped = json.dumps(line)
        # none of the prompt, history, rewritten or answer text may appear
        for leak in ("forecast accuracy", "consolidation hub", "92%",
                     "other site", "workshop"):
            self.assertNotIn(leak, dumped)

    def test_rewrite_off_logs_source_off(self):
        proxy = AsyncMock(return_value=_Resp(_stream_body([{"response": "answer"}])))
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.proxy = proxy
            _run_async(api.answer_ollama_bridge_direct(
                {"model": "lightrag:latest",
                 "messages": [{"role": "user", "content": "what is 42?"}]}))
        line = cap.lines()[0]
        self.assertEqual(line["rewrite_source"], "off")
        self.assertEqual(line["rewrite_attempts"], 0)
        self.assertIsNone(line["rewrite_len_ratio"])
        self.assertFalse(line["rewrite_changed"])

class EmptyRetryLoggingTests(SettingsBackupMixin):
    """The bridge log line reports empty-answer retries as a count, never text."""

    def _payload(self):
        return {"model": "lightrag:latest",
                "messages": [{"role": "user", "content": "what is the vx planning process"}]}

    def test_no_retry_logs_zero(self):
        proxy = AsyncMock(return_value=_Resp(
            _stream_body([{"response": "the vx planning answer body"}])))
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.proxy = proxy
            _run_async(api.answer_ollama_bridge_direct(self._payload()))
        line = cap.lines()[0]
        self.assertIn("empty_retries_used", line)
        self.assertEqual(line["empty_retries_used"], 0)
        self.assertIsInstance(line["empty_retries_used"], int)
        self.assertNotIsInstance(line["empty_retries_used"], bool)

    def test_retry_logs_count_only_never_the_stream_text(self):
        self.settings.bridge_empty_retries = 2
        proxy = AsyncMock(side_effect=[
            _Resp(_stream_body([{"response": ""}])),
            _Resp(_stream_body([{"response": ""}])),
            _Resp(_stream_body([{"response": "the vx planning answer body"}])),
        ])
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.proxy = proxy
            _run_async(api.answer_ollama_bridge_direct(self._payload()))
        lines = cap.lines()
        self.assertEqual(len(lines), 1)  # one line per request, retries included
        self.assertEqual(lines[0]["empty_retries_used"], 2)
        dumped = json.dumps(lines[0])
        for leak in ("vx planning", "answer body"):
            self.assertNotIn(leak, dumped)


class PromptLengthLoggingTests(SettingsBackupMixin):
    """packet-24: prompt_chars / forwarded_chars are lengths, never text."""

    def setUp(self):
        super().setUp()
        self._saved_task_max = self.settings.bridge_task_max_chars

    def tearDown(self):
        self.settings.bridge_task_max_chars = self._saved_task_max
        super().tearDown()

    def _chat_payload(self, content: str):
        return {"model": "lightrag:latest", "messages": [{"role": "user", "content": content}]}

    def _run(self, content: str):
        proxy = AsyncMock(return_value=_Resp(_stream_body([{"response": "answer body"}])))
        with patch.object(api, "client") as client, _LogCapture() as cap:
            client.proxy = proxy
            _run_async(api.answer_ollama_bridge_direct(self._chat_payload(content)))
        return cap.lines()

    def test_start_bridge_log_always_records_prompt_chars(self):
        from app.observability import start_bridge_log

        record = start_bridge_log("rid", prompt="x" * 4321, task_prompt=False,
                                  history_count=0, payload_params={})
        self.assertEqual(record["prompt_chars"], 4321)
        self.assertNotIn("forwarded_chars", record)

    def test_forwarded_chars_only_when_supplied(self):
        from app.observability import start_bridge_log

        record = start_bridge_log("rid", prompt="x" * 100, task_prompt=True, history_count=0,
                                  payload_params={}, forwarded_chars=40)
        self.assertEqual(record["forwarded_chars"], 40)
        self.assertEqual(record["prompt_chars"], 100)

    def test_normal_bridge_line_has_prompt_chars_and_no_forwarded_chars(self):
        lines = self._run("What does the AcmeCorp merger clause say?")
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["prompt_chars"], len("What does the AcmeCorp merger clause say?"))
        self.assertNotIn("forwarded_chars", lines[0])
        self.assertNotIn("merger clause", json.dumps(lines[0]))

    def test_task_line_reports_both_lengths(self):
        self.settings.bridge_task_shortcircuit = True
        self.settings.bridge_task_max_chars = 500
        prompt = "### Task:\nSummarise the AcmeCorp merger clause.\n" + "turn text " * 400 + "end"
        lines = self._run(prompt)
        line = lines[0]
        self.assertEqual(len(lines), 1)
        self.assertTrue(line["task_prompt"])
        self.assertEqual(line["prompt_chars"], len(prompt))
        self.assertLessEqual(line["forwarded_chars"], 500)
        self.assertIsInstance(line["prompt_chars"], int)
        self.assertIsInstance(line["forwarded_chars"], int)
        dumped = json.dumps(line)
        for leak in ("AcmeCorp", "merger clause", "turn text", "### Task"):
            self.assertNotIn(leak, dumped)

    def test_cap_disabled_reports_equal_lengths(self):
        self.settings.bridge_task_shortcircuit = True
        self.settings.bridge_task_max_chars = 0
        prompt = "### Task:\nGenerate a title.\n" + "turn text " * 50 + "end"
        line = self._run(prompt)[0]
        self.assertEqual(line["forwarded_chars"], line["prompt_chars"])


if __name__ == "__main__":
    unittest.main()
