# ops-runner: raise the bridge answer budget to 64000 tokens in production, with a small before/after answer capture (operator GO 2026-12-15: "yes, queue the 64000 change")

Basis: scratch/prod-token-budget/REPORT.md. At max_total_tokens 32000 -> 64000 the retrieval evidence recovered 6 of 28 misses (dev19 dev21 dev22 ho03 ho17 ho36) and lost none; 100000 adds nothing. qwen4-35b max_model_len 252000, context at 64000 is ~10 chunks / ~51k tokens. Answer-side latency is unmeasured: this brief measures it. Latency is not a criterion for accepting; errors and quality are.
Role-file rules apply (script files, backups first, no secrets printed, you do not read answers or corpus: scripts write answers to 600 files and print only counts/lengths/timings; stop and ask on any deviation).

## A: find where the number lives (read-only)
A1. `app/config.py` has `BRIDGE_MAX_TOTAL_TOKENS` (default 32000), used only by the Open WebUI bridge payload (`build_ollama_bridge_query_payload`, app/api.py:254). Confirm in prod: the .env value (if set) and the running value in `rag-gateway-api` (`printenv`). Also report what the `/query` door (gateway) sends for max_total_tokens/chunk_top_k and what LightRAG's own default is, but change NOTHING for them. Only `BRIDGE_MAX_TOTAL_TOKENS` changes. `chunk_top_k` stays 20.

## B: BEFORE capture at 32000 (before any change; this uses macbookm1: 8 full answers, one at a time, no client cut)
B1. Questions: the 6 recovered probes + 2 controls that hit at both budgets (pick 2 that were hit in arm A and C, any types). Take the question texts from the existing probe files by script. Send each through the OpenWebUI bridge path used before (`POST /api/chat` on the gateway, as d1_questions.py did), one at a time, no timeout cut.
B2. Per question write to scratch/token-budget-ab/before/<probe>.json (600): the full answer text, the cited sources, the gateway log record id. Print only: probe id, wall seconds, answer chars, citations count, rerank gate status/candidates, context tokens estimate if logged, HTTP status. Do NOT print or read answer text.

## C: the change (backup first)
C1. Backup .env (sha, mode 600, off-host copy as before). Baseline: container ids/images, health, store counts 47/0/278.
C2. .env: set `BRIDGE_MAX_TOTAL_TOKENS=64000` (add the key if absent). Assert by script that exactly this key changed; no LLM_*, RERANK_*, EMBEDDING_*, GATEWAY_IMAGE_TAG touched.
C3. In-flight guard (nothing running, wait never cut), then recreate ONLY `gateway-api` (the only container that reads this key; confirm from A1 and say so). Named service, no whole-stack, no `--build`, no `up -d` without service names. Note the env_file/recreate behaviour you found: do not touch lightrag-server or open-webui.
C4. Verify: running env value 64000 in rag-gateway-api, health 200, the compose image pin still renders rerank-gpu-1.

## D: AFTER capture at 64000
D1. Same 8 questions, same method, into scratch/token-budget-ab/after/<probe>.json. Print the same numbers.
D2. Report numbers: per question before/after wall seconds, answer chars, citations, chunks kept; medians. Plain statement of the extra time per question.

## Rollback
Restore .env from the backup (cmp), recreate gateway-api only. 64000 -> 32000 is one key.

## Deliverable
~/rag-project/scratch/token-budget-ab/REPORT.md on the Thinkpad (STATUS line 1: APPLIED / ROLLED BACK / STOPPED), numbers only. Leave the 16 answer files in place (600): the lead will send them to Hermes to judge.
