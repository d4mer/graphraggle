# Hermes: draft a scoped command allowlist (DRAFT ONLY, do not apply)

Operator GO: 2026-12-02 (draft only). Applying it needs a separate operator GO.

## Why
Overnight experiment runs stall on approval prompts (smart mode, 720 s timeout, nobody watching the pane). The Arm A/B lost ~10 h. We want
repetitive, safe experiment commands to stop prompting while anything touching production stays gated.

## Task (read-only, no production or stack2 changes, no load on sigma/macbookm1/deltahome)
Do this without interrupting a running experiment unit; if one is running, it is fine to do this while the watcher waits.
1. Read ~/.hermes/config.yaml (approvals, command_allowlist, security sections only) and Hermes' own docs for how command_allowlist entries
   are matched (pattern names vs literal commands, scope: session/permanent). Quote the matching rules you rely on.
2. From your own recent command history (session records, not corpus content), list the commands that triggered approval prompts in the last
   two weeks, grouped by pattern (e.g. "python3 -c", chained cd && ... ; ..., docker compose up, curl). Counts only, no corpus text, no keys.
3. Propose allowlist entries that cover the safe groups: scripts under ~/rag-project/scratch/ run as `python3 <file>`; `docker compose up -d --no-deps`
   limited to the stack2 services (lightrag-server2, gateway-api2); read-only curl/docker inspect/ps/logs. For each entry say what it
   would auto-allow and what it still blocks.
4. Name what MUST stay gated: anything touching production services (lightrag-server, rag-gateway-api, rag-ingest-worker, open-webui),
   ~/rag-project/.env, source_docs/processed_docs/state/, rm/mv outside scratch/, docker compose without --no-deps, off-host copies.
5. Say whether the allowlist can be scoped tightly enough that "python3 <file>" does not become "run anything" (a script can do anything:
   say what residual risk remains and one mitigation, e.g. only files under scratch/ owned by you).

## Deliverable
~/rag-project/scratch/approval-allowlist/DRAFT.md (STATUS line 1): proposed config.yaml diff as text (do not edit config.yaml), the evidence
counts, residual risks. Add a one-line pointer in your run report. Do not apply anything.
