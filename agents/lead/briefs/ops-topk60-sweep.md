# ops-runner: does chunk_top_k=60 help at a 64000 budget? (operator GO 2026-12-15: "try top k 60"); retrieval-only first, prod read-only for arms F/G-prep

Runs AFTER the 64000 change row (ops-bridge-token-budget-64k.md) has reported. Basis: scratch/prod-token-budget/REPORT.md: arm D (chunk_top_k=60, 200000 tokens, rerank ON) found 89/99 but put ~60 chunks (~189k tokens) in the prompt; arm B (top_k 20, 64000) kept ~10 chunks. Key point to test: the gate scores at most `RERANK_GATE_CANDIDATE_CAP=32` candidates per question, so with top_k=60 the rerank may still only choose among the first 32 of ~77 merged chunks. Role-file rules apply (scripts, counts/ids only, no answers/corpus read by you, sequential, 5 s pauses, no client cut, stop after 3 consecutive real errors, one retry on the empty-keyword 500).

## Arm F (no production change)
99 probes (ho37 excluded) via prod `/query/data` as in t1_run.py: chunk_top_k=60, max_total_tokens=64000, rerank ON. Judge with parity_common.judge. Report: evidence in context, paired vs arm B/C (ids), chunks kept median, context tokens median, retrieval wall, gate counters (candidates_in vs planned, dropped_by_cap). Also report how many of the 18 D-only probes F recovers and how many of the 13 "cut by budget" ones.

## Arm G (needs the lead's explicit "GO arm G" note; do NOT start it otherwise)
Same as F but with the gate scoring more candidates: `RERANK_GATE_CANDIDATE_CAP=64` set TEMPORARILY in prod .env (backup first, assert exactly that key changed, recreate `gateway-api` only, named service), run the 99 probes, then RESTORE the cap to 32 and recreate gateway-api again unless the lead says keep. Sigma cost: up to 64 docs per rerank (~2x tokens, expect ~25-45 s on a busy 2060); report the rerank hop seconds from the sigma journal for a few calls (numbers only) and any 500 / oversized / neutral counters.

## Decision rule (lead)
F (or G) is worth taking to an answer-quality A/B if it recovers >= 6 more probes than arm B/C without losing any. Say which of F/G is better, per-type table, and a one-line recommendation. No configuration is changed by you beyond what arm G states.
Report: scratch/topk60-sweep/REPORT.md, STATUS line 1. Delete response files at the end, keep numbers only (600).
