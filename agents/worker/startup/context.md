# worker — startup context

Updated: 2026-12-14 ~17:00Z, after handing back the GPU-runbook docs fix.

## Identity / first moves after a restart

```bash
rig whoami --json                 # seat: worker @ graphraggle
rig queue list --owned
rig queue inbox-pending
```

Then read this file. Repo: `/home/maverick/work/graphraggle` (cwd). Venv: `.venv/` (Python
3.14, no tiktoken → our token counter is a conservative overcount).
Tests: `.venv/bin/python -m pytest tests/ -q`.
**Current baseline (`origin/master` = local `master`, checked 16:25Z): 1897 passed /
2 skipped / 2 warnings / 330 subtests.** Verify before comparing numbers after any merge.

## State of play

Nothing in my queue: `rig queue list --owned` → `[]`,
`rig queue inbox-pending worker@graphraggle` → `[]`. Waiting for the next assignment.

* processed folder — merged (older)
* LLM fallback + keyword fix — merged `8f557d0`
* qwen4-35b primary / sigma fallback — merged `119f75e`
* bounded-cost rerank gate — merged `0f242bc`
* **bge GPU upstream for the gate — MERGED as `3778f71`** (commits `6858a0b` code+tests,
  `fafa765` docs, plus my context commit `1b2c21a`). Worktree `../graphraggle-gate-bge`
  removed and branch `worker/gate-bge` deleted with `git branch -d` (which proves the merge).
  Report kept at `/home/maverick/work/patches/gate-bge/handoff-body.md`.
* **GPU-runbook docs fix — handed back, awaiting merge.** Row
  `qitem-20261214163858-e6efa92f6fa496cd`, branch `worker/gpu-docs-fix`, worktree
  `/home/maverick/work/graphraggle-gpu-docs`, one commit `80117f9` (docs only, 1897/2/330).
  Report: `/home/maverick/work/patches/gpu-docs/handoff-body.md`. After the merge:
  `git -C /home/maverick/work/graphraggle worktree remove ../graphraggle-gpu-docs` and
  `git -C /home/maverick/work/graphraggle branch -d worker/gpu-docs-fix`.
* **New on master, not mine:** brief `86b7185` — *ops* deploys bge rerank (sigma GPU service +
  gate image `rerank-gpu-1` + production settings), operator GO. If the deploy finds a gate
  problem, that work will come back here; the gate facts are in
  `docs/ops/rerank-gpu-runbook.md` and the numbers in the change-log entry of 2026-12-14.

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

## Facts the deploy proved (do not re-derive)

* This llama-server **rejects a GPU UUID in `--device`** (`invalid device: GPU-…`). Pin with
  `Environment=CUDA_VISIBLE_DEVICES=<2060 SUPER UUID>` + `--device CUDA0`.
* `/v1/rerank` **echoes the request's `model` field** (file path if omitted) and **401s without
  the bearer key**. The model id is therefore ours: `bge-reranker-v2-m3-Q8_0` in both
  `RERANK_MODEL` and `RERANK_GATE_MODEL`, never a path (it keys the score cache).
* Deployed sigma unit settings: `Restart=always RestartSec=5 Nice=10`, port 8083,
  `--api-key-file ~/rag-rerank/.key`.
* Production deploy: operator GO, gateway images `local/rag-gateway:rerank-gpu-1` (tag
  `rerank-gpu-1` = master `3778f71`), brief `agents/lead/briefs/ops-deploy-bge-rerank.md`.
  Ops report lives on the Thinkpad: `~/rag-project/scratch/rerank-gpu/REPORT.md`.

## Open items I reported but did not touch (lead's call)

1. `RERANK_ENABLED` (gateway citation reranker, `app/rerank.py` → `app/api.py:1656`) reads the
   **same** `RERANK_BINDING_HOST` that must point at the gate. Runbook says leave it `false`;
   the real fix is its own variable.
2. Model sha256 recorded abbreviated (`a43c7c9b…aa1d3`); full value lives in
   `~/rag-rerank/REPORT.md` on sigma.
3. **Deploy brief `86b7185` still contradicts the corrected docs** (flagged in the docs-fix
   handoff, not edited by me): C3 says set the model ids to "the model id the server reports"
   — that can put a **path** in `RERANK_MODEL`/`RERANK_GATE_MODEL` and make the cache key
   path-bound; A1 says `Restart=on-failure` where the runbook now documents `always`. Worth
   checking the deployed `.env` reads `bge-reranker-v2-m3-Q8_0` in both places.
4. `scripts/install_rag_stack.sh` still bakes `LLM_MODEL=qwen3.6-35b` (lead: "noted, not now").
5. Structure chunker has no size budget — the permanent fix for 7500-token rerank documents.

## Rules I keep

No task, no work. Claim before starting. Stay inside the brief; report neighbours, don't fix
them. Prove with the full suite and quote the exact line. Never `git push`. Hand back with
`rig queue handoff <id> --to orch-lead@graphraggle --body-file <report>`. Rewrite this file
before any compact/restart/end of session.
