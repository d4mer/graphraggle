# Hermes: PRODUCTION deploy of structure-cutover-12 (processed folder) + backfill of the ingested files

Send only after the operator's GO (lead tells you). Production change: snapshot first, rollback ready, stop and report at any unexpected result.
Do this AFTER the stack2 sushi trial has finished and stack2/sushi are released; do not interleave.

Code: tag `structure-cutover-12` = dd16de36571519b7dd043232a4d550c108f43675 (master with worker/processed-folder merged; 1755 tests pass).
Bundle: `~/rag-project/structure-cutover-12.bundle`, sha256 `8168868ab231a6e2d35a853bfde9775527a849d20308f7cb45c1cbf35fec1ee6` (verify; `git bundle verify`; build from the tag only).

## What it does
A file that finishes ingesting moves from `source_docs/` to a sibling `processed_docs/` (same relative path), so `source_docs/` shows only pending / failed / duplicate / needs-a-look files.
`documents.path` stays the logical key; new nullable column `documents.processed_path` (auto-migrated on first start) says where the bytes are. LightRAG-visible names and citations do NOT change.
Feature is OFF unless `PROCESSED_DOCS_DIR=/app/processed_docs` is in .env. Read `docs/03-admin-operations.md` section "Pending and Processed Folders" from the tag first.

## Scope
1. Build `local/rag-gateway:structure-cutover-12` from the tag. Both `rag-gateway-api` and `rag-ingest-worker` move to it (gateway was on -11, worker on -4). lightrag-server, its store, open-webui: untouched
   (use `--no-deps`; confirm lightrag-server and open-webui container ids/uptimes unchanged afterwards).
2. compose: add the `./processed_docs:/app/processed_docs` mount to gateway-api AND ingest-worker (as in the tag's compose.yml; apply only that hunk to the host compose, keep the host's other deviations, mask any keys). `mkdir -p processed_docs` on the host, owner matching source_docs.
3. .env: add `PROCESSED_DOCS_DIR=/app/processed_docs`. Nothing else changes.
4. Backfill the already-ingested documents (21 expected) with `scripts/move_processed.py`.

## Before touching anything
- Snapshot on-host AND deltahome (sha-verified): compose.yml, .env, state/ingest.db, a listing (names, sizes, sha256) of source_docs/ as the file-location rollback manifest. Tag running images `*-pre-cutover12`.
- Pre-state: container ids/uptimes (lightrag-server, gateway, ingest-worker, open-webui), documents count (expect 21 ingested), no rows in flight (validating/accepted/submitted/processing); if any, wait or report. /health 200.
- Never print keys; edit .env/compose over ssh with sed/heredoc, not your patch tool.

## Order
a. Stop ingest-worker. b. Recreate gateway + worker on -12 with the mount and the .env line (`up -d --no-deps rag-gateway-api rag-ingest-worker`; worker stays stopped until backfill is done if you can,
   otherwise stop it again immediately). Confirm the state DB migrated (column `processed_path` exists, row count unchanged, nothing else changed).
c. Backfill DRY RUN in the worker image with the worker stopped: `docker compose run --rm ingest-worker python scripts/move_processed.py`. Counts must match: 21 rows to move, 0 errors. If not, stop and report.
d. `--apply --worker-stopped`; check the manifest `state/move_processed_manifest.json` (copy it to deltahome), source_docs/ now holds only non-ingested files (list names + counts), processed_docs/ holds the 21 with preserved subfolders and matching sha256.
e. Start the worker. Wait one scan cycle: no re-ingest, no duplicate rows, no "missing file" flags, documents count still 21 (+ anything the operator added that is genuinely new).
f. Verify: /health 200 on gateway and LightRAG; a fresh mix-mode query (RAC question) answers with citations naming the same sources as before; `/v1/chat/completions` annotations present; query log clean.
g. One reindex check on ONE document (smallest), request via the usual reindex mechanism: it re-reads from processed_path, ends `ingested`, count unchanged, its answer/citation name unchanged. If reindexing risks the 86/100 recall store, say so and skip it with the reason; stack2 is not needed for this.

## Rollback (any failed check)
Stop worker; move files back using the manifest (reverse of old_path/new_path with sha check) and set `processed_path` back to NULL for those rows (the column can stay; NULL = at path), remove `PROCESSED_DOCS_DIR` from .env, restore compose/.env from snapshot,
retag the `*-pre-cutover12` images, `up -d --no-deps` gateway + worker, restore ingest.db from snapshot if needed. Verify health and count, report.

## Report (summary file, path to me; dated section in structure-cutover.md, .bak first, never open(p,'w') read-modify-write)
Pre/post ids and uptimes (lightrag/open-webui unchanged), image ids, migration confirmation, backfill counts (dry run vs apply), source_docs/ and processed_docs/ counts, check results, reindex result, deltahome sha256s, surprises. Counts only for corpus data.
