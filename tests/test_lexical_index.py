"""GRAG-104: the lexical index build/query/refresh over SYNTHETIC chunks.

No corpus anywhere: every chunk here was written for this file. The real-corpus validation
of this leg is Hermes' offline measurement and, later, a paraphrase run — not these tests.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app import lexical


def _store(**entries: dict) -> dict:
    return {chunk_id: value for chunk_id, value in entries.items()}


CHUNK_A = "chunk-" + "a" * 32
CHUNK_B = "chunk-" + "b" * 32
CHUNK_C = "chunk-" + "c" * 32


def _write_store(directory: Path, chunks: dict) -> Path:
    path = directory / lexical.KV_CHUNKS_FILENAME
    path.write_text(json.dumps(chunks), encoding="utf-8")
    return path


class LexicalTempCase(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="lexical-test-"))
        self.db = str(self.dir / "lexical_index.sqlite3")

    def build(self, chunks: dict) -> dict:
        _write_store(self.dir, chunks)
        return lexical.rebuild_index(chunks_dir=str(self.dir), db_path=self.db)

    def search(self, query: str, top_n: int = 10) -> list[lexical.LexicalHit]:
        return lexical.search(query, top_n=top_n, db_path=self.db)


class TestBuild(LexicalTempCase):
    def test_counts_reported_and_no_text_leaks_into_them(self):
        summary = self.build(_store(
            **{CHUNK_A: {"content": "The quarterly maintenance window is April.",
                         "file_path": "docs/a.txt", "full_doc_id": "doc-1"},
               CHUNK_B: {"content": "Maintenance crews rotate per policy NC-3617.",
                         "file_path": "docs/b.txt", "full_doc_id": "doc-2"}}))
        self.assertEqual(summary["chunks"], 2)
        self.assertEqual(summary["documents"], 2)
        self.assertGreater(summary["tokens"], 0)
        self.assertTrue(summary["rebuilt_at"])
        self.assertTrue(summary["source_present"])
        dumped = json.dumps(summary)
        self.assertNotIn("maintenance", dumped.lower())
        self.assertNotIn(CHUNK_A, dumped)

    def test_malformed_entries_skipped_not_fatal(self):
        summary = self.build(_store(
            **{CHUNK_A: {"content": "Good chunk with content.",
                         "file_path": "docs/a.txt", "full_doc_id": "doc-1"},
               CHUNK_B: {"no_content": True},
               CHUNK_C: "not a dict at all"}))
        self.assertEqual(summary["chunks"], 1)

    def test_rebuild_is_atomic_and_leaves_no_temp_files(self):
        self.build(_store(**{CHUNK_A: {"content": "alpha beta", "file_path": "a",
                                       "full_doc_id": "d"}}))
        self.assertTrue(Path(self.db).is_file())
        leftovers = [p.name for p in self.dir.glob(".lexical-*")]
        self.assertEqual(leftovers, [])

    def test_refresh_after_reingest_replaces_old_chunks(self):
        _write_store(self.dir, _store(
            **{CHUNK_A: {"content": "Old contract says renewal is automatic.",
                         "file_path": "docs/c.txt", "full_doc_id": "doc-9"}}))
        lexical.rebuild_index(chunks_dir=str(self.dir), db_path=self.db)
        hits = self.search("contract renewal automatic")
        self.assertEqual([h.chunk_id for h in hits], [CHUNK_A])
        # Re-ingest: the document is re-cut; the old chunk id is gone from the store.
        _write_store(self.dir, _store(
            **{CHUNK_B: {"content": "New contract requires written renewal notice.",
                         "file_path": "docs/c.txt", "full_doc_id": "doc-9"}}))
        lexical.rebuild_index(chunks_dir=str(self.dir), db_path=self.db)
        hits = self.search("contract renewal written notice")
        self.assertEqual([h.chunk_id for h in hits], [CHUNK_B])
        self.assertEqual(self.search("automatic"), [])


class TestSearch(LexicalTempCase):
    def setUp(self):
        super().setUp()
        self.build(_store(
            **{CHUNK_A: {"content": "The quick fox is running through the woods today.",
                         "file_path": "docs/animals.txt", "full_doc_id": "doc-1"},
               CHUNK_B: {"content": "Machinery requires quarterly maintenance per policy NC-3617.",
                         "file_path": "docs/policy.txt", "full_doc_id": "doc-2"},
               CHUNK_C: {"content": "The café near the cafe Terrace serves cold brew.",
                         "file_path": "docs/misc.txt", "full_doc_id": "doc-3"}}))

    def test_porter_stemming_matches_morphological_variants(self):
        hits = self.search("foxes ran through the woods")
        # "foxes"->fox, "woods"->wood on BOTH sides (index and query): the fox chunk leads.
        self.assertEqual(hits[0].chunk_id, CHUNK_A)
        self.assertEqual(hits[0].rank, 1)
        self.assertNotIn(CHUNK_B, [h.chunk_id for h in hits])

    def test_bm25_ranks_the_relevant_chunk_first(self):
        hits = self.search("quarterly maintenance policy")
        self.assertEqual(hits[0].chunk_id, CHUNK_B)
        self.assertEqual(hits[0].rank, 1)
        self.assertEqual(hits[0].file_path, "docs/policy.txt")

    def test_diacritics_folded_both_ways(self):
        hits = self.search("cafe terrace")
        self.assertEqual(hits[0].chunk_id, CHUNK_C)

    def test_no_match_is_empty_not_an_error(self):
        self.assertEqual(self.search("zeppelin submarines"), [])

    def test_operator_syntax_in_the_query_cannot_break_fts(self):
        for nasty in ['AND OR NOT "unbalanced (NEAR/4', "xyzzy", '""', "a^b* c? ("]:
            lexical.search(nasty, db_path=self.db)  # must not raise

    def test_top_n_bounds_the_list(self):
        self.assertEqual(len(self.search("the", top_n=2)), 2)


class TestFailOpen(LexicalTempCase):
    def test_missing_index_raises_with_reason(self):
        with self.assertRaises(lexical.LexicalError) as ctx:
            lexical.search("anything", db_path=str(self.dir / "absent.sqlite3"))
        self.assertEqual(ctx.exception.reason, "index_missing")

    def test_corrupt_index_raises_with_reason(self):
        Path(self.db).write_bytes(b"this is not a database at all")
        with self.assertRaises(lexical.LexicalError) as ctx:
            lexical.search("anything", db_path=self.db)
        self.assertEqual(ctx.exception.reason, "lexical_query_failed")

    def test_missing_chunk_store_raises_with_reason(self):
        with self.assertRaises(lexical.LexicalError) as ctx:
            lexical.read_text_chunks(chunks_dir=str(self.dir / "absent"))
        self.assertEqual(ctx.exception.reason, "index_missing")

    def test_source_available_tracks_the_file(self):
        self.assertFalse(lexical.source_available(chunks_dir=str(self.dir)))
        _write_store(self.dir, _store(**{CHUNK_A: {"content": "x", "file_path": "",
                                                   "full_doc_id": ""}}))
        self.assertTrue(lexical.source_available(chunks_dir=str(self.dir)))

    def test_index_summary_none_when_absent(self):
        self.assertIsNone(lexical.index_summary(db_path=str(self.dir / "absent.sqlite3")))


class TestFtsQueryConstruction(unittest.TestCase):
    def test_tokens_quoted_deduped_or_joined_capped(self):
        expression = lexical._fts_query('Maintenance AND "NC-3617" maintenance (NEAR/4)')
        terms = expression.split(" OR ")
        self.assertTrue(all(t.startswith('"') and t.endswith('"') for t in terms))
        self.assertIn('"nc"', terms)                   # unicode61 splits NC-3617 on both sides
        self.assertIn('"3617"', terms)                  # once each, quoted, operators inert
        self.assertEqual(len([t for t in terms if t == '"maintenance"']), 1)
        self.assertEqual(len(lexical._fts_query(" ".join(f"w{i}" for i in range(200)))),
                         len(lexical._fts_query(" ".join(f"w{i}" for i in range(64)))))

    def test_one_char_tokens_dropped_and_empty_query_empty(self):
        self.assertEqual(lexical._fts_query("a b!"), "")
        self.assertEqual(lexical._fts_query(""), "")


if __name__ == "__main__":
    unittest.main()


class TestStemmerSetting(LexicalTempCase):
    """GRAG-105: LEXICAL_STEMMER as a setting, default none, mismatch refuses."""

    CONTENT = {"ch-1": {"content": "We ship boxes weekly from the warehouse.",
                        "file_path": "a.txt", "full_doc_id": "d1"},
               "ch-2": {"content": "The runner is running the trial now.",
                        "file_path": "b.txt", "full_doc_id": "d2"}}

    def build_with(self, stemmer):
        _write_store(self.dir, self.CONTENT)
        return lexical.rebuild_index(chunks_dir=str(self.dir), db_path=self.db,
                                     stemmer=stemmer)

    def test_default_build_matches_literally_not_by_stem(self):
        self.build_with(None)                       # settings default: none
        self.assertEqual([h.content for h in self.search("boxes")],
                         ["We ship boxes weekly from the warehouse."])
        self.assertEqual(self.search("box"), [])    # no stem folding without porter
        self.assertEqual([h.content for h in self.search("running")],
                         ["The runner is running the trial now."])
        # ...and unstemmed means UNstemmed: neither direction folds
        self.assertEqual(self.search("run"), [])

    def test_porter_index_stems_both_sides(self):
        self.build_with("porter")
        hits = lexical.search("box", db_path=self.db, stemmer="porter")
        self.assertEqual([h.content for h in hits],
                         ["We ship boxes weekly from the warehouse."])
        # porter folds running<->runs<->run on BOTH sides (the query is stemmed by the
        # index tokenizer too); which exact words stem together is porter's table, so the
        # assertion is the pair that must hold: a stem-only query finds the inflected text
        self.assertEqual(len(lexical.search("running", db_path=self.db,
                                             stemmer="porter")), 1)
        self.assertEqual(len(lexical.search("runs", db_path=self.db,
                                             stemmer="porter")), 1)

    def test_the_index_records_the_tokenizer_it_was_built_with(self):
        _write_store(self.dir, self.CONTENT)
        lexical.rebuild_index(chunks_dir=str(self.dir), db_path=self.db, stemmer="porter")
        self.assertEqual(lexical.index_summary(db_path=self.db)["stemmer"], "porter")
        lexical.rebuild_index(chunks_dir=str(self.dir), db_path=self.db)   # default none
        self.assertEqual(lexical.index_summary(db_path=self.db)["stemmer"], "none")

    def test_mismatch_between_setting_and_index_refuses_with_a_named_reason(self):
        self.build_with("porter")
        with self.assertRaises(lexical.LexicalError) as ctx:
            lexical.search("boxes", db_path=self.db, stemmer="none")
        self.assertEqual(ctx.exception.reason, "index_tokenizer_mismatch")
        self.assertIn("rebuild", str(ctx.exception).lower())
        self.build_with("none")
        with self.assertRaises(lexical.LexicalError) as ctx:
            lexical.search("boxes", db_path=self.db, stemmer="porter")
        self.assertEqual(ctx.exception.reason, "index_tokenizer_mismatch")
        self.assertIn("index_tokenizer_mismatch", lexical.LEXICAL_FALLBACK_REASONS)

    def test_a_legacy_index_without_the_meta_row_is_treated_as_porter(self):
        self.build_with("porter")
        connection = sqlite3.connect(self.db)
        connection.execute("DELETE FROM meta WHERE key = 'stemmer'")
        connection.commit()
        connection.close()
        # porter query still works (that is how it was built)...
        self.assertTrue(lexical.search("box", db_path=self.db, stemmer="porter"))
        # ...while the new default refuses until a rebuild says so explicitly
        with self.assertRaises(lexical.LexicalError) as ctx:
            lexical.search("box", db_path=self.db, stemmer="none")
        self.assertEqual(ctx.exception.reason, "index_tokenizer_mismatch")

    def test_rebuild_after_a_switch_serves_again(self):
        self.build_with("porter")
        with self.assertRaises(lexical.LexicalError):
            lexical.search("boxes", db_path=self.db, stemmer="none")
        self.build_with("none")
        self.assertTrue(lexical.search("boxes", db_path=self.db, stemmer="none"))

    def test_unknown_stemmer_values_normalise_to_none(self):
        self.assertEqual(lexical.normalise_stemmer("Porter"), "porter")
        self.assertEqual(lexical.normalise_stemmer("snowball"), "none")
        self.assertEqual(lexical.normalise_stemmer(None), "none")
