# ops-runner: how much does max_total_tokens cost us, and why do probes still miss with rerank ON? (retrieval only, prod store, read-only) — operator 2026-12-14

Operator asked: "just the max total tokens, and I want to know why probes missed the rerank". Context: your prod replay (scratch/prod-rerank-replay): OFF 36/99, ON 71/99 at max_total_tokens=32000, where the merged pool (~77 chunks) is cut to 3-4 chunks. Same rules as that run: read-only on prod, /query/data only (no answer LLM), strictly sequential, 5 s pauses, no client cut, scripts only, counts/ids/positions only, no corpus text printed, delete response files at the end, reuse parity_common.judge. Run AFTER the embedding deploy (ops-deploy-embed-sigma.md) has reported so the two never overlap; the sigma embedder will then be in use, say so in the report.

## Arms (all rerank ON through the gate unless stated; same 99 probes, ho37 stays excluded; the existing 32000 results in scored.json are arm A, do not rerun)
- A: max_total_tokens=32000 (existing).
- B: max_total_tokens=64000, defaults otherwise.
- C: max_total_tokens=100000, defaults otherwise.
- D (diagnostic): chunk_top_k=60, max_total_tokens=200000, ON. Record the FULL final chunk list order for every probe (rerank order), chunk ids, per-chunk token estimate.
- E (diagnostic, only for the probes that miss in A, ~28): same as D but enable_rerank=false (pool order).
Load: run C and D on all 99 (198 calls) and E on the ~28 misses (28), about 226 calls. Run B (64000) only for probes whose result differs between A and C, to keep it small. Count what you actually send and report it; stop on 3 consecutive real failures. The 500-on-empty-keywords bug: one retry, then mark unmeasurable (as in r2b).

## What to report (scratch/prod-token-budget/REPORT.md, STATUS line 1; numbers/ids only)
1. evidence_in_context for A / (B) / C / D at n=99, paired tables vs A (ids), per-type breakdown, plus median chunks kept and context size (chars/tokens) per arm and the extra wall time per question.
2. For EVERY probe that misses in A (the ~28, and the 2 OFF-only: dev21, ho03) classify the cause, using arms D and E:
   - never retrieved: evidence not in the D or E pool at all (even at 60 chunks, no budget);
   - retrieved, cut by the token budget: in D at rerank position p, but the cumulative tokens before it exceed 32000; give p and the cumulative tokens;
   - retrieved, demoted by the reranker: in E at pool position q < p (or q within the 32000 budget) while rerank put it at p beyond it; give q and p. For dev21/ho03 this is the answer to what rerank loses;
   - split evidence: the matcher finds only some quote parts in any single chunk (report parts found/needed);
   - unmeasurable (the 500).
   Give the counts per class and the ids per class. For the demoted class also report the rerank score rank spread (numbers only).
3. Question for the lead: what max_total_tokens is safe for the answer LLM? Report qwen4-35b's context window as configured on oMLX (config key only, no content) and tokens of the largest context built in arm C/D. If C exceeds the window, say so.
4. A plain recommendation line: "raise to X because Y" or "no change", with the cost (extra seconds per question) next to it. No config change is made by you.
