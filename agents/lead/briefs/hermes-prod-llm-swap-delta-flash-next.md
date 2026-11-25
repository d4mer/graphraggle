# Hermes: PRODUCTION LLM swap -> delta / qwen3.8-flash-next

OPERATOR GO given 2026-11-25 ("prod swap. delta/qwen3.8-flash-next"). Production change: snapshot first, rollback ready, stop and report at any unexpected result.
Do nothing beyond this brief.

## What changes
The LLM that LightRAG uses (entity extraction on ingest, query answering, keyword extraction) and any gateway code path that calls the same LLM
moves from sigma `:1234` (`qwen3.8-flash`, Basalt engine) to deltahome:
- URL `http://192.168.1.180:1234/v1`, model id `qwen3.8-flash-next` (FreeToken `ft serve`, TP=2, max_model_len 262144, reasoning-effort capable).
- Embeddings (BGE-M3 on oMLX), reranker (jina-reranker-v3-mlx), and the judge do NOT change. The store is NOT re-ingested; no re-embedding needed.

## Before touching anything
1. Probe from the Thinkpad: `GET http://192.168.1.180:1234/v1/models` lists `qwen3.8-flash-next`; find out whether it needs a bearer key (sigma used `Bearer 1234`; check
   the deltahome note / `ft serve` config, do not guess). One small chat completion works. If reasoning output is returned separately (reasoning_content / think tags),
   record how, because LightRAG and the gateway must not get thinking text in the answer. If it is a problem, set the reasoning effort off/low in the request
   path that supports it and tell me; do not patch our code.
2. Find EVERY place the old LLM is configured: `.env` (LLM_MODEL, LLM_BINDING, LLM_BINDING_HOST, LLM_BINDING_API_KEY, any KEYWORD/query-specific model vars,
   timeouts) and gateway settings that name sigma or `qwen3.8-flash` (grep compose.yml, .env, the gateway container env). List them in the report (key names, no values for keys).
3. Snapshot on-host AND copy to deltahome with sha256 verification: compose.yml, .env, state/ingest.db, lightrag store (or the rollback copy you already hold if unchanged
   and sha-verified since the last snapshot, say which). Record pre-state: container ids/uptimes, documents count (ingested 20), /health 200.
4. Edit .env over ssh with sed/heredoc; NEVER with your file-patch tool for anything containing a key. Never print a key value.

## Swap
Change only the LLM variables. Recreate only what reads them (`docker compose up -d --no-deps lightrag-server rag-gateway-api`; ingest-worker only if it carries
the LLM vars and is running; otherwise leave it and mention it). Confirm /health 200 on LightRAG and gateway, documents count unchanged.

## Verify
- The RAC question via `/api/chat` and via `/v1/chat/completions` (stream): both answer, no thinking text in the answer, no errors in the query log. Counts/booleans in the report.
- Run the 100-probe regression (same driver and judge as the structure-cutover-2 baseline: 86/100 evidence_in_context, p50 ~85 s, p95 ~128 s). Report ok count,
  p50/p95, refusals, hallucination count, errors.
- Do NOT roll back on recall alone: leave the swap in place and report the numbers; I decide with the operator. Roll back immediately only on a functional failure
  (errors, empty/garbled answers, thinking text leaking, health failing, endpoint unreachable).

## Rollback
Restore .env (and compose.yml if touched) from the snapshot, `docker compose up -d --no-deps lightrag-server rag-gateway-api`, verify health and documents count, report.
(No store restore is needed unless an ingest ran against the new LLM; none should.)

## Report (summary file, path to me)
Variables changed (names only), pre/post container ids and uptimes, endpoint probe results (key requirement, reasoning handling), check results, 100-probe numbers vs baseline,
snapshot locations with deltahome sha256, anything surprising. Counts only for corpus data. Update STATUS on line 1 of structure-cutover.md (append safely, never open(p,'w') on the read-modify-write one-liner).
