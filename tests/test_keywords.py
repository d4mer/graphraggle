from __future__ import annotations

import asyncio
import json
import unittest

from app.keywords import (
    REASON_ARRAY_MULTI,
    REASON_ARRAY_NON_DICT,
    REASON_BOTH_EMPTY,
    REASON_EMPTY_TEXT,
    REASON_HTTP_ERROR,
    REASON_MISSING_KEYS,
    REASON_NO_JSON,
    REASON_THOUGHT_DUMP,
    REASON_TIMEOUT,
    REASON_TOOL_CALL,
    REASON_UNEXPECTED,
    REASON_WRONG_TYPES,
    UPSTREAM_MAX_KEYWORD_CHARS,
    UPSTREAM_MAX_KEYWORD_ITEMS,
    KeywordResult,
    attach_keywords,
    build_keyword_prompt,
    clamp_for_upstream,
    extract_keywords,
    fallback_keywords,
    is_infrastructure_failure,
    mode_uses_keyword_extraction,
    parse_keyword_payload,
    prepare_keywords,
    seed_origin_query,
)

OPEN_T = "<" + "think" + ">"
CLOSE_T = "<" + "/think" + ">"


def _run_async(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _settings():
    from app.config import settings
    return settings


class SettingsMixin(unittest.TestCase):
    def setUp(self):
        s = _settings()
        self._saved = {
            name: getattr(s, name)
            for name in (
                "bridge_keyword_retries",
                "bridge_keyword_max_items",
                "bridge_keyword_no_think",
            )
        }

    def tearDown(self):
        s = _settings()
        for name, value in self._saved.items():
            setattr(s, name, value)


def _chat(text: str) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


class TestPrompt(SettingsMixin):
    def test_prompt_contains_query_and_no_placeholders_left(self):
        prompt = build_keyword_prompt("What is eCommit?")
        self.assertIn("User Query: What is eCommit?", prompt)
        self.assertIn("<high_level_keyword>", prompt)  # examples template kept
        self.assertIn("English", prompt)

    def test_prompt_matches_lightrag_shape(self):
        # the LightRAG template ends with the Output marker
        self.assertTrue(build_keyword_prompt("x").rstrip().endswith("Output:"))


class TestParseHappyPath(SettingsMixin):
    def test_plain_dict(self):
        r = parse_keyword_payload(
            '{"high_level_keywords": ["logistics"], "low_level_keywords": ["eCommit"]}')
        self.assertEqual(r.source, "llm")
        self.assertEqual(r.hl, ["logistics"])
        self.assertEqual(r.ll, ["eCommit"])

    def test_fenced_dict(self):
        r = parse_keyword_payload(
            '```json\n{"high_level_keywords": ["a"], "low_level_keywords": ["b"]}\n```')
        self.assertEqual(r.source, "llm")
        self.assertEqual(r.hl, ["a"])

    def test_dict_after_prose(self):
        r = parse_keyword_payload(
            'Sure! Here you go: {"high_level_keywords": ["x"], "low_level_keywords": []}')
        self.assertEqual(r.source, "llm")
        self.assertEqual(r.hl, ["x"])

    def test_dict_after_reasoning_block(self):
        r = parse_keyword_payload(
            OPEN_T + "some reasoning here" + CLOSE_T
            + '\n{"high_level_keywords": ["y"], "low_level_keywords": ["z"]}')
        self.assertEqual(r.source, "llm")
        self.assertEqual(r.hl, ["y"])
        self.assertEqual(r.ll, ["z"])

    def test_single_element_array_wrapping_dict_is_unwrapped(self):
        r = parse_keyword_payload(
            '[{"high_level_keywords": ["a"], "low_level_keywords": ["b"]}]')
        self.assertEqual(r.source, "llm_unwrapped")
        self.assertEqual(r.hl, ["a"])
        self.assertEqual(r.ll, ["b"])

    # The 2026-12-02 qwen3.6-35b A/B produced list-shaped payloads that are
    # recoverable and used to be thrown away (the caller then fell back to query
    # terms). Accepting them is the widening the brief asked for; LightRAG itself
    # still gets no second chance because these lists never reach it.
    def test_first_object_with_the_keys_wins_even_when_not_first(self):
        r = parse_keyword_payload(
            '[{"note": "thinking"}, '
            '{"high_level_keywords": ["a"], "low_level_keywords": ["b"]}]')
        self.assertEqual(r.source, "llm_unwrapped")
        self.assertEqual(r.hl, ["a"])
        self.assertEqual(r.ll, ["b"])

    def test_two_objects_with_the_keys_uses_the_first(self):
        r = parse_keyword_payload(
            '[{"high_level_keywords": [], "low_level_keywords": ["a"]},'
            ' {"high_level_keywords": [], "low_level_keywords": ["b"]}]')
        self.assertEqual(r.source, "llm_unwrapped")
        self.assertEqual(r.ll, ["a"], "the rest of the list is dropped, not merged")

    def test_nested_list_is_flattened_one_level(self):
        r = parse_keyword_payload(
            '[[{"high_level_keywords": ["a"], "low_level_keywords": ["b"]}]]')
        self.assertEqual(r.source, "llm_unwrapped")
        self.assertEqual(r.hl, ["a"])


class TestParseRejections(SettingsMixin):
    def test_tool_call_array(self):
        r = parse_keyword_payload('[{"name": "default", "arguments": {}}]')
        self.assertEqual(r.source, "rejected")
        self.assertIn(REASON_TOOL_CALL, r.failure_reasons)

    def test_two_element_array_without_the_keys_still_rejected(self):
        # Widen the coercion, do not remove it: a list of objects that carry no
        # keyword keys at all is not a keyword answer.
        r = parse_keyword_payload('[{"role": "assistant"}, {"content": "x"}]')
        self.assertEqual(r.source, "rejected")
        self.assertIn(REASON_ARRAY_MULTI, r.failure_reasons)

    def test_tool_call_shape_wins_over_a_later_object_with_the_keys(self):
        r = parse_keyword_payload(
            '[{"name": "default", "arguments": {}},'
            ' {"high_level_keywords": ["a"], "low_level_keywords": ["b"]}]')
        self.assertEqual(r.source, "rejected")
        self.assertIn(REASON_TOOL_CALL, r.failure_reasons)

    def test_number_array(self):
        r = parse_keyword_payload("[1]")
        self.assertIn(REASON_ARRAY_NON_DICT, r.failure_reasons)
        r = parse_keyword_payload("[1.0, 2.0, 3.0]")
        self.assertIn(REASON_ARRAY_NON_DICT, r.failure_reasons)

    def test_thought_dump_array(self):
        prose = "The user wants me to extract keywords from the query and I think " * 5
        r = parse_keyword_payload(f'[{{"key": "thought", "value": "{prose}"}}]')
        # single dict element without the two expected keys -> missing_keys,
        # and if it did carry them the long prose would trip thought_dump
        self.assertIn(r.failure_reasons[0], (REASON_MISSING_KEYS, REASON_THOUGHT_DUMP))
        r = parse_keyword_payload(
            '{"high_level_keywords": ["' + prose + '"], "low_level_keywords": []}')
        self.assertIn(REASON_THOUGHT_DUMP, r.failure_reasons)

    def test_both_lists_empty(self):
        r = parse_keyword_payload('{"high_level_keywords": [], "low_level_keywords": []}')
        self.assertIn(REASON_BOTH_EMPTY, r.failure_reasons)

    def test_missing_key(self):
        r = parse_keyword_payload('{"high_level_keywords": ["a"]}')
        self.assertIn(REASON_MISSING_KEYS, r.failure_reasons)

    def test_wrong_types(self):
        r = parse_keyword_payload('{"high_level_keywords": "a", "low_level_keywords": ["b"]}')
        self.assertIn(REASON_WRONG_TYPES, r.failure_reasons)

    def test_empty_text(self):
        r = parse_keyword_payload("")
        self.assertIn(REASON_EMPTY_TEXT, r.failure_reasons)
        r = parse_keyword_payload(None)
        self.assertIn(REASON_EMPTY_TEXT, r.failure_reasons)

    def test_non_json(self):
        r = parse_keyword_payload("I cannot extract keywords from that.")
        self.assertIn(REASON_NO_JSON, r.failure_reasons)


class TestNormalization(SettingsMixin):
    def test_dedupe_case_insensitive_and_cap(self):
        s = _settings()
        s.bridge_keyword_max_items = 3
        r = parse_keyword_payload(
            '{"high_level_keywords": ["Alpha", "alpha", "beta", "gamma", "delta"],'
            ' "low_level_keywords": []}')
        self.assertEqual(r.hl, ["Alpha", "beta", "gamma"])

    def test_strip_and_drop_empty_nonstring(self):
        r = parse_keyword_payload(
            '{"high_level_keywords": [" a ", "", 5, null, "b"], "low_level_keywords": []}')
        self.assertEqual(r.hl, ["a", "b"])


class TestRetryAndFallback(SettingsMixin):
    def _poster(self, texts):
        it = iter(texts)

        async def post(body, timeout):
            item = next(it)
            if isinstance(item, Exception):
                raise item
            return _chat(item)
        return post

    def test_bad_bad_good(self):
        s = _settings()
        s.bridge_keyword_retries = 2
        good = '{"high_level_keywords": ["ok"], "low_level_keywords": []}'
        r = _run_async(extract_keywords(
            "what is the firm horizon",
            post=self._poster(["[1]", "not json", good])))
        self.assertEqual(r.source, "llm")
        self.assertEqual(r.attempts, 3)
        self.assertIn(REASON_ARRAY_NON_DICT, r.failure_reasons)

    def test_all_bad_falls_back(self):
        s = _settings()
        s.bridge_keyword_retries = 2
        r = _run_async(extract_keywords(
            "What did the workshop say about CMO scope?",
            post=self._poster(["[1]", "[1]", "[1]"])))
        self.assertEqual(r.source, "fallback")
        self.assertEqual(r.attempts, 3)
        self.assertTrue(r.hl or r.ll)

    def test_http_error_falls_back_never_raises(self):
        s = _settings()
        s.bridge_keyword_retries = 1
        r = _run_async(extract_keywords(
            "hello there", post=self._poster([RuntimeError("boom"), RuntimeError("boom")])))
        self.assertEqual(r.source, "fallback")
        self.assertIn("http_error", r.failure_reasons)

    def test_zero_retries_single_attempt(self):
        s = _settings()
        s.bridge_keyword_retries = 0
        r = _run_async(extract_keywords("hello there", post=self._poster(["[1]"])))
        self.assertEqual(r.source, "fallback")
        self.assertEqual(r.attempts, 1)


class TestUpstreamLimits(SettingsMixin):
    """What may be sent upstream at all (LightRAG's own validators reject more)."""

    def test_long_keyword_is_truncated_not_dropped(self):
        long_item = "k" * (UPSTREAM_MAX_KEYWORD_CHARS + 200)
        hl, ll = clamp_for_upstream([long_item], ["ok"])
        self.assertEqual(len(hl[0]), UPSTREAM_MAX_KEYWORD_CHARS)
        self.assertEqual(ll, ["ok"])

    def test_list_is_capped(self):
        hl, _ll = clamp_for_upstream([f"k{i}" for i in range(UPSTREAM_MAX_KEYWORD_ITEMS + 10)], [])
        self.assertEqual(len(hl), UPSTREAM_MAX_KEYWORD_ITEMS)

    def test_seed_collapses_whitespace_and_caps(self):
        seed = seed_origin_query("what   did\n the " + "x" * 400 + "  say?")
        self.assertTrue(seed.startswith("what did the x"))
        self.assertEqual(len(seed), 200)
        self.assertNotIn("\n", seed)


class TestSuppressionRule(SettingsMixin):
    """LightRAG skips its own extraction only when a supplied list is non-empty.

    operate.py:4866 is `if query_param.hl_keywords or query_param.ll_keywords`, so a
    payload with two empty lists hands extraction back to the LLM - the exact
    failure this module exists to prevent. Nothing here may send that.
    """

    def test_extract_keywords_never_returns_two_empty_lists(self):
        async def post(body, timeout):
            raise RuntimeError("no endpoint configured")

        # a query made only of stopword-ish tokens: fallback_keywords finds nothing
        # 11 words, every one of them a stopword: no hl terms, and too long for the
        # whole-query ll term, so fallback alone would hand extraction back to the LLM.
        result = _run_async(extract_keywords(
            "is it what it is or is it not what it is", post=post))
        self.assertEqual(result.source, "fallback")
        self.assertTrue(result.hl or result.ll, "the payload must still suppress extraction")
        self.assertTrue(result.seeded)
        self.assertEqual(result.ll, ["is it what it is or is it not what it is"])

    def test_fallback_that_found_terms_is_not_seeded(self):
        async def post(body, timeout):
            raise RuntimeError("no endpoint configured")

        result = _run_async(extract_keywords("What did Northwind report for Q3?", post=post))
        self.assertEqual(result.source, "fallback")
        self.assertFalse(result.seeded)

    def test_attach_writes_both_lists(self):
        payload: dict = {"query": "q"}
        self.assertTrue(attach_keywords(payload, KeywordResult(["a"], [], "llm", 1, [])))
        self.assertEqual(payload["hl_keywords"], ["a"])
        self.assertEqual(payload["ll_keywords"], [])

    def test_attach_leaves_payload_alone_for_unusable_results(self):
        for kw in (None, KeywordResult([], [], "rejected", 2, ["no_json_found"]),
                   KeywordResult([], [], "error", 0, ["unexpected_error"])):
            payload: dict = {"query": "q"}
            self.assertFalse(attach_keywords(payload, kw))
            self.assertEqual(payload, {"query": "q"},
                             "an unusable step must not change the payload at all")

    def test_attach_copies_the_lists(self):
        kw = KeywordResult(["a"], ["b"], "llm", 1, [])
        payload: dict = {}
        attach_keywords(payload, kw)
        payload["hl_keywords"].append("mutated")
        self.assertEqual(kw.hl, ["a"])

    def test_only_kg_modes_expect_extraction(self):
        for mode in ("local", "global", "hybrid", "mix"):
            self.assertTrue(mode_uses_keyword_extraction(mode), mode)
        for mode in ("naive", "bypass", "", None):
            self.assertFalse(mode_uses_keyword_extraction(mode), mode)


class TestPrepareKeywords(SettingsMixin):
    """The single entry point every door uses, including its off switches."""

    def test_off_setting_runs_nothing(self):
        from unittest.mock import patch

        from app.config import settings

        patch.object(settings, "bridge_keyword_supply", False).start()
        self.addCleanup(patch.stopall)

        async def post(body, timeout):  # pragma: no cover - must not be reached
            raise AssertionError("the keyword step must not run when it is off")

        self.assertIsNone(_run_async(prepare_keywords("what is eCommit?", mode="mix",
                                                      post=post)))

    def test_naive_and_bypass_passes_run_nothing(self):
        async def post(body, timeout):  # pragma: no cover - must not be reached
            raise AssertionError("naive/bypass retrieval never extracts keywords")

        for mode in ("naive", "bypass"):
            self.assertIsNone(_run_async(prepare_keywords("what is eCommit?", mode=mode,
                                                          post=post)))

    def test_a_raising_keyword_call_becomes_an_error_result_not_an_exception(self):
        async def post(body, timeout):
            raise RuntimeError("boom")

        async def broken_extract(query, *, post=None):
            raise RuntimeError("unexpected")

        import app.keywords as keywords

        original = keywords.extract_keywords
        keywords.extract_keywords = broken_extract
        try:
            result = _run_async(prepare_keywords("what is eCommit?", mode="mix", post=post))
        finally:
            keywords.extract_keywords = original
        self.assertEqual(result.source, "error")
        self.assertEqual(result.failure_reasons, ["unexpected_error"])


class TestFallbackExtractor(SettingsMixin):
    def test_stopwords_dropped_proper_nouns_kept(self):
        hl, ll = fallback_keywords("What did the workshop say about Code Orange?")
        self.assertIn("workshop", hl)
        self.assertIn("Code Orange", ll)
        self.assertNotIn("what", hl)
        self.assertNotIn("the", hl)

    def test_numbers_kept(self):
        hl, ll = fallback_keywords("Summarize the 8-week shipment planning plan")
        self.assertIn("8-week", ll)
        self.assertIn("shipment", hl)

    def test_short_query_whole_phrase(self):
        hl, ll = fallback_keywords("What is eCommit?")
        self.assertIn("What is eCommit?", ll)

    def test_quoted_phrase_kept(self):
        hl, ll = fallback_keywords('Tell me about the "firm horizon" task')
        self.assertIn("firm horizon", ll)

    def test_very_short_query(self):
        hl, ll = fallback_keywords("eCommit")
        self.assertTrue(hl or ll)

    def test_empty_query(self):
        hl, ll = fallback_keywords("")
        self.assertEqual(hl, [])
        self.assertEqual(ll, [])


class TestInfrastructureFailureClassification(SettingsMixin):
    """Which keyword failure reasons mean "a service did not answer".

    This split is what the user-visible "the answer service is unavailable" claim keys on, so
    both directions matter: a 409 storm must qualify, and a model that merely answered badly
    — or a content-free prompt like "say hello", where `both_lists_empty` is normal — must not.
    """

    def test_outage_reasons_are_infrastructure(self):
        self.assertTrue(is_infrastructure_failure([REASON_HTTP_ERROR]))
        self.assertTrue(is_infrastructure_failure([REASON_TIMEOUT]))
        self.assertTrue(is_infrastructure_failure([REASON_NO_JSON, REASON_HTTP_ERROR]))

    def test_quality_and_content_free_reasons_are_not(self):
        self.assertFalse(is_infrastructure_failure([]))
        self.assertFalse(is_infrastructure_failure(None))
        for reason in (REASON_BOTH_EMPTY, REASON_EMPTY_TEXT, REASON_NO_JSON,
                       REASON_MISSING_KEYS, REASON_WRONG_TYPES, REASON_THOUGHT_DUMP,
                       REASON_ARRAY_MULTI, REASON_ARRAY_NON_DICT, REASON_TOOL_CALL,
                       REASON_UNEXPECTED):
            with self.subTest(reason=reason):
                self.assertFalse(is_infrastructure_failure([reason]))

    def test_a_409_from_the_keyword_llm_is_classified_as_an_outage(self):
        # The 2026-12-15 incident, in fixtures: oMLX answered every keyword call with
        # 409 "unavailable after a previous load failure". LightRAG's LLM call raises for a
        # 4xx status and `extract_keywords` classifies the raise as http_error (app/keywords.py),
        # which is why the visible-failure rule keys on http_error rather than a new reason.
        import httpx

        req = httpx.Request("POST", "http://127.0.0.1:8080/v1/chat/completions")
        resp = httpx.Response(409, request=req)
        err = httpx.HTTPStatusError("409 Client Error: Conflict", request=req, response=resp)

        s = _settings()
        s.bridge_keyword_retries = 2

        async def post(body, timeout):
            raise err

        r = _run_async(extract_keywords("What is the demurrage rate?", post=post))
        self.assertEqual(r.source, "fallback")
        self.assertEqual(r.failure_reasons, [REASON_HTTP_ERROR] * 3)
        self.assertTrue(is_infrastructure_failure(r.failure_reasons))

    def test_both_lists_empty_on_a_content_free_prompt_is_not_an_outage(self):
        s = _settings()
        s.bridge_keyword_retries = 1
        r = _run_async(extract_keywords(
            "say hello", post=self._both_empty()))
        self.assertEqual(r.source, "fallback")
        self.assertIn(REASON_BOTH_EMPTY, r.failure_reasons)
        self.assertFalse(is_infrastructure_failure(r.failure_reasons))
        self.assertTrue(r.hl or r.ll)  # the query itself was seeded, as today

    def _both_empty(self):
        async def post(body, timeout):
            return _chat('{"high_level_keywords": [], "low_level_keywords": []}')
        return post


if __name__ == "__main__":
    unittest.main()
