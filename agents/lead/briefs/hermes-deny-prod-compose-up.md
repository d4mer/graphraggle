# Hermes: gate production `docker compose up` (operator GO 2026-12-03)

Context: your APPLIED note found `docker compose up ...` is flagged by no guard, so an `up` that names or recreates a production service runs
unprompted. Operator wants that closed. Style: one short command per step; multi-line content goes into a script under
scratch/approval-allowlist/ first.

## Steps
1. Backup ~/.hermes/config.yaml to scratch/approval-allowlist/config.yaml.pre-deny-<UTC stamp>, record sha256.
2. First find out (docs/source, tools/approval.py) whether Hermes has a rule type that ASKS rather than hard-denies for a custom pattern.
   Prefer ask: production recreates are legitimate on an operator GO, and a hard deny would block those too. Use deny only if ask is not available.
3. Add patterns covering, for the production stack in ~/rag-project:
   - an `up` naming rag-gateway-api, rag-ingest-worker, lightrag-server (but NOT lightrag-server2 - use the anchored pair from your note),
     open-webui;
   - an `up` with no service names at all (recreates the whole prod stack), and the `-f <file>` / `--project-directory` forms you actually use.
   Stack2 (`lightrag-server2 gateway-api2`) must still run unprompted.
4. Verify with `hermes approvals test` (faithful for glob/exact entries): each prod form -> ask/deny; the exact stack2 command -> allow;
   `lightrag-server2` alone -> allow. Execute nothing against docker.
5. If you ended up with hard deny: write in docs/ops/ the one-step procedure for a GO'd prod deploy (temporarily remove the entry, deploy,
   restore it) so future deploy briefs can include it.
Rollback: restore the backup. Deliverable: section "DENY APPLIED" appended to scratch/approval-allowlist/DRAFT.md (diff, verdict table,
backup path+sha, ask-vs-deny finding), STATUS line 1 updated, one-line pointer in your run report.
