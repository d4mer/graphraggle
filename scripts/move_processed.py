#!/usr/bin/env python3
"""One-time backfill: move already-ingested source files into the processed folder.

The worker moves a file the moment its row reaches ``ingested``. Rows that were ingested
before ``PROCESSED_DOCS_DIR`` existed are still sitting in ``source_docs/``, and the operator
is looking at a folder full of finished work. This script does the same thing to those rows,
in one careful pass: dry-run by default, ``--apply`` to do it.

What it does per ``ingested`` row:

- resolves the file (at ``documents.path``, or at ``documents.processed_path`` if a worker
  already moved it), keeps the relative path under that row's root, and moves it with the
  app's own move rule (rename on one filesystem, copy + fsync + verify + unlink across mounts,
  never overwriting a name clash - the collision copy keeps both files)
- re-hashes the destination and compares it with the digest taken before the move; the row is
  only updated when those agree
- writes ``documents.processed_path`` (``documents.path`` is not touched: it is the logical key
  the citation join, company attribution and every operator-facing listing read)
- appends an entry to a manifest (old path, new path, sha) so the pass can be undone by hand

What it refuses to do:

- run while the worker is mid-submit. A row in ``validating``/``accepted``/``submitted``/
  ``processing`` means bytes are in flight; moving their file would take the file out from
  under a submit that has not finished. Stop the worker first
  (``docker compose stop ingest-worker``), then confirm with ``--worker-stopped``.
- move anything without ``--apply``.

Prints counts only. The manifest holds the per-file detail; nothing here reads file contents
beyond their digest.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _path in (str(_REPO_ROOT), str(_REPO_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

# One move rule, shared with the worker rather than reimplemented here: a backfill that
# disagrees with the live code about collisions or cross-mount copies is worse than none.
from app import processed_docs  # noqa: E402
from app.state_store import MIGRATIONS  # noqa: E402

IN_FLIGHT_STATUSES = ("validating", "accepted", "submitted", "processing")
FINAL_SUCCESS = "ingested"

# row status → the bucket the summary counts it under.
PLANNED = "planned"
ALREADY = "already_moved"
MISSING = "missing_source"
PROCESSED_MISSING = "processed_file_missing"
OUTSIDE_ROOT = "outside_root"


def connect(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    return connection


def ensure_schema(connection: sqlite3.Connection) -> bool:
    """Add ``processed_path`` to an older database, using the app's own migration.

    Returns True when the column had to be added. The statement is imported from
    ``app.state_store.MIGRATIONS``, so the script and ``init_db`` cannot drift.
    """
    columns = {row[1] for row in connection.execute("PRAGMA table_info(documents)")}
    if "processed_path" in columns:
        return False
    connection.execute(MIGRATIONS["processed_path"])
    connection.commit()
    return True


def in_flight_counts(connection: sqlite3.Connection) -> dict[str, int]:
    placeholders = ", ".join("?" for _ in IN_FLIGHT_STATUSES)
    counts: dict[str, int] = {}
    for row in connection.execute(
        f"SELECT status, COUNT(*) AS n FROM documents WHERE status IN ({placeholders})"
        " GROUP BY status",
        IN_FLIGHT_STATUSES,
    ):
        counts[str(row["status"])] = int(row["n"])
    return counts


def roots_from(source_docs: str, uploads: str) -> dict[str, Path]:
    return {"filesystem": Path(source_docs), "upload": Path(uploads)}


def iter_ingested_rows(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(connection.execute(
        "SELECT document_id, path, processed_path, source_type, sha256 FROM documents"
        " WHERE status=? ORDER BY path",
        (FINAL_SUCCESS,),
    ))


def plan_rows(rows: list[sqlite3.Row], roots: dict[str, Path]) -> list[dict[str, Any]]:
    """Classify every ingested row without touching the filesystem beyond existence checks."""
    plans: list[dict[str, Any]] = []
    for row in rows:
        plan = {
            "document_id": row["document_id"],
            "source_type": row["source_type"],
            "old_path": row["path"],
            "new_path": None,
            "sha256": row["sha256"],
            "state": PLANNED,
            "reason": None,
        }
        root = roots.get(str(row["source_type"]))
        if root is None:
            plan["state"] = OUTSIDE_ROOT
            plan["reason"] = f"no configured root for source_type={row['source_type']}"
            plans.append(plan)
            continue
        processed_path = row["processed_path"]
        if processed_path and Path(str(processed_path)).exists():
            plan["state"] = ALREADY
            plan["new_path"] = str(processed_path)
            plans.append(plan)
            continue
        if processed_path:
            # The row says the file moved and it is not there. Moving nothing is the only
            # honest answer; the reason belongs in the manifest.
            plan["state"] = PROCESSED_MISSING
            plan["reason"] = f"processed_path {processed_path} does not exist"
            plans.append(plan)
            continue
        logical = Path(str(row["path"]))
        if not logical.exists():
            plan["state"] = MISSING
            plan["reason"] = "no file at documents.path"
            plans.append(plan)
            continue
        plans.append(plan)
    return plans


def _record_manifest(manifest_path: Path, entries: list[dict[str, Any]], processed_root: Path) -> None:
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "processed_docs_dir": str(processed_root),
        "entries": entries,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def apply_plan(connection: sqlite3.Connection, plans: list[dict[str, Any]],
               roots: dict[str, Path], processed_root: Path) -> dict[str, int]:
    """Move the planned files, verify the digest, then update the row. Counts only out."""
    counts: dict[str, int] = {
        "moved": 0, "already_moved": 0, "missing_source": 0, "processed_file_missing": 0,
        "outside_root": 0, "failed": 0, "collision": 0, "sha_verify_failed": 0,
    }
    manifest_entries: list[dict[str, Any]] = []
    for plan in plans:
        if plan["state"] == ALREADY:
            counts["already_moved"] += 1
            continue
        if plan["state"] in (MISSING, PROCESSED_MISSING, OUTSIDE_ROOT):
            counts[plan["state"] if plan["state"] != PROCESSED_MISSING else "processed_file_missing"] += 1
            manifest_entries.append(dict(plan))
            continue
        root = roots[str(plan["source_type"])]
        logical = Path(str(plan["old_path"]))
        report = processed_docs.move_into_processed(logical, root, processed_root)
        entry = dict(plan)
        entry["new_path"] = report["destination"]
        entry["sha256"] = report["sha256"] or plan["sha256"]
        entry["status"] = report["status"]
        entry["reason"] = report["reason"]
        entry["collision"] = report["collision"]
        entry["mechanism"] = report["mechanism"]
        manifest_entries.append(entry)
        if report["collision"] == "collision_sha_suffix":
            counts["collision"] += 1
        if report["status"] not in (processed_docs.MOVED, processed_docs.ALREADY_IN_PLACE):
            counts["failed"] += 1
            print(f"FAILED {logical}: {report['status']}: {report['reason']}", file=sys.stderr)
            continue
        # Verify before/after at the destination, then record. A digest that disagrees means
        # the row must NOT point at the copy, so the row stays as it was.
        try:
            after = processed_docs.sha256_of(Path(str(report["destination"])))
        except OSError as exc:
            counts["sha_verify_failed"] += 1
            print(f"VERIFY FAILED {report['destination']}: {exc}", file=sys.stderr)
            continue
        if report["sha256"] is not None and after != report["sha256"]:
            counts["sha_verify_failed"] += 1
            print(f"VERIFY FAILED {report['destination']}: digest changed", file=sys.stderr)
            continue
        connection.execute(
            "UPDATE documents SET processed_path=?, updated_at=datetime('now')"
            " WHERE document_id=?",
            (str(report["destination"]), plan["document_id"]),
        )
        connection.commit()
        counts["moved" if report["status"] == processed_docs.MOVED else "already_moved"] += 1
    return counts, manifest_entries


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true",
                        help="actually move files (default is a dry run that prints counts)")
    parser.add_argument("--worker-stopped", action="store_true",
                        help="confirm the ingest worker is stopped; required when rows are in flight")
    parser.add_argument("--db", help="state db path (default: STATE_DB_PATH)")
    parser.add_argument("--source-docs", help="source docs root (default: SOURCE_DOCS_DIR)")
    parser.add_argument("--uploads", help="uploads root (default: UPLOADS_DIR)")
    parser.add_argument("--processed-docs", help="processed folder (default: PROCESSED_DOCS_DIR)")
    parser.add_argument("--manifest", help="manifest path (default: <state dir>/move_processed_manifest.json)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    from app.config import settings  # imported here: the module stays importable without a .env

    db_path = Path(args.db or settings.state_db_path)
    processed_root = processed_docs.processed_root(args.processed_docs if args.processed_docs
                                                   is not None else settings.processed_docs_dir)
    roots = roots_from(args.source_docs or settings.source_docs_dir,
                       args.uploads or settings.uploads_dir)

    if processed_root is None:
        print("PROCESSED_DOCS_DIR is empty: the feature is off. Pass --processed-docs or set it"
              " in .env and restart the gateway.", file=sys.stderr)
        return 3
    if not db_path.exists():
        print(f"state database not found: {db_path}", file=sys.stderr)
        return 3

    connection = connect(db_path)
    try:
        if ensure_schema(connection):
            print("added the documents.processed_path column (app migration)")
        in_flight = in_flight_counts(connection)
        if in_flight and not args.worker_stopped:
            print("ingest worker may be mid-submit; these rows are in flight:", file=sys.stderr)
            for status, count in sorted(in_flight.items()):
                print(f"  {status}: {count}", file=sys.stderr)
            print("stop it (docker compose stop ingest-worker) and re-run with --worker-stopped",
                  file=sys.stderr)
            return 2

        plans = plan_rows(iter_ingested_rows(connection), roots)
        summary = {
            "ingested_rows": len(plans),
            "planned": sum(1 for plan in plans if plan["state"] == PLANNED),
            "already_moved": sum(1 for plan in plans if plan["state"] == ALREADY),
            "missing_source": sum(1 for plan in plans if plan["state"] == MISSING),
            "processed_file_missing": sum(1 for plan in plans if plan["state"] == PROCESSED_MISSING),
            "outside_root": sum(1 for plan in plans if plan["state"] == OUTSIDE_ROOT),
            "moved": 0,
            "failed": 0,
            "collision": 0,
            "sha_verify_failed": 0,
            "in_flight_rows": sum(in_flight.values()),
        }
        manifest_entries: list[dict[str, Any]] = []
        if args.apply:
            counts, manifest_entries = apply_plan(connection, plans, roots, processed_root)
            summary.update(counts)
            manifest_path = Path(args.manifest) if args.manifest else (
                db_path.parent / "move_processed_manifest.json")
            _record_manifest(manifest_path, manifest_entries, processed_root)
            summary["manifest"] = str(manifest_path)
        for key in sorted(summary):
            print(f"{key}: {summary[key]}")
        if not args.apply:
            print("dry run: nothing moved; re-run with --apply")
        return 0
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
