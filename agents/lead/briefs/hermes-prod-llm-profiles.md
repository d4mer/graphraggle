# Hermes: deploy the LLM profile switch to production (operator GO 2026-12-04)

Do this AFTER hermes-prod-llm-qwen4.md is finished (REPORT.md STATUS APPLIED). Production stays on qwen4-35b; this adds the one-command
sigma fallback and makes a plain recreate always land on qwen4. Repo master 119f75e. Compose/env only: no image change, prod gateway
stays local/rag-gateway:structure-cutover-12, store untouched. Latency is irrelevant; no time caps.

Files copied next to this brief in ~/rag-project/docs/ops/: `env.llm.qwen4` (= repo `.env.llm.qwen4`, sets LLM_MODEL + LLM_BINDING_HOST
only) and `llm-profiles-runbook.md` (the procedure and deploy checklist; follow it where it is more specific than this brief).

## Steps (script files under scratch/prod-profiles/, one short command each)
1. Backup prod compose.yml and .env (sha256, chmod 600 for .env).
2. Prod compose.yml: for lightrag-server, gateway-api (rag-gateway-api) and ingest-worker only, make env_file the two entries
   `.env` then `.env.llm.${LLM_PROFILE:-qwen4}` (in that order). Change nothing else (keep the host's image pins). Record the diff.
3. Install `~/rag-project/.env.llm.qwen4` from docs/ops/env.llm.qwen4 (cmp after copy). Create `~/rag-project/.env.llm.sigma`, chmod
   600, with exactly LLM_MODEL=qwen3.8-flash, LLM_BINDING_HOST=http://192.168.1.195:1234/v1 and LLM_BINDING_API_KEY = the sigma key
   from your pre-qwen4 .env backup (scratch/prod-qwen4/env.pre-qwen4-*). Never print the key.
4. Pre-flight, config only: `docker compose config` shows qwen4-35b / 192.168.1.190 for all three services; with LLM_PROFILE=sigma it
   shows qwen3.8-flash / 192.168.1.195. Embeddings/rerank unchanged in both. Stop on any mismatch.
5. Deny window per docs/ops/prod-deploy-deny-window.md; named-service recreate of the three services (if compose says up-to-date,
   fine); restore deny at once and re-verify.
6. Verify: health 200, running env qwen4-35b, one question through the OpenWebUI bridge path answered with citations, store 44/0.
   Do NOT switch production to sigma to test it; the config render in step 4 is the test.
Rollback: restore compose.yml + .env backups (cmp), remove the two profile files, same recreate in a deny window.

## Deliverable
scratch/prod-profiles/REPORT.md (STATUS line 1: APPLIED / ROLLED BACK / STOPPED) + dated section in your run report.
