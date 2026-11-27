# worker @ graphraggle — session context

Update time: 2026-11-27 ~11:4xZ. Rewrite this before any compact, restart or session end.

## CURRENT ROW — processed folder — DONE, handed back, **awaiting lead merge**

Row `qitem-20261127104456-63b683275500d83d` (claimed 10:45Z) → handed back ~11:4xZ with
`rig queue handoff --to orch-lead@graphraggle`. Body:
`/home/maverick/work/patches/processed-folder-handback-body.md`.
Branch **`worker/processed-folder`**, worktree **`../graphraggle-processed`** — keep both until the
lead merges, then verify (`merge-base --is-ancestor worker/processed-folder master` **and**
`origin/master`), `git worktree remove ../graphraggle-processed` + `git branch -d`.
Two commits: `3d94368` (code+tests), `caf631b` (docs/compose/Containerfile/install/.gitignore).
Base = local `master` `68c885b`. Patches `/home/maverick/work/patches/processed-folder/000{1,2}-*.patch`;
verified by `git am -3` onto a detached worktree at `origin/master` (`0170b78`) + full suite there,
temp worktree removed.
Suite on the branch: **1755 passed, 2 skipped, 2 warnings, 330 subtests passed in 31.41s**
(base `68c885b`: 1712 / 2 / 327 → +43 tests in `tests/test_processed_folder.py` (34) and
`tests/test_move_processed_script.py` (9)).

### The decision (do not re-litigate if the lead asks for a follow-up)

`documents.path` stays the **logical key forever**; new nullable column
`documents.processed_path` = where the bytes are now. **Writes + the upstream-visible name follow
`path`; byte reads follow `read_path`/`processed_path`.** So LightRAG names, `rag-doc://` labels and
existing citations never change, and no LightRAG-visible path moved (the brief's stop-condition was
never hit).

Built: `app/processed_docs.py` (the one move rule: relative path preserved, collision keeps both with
`<stem>-<sha8><ext>` + log, same-fs `os.replace`, cross-mount copy → fsync → re-hash → rename →
unlink, never raises, `already_in_place` idempotence); `worker.move_processed_file` on the write
that sets `ingested` (after it; a failed move never fails/re-queues the ingest and never clears an
existing `processed_path`; outcome in `warnings_json.worker.processed_move`); `read_path` threaded
through `handle_candidate`/`submit_file`/`mark_duplicate_candidate`; `scan_once` skips the processed
root and `scan_processed_once` (pass 2) maps processed files back to rows (`processed_path`, else
the logical path) for reindex/content-change — it never creates rows, unmapped files are counted +
warned, and a row whose file is also back in pending is left to pass 1; `scan_root_for`,
`configured_processed_root` (a processed dir that is/contains a scanned root disables itself with a
warning; a nested one is excluded from the scan).
`state_store`: `processed_path` in SCHEMA + MIGRATIONS + `update_document_state(processed_path=…)`
+ `get_document_by_processed_path`; deliberately NOT in `upsert_document`.
`config`: `PROCESSED_DOCS_DIR` (default `""` = off). `lightrag_client.post_file(…, filename=None)`.
`scripts/move_processed.py`: dry-run default, `--apply`, exit 2 while rows are in flight unless
`--worker-stopped`, sha before/after gate on the row write, idempotent, manifest
`state/move_processed_manifest.json`, migration statement imported from `state_store.MIGRATIONS`.

### Deviations stated in the hand-back

(1) mount `/app/processed_docs` (host `./processed_docs`), not the brief's `/data/processed_docs`;
also on gateway-api. (2) uploads root covered too, same rule. (3) **Containerfile `COPY scripts
/app/scripts`** — extra, needed so the backfill runs where `documents.path`'s container paths
resolve (`docker compose run --rm ingest-worker python scripts/move_processed.py`). (4) pass 2 also
detects content changes under the processed copy. (5) misconfiguration guards. (6) move outcome on
the row.
One existing test touched: `tests/test_state_store_lifecycle.py`'s `submit_file` spy now accepts +
forwards `read_path`.

### Reported, not fixed

`scripts/install_rag_stack.sh` embeds a **vendored older copy of the gateway app** (its scaffold's
`MIGRATIONS` lacks `submitted_source`/`company_source`) — a fresh install from it would not match
`app/`. Untouched; needs its own row if wanted. The two older ruled-low-priority gaps
(`BRIDGE_SOURCES_ENABLED` on the `gateway_pipeline` backend; `overnight_loop.py:GATEWAY_ENV_WHITELIST`)
stay untouched.

### Hermes owes (live)

Set `PROCESSED_DOCS_DIR=/app/processed_docs` + mount, rebuild image, restart worker; backfill
dry-run then `--apply --worker-stopped` with the worker stopped; acceptance = existing 21 docs'
answers/citations byte-identical, one `force=true` reindex of a moved doc keeps `submitted_source`
+ label, new ingests move on poll success, `processed_move` counts.

## Repo facts

- Local `master` `68c885b` is **6 ahead of `origin/master` `0170b78`** (the lead's brief commits are
  unpushed). Tags newest first: `structure-cutover-11` (`f66ae8f`), `-10` (`31fec4d`).
- Worktrees: 22 incl. main; mine is `../graphraggle-processed`. Worktrees have no venv — run
  `/home/maverick/work/graphraggle/.venv/bin/python -m pytest tests/ -q` from inside and report the
  exact line. Never `git push`.
- Test counts to compare against: base `68c885b` = 1712 / 2 / 327.
- pypdf / python-docx / tiktoken NOT installed (the 2 skips); poppler `pdftotext`, python-pptx installed.
- Discipline reminders that bit this cycle: `patch.object(x,"m")` is a MagicMock → assertions go in
  `call_args_list`, NOT `await_args_list` (empty) unless it's an AsyncMock; don't name a TestCase
  helper method `run` (shadows `TestCase.run`); `os.EXDEV` does not exist — use the `errno` module;
  the gateway strips trailing whitespace from a text submission (`normalize_text_submission_payload`),
  so payload assertions must use the stripped text; a test that spies a real function's signature
  must be updated when the signature grows.

## Next step

Idle: nothing in flight on my side except the branch awaiting merge. After any compaction re-run
`rig whoami --json` and `rig queue list --owned` before concluding anything. If the lead asks for a
follow-up on this feature, start in `../graphraggle-processed` (do not re-derive the coupling
decision above).
