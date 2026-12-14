# Hermes: turn reranking OFF in production (operator GO 2026-12-14; lifts the 12-05 postponement for this task only)

Why: every production question reranks 70-100 passages / 160-250K tokens on macbookm1 (395-677 s per call on 12-14 per oMLX log), blocking
the LLM and causing "model busy" 409s. Operator: "we can not have a rerank on every request". Latency is not the reason by itself; the
box being blocked is. Settings only, no image/code/store change. Stack2 untouched, nothing else to macbookm1 or sigma.

## Change (prod ~/rag-project/.env only; keep RERANK_BINDING / RERANK_BINDING_HOST / RERANK_MODEL / RERANK_TIMEOUT lines in place so rollback is trivial)
- `RERANK_BY_DEFAULT=False` (LightRAG's own rerank, used by the gateway /query door and any caller that does not set it)
- `BRIDGE_ENABLE_RERANK=false` (OpenWebUI Ollama-bridge path sets enable_rerank explicitly from this)
- `RERANK_ENABLED=false` (gateway's own citation rerank, app/rerank.py)
If a key is absent from .env, add it. Do not touch LLM_*, EMBEDDING_*, the `.env.llm.*` profile files or compose.yml.

## Steps (script files under scratch/prod-rerank-off/, one short command each)
1. Baseline: container ids, health, store counts (44/0), sha256 of .env; backup .env (chmod 600) + off-host copy as usual.
2. Edit .env with a script (tmp + assert exactly these three keys changed/added, no other line differs; record masked diff).
3. Pre-flight, config only: `docker compose config` shows the three values for lightrag-server / gateway-api as expected.
4. Deny window per docs/ops/prod-deploy-deny-window.md; named-service recreate of lightrag-server, gateway-api, ingest-worker (env changed, so
   compose will recreate); restore deny at once and re-verify.
5. Verify, ONE question at a time, nothing parallel, no client time cut: health 200 both; store 44/0; running env shows the three values;
   one question through the OpenWebUI bridge path answered with a Sources block; one through the gateway /query door answered with citations.
   Confirm no rerank call happened: lightrag-server log shows no rerank lines since the recreate (count only).
Rollback: restore the .env backup (cmp), same recreate in a deny window, same verification.

## Deliverable
scratch/prod-rerank-off/REPORT.md (STATUS line 1: APPLIED / ROLLED BACK / STOPPED) + dated section in your run report. Report the two answers'
lengths and source counts, and per-question wall time as plain numbers. Do not run any other queries.
