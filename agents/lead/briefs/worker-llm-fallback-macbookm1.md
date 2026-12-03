# Worker: make qwen3.6-35b on macbookm1 a safe LLM fallback for sigma

Base: branch `worker/llm-fallback` from current `origin/master`. Operator GO 2026-12-03.

## Intent
Production's LLM is sigma qwen3.8-flash (shared, has had outages). The operator wants a fallback: when sigma is down, production can run on
qwen3.6-35b on macbookm1's oMLX (http://192.168.1.190:1234/v1) instead of going dark. The 2026-12-02 stack2 A/B
(Hermes, scratch/llm-compare/SUMMARY.md on the Thinkpad; numbers below, you do not need to read it) showed B is usable except for one defect.

## What the A/B found (all you need)
- B regression 81/100 vs sigma 85/100; mix queries 9/10 usable; response_format json_object accepted (5/5 valid in a direct probe).
- Defect: ~2% of LightRAG's own keyword-extraction calls get a JSON LIST instead of the required OBJECT. LightRAG logs
  "Keyword extraction payload is not a JSON object: list", both keyword sets go empty, retrieval degrades to bare vector, answer is near-empty.
  That accounts for most of the -4.
- The A/B queried through the gateway door on stack2 (:8021) and also ran the regression driver; you can find which door/route the driver uses
  in scripts/ (overnight_loop.py / eval_*).

## Start here: we already fixed this once
app/keywords.py (issue-08) does gateway-side keyword extraction for the Ollama bridge and passes hl_keywords/ll_keywords so LightRAG skips its
own extraction - for exactly this oMLX list-vs-object failure. Find out why it did not protect the A/B: which doors/routes use it and which
bypass it, whether it is enabled by config in prod/stack2, whether its list-unwrapping covers the shape seen here. Report that first, with
file:line refs.

## Outcome / done means
1. Every production query path is protected from the list-shaped keyword payload when the LLM is qwen3.6-35b (extend the existing mechanism
   rather than adding a parallel one, unless you find a reason it cannot work; say why).
2. A way to switch production between sigma and the fallback that Hermes can execute in one step and roll back in one step. Default to the
   simplest thing (an env/config switch plus a documented runbook in docs/). Automatic failover, health-check routing or a new proxy service
   are OUT of scope unless trivial: if you think one is needed, stop and report the design before building it.
3. Tests for the new parsing/coercion cases and for the switch config; full suite green: `.venv/bin/python -m pytest tests/ -q`.
4. Note the known limit plainly in the runbook: macbookm1 also serves production embeddings + rerank, so this fallback covers a sigma-side
   outage only, not a macbookm1 outage.

## Constraints
- Do not read corpus/LightRAG store content; synthetic payloads only in tests. No calls to sigma or macbookm1 needed; if you think you need one, ask.
- No production or stack2 changes; Hermes validates on stack2 after merge.
Hand back: branch name, summary of the bypass finding, diff summary, test count.
