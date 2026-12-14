# Docs Index

Use this file as the main navigation page for the GraphRAG documentation set.

## Start Here

1. `README.md`: documentation bundle overview
2. `01-quickstart.md`: shortest operator path
3. `11-first-5-minutes-after-reboot.md`: reboot recovery checklist

## Daily Use

1. `02-daily-workflow.md`
2. `07-openwebui-guide.md`
3. `09-operator-cheat-sheet.md`
4. `12-large-pdf-ingestion.md`
5. `13-getting-the-best-answers.md`: how to ask, check and tune questions

## Operations

1. `03-admin-operations.md`
2. `06-api-reference.md`
3. `10-printable-handbook.md`
4. `ops/llm-profiles-runbook.md`: switch the answer LLM (qwen4-35b on macbookm1, the
   primary ↔ sigma qwen3.8-flash) in one command, and the limit that comes with it
5. `ops/rerank-cost-runbook.md`: bound the reranker's per-question cost (the gate at
   `POST /internal/rerank`), the numbers behind it, and what to measure after turning it on
6. `ops/rerank-gpu-runbook.md`: the profile production should actually deploy —
   bge-reranker-v2-m3 on sigma's RTX 2060 SUPER (measured 90 vs jina's 81 vs 87 unreranked),
   the systemd unit, the `.env` checklist, and rollback

## Troubleshooting And History

1. `04-troubleshooting.md`
2. `05-known-good-config.md`
3. `08-change-log.md`

## Validated Facts

Verified on the production Thinkpad (`~/rag-project`) on 2026-10-09; details in
`05-known-good-config.md`.

1. Runtime: **Docker** (`docker compose`) — not podman
2. LightRAG image tag: `ghcr.io/hkuds/lightrag:v1.5.7` (the repo `compose.yml` was reconciled to it on 2026-10-11)
3. Embedding model: `bge-m3-mlx-fp16` (dimension 1024, window 8192 tokens)
4. Reranker model: `jina-reranker-v3-mlx` — configured, but reranking is **off** in
   production, and the measurement case for it is now against it: 81/100 with jina against
   87/100 with no reranking at all. See `ops/rerank-gpu-runbook.md`
5. LLM, embeddings and reranker host: `192.168.1.190:1234` — one oMLX server for all three.
   The reranker's recommended home is now sigma's GPU on `:8083`, same LAN
6. Host ports: gateway `8020`, Open WebUI `3010`, LightRAG `9621`
7. Gateway health: `GET http://localhost:8020/health` — never use LightRAG `pipeline_status`, it hangs
8. `rag-ingest-worker` runs an old pre-packet-18 image; the worker dedupe hardening (`2f74255`) is in the repo but not deployed
9. Text files should ingest through LightRAG `POST /documents/text`
10. Uploads should remain in `uploads/`
11. Ignore `source_docs/__enqueued__`
