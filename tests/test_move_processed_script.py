"""The one-time backfill for rows that were ingested before the processed folder existed.

Why this exists
---------------
The worker moves a file at the moment its row reaches ``ingested``. The 21 production documents
already ingested have no such marker, and the operator's ``source_docs/`` is exactly the pile the
feature was asked for. Hermes runs this script once, so it is the piece that must be careful on
its own: dry-run by default, refuse while the worker may be mid-submit, verify the digest before
and after, update the row only then, and write a manifest so the pass can be undone.

Fixtures are invented text in temp folders and a real SQLite database created by
``app.state_store``. The counts printed are the assertion surface; no corpus, no network.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

_SPEC = importlib.util.spec_from_file_location(
    "move_processed",
    Path(__file__).resolve().parents[1] / "scripts" / "move_processed.py")
mover = importlib.util.module_from_spec(_SPEC)
assert _SPEC and _SPEC.loader
_SPEC.loader.exec_module(mover)

import app.state_store as state_store


def _run(coro):
    import asyncio
    return asyncio.run(coro)


class _Stack(unittest.TestCase):
    """A throwaway stack: source_docs, uploads, processed_docs, and a real state db."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="grg-backfill-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.src = self.base / "source_docs"
        self.uploads = self.base / "uploads"
        self.dest = self.base / "processed_docs"
        self.db = self.base / "state.db"
        self.src.mkdir()
        self.uploads.mkdir()

        saved = (state_store.settings.state_db_path, state_store.settings.source_docs_dir,
                 state_store.settings.uploads_dir)
        state_store.settings.state_db_path = str(self.db)
        state_store.settings.source_docs_dir = str(self.src)
        state_store.settings.uploads_dir = str(self.uploads)
        self.addCleanup(lambda: setattr(state_store.settings, "state_db_path", saved[0]))
        self.addCleanup(lambda: setattr(state_store.settings, "source_docs_dir", saved[1]))
        self.addCleanup(lambda: setattr(state_store.settings, "uploads_dir", saved[2]))
        _run(state_store.init_db())

    def seed(self, relative: str, *, text: str = "invented finished content\n",
             source_type: str = "filesystem", status: str = "ingested",
             root: Path | None = None, company: str | None = None) -> Path:
        path = (root or self.src) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if company is None and source_type == "filesystem" and len(Path(relative).parts) > 1:
            company = Path(relative).parts[0]
        _run(state_store.upsert_document(
            document_id=f"doc-{relative}", path=str(path), source_type=source_type,
            company=company, filename=Path(relative).name,
            original_filename=Path(relative).name,
            sha256=_sha(path),
            status=status, track_id="track-x" if status == "submitted" else None,
            query_ready=status == "ingested",
        ))
        return path

    def args(self, *extra: str) -> list[str]:
        return ["--db", str(self.db), "--source-docs", str(self.src),
                "--uploads", str(self.uploads), "--processed-docs", str(self.dest),
                "--manifest", str(self.base / "manifest.json"), *extra]

    def row(self, path: Path) -> dict | None:
        return _run(state_store.get_document_by_path(str(path)))

    def run_cli(self, argv: list[str]) -> tuple[int, str]:
        """Run the CLI, capturing its counts-only output."""
        import contextlib
        import io
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
            code = mover.main(argv)
        return code, buffer.getvalue()

    def manifest(self) -> dict:
        return json.loads((self.base / "manifest.json").read_text(encoding="utf-8"))


def _sha(path: Path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestDryRunLeavesEverythingAlone(_Stack):
    def test_dry_run_reports_and_moves_nothing(self):
        first = self.seed("Solvay/boiler.md")
        second = self.seed("Northwind/q3.md", text="other invented content\n")
        code, out = self.run_cli(self.args())
        self.assertEqual(code, 0)
        self.assertIn("ingested_rows: 2", out)
        self.assertIn("planned: 2", out)
        self.assertIn("moved: 0", out)
        self.assertIn("dry run: nothing moved", out)
        self.assertTrue(first.exists() and second.exists())
        self.assertFalse(self.dest.exists())
        self.assertIsNone(self.row(first)["processed_path"])

    def test_missing_rows_are_counted_not_moved(self):
        missing = self.seed("Contoso/gone.md")
        missing.unlink()
        self.seed("Solvay/boiler.md")
        code, out = self.run_cli(self.args())
        self.assertEqual(code, 0)
        self.assertIn("missing_source: 1", out)
        self.assertIn("planned: 1", out)
        self.assertEqual(self.row(missing)["processed_path"], None)


class TestApply(_Stack):
    def test_apply_moves_verifies_updates_and_writes_a_manifest(self):
        path = self.seed("Solvay/Q3/boiler.md", text="invented finished content\n")
        before = _sha(path)
        code, out = self.run_cli(self.args("--apply", "--worker-stopped"))
        self.assertEqual(code, 0)
        self.assertIn("moved: 1", out)
        self.assertIn("failed: 0", out)

        moved = self.dest / "Solvay" / "Q3" / "boiler.md"
        self.assertTrue(moved.exists())
        self.assertFalse(path.exists())
        self.assertEqual(_sha(moved), before)

        row = self.row(path)
        self.assertEqual(row["processed_path"], str(moved))
        self.assertEqual(row["path"], str(path), "the logical key is untouched")
        self.assertEqual(row["status"], "ingested")
        self.assertEqual(row["company"], "Solvay")

        manifest = self.manifest()
        self.assertEqual(manifest["processed_docs_dir"], str(self.dest))
        entry = manifest["entries"][0]
        self.assertEqual(entry["old_path"], str(path))
        self.assertEqual(entry["new_path"], str(moved))
        self.assertEqual(entry["sha256"], before)
        self.assertEqual(entry["status"], "moved")

    def test_apply_is_idempotent(self):
        path = self.seed("Solvay/boiler.md")
        self.run_cli(self.args("--apply", "--worker-stopped"))
        first_name = (self.dest / "Solvay" / "boiler.md").name
        code, out = self.run_cli(self.args("--apply", "--worker-stopped"))
        self.assertEqual(code, 0)
        self.assertIn("moved: 0", out)
        self.assertIn("already_moved: 1", out)
        self.assertEqual([p.name for p in (self.dest / "Solvay").iterdir()], [first_name])
        self.assertEqual(self.row(path)["processed_path"], str(self.dest / "Solvay" / "boiler.md"))

    def test_upload_rows_follow_the_same_rule_under_their_own_root(self):
        path = self.seed("6f2a--q3.md", source_type="upload", root=self.uploads, company=None)
        self.run_cli(self.args("--apply", "--worker-stopped"))
        moved = self.dest / "6f2a--q3.md"
        self.assertTrue(moved.exists())
        self.assertEqual(self.row(path)["processed_path"], str(moved))

    def test_a_destination_clash_keeps_both_and_still_records_the_row(self):
        path = self.seed("Solvay/boiler.md", text="the new finished document\n")
        clash = self.dest / "Solvay" / "boiler.md"
        clash.parent.mkdir(parents=True)
        clash.write_text("an unrelated document that was already there\n", encoding="utf-8")
        self.run_cli(self.args("--apply", "--worker-stopped"))
        row = self.row(path)
        self.assertTrue(clash.exists())
        self.assertEqual(clash.read_text(encoding="utf-8"),
                         "an unrelated document that was already there\n")
        self.assertNotEqual(Path(str(row["processed_path"])), clash)
        self.assertTrue(Path(str(row["processed_path"])).exists())

    def test_apply_refuses_while_rows_are_in_flight(self):
        path = self.seed("Solvay/boiler.md")
        self.seed("Contoso/inflight.md", status="submitted")
        code, out = self.run_cli(self.args("--apply"))
        self.assertEqual(code, 2)
        self.assertIn("--worker-stopped", out)
        self.assertTrue(path.exists())
        self.assertFalse(self.dest.exists())
        self.assertIsNone(self.row(path)["processed_path"])

    def test_apply_proceeds_once_the_worker_is_confirmed_stopped(self):
        path = self.seed("Solvay/boiler.md")
        self.seed("Contoso/inflight.md", status="submitted")
        code, out = self.run_cli(self.args("--apply", "--worker-stopped"))
        self.assertEqual(code, 0)
        self.assertTrue((self.dest / "Solvay" / "boiler.md").exists())
        self.assertTrue((self.base / "source_docs" / "Contoso" / "inflight.md").exists(),
                        "the in-flight row's file is not touched: it is not ingested")

    def test_an_older_database_gets_the_column_first(self):
        """The prod database predates the column; the script must not crash on it."""
        path = self.seed("Solvay/boiler.md")
        connection = sqlite3.connect(str(self.db))
        connection.execute("PRAGMA writable_schema=ON")
        connection.commit()
        connection.close()
        # Drop the column the way an older build's database simply never had it: rebuild the
        # table without it, then let the script's ensure_schema put it back.
        connection = sqlite3.connect(str(self.db))
        connection.executescript(
            "ALTER TABLE documents RENAME TO documents_old;\n"
            + state_store.SCHEMA.replace("    processed_path TEXT\n", "")
            .replace("warnings_json TEXT,\n", "warnings_json TEXT\n")
            + "INSERT INTO documents SELECT document_id, path, source_type, company,"
              " company_source, company_source_detail, filename, original_filename,"
              " submitted_source, sha256, status, validation_state, error_stage, error_code,"
              " error_message, error_detail, query_ready, retry_count, track_id, last_error,"
              " created_at, updated_at, content_hash, detected_mime, detected_encoding,"
              " byte_size, page_count, source_uri, supersedes_document_id, ingested_at,"
              " warnings_json FROM documents_old;\n"
              "DROP TABLE documents_old;\n")
        connection.commit()
        columns = {row[1] for row in connection.execute("PRAGMA table_info(documents)")}
        self.assertNotIn("processed_path", columns)
        connection.close()

        code, out = self.run_cli(self.args("--apply", "--worker-stopped"))
        self.assertEqual(code, 0)
        self.assertTrue((self.dest / "Solvay" / "boiler.md").exists())
        self.assertEqual(self.row(path)["processed_path"], str(self.dest / "Solvay" / "boiler.md"))


if __name__ == "__main__":
    unittest.main()
