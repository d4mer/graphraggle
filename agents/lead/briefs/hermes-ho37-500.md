# Hermes: diagnose the HTTP 500 on probe ho37 (production /query/data) — operator GO 2026-12-15 ("yes, diagnose the ho37 500")

Basis: scratch/order-stability/VERDICT.md: at production config `/query/data` for probe ho37 answers HTTP 500, reproducible, described as a response-validation bug. Question for the operator and the worker: where does the 500 come from (LightRAG image, or our gateway), what exactly fails, and what input property triggers it (so it can be fixed or guarded)? Read-only; nothing in production changes.

Rules: you may read corpus/logs. VERDICT.md carries NO corpus text, no quotes, no values from documents or chunks: exception class names, file paths and line numbers, field names, counts, types, lengths only. A pydantic/validation error message normally prints the offending INPUT VALUE: strip those; if in doubt put it in DETAIL-operator-only.md (0600), never in VERDICT.md. Script files only under ~/rag-project/scratch/ho37-500/, one short command per step, no python3 -c, no chains. No compose, no .env, no restarts, no production change.
LLM load: at most 3 /query/data calls in total (each includes one small keyword-step call on macbookm1), one at a time, no client cut.

## Steps
1. Find the 500 in the logs first (no new call): which container produced it (gateway-api or lightrag-server), the traceback's exception class, the innermost frames (file:line, in LightRAG's /app/lightrag/... or our /app/app/...), and the pydantic model/field that failed if it is a validation error. Search the gateway and LightRAG logs around the time of your order-stability runs for ho37.
2. If the logs don't hold a traceback (or the log level hides it): reproduce with ONE call to the same path as order-stability (same payload), and capture the logs of that moment. Max 3 calls.
3. Property of the trigger: from the failing response/model, characterise what is odd about ho37's retrieval result in abstract terms only: field type mismatch (for example a None where a str is required), an empty/missing field, an oversized or non-UTF8 field, a reference count, an entity or relation with a missing attribute. Compare with a neighbouring probe that returns 200 (one call from the same budget, probe of your choice) for the same property (yes/no). Do not print values.
4. Is it in our gateway (app/...) or in the LightRAG image (/app/lightrag/...)? Does the gateway already catch it (app/scoped_pass.py:252 catches a /query/data 500 and falls back to /query retrieval)? Does the bridge answer path (POST /api/chat) for ho37 work (do NOT call it; infer from code paths, say what you inferred)?
5. State the minimal safe remedy options: fix in our code, guard/catch in our gateway, or only record (LightRAG image, no patch). Name files and functions only.

## Deliverables
- ~/rag-project/scratch/ho37-500/VERDICT.md (STATUS line 1: DIAGNOSED / STOPPED), with exception class, file:line, container, trigger property class, and remedy options. No corpus text, no values.
- ~/rag-project/scratch/ho37-500/DETAIL-operator-only.md (0600) with anything value-bearing.
- Final line of your hand-back: where the 500 lives and the cheapest remedy.
