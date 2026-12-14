"""The bounded-cost planner: pure arithmetic, synthetic payloads, no network.

Each test states the bound it is checking in the same units the config uses (tokens),
and the assertion is made with `app.structure_chunker.token_count` - the same ruler the
planner spends - so the test stays true whichever counter that turns out to be
(tiktoken when installed, the documented conservative overcount otherwise).
"""

from __future__ import annotations

import unittest

from app.rerank_plan import (
    DROP_CANDIDATE_CAP,
    DROP_TOKEN_BUDGET,
    MIN_FILL_TOKENS,
    NEUTRAL_FLOOR,
    TRANSFORM_NONE,
    TRANSFORM_SIGMOID,
    assemble_results,
    merge_batch_scores,
    neutral_scores,
    plan_rerank,
    plan_stats,
    sigmoid,
    transform_scores,
    truncate_to_tokens,
)
from app.structure_chunker import token_count


def filler(tokens: int, *, marker: str = "d0") -> str:
    """Deterministic text whose token count is at least `tokens` (words + length)."""
    words = ["alpha", "bravo", "charlie", "delta"]
    body = " ".join(words * max(tokens, 1))
    return f"[{marker}] " + body


def filler_each(count: int, tokens: int) -> list[str]:
    return [filler(tokens, marker=f"d{i}") for i in range(count)]


class TestTruncateToTokens(unittest.TestCase):
    def test_short_text_is_returned_unchanged(self):
        text = "a short passage"
        self.assertEqual(truncate_to_tokens(text, 500), text)

    def test_result_never_exceeds_the_budget(self):
        text = filler(900)
        cut = truncate_to_tokens(text, 300)
        self.assertLessEqual(token_count(cut), 300)
        self.assertLess(len(cut), len(text))
        self.assertTrue(text.startswith(cut[:50]))

    def test_it_is_the_longest_such_prefix(self):
        # One more character than the returned prefix must break the bound, which is what
        # "longest" means; without this the planner could silently send less than it may.
        text = filler(900)
        cut = truncate_to_tokens(text, 300)
        self.assertGreater(token_count(text[:len(cut) + 1]), 300)

    def test_zero_and_empty(self):
        self.assertEqual(truncate_to_tokens("", 100), "")
        self.assertEqual(truncate_to_tokens("anything", 0), "")


class TestPlanCap(unittest.TestCase):
    def test_cap_keeps_the_incoming_order_and_records_the_reason(self):
        docs = filler_each(50, 40)
        plan = plan_rerank(docs, candidate_cap=20, total_token_budget=10 ** 9)

        self.assertEqual(len(plan.docs), 20)
        self.assertEqual(plan.indices, tuple(range(20)),
                         "the cap takes the head of the caller's order, never a re-ranking")
        self.assertEqual(plan.dropped_indices(DROP_CANDIDATE_CAP), tuple(range(20, 50)))
        self.assertEqual(plan.dropped_indices(DROP_TOKEN_BUDGET), ())

    def test_zero_cap_means_unbounded(self):
        plan = plan_rerank(filler_each(7, 30), candidate_cap=0, total_token_budget=10 ** 9)
        self.assertEqual(len(plan.docs), 7)


class TestPerDocumentBudget(unittest.TestCase):
    def test_every_document_is_within_its_own_budget(self):
        docs = filler_each(5, 3000)
        plan = plan_rerank(docs, candidate_cap=5, max_tokens_per_doc=400,
                           total_token_budget=10 ** 9)

        self.assertEqual(len(plan.docs), 5)
        for doc in plan.docs:
            self.assertLessEqual(doc.tokens, 400)
            self.assertTrue(doc.truncated)
            self.assertGreater(doc.original_tokens, doc.tokens)
            self.assertEqual(doc.tokens, token_count(doc.text))

    def test_a_short_document_is_never_marked_truncated(self):
        plan = plan_rerank(["tiny note"], max_tokens_per_doc=400, total_token_budget=10 ** 9)
        self.assertFalse(plan.docs[0].truncated)
        self.assertEqual(plan.docs[0].text, "tiny note")


class TestTotalTokenBudget(unittest.TestCase):
    def test_the_budget_is_a_hard_ceiling(self):
        docs = filler_each(100, 2000)
        plan = plan_rerank(docs, candidate_cap=100, max_tokens_per_doc=2000,
                           total_token_budget=20000)

        self.assertLessEqual(plan.tokens_planned, 20000)
        self.assertEqual(plan.tokens_planned, sum(doc.tokens for doc in plan.docs))
        self.assertGreater(len(plan.dropped_indices(DROP_TOKEN_BUDGET)), 0)
        # The budget, not the cap, is what stopped it.
        self.assertEqual(plan.dropped_indices(DROP_CANDIDATE_CAP), ())

    def test_no_stub_is_sent_when_the_remainder_is_small(self):
        docs = filler_each(20, 900)
        plan = plan_rerank(docs, candidate_cap=20, max_tokens_per_doc=900,
                           total_token_budget=2000)

        self.assertLessEqual(plan.tokens_planned, 2000)
        self.assertLessEqual(2000 - plan.tokens_planned, MIN_FILL_TOKENS,
                            "the leftover must be too small to matter, otherwise the "
                            "planner stopped early instead of spending the budget")
        for doc in plan.docs:
            self.assertGreaterEqual(doc.tokens, MIN_FILL_TOKENS)

    def test_zero_budget_means_unbounded(self):
        plan = plan_rerank(filler_each(6, 500), candidate_cap=0, total_token_budget=0)
        self.assertEqual(len(plan.docs), 6)
        self.assertEqual(plan.dropped, ())


class TestBatching(unittest.TestCase):
    def test_batches_group_the_planned_documents_in_order(self):
        docs = filler_each(20, 30)
        plan = plan_rerank(docs, candidate_cap=20, max_tokens_per_doc=100000,
                           total_token_budget=10 ** 9, batch_size=8)

        self.assertEqual([len(batch) for batch in plan.batches], [8, 8, 4])
        flat = [doc.index for batch in plan.batches for doc in batch]
        self.assertEqual(flat, list(range(20)))

    def test_default_is_one_batch(self):
        plan = plan_rerank(filler_each(20, 30), total_token_budget=10 ** 9)
        self.assertEqual(len(plan.batches), 1)

    def test_merge_maps_batch_local_indices_back_to_the_callers(self):
        docs = filler_each(6, 30)
        plan = plan_rerank(docs, candidate_cap=6, max_tokens_per_doc=100000,
                           total_token_budget=10 ** 9, batch_size=4)

        merged = merge_batch_scores(plan.batches, [
            [(0, 0.10), (1, 0.90), (9, 0.5)],      # 9 is not in this batch: dropped
            [(0, 0.40), (1, 0.20)],
        ])
        self.assertEqual(merged, {0: 0.10, 1: 0.90, 4: 0.40, 5: 0.20})


class TestScoreTransformPrimitives(unittest.TestCase):
    """bge-reranker-v2-m3 answers with a raw logit; LightRAG compares it to a threshold."""

    def test_sigmoid_is_strictly_increasing_across_the_measured_range(self):
        values = [-11.0, -8.0, -3.0, -0.4, 0.0, 1.7, 3.1, 8.0, 12.0]
        transformed = [sigmoid(value) for value in values]
        self.assertEqual(transformed, sorted(transformed))
        self.assertEqual(len(set(transformed)), len(values),
                         "two distinct logits must not collapse to one reported score")
        for score in transformed:
            self.assertGreater(score, 0.0)
            self.assertLess(score, 1.0)

    def test_the_endpoints_the_measured_logits_land_on(self):
        self.assertAlmostEqual(sigmoid(0.0), 0.5)
        self.assertAlmostEqual(sigmoid(-11.0), 1.6701e-5, places=8)
        self.assertGreater(sigmoid(12.0), 0.99999)

    def test_it_does_not_overflow_at_absurd_logits(self):
        # A broken or hostile upstream is not allowed to raise inside the gate: the
        # fail-open promise depends on nothing between the response and the caller throwing.
        self.assertEqual(sigmoid(1e6), 1.0)
        self.assertEqual(sigmoid(-1e6), 0.0)

    def test_none_is_the_identity_and_sigmoid_is_applied_per_score(self):
        scores = {0: 3.1, 1: -11.0, 2: -0.4}
        self.assertEqual(transform_scores(scores, TRANSFORM_NONE), scores)
        mapped = transform_scores(scores, TRANSFORM_SIGMOID)
        self.assertEqual(set(mapped), set(scores))
        self.assertAlmostEqual(mapped[0], 0.9569, places=4)
        self.assertLess(mapped[1], mapped[2] < mapped[0])

    def test_the_transform_does_not_mutate_the_input(self):
        # The same dict is what the cache produced; mutating it would corrupt the next
        # request that reads the same rows.
        scores = {0: 1.0}
        transform_scores(scores, TRANSFORM_SIGMOID)
        self.assertEqual(scores, {0: 1.0})


class TestNeutralScores(unittest.TestCase):
    def test_strictly_descending_within_the_band(self):
        scores = neutral_scores(5)
        self.assertEqual(len(scores), 5)
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertNotEqual(scores[0], scores[-1])
        for score in scores:
            self.assertLessEqual(score, 1.0)
            self.assertGreaterEqual(score, NEUTRAL_FLOOR)

    def test_counts_of_zero_and_one(self):
        self.assertEqual(neutral_scores(0), [])
        self.assertEqual(neutral_scores(1), [1.0])


class TestAssembleResults(unittest.TestCase):
    def test_scored_come_first_then_the_rest_in_incoming_order(self):
        results = assemble_results(6, {4: 0.9, 1: 0.2}, [1, 2, 3, 4])

        indices = [item["index"] for item in results]
        self.assertEqual(indices[:2], [4, 1])
        self.assertEqual(sorted(indices[2:]), [0, 2, 3, 5])
        self.assertEqual([item["index"] for item in results[2:]], [0, 2, 3, 5],
                         "unscored documents keep the caller's own order")

    def test_unscored_never_overtake_the_lowest_real_score(self):
        results = assemble_results(10, {0: 0.30, 1: 0.02}, [0, 1])
        lowest_scored = 0.02
        for item in results[2:]:
            self.assertLess(item["relevance_score"], lowest_scored)
            self.assertGreater(item["relevance_score"], 0.0,
                               "a positive range must not push the tail negative: "
                               "MIN_RERANK_SCORE=0.0 would then silently delete the "
                               "documents the gate had no opinion about")

    def test_a_positive_range_keeps_the_tail_positive_and_strictly_ordered(self):
        # What a sigmoid transform always produces: tiny positives at the bottom.
        results = assemble_results(8, {0: 0.9569, 1: 1.67e-5}, [0, 1])
        tail = [item["relevance_score"] for item in results[2:]]
        self.assertEqual(tail, sorted(tail, reverse=True))
        self.assertLess(tail[0], 1.67e-5)
        for score in tail:
            self.assertGreater(score, 0.0)

    def test_negative_upstream_scores_put_the_tail_strictly_below_them(self):
        # Raw logits with the transform left off. Tying the tail at 0.0 would let an
        # unscored document beat one the reranker disliked (0.0 > -0.4), so here the tail
        # goes below the lowest score and takes the negative with it.
        results = assemble_results(4, {0: 3.1, 1: -0.4, 2: 1.7}, [0, 1, 2])
        tail = [item["relevance_score"] for item in results[3:]]
        self.assertEqual([item["index"] for item in results[3:]], [3])
        self.assertLess(tail[0], -0.4)
        self.assertEqual([item["index"] for item in results[:3]], [0, 2, 1],
                         "logits order, highest first; the disliked one keeps its place")

    def test_ties_keep_the_incoming_order(self):
        results = assemble_results(3, {2: 0.5, 0: 0.5, 1: 0.5}, [0, 1, 2])
        self.assertEqual([item["index"] for item in results], [0, 1, 2])

    def test_top_n_limits_the_list_the_way_the_api_does(self):
        results = assemble_results(40, {i: 1.0 - i / 100 for i in range(40)},
                                   list(range(40)), top_n=16)
        self.assertEqual(len(results), 16)
        self.assertEqual([item["index"] for item in results[:3]], [0, 1, 2])

    def test_no_scores_at_all_reproduces_the_incoming_order(self):
        results = assemble_results(5, {}, [])
        self.assertEqual([item["index"] for item in results], [0, 1, 2, 3, 4])
        scores = [item["relevance_score"] for item in results]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_empty_input(self):
        self.assertEqual(assemble_results(0, {}, []), [])


class TestPlanStats(unittest.TestCase):
    def test_the_decision_is_reportable_without_wall_time(self):
        plan = plan_rerank(filler_each(30, 500), candidate_cap=10,
                           max_tokens_per_doc=200, total_token_budget=2000)
        stats = plan_stats(plan, total_documents=30, top_n=16)

        self.assertEqual(stats["candidates_in"], 30)
        self.assertEqual(stats["candidates_planned"], 10)
        self.assertLessEqual(stats["tokens_planned"], 2000)
        self.assertEqual(stats["top_n"], 16)
        self.assertIn(stats["token_counter"], ("tiktoken:cl100k_base", "conservative-overcount"))
        for key in stats:
            self.assertNotIn("ms", key, "wall time belongs in the stage timer, never here")
        for value in stats.values():
            self.assertNotIsInstance(value, float, "no timings, no scores in the plan stats")


if __name__ == "__main__":
    unittest.main()
