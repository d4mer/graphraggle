# ops-runner: production quality check with rerank ON vs OFF (runbook 6.7) — retrieval only, 100 probes, prod store (operator "queue both follow-ups" 2026-12-14)

Why: the 90/88/87 numbers are a stack2 replay. This asks the real question: on the 47-doc production store, is rerank-on (bge via the gate) at least as good as rerank-off (pool order)?
Read-only on prod. No config change, no restarts, no deploy. Role-file rules apply (scripts only, counts and ids only, no corpus content printed, files 600, delete data at the end).

## Method
Reuse the drivers from the parity run (agents/ops/scratch-parity/ and Thinkpad scratch/rerank-parity: probe list, pool builder, evidence matcher regress_gw.py). For each of the 100 answerable probes call prod lightrag-server `POST /query/data` (same auth form as the parity run) in mode=mix with the prod defaults the bridge uses (`chunk_top_k=20`, `max_total_tokens=32000`), TWICE:
 - arm OFF: `enable_rerank=false`
 - arm ON:  `enable_rerank=true` (goes through the gate to sigma; the gate cache will warm, that is fine)
Judge each arm's final chunk list with the same evidence-quote matcher (evidence_in_context). No LLM answer is generated.

## Load (macbookm1) — counted, operator has approved queueing this
Per call: 2-3 embeddings + one keyword-extraction LLM call (qwen4). 200 calls total = ~500 embeddings + 200 short LLM calls. Strictly sequential, 5 s pause, no client cut, no parallel. Stop on two consecutive real errors (5xx / 409 / refused). Run OFF and ON for the same probe back to back so macbookm1 load is even. Do not start while the embedding parity run (ops-embedding-parity-sigma.md) is in its macbookm1 phase: run them one after the other.

## Report (counts only) scratch/prod-rerank-replay/REPORT.md, STATUS line 1
evidence_in_context OFF vs ON (n/100); paired table both/off-only/on-only/neither (ids only); gate stats delta (requests, scored, neutral_responses, upstream_failures, http_500, oversized_*, cache hits/misses); per-call wall time median/max for ON vs OFF; any 409 or timeout seen.
Decision rule (lead): ON is accepted if ON >= OFF - 1. If ON < OFF - 1: report, do not change anything; the lead and the operator decide (rollback step 1 is `RERANK_BY_DEFAULT=false`).
