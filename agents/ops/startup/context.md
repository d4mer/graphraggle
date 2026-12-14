# Ops seat context

Created 2026-12-14 by the lead (operator request: a second ops seat, pi on sigma with qwen3.8, because
Hermes' OpenRig session on the Thinkpad was down). Current state of the stack the lead last verified:
- Production (Thinkpad ~/rag-project): LLM qwen4-35b on macbookm1 oMLX (profile overlay `.env.llm.${LLM_PROFILE:-qwen4}`,
  host-only `.env.llm.sigma` is the fallback), embeddings bge-m3, rerank jina (being switched OFF, see brief),
  code image structure-cutover-12, store 44 processed / 0 failed.
- Stack2 (~/rag-project/stack2): test stack, currently on llm-fallback-1 gateway image + sigma; restore pending.
- Brief waiting for you: agents/lead/briefs/hermes-prod-rerank-off.md (written for Hermes; the same steps apply
  to you, except there is no Hermes deny window: just recreate the NAMED services lightrag-server, gateway-api,
  ingest-worker). It is already copied to the Thinkpad at ~/rag-project/docs/ops/. Wait for the lead's queue row
  that says GO and names it.
