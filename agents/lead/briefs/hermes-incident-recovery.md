# Hermes: incident recovery (operator GO 2026-11-27): preconditions, backup, verify, recover the batch

Context: root cause of the 15 batch failures = the operator is rolling sushi back on macbookm1 and oMLX (embeddings BGE-M3 + rerank, 192.168.1.190:1234) was unavailable/unloaded during that, so LightRAG's embedding calls
timed out (60 s) and the pipeline halted. The oMLX process is up now (omlx-server running since boot, 401 without key, sushi also still running on :12345). Being "up" is not proof the models answer.
Production is no longer frozen for the steps below only. Every step is bounded by the guards stated; stop and report on anything unexpected.

## 0. Precondition: oMLX really serves embeddings and rerank (read-only)
With the bearer key (never print it): one small `/v1/embeddings` call (bge-m3-mlx-fp16, expect dim 1024, record latency; a cold load may take a minute: wait, do not hammer) and one `/v1/rerank` call (jina-reranker-v3-mlx).
Both must answer 200 within normal latency, twice in a row. If either fails or the model is unloaded, tell me (the operator can reload it) and WAIT. Do not proceed to step 1 writes until this passes.

## 1. Fresh store backup (current 29-doc store has no tar)
Pipeline must be idle (busy=false, nothing pending/processing). Consistent copy of lightrag_store (stop lightrag-server briefly for a cold copy ONLY if a hot tar is not safe; if you stop it, same image/container, `docker start`, verify health, say how long it was down).
On-host ~/rag-project/backups/ AND deltahome, sha256 verified, plus the current state/ingest.db copy. Report sizes/shas.

## 2. Recall-store verification
One mix-mode query (RAC question): answers with citations naming the same sources as before, no errors in the query log. Report booleans/counts.

## 3. Recover the operator batch (only after 0-2 pass)
a. Build the EXPECTED id set from the gateway side first (the 15 batch failed names + the status of each in LightRAG). List LightRAG failed docs with the CORRECT filter (`status_filter: "failed"` per the openapi) and cross-check by name:
   the set you will delete must equal exactly the batch failures that still have a LightRAG failed entry (12 expected). HARD ASSERT `len(ids)==12` and names are a subset of the expected batch names, and that NONE has status processed. If the assertion fails, stop and report; do not delete.
b. Do NOT use a single bulk delete: delete one id at a time (or 3 at a time), checking after each that processed count is still 29 and the doc removed is in the expected set. Abort on the first deviation.
c. Raise the embedding timeout for the retry if that is a config the stack honours (EMBEDDING_TIMEOUT; state what you set and the rollback value) and lower concurrency to 1 for the ingest (the worker/LightRAG max-parallel setting you already know); do not change anything else.
   No verification queries and no other load on oMLX while the batch runs.
d. Resubmit the 15 batch files from source_docs/Solvay/ (the 3 deleted ones have no LightRAG entry, bytes intact), one at a time via the gateway's normal path (reindex of failed rows / fresh ingest as you judge, explain which and why),
   watching each reach `ingested`. Stop and report if two in a row fail; do not retry-storm.
e. When done: restore any timeout/concurrency settings you changed UNLESS I confirm keeping them; documents count (expect 28 originals + 16 batch = 44 ingested, the gateway UAT row reconciled or documented), LightRAG processed count, finished files moved to processed_docs, source_docs holds only what needs a look.
f. Re-run the single mix query check; do NOT run the 100-probe regression in this brief (I will schedule it when the batch is stable).

## Guards (from the error just made)
Any bulk write needs: expected count and name-set asserted from the gateway's own scope BEFORE the call, correct filter field verified against the openapi, a dry-run listing printed, and one-at-a-time execution with a stop condition.

## Report
`scratch/prod-cutover12/RECOVERY-SUMMARY.md` + dated run-log section (.bak first). Counts and names of files only; no corpus content.
