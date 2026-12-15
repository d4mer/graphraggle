# ops-runner: deploy the bridge visible-failure change to production (operator GO 2026-12-15: "yes, queue the visible-failure deploy")

What changes for users: when the answer LLM or the keyword step is down, the Open WebUI bridge now says "The answer service is unavailable right now, so this question was not answered. Please try again in a few minutes." instead of the silent "No relevant context found for the query." Code: repo master b9c5762 = local tag `visible-fail-1` (suite 1923/2/346). Gateway code only; no .env behaviour keys, no config changes.
Role-file rules apply (script-file steps, backups first, no secrets printed, no corpus or answer content, one request at a time to macbookm1, stop and ask on any deviation).
Compose rules: service names only, ALWAYS `docker compose up -d --no-deps <service>`, never `--build`, never whole-stack.

## A: build the image from the tag (nothing in production touched yet)
A1. Bundle on sigma: /home/maverick/work/patches/visible-fail-1.bundle, sha256 0107b7af071b6ec5cd237d70d9cafdaeaab9189477dbf0bd277f2472e3d188d0 (verify). Copy it to the Thinkpad ~/rag-project/visible-fail-1.bundle and re-check the sha there. `git bundle verify`, then clone ref refs/tags/visible-fail-1 into ~/rag-project/scratch/visible-fail/src and check the tag out (HEAD must be b9c5762).
A2. Build `local/rag-gateway:visible-fail-1` the same way the rerank-gpu-1 image was built: host Dockerfile (~/rag-project/Dockerfile) with the clone as context. NOT in ~/rag-project's own tree as context, never `docker compose build`, never retag :latest / rerank-gpu-1 / structure-cutover-12. Record the image id. All older images stay for rollback.
A3. Prove the image has the change without starting it: run a throwaway `docker run --rm --entrypoint` command (or `docker create` + `docker cp`, whichever the host allows) that counts the string `answer service is unavailable` in /app/app/api.py (expect >= 1) and in the image the old tag (expect 0). Print counts only.

## B: change (backup first; restarts one service)
B1. Baseline + backup: container ids and images, health, store counts (47 / 0 / 278 expected), sha256 + 600 backup of ~/rag-project/.env and compose.yml, plus the off-host copy as before.
B2. .env: set `GATEWAY_IMAGE_TAG=visible-fail-1` (the key exists, value rerank-gpu-1). Assert by script that exactly this one key changed.
B3. Pre-flight: `docker compose config` must render `image: local/rag-gateway:visible-fail-1` for gateway-api and ingest-worker, and nothing else different. compose.yml itself is NOT edited.
B4. In-flight guard (nothing running; wait, never cut), then `docker compose up -d --no-deps gateway-api` ONLY. ingest-worker deliberately stays on rerank-gpu-1 for now (no ingest is running; it picks up the new tag at its next planned restart); do not touch lightrag-server, open-webui, stack2.
B5. Verify: gateway-api container image = visible-fail-1 (tag + id), every other container id identical to the baseline, gateway health 200, LightRAG health 200, store counts unchanged, `/internal/rerank/stats` reachable.

## C: one real question (macbookm1 budget: 1 question total, no client cut)
C1. One question through the OpenWebUI bridge path (POST /api/chat on the gateway, as before), any single probe question from the existing probe files, taken by script. Expect a normal answer with sources. Print only: HTTP status, wall seconds, answer chars, citations count, and from the gateway log line: `llm_unavailable` (expect false), `failure_stage` (expect null), `keyword_source`. Do not read or print answer text.
C2. Count in the gateway log since the restart: lines with `"llm_unavailable": true` (expect 0).
Do NOT simulate an outage on macbookm1 (no stopping or loading models there).

## Rollback (any failure, any doubt)
Restore .env from the backup (cmp), then `docker compose up -d --no-deps gateway-api`; the old image is still on the host. Re-verify health and store. Report STATUS ROLLED BACK with the reason.

## Deliverable
~/rag-project/scratch/visible-fail/REPORT.md on the Thinkpad (STATUS line 1: APPLIED / ROLLED BACK / STOPPED), numbers and ids only, plus a short pointer in your hand-back note. Mention in it that ingest-worker still runs rerank-gpu-1 and the compose "Recreate" hazard on ingest-worker/open-webui is unchanged.
