# Worker: adapt the rerank gate to a bge-reranker-v2-m3 upstream on sigma's GPU (operator wants the GPU reranker; measured, see numbers)

Base: branch `worker/gate-bge` from current `origin/master` (0f242bc or later). Repo-only; no live calls, no corpus content.

## Measured (ops seat, offline replay of 100 probes on stack2; reports on the Thinkpad, numbers only here)
evidence_in_context: no rerank 87 | jina-v3 on the gate's bounded input (cap 32, 768 tok/doc) 81 | bge-768 (same bounded input) 88 | bge-full (cap 32,
NO per-doc truncation) 90. bge-full vs jina: bge wins 9, loses 0. Jina reranking was WORSE than no rerank. Speed on sigma's idle RTX 2060 SUPER
(llama.cpp `llama-server --reranking`, Q8 GGUF, port 8083, bearer key): 20K tokens ~1.2 s; 204,707 tokens (100 docs x 2500) ~15 s. bge-full median 4.4 s per
question (max 10 s). Pool sizes median 60. Server facts: `/v1/rerank` accepts {model?, query, documents:[str]}; response
`{model, object, usage:{prompt_tokens,total_tokens}, results:[{index, relevance_score}]}` sorted best-first, index into the request; **relevance_score is a raw
logit (about -11 ... +x), not 0..1**; **one document must be <= 8192 tokens, longer -> HTTP 500**; total tokens per request are not limited.

## What to change in the gate
1. **Score normalisation.** Add `RERANK_GATE_UPSTREAM_SCORE_TRANSFORM` (`none` default = jina-compatible 0..1, `sigmoid`). With sigmoid the gate returns
   scores in (0,1) to LightRAG, so `MIN_RERANK_SCORE=0.0` (and small positive thresholds) keep working. Tests: logit ordering preserved, range (0,1), none unchanged.
   Check your fallback score band [0.5,1.0] for neutral responses still makes sense next to sigmoid scores (a neutral batch must never outrank real scores
   within one response; say what you do).
2. **Per-document limit.** Clamp `RERANK_GATE_MAX_TOKENS_PER_DOC` so it can never exceed a configurable `RERANK_GATE_UPSTREAM_MAX_DOC_TOKENS` (default 7500, below the
   8192 hard limit; your conservative counter overcounts, so say how the real limit is respected). A document that still gets an upstream 500 must fail-open
   exactly as before, not poison the whole question: consider scoring such a document neutral and retrying the rest once, if simple; otherwise fail-open.
3. **Defaults / profile for the bge upstream** in docs + a documented env block (do not change the code defaults that exist unless a number is plainly wrong):
   cap 32, max tokens per doc 7500, total token budget large or off (say which), concurrency 1, batch 0, upstream URL `http://192.168.1.195:8083/v1/rerank`,
   upstream key from `RERANK_GATE_UPSTREAM_API_KEY`, upstream timeout 120 s with LightRAG's `RERANK_TIMEOUT` 180 (the larger of the pair), transform sigmoid.
   `MIN_RERANK_SCORE=0.0` stays.
4. **Fail-open check.** If sigma/the 8083 server is down, the gate must return LightRAG's incoming order (= the 87-probe baseline), 200, counted in stats. Add/confirm a
   test with a refused connection and a hung upstream (no cancel of a running request).
5. **Runbook** (docs/ops/rerank-cost-runbook.md or a new docs/ops/rerank-gpu-runbook.md): the sigma server command (CUDA_VISIBLE_DEVICES pinned by GPU UUID so only the 2060
   is used; `--device CUDA0 --reranking --pooling rank -ngl 99 -c 8192 -b 8192 -ub 8192 -np 1 --port 8083 --api-key-file`), a systemd user unit sketch that restarts it and
   survives reboot, the model path/sha256/license (a43c7c9b...aa1d3, apache-2.0), the deploy checklist for the production `.env` (RERANK_BINDING_HOST ->
   gateway endpoint, gate settings, token pair, MIN_RERANK_SCORE=0.0, RERANK_BY_DEFAULT=true again, BRIDGE_ENABLE_RERANK=true, RERANK_ENABLED decision) and rollback
   (delete RERANK_BINDING_HOST / set RERANK_BY_DEFAULT false), and the measurements to take after deploy (stats counters, one question's rerank time).
6. Tests, full suite green (base 1871/2/330). Hand back: branch, diff summary, the exact test line, anything you could not decide.

## Constraints
No macbookm1/sigma/Thinkpad calls. No reading of corpus or LightRAG content. If the gate cannot honour LightRAG's expectations with the sigmoid transform, stop and report.
