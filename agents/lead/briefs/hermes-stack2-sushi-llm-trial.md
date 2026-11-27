# Hermes: stack2 trial of sushi (flash-next-sushi) as the LightRAG LLM

Operator GO 2026-11-27 for a STACK2-ONLY trial. Production stays untouched (sigma qwen3.8-flash); confirm prod diff is EMPTY at the end.
Background: ft serve rejected response_format and the prod swap rolled back; your probe showed sushi (macbookm1, `http://192.168.1.190:12345/v1`, model `flash-next-sushi`,
bearer key from the runbook, never print it) enforces json_object/json_schema. Open questions this trial answers: M1 Max prefill on big contexts, the single slot, and recall.

## Precondition (coding agents share this endpoint, total_slots=1)
Ask the operator is NOT needed: I will tell the operator. Before starting, check sushi /metrics (or equivalent) shows idle; if busy, wait/retry and say so in the report.
Stop immediately and report if sushi becomes unresponsive for other users (agent traffic is the endpoint's primary job).

## Setup (stack2 only)
1. Snapshot stack2 .env/compose and its store (on-host; deltahome copy not required for a scratch stack). Stack2 = lightrag-server2 + gateway-api2 at the
   same code/tag as production (structure-cutover-11 for the gateway) and a store equal to production's (21 docs); if stack2's store differs from prod's, say how and use it as is.
2. Set ONLY the LLM vars on stack2: LLM_BINDING_HOST=http://192.168.1.190:12345/v1, LLM_MODEL=flash-next-sushi, LLM_BINDING_API_KEY (via sed/heredoc over ssh, never the patch tool),
   LLM_MODEL_MAX_ASYNC=1 (single slot), LLM_TIMEOUT raised to cover long prefills (use 900 and tell me; note the aiohttp ClientTimeout issue from earlier if >300 is not honoured).
   Embeddings, rerank, judge unchanged. Keep RELATED_CHUNK_NUMBER=1 as in prod.

## Checks, in order (stop at the first failure and report)
a. Health 200. A FRESH, uncached mix-mode query (the one that failed on ft serve): answers with citations, no 400, no thinking text in the answer, query log clean.
   Remember naive/bridge paths mask the keyword step; judge only by a mix/local/global query.
b. Timing: 10 mix queries sequentially, record p50/p95, and the share of time in generation vs retrieval if the log shows it. Context sizes (tokens) if visible.
c. 100-probe regression, same driver and judge as the structure-cutover-2 baseline (86/100 evidence_in_context; p50 ~85 s, p95 ~128 s on sigma; driver staged at
   scratch/prod-recall-20261125/run.py). Pace per the single slot, no concurrency. Report ok count, refusals, hallucinations, errors, p50/p95. Mention any 408/timeouts.
d. One ingest on stack2 only: a small new test document (use a document already known to you, e.g. a copy of an existing small transcript under a new name so it is a different sha
   is NOT acceptable; use the smallest real unseen staged file if any, otherwise skip d and say so). Report entity/relation counts and extraction time vs the same doc's sigma time if known.

## Finish
Restore stack2 to its prior .env (or leave it on sushi and say so), stop stack2 if it was stopped before. Prod diff must be empty: container ids/uptimes unchanged, .env sha unchanged.
Release sushi (no lingering requests).

## Report
Summary file path to me, dated section in structure-cutover.md (never open(p,'w') read-modify-write; .bak first). Include: setup deltas (names only), a-d results vs the sigma baseline,
sushi load/contention observations, and your verdict on whether sushi is viable for prod (speed, recall, ingest) and what it would cost operationally (agents blocked while LightRAG runs).
