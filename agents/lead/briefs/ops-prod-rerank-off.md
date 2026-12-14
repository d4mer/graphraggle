# ops-runner: turn production reranking OFF (operator GO 2026-12-14, the rerank-off GO given to Hermes carries to you; Hermes is down)

Follow agents/lead/briefs/hermes-prod-rerank-off.md exactly (same copy is on the Thinkpad at ~/rag-project/docs/ops/hermes-prod-rerank-off.md), with these
adaptations for your seat:
- You work over `ssh maverick@100.64.0.6`; scripts go under ~/rag-project/scratch/prod-rerank-off/ on the Thinkpad; REPORT.md there, STATUS line 1.
- There is NO Hermes deny window for you (step 4's window is Hermes-only). Recreate only the NAMED services lightrag-server, gateway-api,
  ingest-worker with `docker compose up -d lightrag-server gateway-api ingest-worker` from ~/rag-project. Never a whole-stack up.
- Do not touch ~/.hermes/ or any Hermes config. Do not touch stack2, LLM_*/EMBEDDING_* keys, compose.yml, .env.llm.* files.
- Verification: one question at a time, nothing parallel, no client time cut; macbookm1 is a small shared box (see your role file).
  Report lengths/source counts/wall times as numbers only, no quoted content.
- If anything differs from the brief (a key names differently, a service missing), STOP and ask the lead.
