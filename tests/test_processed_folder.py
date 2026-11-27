"""The processed folder: a finished file leaves the pending folder, its row stays put.

Why this exists
---------------
The operator's `source_docs/` on the Thinkpad fills up with files that are already ingested, so
the folder no longer says what is waiting. Once a document reaches final success its file moves
to a separate folder, keeping its relative path, and `source_docs/` shows only what is pending or
needs a look.

The risk in that sentence is everything else in the stack that reads a file by its path: the
`documents.path` key, company attribution from the first directory under the root, the citation
join (`submitted_source` / basename), duplicate detection by SHA, the cross-company `file_path`
guard, and a reindex that has to find the file again. So the rule under test is the one the
hand-back names:

- `documents.path` stays the **logical** key forever, and is what the gateway sends upstream as
  the document's name. `documents.processed_path` records where the bytes are now.
- reads follow `processed_path`; writes and upstream names follow `path`. A moved document's
  LightRAG-visible name, and therefore its citations, do not change.
- a move can never fail or re-queue an ingest: the file stays, the row keeps its `ingested`
  verdict, and the backfill script can redo it later.

Real `state_store` against a throwaway SQLite file, real temp folders, mocked LightRAG. Every
fixture is invented text. No network, no corpus.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app.processed_docs as processed_docs
import app.state_store as state_store
import app.worker as worker


def _run(coro):
    return asyncio.run(coro)


def _row(path: str) -> dict | None:
    return _run(state_store.get_document_by_path(path))


def _worker_meta(row: dict | None) -> dict:
    meta = worker.parse_warning_metadata((row or {}).get("warnings_json")).get("worker")
    return meta if isinstance(meta, dict) else {}


def _reindex_marker(row: dict) -> str:
    """The `worker.reindex_requested` marker app/api.py's /ingest/reindex writes."""
    meta = worker.parse_warning_metadata(row.get("warnings_json"))
    worker_meta = meta.get("worker") if isinstance(meta.get("worker"), dict) else {}
    worker_meta["reindex_requested"] = True
    meta["worker"] = worker_meta
    return json.dumps(meta, sort_keys=True)


# ── the move rule itself ────────────────────────────────────────────────────

class TestProcessedRoot(unittest.TestCase):
    def test_empty_setting_means_off(self):
        for value in ("", "   ", None):
            with self.subTest(value=repr(value)):
                self.assertIsNone(processed_docs.processed_root(value))

    def test_configured_value_is_a_path(self):
        self.assertEqual(processed_docs.processed_root("/data/processed_docs"),
                         Path("/data/processed_docs"))

    def test_target_keeps_the_relative_path(self):
        """Company attribution reads the first directory under the root, so the layout moves with it."""
        target = processed_docs.target_path(
            Path("/data/source_docs/Solvay/Q3/boiler.pdf"),
            Path("/data/source_docs"),
            Path("/data/processed_docs"),
        )
        self.assertEqual(target, Path("/data/processed_docs/Solvay/Q3/boiler.pdf"))

    def test_a_path_outside_the_root_has_no_target(self):
        self.assertIsNone(processed_docs.target_path(
            Path("/elsewhere/Solvay/x.pdf"), Path("/data/source_docs"), Path("/data/processed")))

    def test_under_root(self):
        root = Path("/data/source_docs")
        self.assertTrue(processed_docs.under_root(Path("/data/source_docs/a/b.pdf"), root))
        self.assertTrue(processed_docs.under_root(root, root))
        self.assertFalse(processed_docs.under_root(Path("/data/processed_docs/a.pdf"), root))
        self.assertFalse(processed_docs.under_root(Path("/data/source_docsx/a.pdf"), root))


class TestCollisionRule(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="grg-collision-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.target = self.root / "Solvay" / "boiler.pdf"
        self.target.parent.mkdir()
        self.target.write_text("the bytes already there", encoding="utf-8")
        self.other_digest = "deadbeef" * 8

    def test_free_name_is_used_as_is(self):
        fresh = self.root / "Solvay" / "other.pdf"
        self.assertEqual(processed_docs.resolve_collision(fresh, self.other_digest),
                         (fresh, None))

    def test_different_bytes_keep_both_with_a_sha_suffix(self):
        candidate, note = processed_docs.resolve_collision(self.target, self.other_digest)
        self.assertEqual(note, "collision_sha_suffix")
        self.assertEqual(candidate.name, f"boiler-{self.other_digest[:8]}.pdf")
        self.assertEqual(self.target.read_text(encoding="utf-8"), "the bytes already there")

    def test_identical_bytes_at_the_destination_are_recognised(self):
        """The self-healing case: an earlier run copied and died before the unlink."""
        digest = processed_docs.sha256_of(self.target)
        candidate, note = processed_docs.resolve_collision(self.target, digest)
        self.assertEqual((candidate, note), (self.target, "same_bytes_at_destination"))


class TestMoveMechanics(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="grg-move-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.src = self.base / "source_docs"
        self.dest = self.base / "processed_docs"
        self.file = self.src / "Solvay" / "boiler.pdf"
        self.file.parent.mkdir(parents=True)
        self.file.write_text("invented boiler text\n", encoding="utf-8")

    def _move(self, **kwargs):
        return processed_docs.move_into_processed(self.file, self.src, self.dest, **kwargs)

    def test_same_filesystem_move_is_a_rename(self):
        report = self._move()
        self.assertEqual(report["status"], processed_docs.MOVED)
        self.assertEqual(report["mechanism"], "rename")
        self.assertEqual(report["destination"], str(self.dest / "Solvay" / "boiler.pdf"))
        self.assertFalse(self.file.exists())
        self.assertEqual((self.dest / "Solvay" / "boiler.pdf").read_text(encoding="utf-8"),
                         "invented boiler text\n")

    def test_cross_filesystem_route_copies_verifies_then_unlinks(self):
        """EXDEV from the rename is the intended prod layout: a processed_docs bind mount."""
        real_replace = os.replace
        calls = {"count": 0}

        def _cross_device(src, dst):
            calls["count"] += 1
            if calls["count"] == 1:
                raise OSError(18, "Invalid cross-device link")  # errno EXDEV
            return real_replace(src, dst)

        with patch.object(processed_docs.os, "replace", _cross_device):
            report = self._move()
        self.assertEqual(report["status"], processed_docs.MOVED)
        self.assertEqual(report["mechanism"], "copy_verify_unlink")
        self.assertFalse(self.file.exists())
        moved = self.dest / "Solvay" / "boiler.pdf"
        self.assertEqual(moved.read_text(encoding="utf-8"), "invented boiler text\n")
        # No temp file left behind in the destination folder.
        self.assertEqual([p.name for p in (self.dest / "Solvay").iterdir()], ["boiler.pdf"])

    def test_a_copy_whose_digest_disagrees_loses_the_copy_not_the_source(self):
        """The cross-mount route must never leave a half-written destination or lose the source."""
        real_replace = os.replace

        def _cross_device(src, dst):
            if ".moving-" not in str(dst):
                raise OSError(18, "Invalid cross-device link")
            return real_replace(src, dst)

        def _wrong_digest_for_the_temp(path):
            return "0" * 64 if ".moving-" in str(path) else _real_sha(path)

        with patch.object(processed_docs, "sha256_of", _wrong_digest_for_the_temp), \
                patch.object(processed_docs.os, "replace", _cross_device):
            report = self._move()
        self.assertEqual(report["status"], processed_docs.FAILED)
        self.assertIn("digest", str(report["reason"]))
        self.assertTrue(self.file.exists())
        self.assertEqual(list((self.dest / "Solvay").iterdir()), [])

    def test_a_failed_move_reports_and_leaves_the_source(self):
        with patch.object(processed_docs, "_rename",
                          side_effect=OSError(13, "Permission denied")):
            report = self._move()
        self.assertEqual(report["status"], processed_docs.FAILED)
        self.assertTrue(self.file.exists())
        self.assertFalse((self.dest / "Solvay" / "boiler.pdf").exists())

    def test_moving_twice_is_a_no_op(self):
        first = self._move()
        second = self._move(read_path=Path(first["destination"]))
        self.assertEqual(second["status"], processed_docs.ALREADY_IN_PLACE)
        self.assertEqual(second["destination"], first["destination"])
        self.assertEqual(sorted(p.name for p in (self.dest / "Solvay").iterdir()), ["boiler.pdf"])

    def test_a_name_clash_keeps_both_files(self):
        clash = self.dest / "Solvay" / "boiler.pdf"
        clash.parent.mkdir(parents=True)
        clash.write_text("a different document with the same name\n", encoding="utf-8")
        report = self._move()
        self.assertEqual(report["status"], processed_docs.MOVED)
        self.assertEqual(report["collision"], "collision_sha_suffix")
        digest = report["sha256"]
        self.assertEqual(Path(report["destination"]).name, f"boiler-{digest[:8]}.pdf")
        self.assertEqual(clash.read_text(encoding="utf-8"),
                         "a different document with the same name\n")
        self.assertFalse(self.file.exists())

    def test_missing_source_and_outside_root_are_reported_not_raised(self):
        report = processed_docs.move_into_processed(self.src / "Solvay" / "gone.pdf",
                                                    self.src, self.dest)
        self.assertEqual(report["status"], processed_docs.MISSING_SOURCE)
        outside = self.base / "elsewhere" / "x.pdf"
        outside.parent.mkdir()
        outside.write_text("x", encoding="utf-8")
        report = processed_docs.move_into_processed(outside, self.src, self.dest)
        self.assertEqual(report["status"], processed_docs.OUTSIDE_ROOT)


_real_sha = processed_docs.sha256_of


# ── the schema change ───────────────────────────────────────────────────────

class TestProcessedPathColumnMigrates(unittest.TestCase):
    def test_an_existing_database_gains_the_column(self):
        """The prod database was built before this column existed; init_db must add it.

        The "old" schema is the shipped one with the new column line removed, so this test
        cannot drift from app/state_store.py the way a hand-copied CREATE TABLE would.
        """
        with tempfile.TemporaryDirectory(prefix="grg-migration-") as tmp:
            db = Path(tmp) / "state.db"
            saved = state_store.settings.state_db_path
            try:
                state_store.settings.state_db_path = str(db)
                old_schema = state_store.SCHEMA.replace(
                    "warnings_json TEXT,\n    processed_path TEXT\n", "warnings_json TEXT\n")
                self.assertNotIn("processed_path", old_schema)
                import sqlite3
                connection = sqlite3.connect(str(db))
                connection.executescript(old_schema)
                connection.commit()
                connection.close()

                _run(state_store.init_db())
                self.assertEqual({row[1] for row in _fetch_columns(db, "processed_path")},
                                 {"processed_path"})

                _run(state_store.init_db())  # idempotent
                self.assertEqual({row[1] for row in _fetch_columns(db, "processed_path")},
                                 {"processed_path"})
            finally:
                state_store.settings.state_db_path = saved

    def test_a_write_can_set_and_clear_it(self):
        with tempfile.TemporaryDirectory(prefix="grg-migration-") as tmp:
            db = Path(tmp) / "state.db"
            saved = state_store.settings.state_db_path
            try:
                state_store.settings.state_db_path = str(db)
                _run(state_store.init_db())
                _run(state_store.upsert_document(
                    document_id="d1", path="/data/source_docs/a.txt", source_type="filesystem",
                    company=None, filename="a.txt", original_filename="a.txt", sha256="s",
                    status="ingested", track_id=None, query_ready=True))
                self.assertTrue(_run(state_store.update_document_state(
                    "/data/source_docs/a.txt", processed_path="/data/processed_docs/a.txt")))
                self.assertEqual(_row("/data/source_docs/a.txt")["processed_path"],
                                 "/data/processed_docs/a.txt")
                self.assertEqual(
                    _run(state_store.get_document_by_processed_path(
                        "/data/processed_docs/a.txt"))["document_id"], "d1")
                self.assertTrue(_run(state_store.update_document_state(
                    "/data/source_docs/a.txt", processed_path=None)))
                self.assertIsNone(_row("/data/source_docs/a.txt")["processed_path"])
            finally:
                state_store.settings.state_db_path = saved


def _fetch_columns(db: Path, only: str):
    import sqlite3
    connection = sqlite3.connect(str(db))
    try:
        return [row for row in connection.execute("PRAGMA table_info(documents)")
                if row[1] == only]
    finally:
        connection.close()


# ── the worker: when a file moves, and when it must not ─────────────────────

class _IngestFixture(unittest.TestCase):
    """Real store, real folders, mocked LightRAG; the success path runs for real."""

    PROCESSED = "processed_docs"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="grg-processed-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.src = self.base / "source_docs"
        self.uploads = self.base / "uploads"
        self.dest = self.base / self.PROCESSED
        self.src.mkdir()
        self.uploads.mkdir()
        settings = state_store.settings
        self._saved = (settings.state_db_path, settings.source_docs_dir,
                       settings.uploads_dir, settings.processed_docs_dir,
                       settings.company_qualified_file_source)
        settings.state_db_path = str(self.base / "state.db")
        settings.source_docs_dir = str(self.src)
        settings.uploads_dir = str(self.uploads)
        settings.processed_docs_dir = str(self.dest)
        settings.company_qualified_file_source = False
        _run(state_store.init_db())

        self.client = AsyncMock()
        self.client.post_json = AsyncMock(return_value={"track_id": "track-1"})
        self.client.post_file = AsyncMock(return_value={"track_id": "track-2"})
        self.client.get = AsyncMock(return_value={
            "track_id": "track-1",
            "documents": [{"status": "PROCESSED", "file_path": "boiler.pdf"}],
        })
        self._client_patch = patch.object(worker, "client", self.client)
        self._client_patch.start()
        self.addCleanup(self._client_patch.stop)

    def tearDown(self) -> None:
        settings = state_store.settings
        (settings.state_db_path, settings.source_docs_dir, settings.uploads_dir,
         settings.processed_docs_dir, settings.company_qualified_file_source) = self._saved

    def configure(self, **values) -> None:
        for name, value in values.items():
            setattr(state_store.settings, name, value)

    def write(self, relative: str, text: str = "invented content\n", root: Path | None = None) -> Path:
        path = (root or self.src) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def scan(self) -> None:
        _run(worker.scan_once())

    def ingest_to_success(self, relative: str, text: str = "invented content\n") -> Path:
        path = self.write(relative, text)
        self.scan()   # validate + accept + submit
        _run(worker.poll_track(_row(str(path))))   # PROCESSED -> ingested
        return path

    def processed(self, relative: str) -> Path:
        return self.dest / relative

    def submissions(self) -> list[tuple]:
        calls = list(self.client.post_json.await_args_list) + list(
            self.client.post_file.await_args_list)
        out = []
        for call in calls:
            if call.args[0] == "/documents/text":
                out.append(("text", call.args[1]["file_source"], call.args[1]["text"]))
            else:
                out.append(("upload", call.args[1], (call.kwargs or {}).get("filename")))
        return out


class TestTheMoveHappensOnFinalSuccess(_IngestFixture):
    def test_feature_off_changes_nothing(self):
        self.configure(processed_docs_dir="")
        path = self.ingest_to_success("Solvay/boiler.md")
        row = _row(str(path))
        self.assertEqual(row["status"], "ingested")
        self.assertTrue(path.exists(), "the file stays in the pending folder when the feature is off")
        self.assertIsNone(row["processed_path"])
        self.assertFalse(self.dest.exists())

    def test_success_moves_the_file_and_records_it(self):
        path = self.ingest_to_success("Solvay/Q3/boiler.md")
        row = _row(str(path))
        moved = self.processed("Solvay/Q3/boiler.md")

        self.assertFalse(path.exists())
        self.assertTrue(moved.exists())
        self.assertEqual(moved.read_text(encoding="utf-8"), "invented content\n")
        self.assertEqual(row["path"], str(path), "the row keeps the logical key")
        self.assertEqual(row["processed_path"], str(moved))
        self.assertEqual(row["status"], "ingested")
        self.assertEqual(row["query_ready"], 1)
        self.assertEqual(_worker_meta(row).get("processed_move"), "moved")

    def test_company_attribution_survives_the_move(self):
        path = self.ingest_to_success("Solvay/boiler.md")
        before = _row(str(path))
        self.assertEqual((before["company"], before["company_source"]),
                         ("Solvay", "path_inferred"))
        self.assertEqual(Path(before["processed_path"]).parent, self.dest / "Solvay")

    def test_a_failed_document_stays(self):
        failed = self.write("Solvay/failed.md", "invented failing content\n")
        self.scan()
        self.client.get = AsyncMock(return_value={
            "track_id": "track-1", "documents": [{"status": "FAILED", "file_path": "failed.md"}]})
        _run(worker.poll_track(_row(str(failed))))
        self.assertEqual(_row(str(failed))["status"], "failed")
        self.assertTrue(failed.exists())
        self.assertFalse(self.dest.exists())

    def test_a_duplicate_document_stays(self):
        original = self.write("Northwind/original.md", "the very same bytes\n")
        self.scan()                      # submitted, therefore an active row
        twin = self.write("Contoso/twin.md", "the very same bytes\n")
        self.scan()                      # the duplicate is refused, not moved
        self.assertEqual(_row(str(twin))["status"], "skipped")
        self.assertTrue(twin.exists())

    def test_a_skipped_by_name_file_stays(self):
        manifest = self.write("Contoso/manifest.json", "{}\n")
        self.scan()
        self.assertEqual(_row(str(manifest))["status"], "skipped")
        self.assertTrue(manifest.exists())
        self.assertFalse(self.dest.exists())

    def test_a_failed_move_never_touches_the_ingest(self):
        with patch.object(processed_docs, "_rename", side_effect=OSError(13, "Permission denied")):
            path = self.ingest_to_success("Solvay/boiler.md")
        row = _row(str(path))
        self.assertEqual(row["status"], "ingested")
        self.assertEqual(row["query_ready"], 1)
        self.assertTrue(path.exists())
        self.assertIsNone(row["processed_path"])
        self.assertEqual(_worker_meta(row).get("processed_move"), "failed")

    def test_a_failed_move_does_not_lose_a_known_processed_path(self):
        """A failing move attempt must not drop the pointer to where the file actually is."""
        path = self.ingest_to_success("Solvay/boiler.md")
        moved = self.processed("Solvay/boiler.md")
        relocated = self.processed("Solvay/boiler-archive.md")
        moved.rename(relocated)           # the bytes are elsewhere; the row knows where
        _run(state_store.update_document_state(str(path), processed_path=str(relocated)))
        row = _row(str(path))
        _run(state_store.update_document_state(
            str(path), status="pending", error_code="reindex_requested", query_ready=False,
            track_id=None, warnings_json=_reindex_marker(row)))
        self.scan()                       # re-submitted from the relocated copy
        with patch.object(processed_docs, "_rename", side_effect=OSError(13, "Permission denied")):
            _run(worker.poll_track(_row(str(path))))
        after = _row(str(path))
        self.assertEqual(after["status"], "ingested")
        self.assertEqual(after["processed_path"], str(relocated))
        self.assertTrue(relocated.exists())
        self.assertEqual(_worker_meta(after)["processed_move"], "failed")

    def test_a_destination_clash_keeps_both_and_says_so(self):
        clash = self.processed("Solvay/boiler.md")
        clash.parent.mkdir(parents=True)
        clash.write_text("a different finished document\n", encoding="utf-8")
        path = self.write("Solvay/boiler.md", "brand new document\n")
        self.scan()
        with patch.object(worker, "warn") as warned:
            _run(worker.poll_track(_row(str(path))))

        row = _row(str(path))
        self.assertEqual(row["status"], "ingested")
        moved = Path(str(row["processed_path"]))
        self.assertNotEqual(moved, clash)
        self.assertEqual(clash.read_text(encoding="utf-8"), "a different finished document\n")
        self.assertEqual(moved.read_text(encoding="utf-8"), "brand new document\n")
        self.assertFalse(path.exists())
        warned = " ".join(str(call) for call in warned.call_args_list)
        self.assertIn("kept both", warned)
        self.assertIn(str(path), warned)


class TestTheScanSeesMovedFilesCorrectly(_IngestFixture):
    def test_moved_files_are_not_reingested_and_are_not_flagged_missing(self):
        path = self.ingest_to_success("Solvay/boiler.md")
        submissions_before = len(self.submissions())
        self.scan()
        self.scan()
        row = _row(str(path))
        annotated = _run(state_store.get_documents_by_paths([str(path)]))[0]
        self.assertEqual(row["status"], "ingested")
        self.assertEqual(row["query_ready"], 1)
        self.assertEqual(annotated["readiness_reason"], "ingested",
                         "a row whose file left the scanned folder is not flagged missing")
        self.assertEqual(len(self.submissions()), submissions_before, "no second submit")
        documents = _run(state_store.list_documents())
        self.assertEqual(len(documents), 1, "no duplicate row for the moved file")

    def test_a_processed_folder_nested_in_the_source_folder_is_never_scanned_as_pending(self):
        """The brief allows a subfolder; the scan must not then re-ingest what it moved."""
        self.configure(processed_docs_dir=str(self.src / "processed"))
        path = self.ingest_to_success("Solvay/boiler.md")
        submissions_before = len(self.submissions())
        self.assertTrue((self.src / "processed" / "Solvay" / "boiler.md").exists())
        self.scan()
        self.scan()
        self.assertEqual(len(self.submissions()), submissions_before)
        self.assertEqual(len(_run(state_store.list_documents())), 1)
        self.assertEqual(_row(str(path))["status"], "ingested")

    def test_a_processed_folder_that_contains_the_source_folder_disables_itself(self):
        """A .env typo must not silently stop ingestion."""
        self.configure(processed_docs_dir=str(self.base))
        with patch.object(worker, "warn") as warned:
            path = self.ingest_to_success("Solvay/boiler.md")
        self.assertEqual(_row(str(path))["status"], "ingested")
        self.assertTrue(path.exists(), "nothing moved: the folder is disabled for this scan")
        self.assertIsNone(_row(str(path))["processed_path"])
        self.assertIn("disabled for this scan", " ".join(str(c) for c in warned.call_args_list))
        self.scan()
        self.assertEqual(len(_run(state_store.list_documents())), 1, "pending files still scanned")

    def test_a_file_dropped_into_the_processed_folder_is_not_ingested(self):
        self.processed("Handmade").mkdir(parents=True)
        stray = self.processed("Handmade/stray.md")
        stray.write_text("someone put this here\n", encoding="utf-8")
        with patch.object(worker, "warn") as warned:
            self.scan()
        self.assertEqual(_run(state_store.list_documents()), [])
        self.assertIn("no state row", " ".join(str(call) for call in warned.call_args_list))

    def test_reindex_of_a_moved_document_reads_the_processed_copy(self):
        path = self.ingest_to_success("Solvay/boiler.md", "the first content\n")
        row = _row(str(path))
        _run(state_store.update_document_state(
            str(path), status="pending", error_code="reindex_requested",
            query_ready=False, track_id=None,
            warnings_json=_reindex_marker(row)))

        self.scan()
        submissions = self.submissions()
        self.assertEqual(len(submissions), 2, "the re-submitted document went upstream again")
        door, file_source, text = submissions[-1]
        self.assertEqual(door, "text")
        # The LightRAG-visible name is the LOGICAL path: a move must not change citations.
        self.assertEqual(file_source, str(path))
        # The gateway normalises trailing whitespace before submitting, so compare the payload
        # against the stripped text: what matters here is WHICH file the bytes came from.
        self.assertEqual(text, "the first content")   # read from the processed copy

        moved = self.processed("Solvay/boiler.md")
        after = _row(str(path))
        self.assertEqual(after["processed_path"], str(moved), "still in place, not copied again")
        self.assertEqual(after["company"], "Solvay")
        self.assertTrue(moved.exists())
        self.assertFalse(path.exists())

        # ...and the re-submitted document lands back in the processed folder unchanged.
        _run(worker.poll_track(after))
        final = _row(str(path))
        self.assertEqual((final["status"], final["query_ready"]), ("ingested", 1))
        self.assertEqual(final["processed_path"], str(moved))
        self.assertEqual(_worker_meta(final).get("processed_move"), "already_in_place")
        self.assertEqual(sorted(p.name for p in (self.dest / "Solvay").iterdir()), ["boiler.md"])

    def test_the_upload_door_names_the_document_by_its_logical_name(self):
        """A moved upload goes back up under the name LightRAG already stored for it."""
        stored = self.write("6f2a2b--q3.pdf", "invented pdf bytes\n", root=self.uploads)
        _run(state_store.upsert_document(
            document_id="doc-up", path=str(stored), source_type="upload", company=None,
            filename="6f2a2b--q3.pdf", original_filename="q3.pdf", sha256="pending",
            status="accepted", track_id=None, validation_state="accept", query_ready=False,
            submitted_source="6f2a2b--q3.pdf"))
        # The upload door submits the bytes; poll it to success so the file moves.
        _run(worker.submit_file(stored, "upload", worker.sha256_of(stored)))
        _run(worker.poll_track(_row(str(stored))))
        moved = self.processed("6f2a2b--q3.pdf")
        self.assertTrue(moved.exists())

        row = _row(str(stored))
        _run(state_store.update_document_state(
            str(stored), status="pending", error_code="reindex_requested", query_ready=False,
            track_id=None, warnings_json=_reindex_marker(row)))
        self.client.post_file = AsyncMock(return_value={"track_id": "track-3"})
        self.scan()
        call = self.client.post_file.await_args
        self.assertEqual(call.args[0], "/documents/upload")
        self.assertEqual(call.args[1], str(moved), "read from the processed copy")
        self.assertEqual(call.kwargs["filename"], stored.name, "named as before the move")

    def test_a_content_change_under_the_processed_copy_is_picked_up(self):
        path = self.ingest_to_success("Solvay/boiler.md", "first content\n")
        self.client.post_json = AsyncMock(return_value={"track_id": "track-9"})
        self.processed("Solvay/boiler.md").write_text("edited in place\n", encoding="utf-8")
        self.scan()
        submissions = self.submissions()
        self.assertEqual(submissions[-1][2], "edited in place")
        self.assertEqual(submissions[-1][1], str(path), "and still under the logical name")

    def test_a_row_whose_file_is_back_in_the_pending_folder_is_left_to_the_normal_pass(self):
        path = self.ingest_to_success("Solvay/boiler.md", "first content\n")
        self.write("Solvay/boiler.md", "a brand new file with the same name\n")
        self.scan()
        submissions = self.submissions()
        self.assertEqual(submissions[-1][2], "a brand new file with the same name")
        self.assertEqual(len([s for s in submissions if s[2] == "first content"]), 1,
                         "the processed copy was not submitted a second time in the same scan")


if __name__ == "__main__":
    unittest.main()
