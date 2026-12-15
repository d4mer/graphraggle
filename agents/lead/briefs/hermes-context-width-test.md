# Hermes: does a wider context (max_total_tokens 100000) fix the pool-depth / rerank-cut misses for bridge users? (operator GO 2026-12-15 "yes, queue it")

Basis: scratch/bridge-baseline/VERDICT.md (82/100 bridge-equivalent). Final pools are 8-13 chunks although chunk_top_k allows 20: the 64000 token budget is what trims them. Targets: pool-depth ho24 dev23 ho28 ho32, rerank-cut ho12; the other stable misses and the flappers are tracked too. Question for the operator: at 100000 (and 80000), which misses become hits, does any current hit become a miss, and how many chunks/tokens does the context grow to? Test only; the change itself (raising BRIDGE_MAX_TOTAL_TOKENS in production) is NOT part of this task and needs the operator's separate GO.

Rules: you may read corpus/logs. VERDICT.md carries NO corpus text, no query/keyword text, no values: ids, counts, labels only. Script files only under ~/rag-project/scratch/context-width/, one short command per step, no python3 -c, no chains. No .env, compose, restart or gateway change. Use the driver from scratch/bridge-baseline.
macbookm1 load: ZERO LLM calls expected. REUSE the supplied keywords (hl/ll) and rewritten queries that bridge-baseline pass 1 stored (0600), so /query/data with supplied keywords makes no LLM call (rerank runs on sigma's GPU, embeddings on sigma). If some probe's keywords were not retained, regenerate those only via the same deployed keyword step: cap 20 LLM calls in total, one at a time, no client cut, stop after 3 consecutive failures (a 409 means the model is busy or down: do not retry in a loop). Never call /api/chat or /query stream (no answer generation).

## Steps
1. Probe sets: (a) all 18 pass-1 misses of bridge-baseline (15 stable + 3 flappers); (b) 22 controls = probes that hit in pass 1, chosen to span types, INCLUDING the 10 that were fragile (the 11 miss-to-hit probes: dev01 dev15 dev19 ho26 ho29 ho36 sh-06 sh-08 sh-09 sh-10 sh-15; take as many as fit) so a regression is visible. Total 40 probes.
2. Arms, same stored keywords, mix, top_k 40, chunk_top_k 20, enable_rerank true: A = 64000 (determinism check: should match pass 1; report any probe that differs), B = 80000, C = 100000. Keep the gate cap/settings as production. One request at a time. Store chunk ids, pool size, estimated tokens (0600).
3. Report per arm: hits/denominator for the 18 misses and for the 22 controls; ids that flip miss-to-hit and hit-to-miss in B and C versus A (ids only, plus abstract cause label from the earlier verdicts); chunk count and estimated token median/max per arm (the real cost of the wider context for the answer LLM). Note any /query/data failures.
4. For the probes that flip to hit: is the evidence chunk's rank in the pool high or low (does it ride in on the budget or on a trimmed top-up)? Abstract only.
5. Conclusion: recommended value (64000 stays / 80000 / 100000) on retrieval evidence alone, the number of recovered probes, the regression count, and what the answer-side risk is (more chunks, longer prompt; the 64000 answer judge found 2 invented specifics, so say whether a Hermes answer-judge pass on the flipped probes is advisable and how many answer calls it would need: do NOT run it).

## Deliverables
- ~/rag-project/scratch/context-width/VERDICT.md (STATUS line 1: JUDGED / STOPPED), no corpus text.
- ~/rag-project/scratch/context-width/DETAIL-operator-only.md (0600).
- Final line of your hand-back: the recommended value and the recovered / regressed counts.
