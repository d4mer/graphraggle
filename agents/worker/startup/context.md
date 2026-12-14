# worker — startup context

Updated: 2026-12-14, after handing back qitem-20261214134422-76710586744c9f91.

## Identity / first moves after a restart

```bash
rig whoami --json                 # seat: worker @ graphraggle
rig queue list --owned
rig queue inbox-pending
```

Then read this file. Repo: `/home/maverick/work/graphraggle` (cwd). Venv: `.venv/` (Python
3.14, no tiktoken → our token counter is a conservative overcount).
Tests: `.venv/bin/python -m pytest tests/ -q`.
**origin/master baseline after this task: 1871 passed / 2 skipped / 330 subtests.** My branch
`worker/gate-bge` is at 1897 / 2 / 330.

## State of play

All assigned work is handed back. Nothing in my queue is open as of this write.

* processed folder — merged (older)
* LLM fallback + keyword fix — merged `8f557d0`
* qwen4-35b primary / sigma fallback — merged `119f75e`
* bounded-cost rerank gate — merged `0f242bc` (1871/2/330)
* **bge GPU upstream for the gate — handed back, awaiting lead merge.** Branch
  `worker/gate-bge`, worktree `/home/maverick/work/graphraggle-gate-bge`, commits `6858a0b`
  (code+tests) and `fafa765` (docs+docs tests), based on `origin/master` `ce25aad`.
  Report: `/home/maverick/work/patches/gate-bge/handoff-body.md`.
  I left the worktree and branch in place (the lead integrates and pushes). After the merge:
  `git -C /home/maverick/work/graphraggle worktree remove ../graphraggle-gate-bge` and
  `git -C /home/maverick/work/graphraggle branch -d worker/gate-bge` (safe only once
  `git branch -d` proves it merged).

## What the bge change is (one paragraph, for the next seat)

The gate can now talk to llama.cpp's bge-reranker-v2-m3 on sigma's 2060 SUPER
(`http://192.168.1.195:8083/v1/rerank`), which measured **90/100** on the 100-probe replay
against 87 unreranked and 81 for jina-on-macbookm1. Three settings:
`RERANK_GATE_UPSTREAM_SCORE_TRANSFORM` (`none` default; `sigmoid` maps raw logits −11..+12 to
(0,1) monotonically), `RERANK_GATE_UPSTREAM_MAX_DOC_TOKENS` (7500, **clamps**
`MAX_TOKENS_PER_DOC`, inert at the shipped 768 — the upstream 500s above its `-c 8192`), and
`RERANK_GATE_SHRINK_RETRY_ON_500` (default **true** — the one default that is not "exactly as
before": one resend without the batch's largest document, positional response reading).
Transform is applied *before* assembly so the neutral tail can never outrank a real score;
the cache stores the *upstream's* number, not the transformed one. Counters: `http_500`,
`retries_500_shrink`, `documents_dropped_oversized`, `scores_out_of_band`.
Docs: `docs/ops/rerank-gpu-runbook.md` (server unit pinned by GPU UUID, `.env` checklist,
rollback, 7 post-deploy measurements). **Still dark** — `RERANK_GATE_ENABLED=false`, gate
stays off until the operator says deploy.

## Open items I reported but did not touch (lead's call)

1. `RERANK_ENABLED` (gateway citation reranker, `app/rerank.py` → `app/api.py:1656`) reads the
   **same** `RERANK_BINDING_HOST` that must point at the gate. Runbook says leave it `false`;
   the real fix is its own variable.
2. Model sha256 recorded abbreviated (`a43c7c9b…aa1d3`); full value lives in
   `~/rag-rerank/REPORT.md` on sigma.
3. The gate has never made a real call to llama.cpp — deploy checklist ends with the two
   checks that prove it.
4. `scripts/install_rag_stack.sh` still bakes `LLM_MODEL=qwen3.6-35b` (lead: "noted, not now").
5. Structure chunker has no size budget — the permanent fix for 7500-token rerank documents.

## Rules I keep

No task, no work. Claim before starting. Stay inside the brief; report neighbours, don't fix
them. Prove with the full suite and quote the exact line. Never `git push`. Hand back with
`rig queue handoff <id> --to orch-lead@graphraggle --body-file <report>`. Rewrite this file
before any compact/restart/end of session.
