# ops-runner: move production embeddings from macbookm1 oMLX to bge-m3 on sigma's GPU (DRAFT: do NOT start until the lead sends "GO deploy-embed" in a queue note)

Gate: (1) operator GO for the production change, relayed by the lead; (2) the prod rerank replay row has reported (no overlapping prod load). Measured basis: scratch/embed-parity/REPORT.md on the Thinkpad (mean chunk cosine 0.9991, min 0.9975; evidence hits today 85, sigma-query-only 86, all-sigma 87; no probe lost). Result means: NO re-embed of any store, old and new vectors can mix.
Why: oMLX serializes requests, so every embedding call stalls the qwen4 LLM on macbookm1. Role-file rules apply (script-file steps, backups first, no secrets printed, no corpus content, stop and ask on any deviation).

## Part A: durable embedding service on sigma (no production)
A1. User unit `rag-embed-bge` modelled on `rag-rerank-bge` (docs/ops/rerank-gpu-runbook.md section 3): `/usr/bin/llama-server --embeddings --pooling cls`, model bge-m3-Q8_0.gguf from the parity run (verify its sha256 against REPORT), `-ngl 99 -c 8192 -b 8192 -ub 8192 -np 1`, port 8084, key file mode 600 (new key, not the rerank key), same GPU pin (`Environment=CUDA_VISIBLE_DEVICES=<2060 UUID>` + `--device CUDA0`), `Restart=always RestartSec=5 Nice=10`, linger already on. Decide with a measurement (not a guess) whether `-np 1` is enough: embeddings for ingest are sequential here.
A2. Verify: enabled+active, kill test restores it, 401 without/with wrong key, vectors are 1024-dim, 2060 only grows (rerank server on 8083 still answers during an embedding call), the two LLM cards unchanged, from the Thinkpad `/health` and one synthetic embedding.

## Part B: pre-flight facts (read-only on prod)
B1. In the running containers (lightrag-server, rag-gateway-api, rag-ingest-worker) list by script the EMBEDDING_* / embedding-related env names (values masked except model/dim/host): binding, host, model, dim, key var, timeout, max-async, token limit. Record which container reads which.
B2. Decide the label: EMBEDDING_MODEL must stay a label that does not change any stored metadata. Check by script whether LightRAG's storage in this image keys anything on the embedding model NAME (workspace/collection suffix, vdb meta). Default: keep `EMBEDDING_MODEL=bge-m3-mlx-fp16` unchanged ONLY IF the model name is not used by the sigma server to pick weights (llama.cpp echoes whatever is sent) and nothing stored depends on it; otherwise report and ask. Do not change dim.
B3. Report any embedding cache keyed on model/host (gateway or LightRAG) so we know whether the switch invalidates anything.

## Part C: production change (backup first)
C1. Baseline + backups of .env and compose.yml (cmp, 600, off-host copy as in the rerank deploy), container ids/images, health, store counts.
C2. .env: change ONLY the embedding host/key (and the label if B2 says so; and the timeout only if B1 shows 60 s is too tight for sigma, which it should not be). Assert by script exactly those keys change; no LLM_*, RERANK_*, .env.llm.* touched.
C3. In-flight guard (no request or ingest running; wait, never cut), recreate ONLY the services that read the changed keys (from B1), named, never whole-stack.

## Part D: verify (macbookm1 budget: 2 questions total, one at a time, no client cut)
D1. health 200, store counts unchanged, running env as intended, no embedding request in the oMLX log after the recreate (count only).
D2. Q1 via the bridge, Q2 via /query: answered with citations; per-question wall time; sigma embedding service log shows the calls (count, tokens, seconds).
D3. Failure behaviour (embeddings have NO fail-open): stop `rag-embed-bge`, make ONE /query/data call: record exactly what happens (error status and time, no hang), then start it again and confirm a call works. Report this plainly: it is the new single point of failure for queries and ingest.
D4. Do NOT run a prod ingest. The next real ingest is the test; note in the report how to verify it (oMLX shows zero embedding lines, sigma shows N).

## Rollback
Restore .env (and compose if touched) from the backups, recreate the same named services; macbookm1 still has bge-m3-mlx-fp16, so this works any time. Leave the sigma unit running. STATUS ROLLED BACK with the reason.

## Deliverable
~/rag-project/scratch/embed-deploy/REPORT.md on the Thinkpad (STATUS line 1: APPLIED / ROLLED BACK / STOPPED) + pointer in your hand-back note.
