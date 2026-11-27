# Worker: move processed source files out of source_docs

Base: branch `worker/processed-folder` from current origin/master (check `git fetch && git rev-list --left-right --count HEAD...origin/master` = `0 0` first). Do not push; hand back for lead review.

## Problem and intent
Operator: on the Thinkpad `source_docs/` fills up with files that are already processed, so you cannot see at a glance what is still waiting. Once a file is fully
processed it must move to a separate folder, so `source_docs/` contains only pending (and attention-needed) files and the processed folder is the record of what is done.
Single user (the operator); keep it simple.

## Defaults I chose (change only with a stated reason)
- New setting `PROCESSED_DOCS_DIR` (alias, default empty = feature OFF, so current behaviour and tests are unchanged until Hermes enables it). Intended prod value: a sibling
  bind mount `./processed_docs:/data/processed_docs` (outside `source_docs`, so the scanner never sees it; if you prefer a subfolder instead, scan_once must exclude it).
- Move trigger: the document reaches final success (status `ingested` / query_ready, i.e. poll_track success). NOT on submit, NOT on failure, duplicate, skipped, or
  needs-attention statuses: those stay in `source_docs/` because they are the "still needs a look" files.
- Preserve the relative path under the root (`source_docs/Solvay/x.pdf` -> `processed_docs/Solvay/x.pdf`) because company attribution is inferred from the path
  (`infer_company_from_path`). Same for the uploads root if it applies; say what you decided for `uploads_dir`.
- Collision at the destination (same name exists): do not overwrite; keep both with a short sha suffix, and log it.
- Move must be atomic (rename on the same filesystem; across mounts copy + fsync + verify sha + unlink) and idempotent. A failed move must never fail or re-queue the ingest: warn and leave the file.

## The real work: path coupling (investigate before coding)
The `documents.path` column in `state/ingest.db`, company attribution, `refresh_company_attribution`, poll_track's file_path guard ("processed without our path"), reindex
requests (`is_reindex_requested`, re-submitting a file), duplicate detection (sha256 across rows), `supersedes_document_id`, and the cleanup/reconcile scripts all use the file path.
Decide and implement how the state row keeps working once the file has moved, e.g. keep `path` as the original logical key and add a `processed_path` (migration-safe, schema change with a
migration for existing DBs), so that:
- scan_once does not re-ingest a moved file (its sha/path row already exists as ingested; confirm no duplicate row or "missing file" flag appears when the source path is gone);
- a reindex request on a moved document still finds the file and re-ingests it from `processed_path`;
- LightRAG's stored file_path / citations (`rag-doc://solvay/...` base URL, source names in answers) do NOT change: answers and citations for existing documents must be byte-identical.
If the cleanest solution would change LightRAG-visible file_path, stop and tell me instead.

## One-time backfill (for Hermes to run, you provide it)
Add a script `scripts/move_processed.py` (dry-run by default, `--apply`) that moves files for rows already `ingested` (the 21 production docs), updates the state row exactly as above,
verifies sha before/after, and prints counts only. Idempotent. It must refuse to run while the worker is mid-submit (or document that the worker must be stopped), and write a manifest (old path, new path, sha) for rollback.

## Tests and docs
Unit tests for: feature off = no change; success moves + row updated; failure/duplicate/skipped stay; collision; move failure doesn't affect ingest; scan_once ignores moved files; reindex from processed_path;
backfill dry-run/apply/idempotent. Full suite `.venv/bin/python -m pytest tests/ -q` must pass. Update docs/02-daily-workflow.md and docs/03-admin-operations.md (where pending vs processed lives), compose.yml (mount, commented
note), .env example, CHANGELOG. Never read corpus content; synthetic fixtures only.

## Hand-back
Branch name, summary of the path-coupling decision and any schema change, test counts, and anything you chose differently from the defaults above.
