# Handoff - lead

Last updated: 2026-12-17 (addendum on top of the 2026-10-31 body below, which is stale where it conflicts).

## Delta 2026-12-16/17 (verified: queue rows, Hermes VERDICT files, ops-runner reports, git)
- 2026-12-16 retrieval diagnostics: bridge-equivalent baseline 82/100 (range 82-85); more context (80000/100000) flips nothing; missing evidence is lost at candidate generation -> lexical leg. Keyword nondeterminism ~ +-4 probes; keyword pinning parked.
- LEXICAL (BM25) LEG LIVE IN PROD 2026-12-17 (operator GO; ops-runner row qitem-20261217064723, report ~/rag-project/scratch/lexical-deploy/REPORT.md): image local/rag-gateway:lexical-2 = e59988f0bacd (tag lexical-2 = 0935585, bundle /home/maverick/work/patches/lexical-2.bundle) on gateway-api AND ingest-worker (one GATEWAY_IMAGE_TAG variable); host compose +2 read-only mount lines; index 278 chunks / 47 docs in state/lexical_index.sqlite3; BRIDGE_LEXICAL_ENABLED=true, LEXICAL_STEMMER=none, prompt v2, KG context on, direct generation route. Hermes live check (scratch/lexical-live-check/VERDICT.md): 2 of 2 real answers correct, 0 invented specifics, 0 fallbacks, route direct; chunks_used 10-11, trimmed 9-10 of 20. Rerun gate (scratch/lexical-rerun/VERDICT.md): 17/19 answer, 0 invented. Fast rollback: BRIDGE_LEXICAL_ENABLED=false + `docker compose up -d --no-deps gateway-api`. Open: worker-side index rebuild unproven until the next real ingest; trimming at the 64k budget; split image tags (gateway visible-fail-1 / worker rerank-gpu-1) can no longer be restored in one step.
- IMAGE INGESTION: all worker rows merged, flags OFF, not enabled in prod (IMG-03..09 = GRAG-94..100 Done). IMG-10 (GRAG-101) DONE: sigma user units rag-image-reader :8087 (CPU OCR, python3.12 venv, rapidocr 1.4.4) and rag-image-vlm :8085 (Gemma-3-4B-it Q4_K_M + mmproj on the 2060, guarded start, peak 5503 MiB); runbook docs/ops/image-reader-runbook.md. Known: OCR on synthetic flow diagrams 60% (was 93% on rapidocr 1.2.3); VLM invents more digit groups with better hints (number guard drops them). IMG-11 (GRAG-102) Hermes evaluation on stack2 RUNNING (brief hermes-image-eval.md, cap 60 bridge questions, stack2 ingest on the sigma LLM; keys placed by ops-runner at Thinkpad scratch/image-eval/keys). IMG-12 (GRAG-103) prod rollout needs operator GO + backup + re-ingest of the 6 image documents only.
- Hermes seat: its model runs on sigma (custom:sigma qwen3.8-flash); sigma RAM dips (<1 GB free) stop it ("RAM critical"); nudge with `/retry`. OPERATOR ORDER 2026-12-17: when the image evaluation finishes, switch Hermes' model to qwen3.8-flash-next on deltahome (config ~/.hermes/config.yaml on the Thinkpad, main model + auxiliary slots; Thinkpad route to deltahome and key location still to check; back up first).
- Plane workflow: agents/plane-workflow.md; seats comment + In Review, lead closes. Docling bake-off deferred until prod stable (memory docling-bakeoff-deferred). Standing watch = recurring cron + Monitor re-armed every 30 min.
- Named but not fixed: app/scoped_pass.py generation has the same 65536-char exposure (prod uses COMPANY_SCOPE_ENFORCEMENT=citations, not exposed); include_chunk_content on the streamed request (page-level citations) undecided; test_real_rewrite_skips_without_network order-dependent.

## Delta 2026-12-14 (verified: Thinkpad scratch/rerank-gpu/REPORT.md APPLIED, docker exec env, oMLX log, queue)
- Operator: rerank on every request unusable (jina-v3 on macbookm1: 160-250K tokens, 395-762 s/question, 409 "busy"). Rerank turned OFF in prod, then replaced.
- Master head 220e2a0+. Merged: bounded rerank gate 0f242bc, gate-bge 3778f71 (tag rerank-gpu-1, pushed unrequested; offer to delete), docs fix 682aac5. Suite 1897/2/330.
- Gate: POST /internal/rerank (cap 32, 7500 tok/doc, single-flight, sqlite cache, fail-open, sigmoid for logits). bge-reranker-v2-m3 Q8 on sigma RTX 2060 SUPER via systemd user unit rag-rerank-bge, port 8083 (CUDA_VISIBLE_DEVICES UUID + --device CUDA0; UUID in --device is rejected).
- Offline parity (stack2, 100 probes): no rerank 87, jina bounded 81, bge-768 88, bge-full 90 (differences vs baseline 1-3 probes, not significant).
- PROD DEPLOYED 16:52Z: gateway-api/ingest-worker = local/rag-gateway:rerank-gpu-1, RERANK_BY_DEFAULT/BRIDGE_ENABLE_RERANK true, RERANK_ENABLED false, label bge-reranker-v2-m3-Q8_0, timeouts 120/180. Fail-open proven (sigma stopped: still answered). Rerank hop ~24 s of 66-76 s bridge question; macbookm1 rerank unused. Store 47/0.
- Open hazard: host compose builds gateway from the Thinkpad working tree (no rerank_gate.py): never `--build` there. Worker row queued to pin images in the repo compose.
- Embeddings: oMLX serializes, embedding blocks the LLM. Parity (scratch/embed-parity/REPORT.md): bge-m3 Q8 GGUF on sigma, cosine mean 0.9991, hits 85 / 87 / 86 (today / all-sigma / sigma query only), no re-embed needed. Deploy brief ops-deploy-embed-sigma.md (220e2a0): operator GO given; starts after the prod rerank replay reports (row 182111, brief ops-prod-rerank-replay.md: rerank ON vs OFF on prod store, accept if ON >= OFF-1). Embeddings then have NO fail-open.
- Ops seat ops-runner@graphraggle (pi on sigma, rules + operator GO only; agents/ops/). Hermes still DOWN (Thinkpad OpenRig daemon bound to 127.0.0.1); Hermes restart is operator's call.
- 2026-12-15 DONE in prod: embeddings on sigma (rag-embed-bge :8084, bge-m3 Q8 on the 2060; cosine 0.9991 vs oMLX, no re-embed; NO fail-open, 500 after ~17 s if down; EMBEDDING_TIMEOUT 30 s vs worst batch 19.8 s; chunker timeout 90 s). macbookm1 = LLM only. Host compose pinned: GATEWAY_IMAGE_TAG=rerank-gpu-1 in .env, strict ${...:?} form; repo compose.yml (2ccea4b) has no build block, compose.build.yml for explicit builds. Named prod recreates ALWAYS `up -d --no-deps <service>` (service names; env_file edits mark all services out of date; ingest-worker and open-webui still show Recreate, leave them).
- 2026-12-15 DONE: prod rerank replay (47 docs): OFF 36/99, ON 71/99. Token-budget sweep: 64000 recovers 6 misses (A-only 0); top_k=60 at 64000 = same 77 as 100000, no gain; reranker demoted nothing; the gate scores only 32 of a median 89 merged candidates (cap, arm G not run: operator said skip). BRIDGE_MAX_TOTAL_TOKENS=64000 LIVE (bridge only; /query door still 16 chunks / LightRAG default 30000). Hermes judged 8 answers 32k vs 64k: keep 64000 (6 better, 1 equal, 1 worse; +~55 s/question). Operator declined a 'state the direct answer first' prompt change.
- 2026-12-15 INCIDENT (not ours): macbookm1 qwen4 down ~04:33-05:42 CET while the operator converted weights (added a knowledge n-gram table, Q6 weights unchanged); bridge returned a 40-char 'No relevant context found' at HTTP 200 for ~35 min (LightRAG literal, keyword step 409 -> empty keywords). Open, unqueued: worker row so the bridge fails visibly; /query/data 500 on empty keywords.
- Hermes seat restored 12-14 (daemon `rig daemon start --host 100.64.0.6 --no-kernel`, `rig launch thinkpad-ops ops.hermes --host thinkpad`, then `hermes chat --continue thinkpad-ops-seat -m qwen3.8-flash --in ~/rag-project`; see memory hermes-restart-procedure). Operator: LightRAG :9621 unauthenticated on the LAN, 'leave auth alone for now'.
- 2026-12-15 DONE: visible-failure DEPLOYED (tag visible-fail-1 = b9c5762, local tag + bundle only, tag not pushed): gateway-api a27049939dbf on local/rag-gateway:visible-fail-1, .env GATEWAY_IMAGE_TAG changed only; ingest-worker still on rerank-gpu-1 (takes the new tag at its next restart); one bridge question clean, llm_unavailable count 0. The new message has never been observed (no outage simulation on macbookm1; optional sandbox container test offered by ops-runner, undecided). Recreate-hazard set is ingest-worker + lightrag-server (not open-webui). Open: test_real_rewrite_skips_without_network order-dependent (no row).
- Still open: structure chunker has no size budget; install_rag_stack.sh installs qwen3.6; stack2 not restored to pre-run state.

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
