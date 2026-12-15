# Hermes: split flappers from real misses (order-stability re-run) — operator GO 2026-12-15 ("yes")

Basis: scratch/probe-set-fix/VERDICT.md. 16 probes still miss at production config (rerank ON, 64000). 14 are "order-sensitive tail" (dev01 dev15 dev19 ho06 ho24 ho26 ho29 ho36 ho37 sh-06 sh-08 sh-09 sh-10 sh-15): their evidence sits deep in the pool and the miss list churns +-2 between runs. Question for the operator: which of these 14 are genuine misses (never in the pool at production config, run after run) and which are flappers (in the pool some runs, not others), and for the genuine ones, what is the dominant cause (the sh-* cluster is still unclassified)?
Nothing in production changes. New files only; existing probes, scorer_v2, overlay and results stay untouched.

Rules: you may read corpus/answers. VERDICT.md carries NO corpus text, quotes or figures from documents: ids, counts, labels only. Quotes go to DETAIL-operator-only.md (0600). Script files only under ~/rag-project/scratch/order-stability/, one short command per step, no python3 -c, no chains. No compose, no .env, no production change.
LLM load (macbookm1, count: 14 probes x 2 repeats = 28 retrieval-only /query/data calls, each = one small keyword-step LLM call): strictly one at a time, no client cut, never parallel; stop and report if three in a row fail or return empty. No answer generation at all. Everything else (ranks, embeddings, chunk analysis) runs without macbookm1 (embeddings on sigma only).

## Steps
1. Re-run: each of the 14 probes TWICE at the exact production config used by the probe-set-fix baseline (same payload, rerank ON, max_total_tokens 64000, bridge path or the replay path with the same settings, scorer_v2 + the overlay). Record per run: evidence found yes/no, the evidence chunk's position in the pool (by chunk id), pool size, keyword counts (high/low). Store chunk ids this time (the earlier anchor run had none), under 0600.
2. Classify each probe using the 3 observations (anchor run + 2 new): stable-miss (3/3 absent), flapper (1-2 of 3 present), stable-hit (3/3 present, i.e. the earlier miss was noise). Report counts and ids per class, and the corrected baseline range (lower bound = only stable hits count, upper bound = any present counts).
3. For each stable-miss (and for the sh-* cluster even if flappers): no-LLM analysis as in never-retrieved: evidence document and chunk, vector rank of the evidence chunk for the question (sigma embedder), rank when the evidence text itself is the query, evidence position inside its chunk, chunk length. Assign a cause from the fixed vocabulary: vocabulary-mismatch / table-or-list / long-diluted-chunk / split-boundary / keyword-failure / pool-depth / other. For the sh-* cluster say what the probes share in abstract terms (document type, question type) in DETAIL only; VERDICT only the label.
4. Does the flapping come from the keyword step (different keywords per run) or from pool ordering at the tail? Compare keyword counts and keyword-set identity (hash, not text) across the 3 runs per probe, versus pool membership. Report how many flaps coincide with a keyword change.
5. Conclusion: the stable baseline range, which stable misses a lexical/hybrid lever would fix versus other levers, and whether a cheap setting (for example keyword temperature/seed, chunk_top_k) would remove the flapping. Say what you could not check.

## Deliverables
- ~/rag-project/scratch/order-stability/VERDICT.md (STATUS line 1: JUDGED / STOPPED), no corpus text.
- ~/rag-project/scratch/order-stability/DETAIL-operator-only.md (0600) for the operator; the lead will not read it.
- Final line of your hand-back: the stable baseline range and the one-line recommendation.
