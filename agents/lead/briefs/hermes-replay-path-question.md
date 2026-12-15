# Hermes: which retrieval path did the replay and order-stability runs use? (question only, no new LLM calls)

Context: production bridge (POST /api/chat) runs the gateway's own keyword step first and sends hl_keywords/ll_keywords to LightRAG, so LightRAG's own extraction is skipped (app/api.py:606, app/keywords.py attach_keywords; BRIDGE_KEYWORD_SUPPLY defaults true and is not set in the Thinkpad .env). The ho37 500 only happens when LightRAG runs its OWN extraction. Question: did the baseline numbers (prod-rerank-replay, prod-token-budget, probe-set-fix, order-stability: 81/84/94 of 100) come from requests that carried supplied keywords, or from requests where LightRAG extracted its own?

Rules: read-only; scripts/log reads only; NO new /query/data or LLM calls; VERDICT carries no corpus text/values (no query text, no keyword text). Script files under ~/rag-project/scratch/replay-path/, one short command per step, no python3 -c, no chains.

## Steps
1. From the actual driver scripts (prod-rerank-replay, prod-token-budget t1_run.py, probe-set-fix, order-stability): which URL did they POST to (gateway :8020 route name, or LightRAG :9621 /query/data directly)? Quote only the path/host/port and the payload KEY NAMES (not values).
2. Did the payload contain hl_keywords/ll_keywords (supplied) or not? Was a gateway-side keyword step involved in any of the four runs? Check the gateway log lines for those runs if needed (counts of keyword_source=llm / fallback / absent per run; no text).
3. Is the evidence-quality measure (evidence in the 20 returned chunks / 60-chunk pool) comparable to what a bridge user gets? State the differences: keyword source, rewrite step, chunk_top_k (bridge 20 vs probe payload), max_total_tokens, rerank binding.
4. One-line answer: replay = bridge-equivalent / LightRAG-own-extraction / mixed (per run), and your confidence. If not bridge-equivalent, list in one line what a bridge-equivalent probe would need (path, payload), without running it.

## Deliverable
~/rag-project/scratch/replay-path/VERDICT.md (STATUS line 1: ANSWERED), no corpus text. Final line of your hand-back = the one-line answer.
