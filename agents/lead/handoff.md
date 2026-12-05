# Handoff - lead

Last updated: 2026-11-28 (addendum on top of the 2026-10-31 body below, which is stale where it conflicts).

## Delta since 2026-10-31 (verified 2026-11-28 from git log + Hermes report)
- Prod = structure-cutover-12 (processed folder: finished files leave source_docs/, row keeps logical path). Store 44 processed / 0 failed in LightRAG;
  gateway 43 ingested + 1 documented failed (UAT row, healthy in LightRAG, do not force-resubmit).
- 2026-11-25 LLM swap to delta qwen3.8-flash-next ROLLED BACK (ft serve lacks response_format). Prod LLM stays sigma qwen3.8-flash.
- 2026-11-27 sushi trial on stack2 aborted (too slow, p50 ~7 min); macbookm1 sushi deployment reversed, omlx primary again (Prism decisions/).
- 2026-11-27 incident recovery done (backup prod-store-20261127T160735Z + deltahome, 12 failed batch entries cleared, 15/15 resubmitted).
- 2026-12-03 CLOSED: stack2 LLM A/B (Hermes scratch/llm-compare/SUMMARY.md). Sigma flash-next stays prod LLM: regress 85 vs 81, better tails.
  qwen3.6-35b@macbookm1 ~2% list-shaped keyword payloads -> empty keywords; same host as prod embed+rerank (correlated failure). Operator
  wants it as a sigma-outage FALLBACK: briefs/worker-llm-fallback-macbookm1.md (app/keywords.py issue-08 already handles this shape on the
  Ollama bridge; worker finds the bypass).
- 2026-12-02/03 Hermes approvals: allowlist live (heredoc key, exact stack2 compose, python3 scratch glob; hot-syncs, no restart). `compose up`
  of prod services was never gated; briefs/hermes-deny-prod-compose-up.md closes it. Write Hermes briefs as script-file steps.
- 2026-12-03 DENY live: approvals.deny 22 globs hard-block prod `docker compose up` (Hermes has no ASK rule type). EVERY prod deploy brief
  must include the lift window from Thinkpad docs/ops/prod-deploy-deny-window.md (snapshot+unset, deploy, restore from
  scratch/approval-allowlist/deny.rules.json, re-verify). Known open form: `docker compose -f <file> up -d` with no service names.
  Globs also deny commands that merely mention `up ... <prod-service>`; Hermes edits the ruleset via files, not inline text.
- 2026-12-04 OPERATOR: qwen4-35b (macbookm1 oMLX) replaces qwen3.6-35b and is to be the PRIMARY LLM; sigma becomes the fallback.
  Pending: Hermes stack2 validation (brief hermes-stack2-fallback-validate.md, amendment 12-04: fixed scorer, S-gw / F-gw / F-raw).
  After it passes: worker flips the profile default (primary = qwen4, fallback = sigma) + runbook/docs; prod deploy is a separate GO
  with the deny lift window. Risk: macbookm1 then carries LLM + embed + rerank (single host for the whole query path).
- 2026-12-04 OPERATOR GO: PROD LLM -> qwen4-35b NOW, regardless of the validation (briefs/hermes-prod-llm-qwen4.md: .env LLM keys
  only, deny window, recreate lightrag-server/rag-gateway-api/ingest-worker). Latency is never a criterion (memory).
- 2026-12-04 DONE: prod on qwen4-35b (scratch/prod-qwen4/REPORT.md APPLIED) + profile overlay deployed (scratch/prod-profiles/REPORT.md
  APPLIED; master 119f75e; `LLM_PROFILE=sigma docker compose up -d` = fallback, host-local .env.llm.sigma). Prod gateway still
  structure-cutover-12 (keyword-supply-at-every-door code NOT deployed). Stack2 S-gw (sigma, new code, gateway door): 91/100.
  ON HOLD (operator): stack2 F arms; nothing to macbookm1 beyond normal prod use until the operator finishes deprecating
  multilingual-e5 on macbookm1 (not ours; 11 calls/day from macbookm1 itself) and says continue. Re-plan qwen4 measurement as a small
  sequential sample or none (memory macbookm1-limited-capacity). Stack2 still on llm-fallback-1 image + sigma; restore pending.
  Open ideas for operator: EMBEDDING timeout 60 s fails under load; oMLX 409 "busy" -> gateway retry? Watcher: agents/lead/hermes-watch.sh.
- 2026-12-05 POSTPONED BY OPERATOR until further notice. F-gw20 chain (20-probe qwen4 sample, brief re-plan 12-05) was killed by the
  lead while still in its wait, before any switch; stack2 left on llm-fallback-1 image + sigma (restore pending). Prod unchanged on
  qwen4-35b with the profile overlay. Hermes told to stand by. Resume = re-arm F-gw20 (scripts staged in scratch/fallback-validate/).
- (superseded) PENDING: Hermes stack2 LLM A/B (briefs/hermes-stack2-llm-compare.md, qwen3.6-35b macbookm1 vs flash-next sigma). Hermes ran only response_format probes,
  was told STOP, and is standing by for the operator's go. Nothing running; prod untouched.
- master == origin/master at session start (0 0).

Last updated: 2026-10-31 (structure-cutover-2 LIVE; PPTX ingested; both backups off-host). Replaces the 2026-10-14 handoff.

## Goal
Run GraphRAG in production for the Solvay corpus. Lead delegates code to dev-worker@graphraggle, prod ops to Hermes
(ops-hermes@thinkpad-ops, `rig send --host thinkpad`). RULE: only Hermes reads corpus/LightRAG content (memory
corpus-data-access-hermes-only); dev-worker may read SOURCE transcripts in /home/maverick/work/solvay-src for probes only.
Hermes cannot message lead: it writes ~/rag-project/docs/ops/runs/structure-cutover.md (STATUS on line 1); lead reads it over ssh.

## State (verified 2026-10-30/31)
- Production runs the structure-ingested store, code = tag `structure-cutover-2` on 0047a69 (image local/rag-gateway:structure-cutover-2 = b2647c2579cf).
- Chunking: app/structure_chunker.py (our code decides every cut; delimiter + LightRAG split_by_character_only; no size budget,
  ceiling 7500 tokens for the BGE-M3 8192 window; merge floor 150; turns/headings/tables/lists rules). TRANSCRIPT_PREP_ENABLED false.
- Prod .env: BGE-M3 (bge-m3-mlx-fp16, dim 1024), STRUCTURE_CHUNKING_ENABLED/WORKER_PDF/DOCX_EXTRACT true,
  RELATED_CHUNK_NUMBER=1 (rerank cap, operator option B), RERANK_TIMEOUT=600. Rerank = jina-reranker-v3-mlx on oMLX (macbookm1).
- Store: 11 documents (10 original + Solvay_OPR_ECCFlatfiles_v2.pptx), 135 chunks, 1,483 entities, 1,867 relations. Staged set fully ingested.
- Recall (100 probes, evidence_in_context): 86/100 after cutover and unchanged after the PPTX (zero flips). Validated build uncapped was 91/100;
  the -5 is the R=1 depth cost on unseen held-out probes. Legacy production before cutover was 85. p50 ~85 s, p95 ~128 s.
- Backups, all verified bad=0 and also on deltahome: pre-cutover-20261030T075612Z (~/backups/graphraggle-cutover-...),
  pre-pptx-20261030T184549Z (~/backups/graphraggle-pptx-...), timeout-pre-20261030T155212Z (local only).
- Stray containers on the Thinkpad: lightrag-server2 (stack2, used for the A/B), rag-gateway-api2 (old rc2). Stack2 was stopped after the R=3 arm.

## Open / next
1. Stack2 R=5 arm (RELATED_CHUNK_NUMBER=5, RERANK_TIMEOUT=900) is QUEUED, needs operator GO. R=3 gave 29/34 held-out at p50 ~244 s, too slow.
2. Next-GO candidates from Hermes (operator decides): EMBEDDING_TIMEOUT raise; image patch so RERANK_TIMEOUT>300 is honoured
   (aiohttp ClientTimeout); the R=5 arm. Possible recovery of the 5 lost probes needs faster reranking, not just a bigger R.
3. The heading fix (f7051e6, 13 all-caps lines in the S/4 PDF) was NOT deployed; ship only after its own validation.
4. Sigma (:1234) is a single-request server shared with Hermes and other consumers; contention explains outlier latencies. Engine
   switched Strata -> Basalt on 2026-10-30. Do not use a sigma "quiet gate" (self-referential).
5. New documents need sourcing; any ingest goes through a Hermes brief (see agents/lead/briefs/hermes-pptx-ingest.md as the pattern:
   snapshot, scratch dry-run, ingest, verify counts, 100-probe regression).
6. Housekeeping: OpenWebUI key rotation, GRAG-42 oMLX memory policy, leftover GSK-quoting files on Thinkpad, deltahome cleanup candidates
   (listed in the report, operator call), reconcile.py root-owned-DB fix is in the Thinkpad scratch copy only.

## Repo hygiene (HARD RULE, operator 2026-10-14)
- Lead works ONLY on `master` in /home/maverick/work/graphraggle. First action each session and before any brief:
  `git fetch && git rev-list --left-right --count HEAD...origin/master`. Master is currently AHEAD of origin by this session's brief commits
  (unpushed; push needs operator authorization). git status should show only rig scaffolding.
- Worker briefs name the base: branch from current origin/master. Briefs and handoffs are committed the same day.
- Commit code only after the full suite passes (`.venv/bin/python -m pytest tests/ -q`); docs-only commits do not need it.
- Never push or change production without the operator; Hermes executes production changes only on an explicit GO.

## Access notes
Knowledge base: Prism MCP (mcp__prism__*, on sigma http://192.168.1.195:3800/mcp); the old `understory` instance was stopped on 2026-10-29 and must not be used (all its docs are renamed `prism-*` in the bundle). Update Prism at every milestone: current page /projects/graphraggle/structure-cutover-2-live-2026-10-31.md. Plane: ssh macbookm1.local, tokens in
~/plane-selfhost/plane-mcp/agent-tokens.env, project bfd4e9a9-1ffb-4813-88f8-e44fc3ddd354. Hermes approval dialogs appear only in its
tmux pane (memory hermes-approval-dialogs).
