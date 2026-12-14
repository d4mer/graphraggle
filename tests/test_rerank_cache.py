"""The score cache: bounded, key-only, and unable to break a question.

Two properties are worth more than the rest, and both are tested against the real file:

* the stored row is a key, never the question. Production logs have had to be treated as
  sensitive before now; a cache that survives in `state/` on the host must not be a
  transcript.
* every storage problem degrades to a miss. A cache that can raise is worse than no cache,
  because the caller of a rerank is a user waiting for an answer.
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.rerank_cache import _PRUNE_EVERY_STORES, CACHE_VERSION, RerankCache, document_key, query_key


class Clock:
    def __init__(self, now: float = 1_700_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_cache(tmp: str, *, model: str = "bge-reranker-v2-m3", clock: Clock | None = None,
               **kwargs) -> RerankCache:
    return RerankCache(str(Path(tmp) / "scores.sqlite3"), model=model,
                       clock=clock or Clock(), **kwargs)


class TestKeys(unittest.TestCase):
    def test_keys_are_hashes_of_shape_64_hex(self):
        qkey = query_key("what is the SLA?")
        dkey = document_key("the SLA is 48 hours", model="bge-reranker-v2-m3")

        for key in (qkey, dkey):
            self.assertEqual(len(key), 64)
            int(key, 16)                          # raises if not hex
            self.assertNotIn("SLA", key)

    def test_the_same_question_and_answer_hash_the_same_way(self):
        self.assertEqual(query_key("q"), query_key("q"))
        self.assertEqual(document_key("d", model="m"), document_key("d", model="m"))

    def test_a_different_reranker_cannot_read_another_models_scores(self):
        # The model is in the key precisely so a swap of RERANK_MODEL (or of the whole
        # reranker, as when macbookm1 is replaced) invalidates the cache by construction
        # instead of serving scores from a model nobody is using.
        self.assertNotEqual(document_key("d", model="bge-reranker-v2-m3"),
                            document_key("d", model="something-new"))

    def test_a_different_truncation_is_a_different_document(self):
        full = "alpha bravo charlie delta"
        cut = "alpha bravo"
        self.assertNotEqual(document_key(full, model="m"), document_key(cut, model="m"))

    def test_the_version_is_in_every_key(self):
        self.assertTrue(query_key("q").startswith(query_key("q")[:8]))
        self.assertNotEqual(
            query_key("q"),
            __import__("hashlib").sha256("q".encode()).hexdigest(),
            "an unversioned hash would keep its meaning after a key-format change",
        )
        self.assertEqual(CACHE_VERSION, "1")


class TestLookupAndStore(unittest.TestCase):
    def test_store_then_lookup_is_a_hit_with_the_same_score(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = make_cache(tmp)
            qkey = query_key("what is the SLA?")
            keys = [document_key(t, model=cache.model) for t in ("a", "b", "c")]
            cache.store(qkey, {keys[0]: 0.91, keys[2]: 0.12})

            found = cache.lookup(qkey, keys)
            self.assertEqual(found, {keys[0]: 0.91, keys[2]: 0.12})
            self.assertEqual(cache.stats()["hits"], 2)
            self.assertEqual(cache.stats()["misses"], 1)

    def test_a_different_question_is_a_miss(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = make_cache(tmp)
            key = document_key("a", model=cache.model)
            cache.store(query_key("first"), {key: 0.5})

            self.assertEqual(cache.lookup(query_key("second"), [key]), {})

    def test_a_second_gate_instance_reads_the_same_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = make_cache(tmp)
            key = document_key("a", model=first.model)
            first.store(query_key("q"), {key: 0.77})

            second = make_cache(tmp)
            self.assertEqual(second.lookup(query_key("q"), [key]), {key: 0.77})

    def test_scores_round_trip_to_the_precision_the_api_needs(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = make_cache(tmp)
            key = document_key("a", model=cache.model)
            cache.store(query_key("q"), {key: 0.123456789})
            self.assertAlmostEqual(cache.lookup(query_key("q"), [key])[key], 0.123456789,
                                   places=8)


class TestBounding(unittest.TestCase):
    def test_expired_rows_are_misses_and_are_removed(self):
        clock = Clock()
        with tempfile.TemporaryDirectory() as tmp:
            cache = make_cache(tmp, clock=clock, ttl_days=30)
            key = document_key("a", model=cache.model)
            cache.store(query_key("q"), {key: 0.5})

            clock.advance(31 * 86400)
            self.assertEqual(cache.lookup(query_key("q"), [key]), {})
            self.assertEqual(cache.stats()["expired"], 1)
            self.assertEqual(cache.stats()["rows"], 0)

    def test_a_score_that_keeps_being_used_keeps_being_kept(self):
        # Reads refresh updated_at, so a score a live question still asks for is not aged
        # out underneath it; only scores nobody asks for expire. Worth stating as a test
        # because the alternative (absolute age) silently re-ranks hot documents.
        clock = Clock()
        with tempfile.TemporaryDirectory() as tmp:
            cache = make_cache(tmp, clock=clock, ttl_days=30)
            key = document_key("a", model=cache.model)
            cache.store(query_key("q"), {key: 0.5})

            for _ in range(40):
                clock.advance(2 * 86400)         # 80 days of steady use
                self.assertEqual(cache.lookup(query_key("q"), [key]), {key: 0.5})
            self.assertEqual(cache.stats()["expired"], 0)

    def test_the_row_cap_is_self_enforcing(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = make_cache(tmp, max_rows=5)
            qkey = query_key("q")
            # More stores than the prune interval, so the bound is proved by the cache's
            # own bookkeeping rather than by calling a private method at the end.
            for i in range(_PRUNE_EVERY_STORES + 8):
                cache.store(qkey, {document_key(f"doc{i}", model=cache.model): 0.5})

            stats = cache.stats()
            self.assertEqual(stats["rows"], 5)
            self.assertGreaterEqual(stats["evicted"], 1,
                                    "the cap evicts as it fills, not only when asked")

    def test_eviction_removes_the_least_recently_used_not_the_newest(self):
        clock = Clock()
        with tempfile.TemporaryDirectory() as tmp:
            cache = make_cache(tmp, clock=clock, max_rows=3)
            qkey = query_key("q")
            keys = [document_key(f"doc{i}", model=cache.model) for i in range(3)]
            for key in keys:
                cache.store(qkey, {key: 0.5})
                clock.advance(1)

            cache.lookup(qkey, [keys[0]])         # keys[0] becomes the most recent
            clock.advance(1)
            cache.store(qkey, {document_key("doc99", model=cache.model): 0.4})
            with sqlite3.connect(cache.path) as conn:
                cache._prune(conn, now=clock())

            self.assertEqual(cache.stats()["rows"], 3)
            self.assertIn(keys[0], cache.lookup(qkey, keys),
                          "a score that was just read must survive an eviction round")
            self.assertNotIn(keys[1], cache.lookup(qkey, keys))

    def test_zero_rows_means_no_cache_at_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = make_cache(tmp, max_rows=0)
            self.assertIsNotNone(cache.disabled_reason)
            self.assertEqual(cache.lookup(query_key("q"), ["k"]), {})
            cache.store(query_key("q"), {"k": 0.5})       # must not raise
            self.assertFalse(Path(tmp, "scores.sqlite3").exists())
            self.assertFalse(cache.stats()["enabled"])


class TestDegradesToMiss(unittest.TestCase):
    def test_an_unusable_path_disables_the_cache_without_raising(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "blocker"
            blocker.write_text("i am a file where a directory should be")
            cache = RerankCache(str(blocker / "scores.sqlite3"), model="m")

            self.assertIsNotNone(cache.disabled_reason)
            self.assertEqual(cache.lookup(query_key("q"), ["k"]), {})
            cache.store(query_key("q"), {"k": 0.5})
            stats = cache.stats()
            self.assertFalse(stats["enabled"])
            self.assertIsNone(stats["rows"], "a disabled cache reports unknown rows, not zero")
            self.assertIn("unavailable", stats["disabled_reason"])

    def test_a_corrupt_database_is_a_miss_not_an_error_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scores.sqlite3"
            path.write_bytes(b"this is not a database, it is a rumour")
            cache = RerankCache(str(path), model="m")

            self.assertEqual(cache.lookup(query_key("q"), ["k"]), {})
            cache.store(query_key("q"), {"k": 0.5})       # must not raise
            self.assertIsNotNone(cache.disabled_reason)
            self.assertFalse(cache.stats()["enabled"])

    def test_a_database_broken_after_construction_is_counted_and_survived(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = make_cache(tmp)
            cache.store(query_key("q"), {document_key("a", model=cache.model): 0.5})
            with closing_sqlite(cache.path) as conn:
                conn.execute("DROP TABLE rerank_scores")
                conn.commit()

            self.assertEqual(cache.lookup(query_key("q"), ["k"]), {})
            cache.store(query_key("q"), {"k": 0.5})       # must not raise
            self.assertGreaterEqual(cache.stats()["errors"], 1)


class TestNothingRawIsStored(unittest.TestCase):
    def test_the_file_contains_no_query_and_no_document_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = make_cache(tmp)
            question = "what did the Meridian freight contract say about demurrage?"
            document = "Demurrage accrues after seven free days under the Meridian contract."
            cache.store(query_key(question),
                        {document_key(document, model=cache.model): 0.83})

            raw = Path(tmp, "scores.sqlite3").read_bytes()
            for needle in (question, document, "Meridian", "demurrage", "Demurrage"):
                self.assertNotIn(needle.encode(), raw,
                                 "the cache is keyed content, not a copy of the corpus")

    def test_stats_never_name_a_question(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = make_cache(tmp)
            cache.store(query_key("secret question"), {"k": 0.5})
            self.assertNotIn("secret", repr(cache.stats()))


class TestSchema(unittest.TestCase):
    def test_the_primary_key_makes_a_repeated_pair_an_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = make_cache(tmp)
            qkey, dkey = query_key("q"), document_key("a", model=cache.model)
            cache.store(qkey, {dkey: 0.4})
            cache.store(qkey, {dkey: 0.6})

            self.assertEqual(cache.lookup(qkey, [dkey]), {dkey: 0.6})
            self.assertEqual(cache.stats()["rows"], 1)

    def test_the_same_document_under_two_questions_is_two_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = make_cache(tmp)
            dkey = document_key("a", model=cache.model)
            cache.store(query_key("one"), {dkey: 0.4})
            cache.store(query_key("two"), {dkey: 0.9})

            self.assertEqual(cache.lookup(query_key("one"), [dkey]), {dkey: 0.4})
            self.assertEqual(cache.lookup(query_key("two"), [dkey]), {dkey: 0.9})
            self.assertEqual(cache.stats()["rows"], 2)


class closing_sqlite:
    """Small helper so a test can break the database the way reality would."""

    def __init__(self, path: Path) -> None:
        self.conn = sqlite3.connect(path)

    def __enter__(self) -> sqlite3.Connection:
        return self.conn

    def __exit__(self, *exc) -> None:
        self.conn.close()


if __name__ == "__main__":
    unittest.main()
