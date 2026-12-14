# Worker: bounded-cost reranking (cache + cheaper design) to keep answer quality with reranking off by default

Base: branch `worker/bounded-rerank` from current `origin/master` (b682b4e or later). Operator 2026-12-14: "we can not have a rerank on every
request ... we need some sort of rerank cache or another solution to keep quality as high as possible". Production reranking is being
switched OFF by settings meanwhile (RERANK_BY_DEFAULT, BRIDGE_ENABLE_RERANK, RERANK_ENABLED all false). Your job: a design and implementation
that gets most of the reranker's quality back at a small, BOUNDED cost.

## The measured problem (oMLX log, macbookm1, jina-reranker-v3-mlx, prod)
Per question, LightRAG's rerank gets 70-100 passages / 160-250K tokens (12-14: 84 docs/249,499 tok/677 s; 72/159,452/395 s; 100/197,000/473 s;
12-04: 68/78,706/136 s). Time grows faster than tokens (about 2.5x tokens -> 3-5x time). Candidate COUNT is set by settings (mix mode: TOP_K
entities x RELATED_CHUNK_NUMBER related chunks + vector chunk_top_k), not by corpus size; tokens per passage are large because the structure
chunker has no size budget (ceiling 7500 tokens). While it runs, macbookm1 is blocked for the LLM (409 "model busy"). The box is small and
shared: latency alone is not the issue, load and blocking are.

## Find out first (report with file:line, no macbookm1/sigma calls)
1. Where does the rerank actually happen for each door: LightRAG's internal rerank (enable_rerank / RERANK_BY_DEFAULT; which function in
   LightRAG 1.5.7 calls the jina binding and what does it send: all passages in ONE request? any max tokens per doc / chunking option?), the
   Ollama bridge path (api.py:256), the /query door, app/rerank.py (top 5 citations)?
2. Is jina-reranker-v3 listwise (all docs in one context, hence superlinear)? What request shape does oMLX's /v1/rerank take and does it truncate?
3. Which levers exist without forking LightRAG (env vars, per-request params, a custom rerank function / rerank_model_func passed to LightRAG,
   a gateway-side rerank we run ourselves on LightRAG's returned chunks)?

## Candidate designs (pick, combine, or propose better; say why)
- **Per-passage truncation** to a hard budget (e.g. first ~512-768 tokens) before the rerank call: reranker only needs the opening to judge.
- **Candidate pre-cut** to a hard cap (e.g. 24-32) using retrieval scores before reranking.
- **Chunked / batched calls** (groups of ~8-10 passages, merged by score) so cost is linear and each call is short, if the model's scores are
  comparable across batches (check; say if not).
- **Hard per-query token budget** (e.g. 20K tokens total into the reranker), independent of corpus size and of settings drift.
- **Rerank cache** keyed by hash(query, sorted chunk ids + content hashes, reranker model, truncation setting): helps repeats (regenerate, same
  question twice, multi-pass rewrites reusing passages); be honest in the report that it does not help novel questions. Persist small (sqlite or
  file under a mounted volume), size/TTL capped, invalidated by model/setting change. No query text logged in clear if avoidable.
- Anything that keeps quality without rerank per request, e.g. cheaper first-stage scoring (cosine + KG score) so the reranker is only needed
  for ambiguous cases, as long as it is deterministic and testable.
Default must stay safe: with the new mechanism OFF, behaviour is exactly today's; with it ON, the worst-case reranker input is bounded by config.

## Done means
- Report on the three questions above and the chosen design, then the implementation, config flags documented in docs/ (05 known-good config,
  ops runbook), and a change-log entry.
- Tests with synthetic payloads only (budget enforced, truncation, cap, cache hit/miss/invalidation, failure falls back to un-reranked order,
  scores merged correctly across batches); full suite green: `.venv/bin/python -m pytest tests/ -q` (base 1788/2/330).
- Hand back: branch, design summary, what Hermes should measure on stack2 (small samples, one at a time; macbookm1 is NOT unlimited).

## Constraints
No corpus/LightRAG store content; no calls to sigma or macbookm1; no production or stack2 changes; no secrets in repo. If the best fix needs
forking or patching LightRAG itself, stop and report the design before building it.
