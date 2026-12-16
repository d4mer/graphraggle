# Hermes: would a lexical (BM25) leg have found the evidence for the stable misses? (operator GO 2026-12-16 "yes do that")

Basis: scratch/bridge-baseline/VERDICT.md (82/100; 15 stable misses: 8 vocabulary-mismatch, 4 pool-depth, 1 rerank-cut, 2 split-boundary) and scratch/context-width/VERDICT.md (more context flips nothing, evidence is lost at candidate generation). The only retrieval-side lever left is a lexical leg fused with the dense results by Reciprocal Rank Fusion. Before anyone builds it, measure offline whether it would help.
Nothing in production changes. NO LLM calls at all (no keyword step, no rewrite, no answer): macbookm1 is not touched. No LightRAG calls are needed except reading the stored chunks.

Rules: you may read the corpus/store. VERDICT.md carries NO corpus text, no query text, no keyword text: ids, counts, labels only. DETAIL-operator-only.md (0600) for per-probe ranks. Script files only under ~/rag-project/scratch/bm25-offline/, one short command per step, no python3 -c, no chains.

## Steps
1. Chunk source: read the 278 stored chunks of the 47 documents from the LightRAG store (the same text-chunk table the retrieval uses; read-only copy of the file, never write to it). Map each chunk id to its document. Count chunks and tokens; no text in the report.
2. Index: build a BM25 index (SQLite FTS5 with bm25(), or rank_bm25 if installed in a scratch venv; no system-wide installs). Two variants: A = plain unicode tokens lower-cased; B = A plus a light stemmer if one is available offline (say so if not). Query = the probe's retrieval query exactly as the bridge-equivalent run sent it (use the stored rewritten query where the probe was rewritten; user wording otherwise). Do not use LLM keywords.
3. For the 100 probes (scorer_v2 + probe_overlay_v1, as in scratch/bridge-baseline) record, per variant: rank of the first evidence chunk in the BM25 list (by chunk id), hit@5, hit@10, hit@20, hit@40, and whether the evidence is in the bridge pass-1 final pool already (take the stored chunk ids from scratch/bridge-baseline, 0600 files).
4. Fusion: for every probe compute RRF (K = 60, rank-based, no raw scores) over two lists: the bridge pass-1 pool order (the stored chunk ids, in the order LightRAG returned them) and the BM25 list; then report the rank of the evidence chunk and hit@20 of the fused list. Also report a second variant: the bridge pool unchanged plus the BM25 top 5 appended (dedupe by chunk id), pool size after append.
5. Report, counts and ids only:
   - BM25 alone: hit@5/10/20/40 over all 100 probes and over the 15 stable misses (split into the 8 vocabulary-mismatch, 4 pool-depth, 1 rerank-cut, 2 split-boundary).
   - Probes the bridge pool already hit that BM25 would NOT find (to see how complementary the two are).
   - RRF result: probes that flip miss->hit, probes that flip hit->miss (regressions), net, with the pool size at 20 chunks. Same for the "append BM25 top 5" variant.
   - How many of the 15 stable misses have BM25 rank <= 20 / <= 40 / not at all (variant A and B).
   - One line: if a lexical leg were added, the estimated retrieval baseline (N/100) and whether it is worth building, and which probes it would not rescue.
6. Also add, for each remaining miss in the table, the failure stage in this vocabulary: retrieval failure (not retrieved), ranking failure (retrieved but ranked too low), context failure (retrieved chunks lacked the information, e.g. split boundary), generation failure (not measured here). Ids and labels only.

## Deliverables
- ~/rag-project/scratch/bm25-offline/VERDICT.md (STATUS line 1: JUDGED / STOPPED), no corpus text.
- ~/rag-project/scratch/bm25-offline/DETAIL-operator-only.md (0600) for the operator; the lead will not read it.
- Final line of your hand-back: the estimated baseline with a BM25 leg (N/100) and the one-line recommendation.
