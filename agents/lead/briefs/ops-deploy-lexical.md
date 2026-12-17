# ops-runner: deploy the lexical (BM25) retrieval leg to production (DRAFT: do NOT start until the lead sends "GO deploy-lexical" in a queue note)

Gate: operator approved writing this brief (2026-12-17); the deploy itself needs the operator's separate GO, relayed by the lead. Evidence: Hermes scratch/lexical-rerun/VERDICT.md (17 of 19 previously failing cells answer, 0 invented specifics; originals 81 -> 93 with 0 regressions on 130 runs).

What changes for users: with the flag on, the Open WebUI bridge fuses a BM25 list over LightRAG's text chunks with the dense candidates (RRF, K=60, cap 20), then generates from the fused chunks plus a bounded knowledge-graph section directly from the LLM. Any lexical failure falls back to today's path. Rollback = flag back to false.
Code: repo master tag `lexical-2` = 0935585 (suite 2119 passed / 2 skipped / 346 subtests). Bundle on sigma: /home/maverick/work/patches/lexical-2.bundle, sha256 2c51fc0bd1ce47270b12782b9339efd2bfe894cec7f2ca95d2acbeb60c12bc58 (verify).

Role-file rules apply (script-file steps, backups first, no secrets printed, no corpus or answer content, one request at a time to macbookm1, stop and ask on any deviation).
Compose rules: service names only, ALWAYS `docker compose up -d --no-deps <service>`, never `--build`, never whole-stack, never touch lightrag-server or open-webui.

## A: build the image from the tag (production untouched)
A1. Copy the bundle to the Thinkpad ~/rag-project/lexical-2.bundle, re-check the sha, `git bundle verify`, clone refs/tags/lexical-2 into ~/rag-project/scratch/lexical-deploy/src, check out the tag (HEAD must be 0935585).
A2. Build `local/rag-gateway:lexical-2` exactly as visible-fail-1 was built (host Dockerfile with the clone as context; NOT ~/rag-project's own tree, never `docker compose build`, never retag an existing tag). Record the image id. Old images stay for rollback.
A3. Without starting it, prove the image has the code: count `BRIDGE_LEXICAL_ENABLED` in /app/app/api.py (expect >= 1; the old tag expect 0) and that /app/app/lexical.py exists. Counts only.

## B: preflight on the host (read-only, nothing changed)
B1. Baseline: container ids and images, gateway and LightRAG health, store counts (47 docs / 0 failed / 278 chunks), sha256 + 600 backups of ~/rag-project/.env and compose.yml, plus the off-host copy as before.
B2. The chunk file the leg reads: `~/rag-project/lightrag_store/kv_store_text_chunks.json` must exist (it is the host side of lightrag-server's `/data/lightrag_store`). Print only its size and the number of top-level entries (expect about 278). Do not print contents.
B3. Compose mount: compare the host compose.yml with the repo compose at the tag (git show lexical-2:compose.yml). The leg needs `./lightrag_store:/app/lightrag_store:ro` on gateway-api AND ingest-worker. If the host file lacks them, add exactly those two lines (read-only mount, same comment style) after backing up, and show the diff. No other compose edit. If the host compose differs in any other way from what you expect, stop and ask.
B4. Env: confirm by script (names only, never values) that the gateway-api container sees LLM_BINDING_HOST, LLM_MODEL and LLM_BINDING_API_KEY (the direct generation route uses them). If any is missing, stop and ask: a missing one silently downgrades to the char-capped LightRAG route.

## C: deploy dark (flag still OFF)
C1. .env: set `GATEWAY_IMAGE_TAG=lexical-2`. Add `BRIDGE_LEXICAL_ENABLED=false`, `LEXICAL_STEMMER=none`, `LEXICAL_PROMPT_VERSION=v2`, `LEXICAL_INCLUDE_KG_CONTEXT=true` explicitly (the rest keep their defaults; docs/05-known-good-config.md lists them). Assert by script that only these keys changed.
C2. `docker compose config` must render `local/rag-gateway:lexical-2` for gateway-api and ingest-worker and show the two read-only mounts; nothing else different.
C3. In-flight guard (no ingest or question running; wait, never cut), then `docker compose up -d --no-deps gateway-api`, then `docker compose up -d --no-deps ingest-worker` (the worker rebuilds the index after each ingest). Nothing else recreated: every other container id identical to the baseline.
C4. Verify: both containers on lexical-2, gateway health 200, LightRAG health 200, store counts unchanged, `/internal/rerank/stats` reachable, embeddings and rerank units on sigma still healthy.

## D: build the index (still flag OFF)
D1. `POST /lexical/rebuild` on the gateway (bearer from the existing key file, never printed; see docs/06-api-reference.md), then `GET /lexical/status`. Expect chunks about 278, documents 47, stemmer none, no error. Counts and flags only.
D2. If the build fails or the counts differ from the store, stop: do not flip the flag.

## E: enable
E1. .env: `BRIDGE_LEXICAL_ENABLED=true` (only this key changes), then `docker compose up -d --no-deps gateway-api`.
E2. Two real questions through the OpenWebUI bridge path (POST /api/chat), taken by script from the existing probe files, one at a time (macbookm1 budget: 2 questions, no client cut). Print only: HTTP status, wall seconds, answer chars, citations count, and from the gateway log line: `lexical_enabled` (expect true), `lexical_candidates`, `fused_pool_size`, `lexical_only_chunks`, `lexical_fallback` (expect null), `lexical_generation_route` (expect `direct`; anything else = stop and report, it means the env did not resolve), `lexical_prompt_version` (expect v2), `lexical_context_chunks_used`, `lexical_context_trimmed`. Never read or print answer text.
E3. If a question falls back or the route is not `direct`, set the flag back to false (rollback below) and report. Do not retry in a loop.

## Rollback (any failure, any doubt)
Set `BRIDGE_LEXICAL_ENABLED=false` in .env and `docker compose up -d --no-deps gateway-api`. For a full rollback restore .env and compose.yml from the backups (cmp), set `GATEWAY_IMAGE_TAG` back to visible-fail-1 for gateway-api and rerank-gpu-1 for ingest-worker as they were, recreate those two services, re-verify health and store counts. Report STATUS ROLLED BACK with the reason.

## Deliverable
~/rag-project/scratch/lexical-deploy/REPORT.md on the Thinkpad (STATUS line 1: APPLIED / APPLIED DARK ONLY / ROLLED BACK / STOPPED), numbers and ids only, plus a pointer in your hand-back note. Include the image id, the index counts, the log fields from E2, and a note on what to watch afterwards: `lexical_fallback` reasons (rate of `generation_declined`), `lexical_generation_route` not `direct`, and `lexical_context_trimmed`.
