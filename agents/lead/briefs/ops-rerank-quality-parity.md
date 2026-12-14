# ops-runner: is bge-reranker-v2-m3 (sigma GPU) as good as jina-reranker-v3 (macbookm1)? (operator OK for the macbookm1 load given 2026-12-14; speed test DONE, see ~/rag-rerank/REPORT.md)

Operator: "we need to make sure the quality of bge is as good as jina". Run after the speed test (ops-sigma-gpu-rerank-speedtest.md) is DONE and bge is
fast enough to matter. Read-only on stores; nothing on production changes; stack2 only for retrieval; rerankers are called directly.

## Method: offline replay of the existing 100-probe regression
The regression's metric is "evidence_in_context": does the probe's evidence quote appear in the final context the model would see. Reranking changes which
~20 chunks survive. So for each probe:
1. **Candidates (no rerank, no LLM):** call stack2 LightRAG `POST /query/data` (http://127.0.0.1:9622, as the existing drivers do; the auth form is in
   scratch/fallback-validate/keytest9622.py) with mode=mix, `enable_rerank=false`, a LARGE `chunk_top_k` (60) and `top_k` 40, so the pool holds up to 60
   chunks in vector order. This calls only the embedder on macbookm1 (2-3 cheap embeddings per probe), never an LLM. Save the pool per probe to
   scratch/rerank-parity/pools/<id>.json (chunk_id, rank, text, file_path). These files are corpus content: chmod 600, never print them, never copy
   them off the Thinkpad/sigma pair, delete them at the end unless the lead says keep.
2. **Bound identically for both rerankers:** use the worker's planner (app/rerank_plan.py on master: cap 32, 768 tokens per document, total budget 20 000)
   so both rerankers see the SAME text per question. Record what the planner dropped.
3. **Score with each:** (a) jina-reranker-v3-mlx on macbookm1 `/v1/rerank` (RERANK settings as in prod .env; the jina key stays in .env), ONE request at a time,
   no client cut, 5 s pause between requests; (b) bge-reranker-v2-m3 on sigma, two variants (bge-768, bge-full; see facts below), restart the server for this run and stop it after.
   Also keep (c) the vector order itself (no rerank) as the baseline.
4. **Select and judge:** for each method keep the top `chunk_top_k=20` chunks (full chunk text, not the truncated rerank text), then check whether the
   probe's evidence quote is in them, using the SAME quote-matching function as regress_gw.py / the A/B scorer (reuse, do not rewrite the matching rule).
   Answerable probes only; list unanswerable ids separately.
5. **Report (counts only):** evidence_in_context for jina, bge-768, bge-full, baseline (n/100 each); the paired table both-hit / jina-only / bge-only / neither;
   mean overlap of the top-20 sets (bge vs jina) and Spearman rank correlation of the two orderings over the pool; per-probe ids for jina-only and
   bge-only (ids, not content); planner drops; timing per call as plain numbers.

## Facts from the speed test you must use
- bge server: restart with ~/rag-rerank/scripts/step3c_start_pinned.sh (only the 2060 visible); stop it with stop_server.sh when done. Key in ~/rag-rerank/.key.
- bge `relevance_score` is a raw logit (negative): fine for ordering, do not threshold it. A single document must be <= 8192 tokens (500 above that).
- bge on 200K tokens takes ~15 s, so it is cheap: add a SECOND bge variant, **bge-full**: same 32-candidate cap but NO per-document truncation (documents capped at 7500
  tokens, the chunker ceiling), in addition to **bge-768** (the shared bounded input). Jina only runs the bounded input (it is the expensive one), so the paired
  comparison is jina vs bge-768 on identical text; bge-full shows what trimming costs.
- Sigma's home volume is 96% full: pools for 100 probes x 60 chunks are a few MB, fine, but delete them at the end as written.

## Decision rule the lead will apply (tell me if the data suggests a different one)
bge is "as good" if bge hits >= jina hits - 2 on the 100 probes AND the bge-only misses are not concentrated in one document or question type. A
bge deficit larger than that means: try bge with 1024-token passages or a larger candidate cap before concluding; if still short, jina-on-GPU is the next step.

## macbookm1 budget (needs operator OK before queueing)
About 100 x 2-3 embeddings (retrieval) + 100 jina rerank calls of <= 20 000 tokens, strictly sequential, ~1 hour wall. Nothing else, no LLM calls.
Stop at once on two consecutive real errors (5xx / 409 busy / refused). If a request seems slow, wait; never cut or retry in parallel.

## Constraints
Role-file rules apply: you never read or print content; scripts process it and print counts only. No production changes, no Thinkpad config/Hermes files.
Report: scratch/rerank-parity/REPORT.md on the Thinkpad, STATUS line 1.
