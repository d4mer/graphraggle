# worker: make an LLM/keyword failure VISIBLE on the OpenWebUI bridge instead of a quiet "No relevant context found" at HTTP 200 (operator GO 2026-12-15: "queue the visible-failure row")

Base: branch from current origin/master. Code + tests + docs. No production, no ops, no corpus content (you never read LightRAG output; work from code and synthetic fixtures).

## What happened (evidence, no content)
2026-12-15 04:33-05:42 CET the production answer LLM (qwen4-35b on macbookm1 oMLX) returned HTTP 409 "unavailable after a previous load failure". For ~35 minutes every OpenWebUI bridge answer was the 40-character LightRAG literal `No relevant context found for the query.` at HTTP 200, `reference_count=0`, and nobody noticed. Chain (from gateway logs): keyword step gets 409 x3 -> `keyword_source="fallback"`, `keyword_failure_reasons=["http_error"] x3` -> empty keyword lists -> retrieval has no context -> LightRAG's own chat route (lightrag/api/routers/query_routes.py ~616/~721) returns that literal -> the gateway forwards it as a normal answer. A genuine "nothing relevant in the corpus" and "the LLM is down" look identical to the user.
Not caused by our code, but ours to make visible. NOTE `keyword_failure_reasons=["both_lists_empty"]` on a content-free prompt like "say hello" is NORMAL and must stay silent.

## Requirements
1. In the bridge paths (`answer_ollama_bridge_direct` / `_pipeline` / `_prompt`, app/api.py; also check the streaming path), when the keyword step failed with an INFRASTRUCTURE reason (http_error, timeout, connection error, 409/5xx; see app/keywords.py failure reason enum) on all attempts, OR the answer LLM call itself failed, the user must get an explicit assistant message that says the answer service is unavailable and to retry later (one short fixed sentence, no internals), not the no-context literal and not a silent empty answer. Keep the HTTP/Ollama response shape OpenWebUI accepts (a normal assistant message is fine; do not break streaming framing).
2. A genuine no-context result (keyword step succeeded, retrieval found nothing) keeps today's behaviour. Only infrastructure failure changes. Do not treat `both_lists_empty` / `empty` as a failure.
3. Log: one structured field on the bridge log record (e.g. `llm_unavailable=true`, `failure_stage` = keyword|answer, plus the existing reasons enum). No query text, no answer text, never payload (follow app/observability.py rules). Add it to the documented field list there.
4. Cheap guard against repeat 409 storms is NOT in scope; no retries added; no timeouts added (operator rule: latency is not a concern, never add time caps that halt or fail).
5. The `/query` (gateway door) path: check what it does in the same situation (it has fallback answer fields) and report in the handback what it returns; fix only if it has the same silent-success problem and the fix is small and obviously the same rule, otherwise report.
6. `/query/data` returning 500 on an empty result is inside the LightRAG image (lightrag/api/routers/query_routes.py `QueryDataResponse(**{})`), not our code: do NOT patch it; just state in the handback whether the gateway ever calls `/query/data` and what it would do on that 500.

## Tests and docs
- Unit tests with a fake LightRAG client/transport: keyword step 409 x3 -> visible message + log field; keyword both_lists_empty -> unchanged; answer LLM 5xx -> visible message; genuine no-context after successful keywords -> unchanged literal; streaming and non-streaming variants if both exist.
- Full suite: `.venv/bin/python -m pytest tests/ -q`. Hand back the exact line (current base 1903 passed, 2 skipped, 330 subtests).
- A short entry in docs/08-change-log.md and the bridge section of the docs that describes failure behaviour.
Hand back via queue handoff; I merge and push; the prod deploy is a separate ops step needing the operator's GO.
