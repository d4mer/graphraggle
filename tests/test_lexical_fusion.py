"""GRAG-104: RRF fusion arithmetic, the /query/data dense parse, and the context cap.

Synthetic chunk text only. The fusion is rank-based, so every expectation here is
computable by hand from the two input orders — that is the point of the design, and the
reason the tests carry the arithmetic instead of a second implementation.
"""

from __future__ import annotations

import unittest

from app.lexical import (LexicalHit, build_lexical_context, dense_chunk_items, rrf_fuse)


def _dense(chunk_id: str, text: str = "", path: str = "docs/d.txt") -> dict:
    return {"key": chunk_id, "chunk_id": chunk_id, "file_path": path,
            "content": text or f"content of {chunk_id}"}


def _hit(chunk_id: str, rank: int, text: str = "", path: str = "docs/l.txt") -> LexicalHit:
    return LexicalHit(chunk_id=chunk_id, file_path=path,
                      content=text or f"content of {chunk_id}", rank=rank)


class TestRrfArithmetic(unittest.TestCase):
    def test_shared_chunk_beats_both_lists_and_ties_break_to_dense(self):
        # dense: d1 d2 d3 ; lexical: l1 d2(rank 2).  k=60.
        # d2 = 1/62 + 1/62 = 0.03226 ; d1 = l1 = 1/61 = 0.01639 ; d3 = 1/63 = 0.01587.
        # d1/l1 tie -> the dense-ranked one first; l1 follows at its list rank anyway.
        fusion = rrf_fuse([_dense("d1"), _dense("d2"), _dense("d3")],
                          [_hit("l1", 1), _hit("d2", 2)], k=60, cap=10)
        self.assertEqual([item["key"] for item in fusion.items], ["d2", "d1", "l1", "d3"])
        self.assertAlmostEqual(fusion.items[0]["rrf"], 2 / 62.0, places=10)
        self.assertEqual(fusion.dense_count, 3)
        self.assertEqual(fusion.lexical_count, 2)
        self.assertEqual(fusion.lexical_only, 1)

    def test_cap_trims_the_tail_of_the_fused_order_and_counts_drops(self):
        dense = [_dense(f"d{i}") for i in range(1, 6)]
        hits = [_hit("x1", 1), _hit("x2", 2)]
        fusion = rrf_fuse(dense, hits, k=60, cap=2)
        # x1 (lexical rank 1) ties d1 (dense rank 1) at 1/61 -> the dense-ranked one first.
        self.assertEqual([item["key"] for item in fusion.items], ["d1", "x1"])
        self.assertEqual(fusion.dropped_by_cap, 5)
        self.assertEqual(fusion.lexical_only, 1)  # x2 fell off the cap; x1 is the only keeper

    def test_a_lexical_hit_that_is_in_the_dense_pool_is_one_item(self):
        dense = [_dense("c1", text="alpha report"), _dense("c2", text="beta report")]
        hits = [_hit("c2", 1, text="beta report")]
        fusion = rrf_fuse(dense, hits, k=60, cap=20)
        self.assertEqual(len(fusion.items), 2)
        entry = next(item for item in fusion.items if item["key"] == "c2")
        self.assertTrue(entry["in_dense"] and entry["in_lexical"])
        self.assertEqual(fusion.lexical_only, 0)
        self.assertEqual(fusion.items[0]["key"], "c2")  # rank 1 dense + rank 1 lexical wins

    def test_dense_without_ids_meets_lexical_twins_through_the_content_hash(self):
        shared_text = "renewal notice must be sent 60 days early"
        dense = [{"key": "hashed-only", "chunk_id": "", "file_path": "a.txt",
                  "content": shared_text}]
        hits = [_hit("chunk-" + "e" * 32, 3, text="  " + shared_text + "  ")]
        fusion = rrf_fuse(dense, hits, k=60, cap=20)
        self.assertEqual(len(fusion.items), 1)
        entry = fusion.items[0]
        self.assertTrue(entry["in_dense"] and entry["in_lexical"])

    def test_fusion_is_stable_for_identical_inputs(self):
        dense = [_dense("d1"), _dense("d2"), _dense("d3"), _dense("d4")]
        hits = [_hit("d4", 1), _hit("zz", 2), _hit("d2", 3)]
        first = [item["key"] for item in rrf_fuse(dense, hits, k=60, cap=20).items]
        second = [item["key"] for item in rrf_fuse(dense, hits, k=60, cap=20).items]
        self.assertEqual(first, second)

    def test_two_lexical_only_hits_rank_by_bm25_order_when_scores_would_tie(self):
        # l1 and dense d1 both sit at rank 1 of their list (identical 1/61): the tie goes to
        # the dense one, and l2 follows behind at its BM25 rank — the lexical order is kept.
        fusion = rrf_fuse([_dense("d1")], [_hit("l2", 2), _hit("l1", 1)], k=60, cap=20)
        self.assertEqual([item["key"] for item in fusion.items], ["d1", "l1", "l2"])


class TestDenseParse(unittest.TestCase):
    def test_chunks_list_preferred_and_kept_in_retrieval_order(self):
        body = {"data": {"chunks": [{"content": "second chunk", "file_path": "b.txt"},
                                     {"content": "first chunk", "file_path": "a.txt"}],
                         "references": [{"file_path": "x", "content": ["ignored"]}]}
                }
        items = dense_chunk_items(body)
        self.assertEqual([item["content"] for item in items], ["second chunk", "first chunk"])
        self.assertEqual(items[1]["file_path"], "a.txt")

    def test_references_flatten_per_chunk_in_order(self):
        body = {"data": {"references": [
            {"file_path": "doc.txt", "content": ["para one", "para two"]},
            {"file_path": "other.txt", "content": "single string"}]}}
        items = dense_chunk_items(body)
        self.assertEqual([item["content"] for item in items],
                         ["para one", "para two", "single string"])

    def test_trusted_chunk_ids_are_kept_as_keys(self):
        body = {"data": {"chunks": [
            {"chunk_id": "chunk-" + "f" * 32, "content": "one", "file_path": "p"},
            {"reference_id": "7", "content": "two", "file_path": "p"}]}}
        items = dense_chunk_items(body)
        self.assertEqual(items[0]["key"], "chunk-" + "f" * 32)
        self.assertFalse(items[1]["key"].startswith("7"))  # an ordinal is not an id

    def test_duplicate_ids_and_texts_occupy_one_slot(self):
        body = {"data": {"chunks": [
            {"content": "same text", "file_path": "a"},
            {"content": "same text", "file_path": "a"},
            {"chunk_id": "chunk-" + "a" * 32, "content": "t1"},
            {"chunk_id": "chunk-" + "a" * 32, "content": "t1"}]}}
        items = dense_chunk_items(body)
        self.assertEqual(len(items), 2)

    def test_garbage_bodies_parse_empty(self):
        self.assertEqual(dense_chunk_items(None), [])
        self.assertEqual(dense_chunk_items({}), [])
        self.assertEqual(dense_chunk_items({"data": {"chunks": "not a list"}}), [])
        self.assertEqual(dense_chunk_items({"data": {"chunks": [{"no_text": 1}]}}), [])


class TestContextBudget(unittest.TestCase):
    def test_kept_set_is_a_prefix_and_everything_else_is_counted(self):
        items = [{"file_path": f"d{i}.txt", "content": "word " * 40} for i in range(6)]
        context, kept, dropped = build_lexical_context(items, budget_tokens=120)
        self.assertGreater(len(kept), 0)
        self.assertLess(len(kept), len(items))
        self.assertEqual(dropped, len(items) - len(kept))
        self.assertEqual(context.count("Source:"), len(kept))
        self.assertTrue(context.startswith("Source: d0.txt"))

    def test_first_chunk_survives_even_over_budget(self):
        items = [{"file_path": "big.txt", "content": "word " * 20000}]
        context, kept, dropped = build_lexical_context(items, budget_tokens=10)
        self.assertEqual(len(kept), 1)
        self.assertIn("Source: big.txt", context)

    def test_empty_chunks_are_dropped_not_emptied(self):
        items = [{"file_path": "a", "content": "   "}, {"file_path": "b", "content": "real"}]
        _context, kept, dropped = build_lexical_context(items, budget_tokens=1000)
        self.assertEqual([item["file_path"] for item in kept], ["b"])
        self.assertEqual(dropped, 1)


if __name__ == "__main__":
    unittest.main()


DOC_CHUNK = "doc-" + "0123456789abcdef" * 2 + "-chunk-004"


class TestRealStackChunkIds(unittest.TestCase):
    """GRAG-105: this stack's /query/data ids are doc-<hex32>-chunk-NNN; trust them."""

    def test_doc_dash_chunk_shapes_are_trusted_and_others_are_not(self):
        body = {"data": {"chunks": [
            {"chunk_id": DOC_CHUNK, "content": "one"},
            {"chunk_id": "chunk-" + "e" * 16, "content": "two"},
            {"chunk_id": "b" * 32, "content": "three"},
            {"chunk_id": "doc-nottaHEX-chunk-1", "content": "four"},
            {"chunk_id": "doc-" + "ab" * 16 + "-chunk-notadigit", "content": "five"}]}}
        items = dense_chunk_items(body)
        self.assertEqual(items[0]["key"], DOC_CHUNK)
        self.assertEqual(items[1]["key"], "chunk-" + "e" * 16)
        self.assertEqual(items[2]["key"], "b" * 32)
        self.assertFalse(items[3]["key"].startswith("doc-"))   # non-hex stays untrusted
        self.assertFalse(items[4]["key"].startswith("doc-"))   # non-digit tail likewise

    def test_the_same_chunk_with_and_without_an_id_never_occupies_two_slots(self):
        with_id = {"chunk_id": DOC_CHUNK, "content": "the one text", "file_path": "p"}
        without = {"content": "the one text", "file_path": "p"}
        for order in ([with_id, without], [without, with_id]):
            items = dense_chunk_items({"data": {"chunks": list(order)}})
            self.assertEqual(len(items), 1, order[0])
            self.assertEqual(items[0]["key"], DOC_CHUNK)       # the trusted id wins
            self.assertEqual(items[0]["chunk_id"], DOC_CHUNK)

    def test_different_text_without_ids_stays_two_slots_on_the_hash(self):
        body = {"data": {"chunks": [{"content": "text one"}, {"content": "text two"}]}}
        items = dense_chunk_items(body)
        self.assertEqual(len(items), 2)
        self.assertTrue(all(len(item["key"]) == 64 for item in items))  # hash fallback kept

    def test_an_id_match_merges_dense_and_lexical_even_when_the_text_differs(self):
        dense = [{"key": DOC_CHUNK, "chunk_id": DOC_CHUNK,
                  "content": "alpha beta", "file_path": "p"}]
        hits = [LexicalHit(chunk_id=DOC_CHUNK, file_path="p",
                           content="alpha BETA restated differently", rank=1)]
        fusion = rrf_fuse(dense, hits, k=60, cap=20)
        self.assertEqual(len(fusion.items), 1)
        self.assertTrue(fusion.items[0]["in_dense"])
        self.assertTrue(fusion.items[0]["in_lexical"])
