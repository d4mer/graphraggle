# worker — startup context

Updated: 2026-12-14 ~18:45Z, after handing back the compose image-pin row.

## Identity / first moves after a restart

```bash
rig whoami --json                 # seat: worker @ graphraggle
rig queue list --owned
rig queue inbox-pending
```

Then read this file. Repo: `/home/maverick/work/graphraggle` (cwd). Venv: `.venv/` (Python
3.14, no tiktoken → our token counter is a conservative overcount).
Tests: `.venv/bin/python -m pytest tests/ -q`.
**Current baseline (`origin/master`, checked 18:25Z): 1897 passed / 2 skipped / 2 warnings /
330 subtests.** After `worker/compose-pin` merges it becomes **1903 / 2 / 330**. Verify before
comparing numbers after any merge.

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
* **GPU-runbook docs fix — MERGED as `682aac5`** (row `qitem-20261214163858-e6efa92f6fa496cd`,
  one commit `80117f9`, docs only). Worktree `../graphraggle-gpu-docs` removed and branch
  `worker/gpu-docs-fix` deleted with `git branch -d` (proves the merge). Report kept at
  `/home/maverick/work/patches/gpu-docs/handoff-body.md`. Lead took the deployed-`.env`
  model-id check.
* **Compose image pin — handed back, awaiting merge.** Row
  `qitem-20261214182111-7b97341b8037bffd`, branch `worker/compose-pin`, worktree
  `/home/maverick/work/graphraggle-compose-pin`, commits `eab1cd5` (compose + tests) and
  `8005827` (docs + installer comments), suite 1903/2/330. Report:
  `/home/maverick/work/patches/compose-pin/handoff-body.md`. After the merge:
  `git -C /home/maverick/work/graphraggle worktree remove ../graphraggle-compose-pin` and
  `git -C /home/maverick/work/graphraggle branch -d worker/compose-pin`. The Thinkpad's own
  `compose.yml`/`.env` edit is an ops step after the merge, not mine.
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

## Compose facts (since 2026-12-14, after `worker/compose-pin`)

* Repo `compose.yml` has **no `build:`** for `gateway-api`/`ingest-worker`; their image is
  `local/rag-gateway:${GATEWAY_IMAGE_TAG:-latest}` with `pull_policy: never`. Build on purpose:
  `docker compose -f compose.yml -f compose.build.yml build` from a checkout of the tag.
* Production pins `GATEWAY_IMAGE_TAG=rerank-gpu-1` in the host `.env`; retagging `:latest` no
  longer decides what starts. `pull_policy: never` means the tag must already be on the host —
  a refused start is the intended loud failure (vs the 2026-12-14 near-miss: `~/rag-project` is
  not a git checkout of master, so `up --build` there would have rebuilt a gateway without
  `app/rerank_gate.py`).
* `scripts/install_rag_stack.sh` deliberately still generates a compose **with** build blocks and
  `:latest`, and still runs `up -d --build` — first install has no image to name. Its
  generated output must stay byte-identical; `tests/test_compose_config.py` pins that.
* Guard tests in `tests/test_compose_config.py`: no build block, pinned variable (no literal
  `:latest`), `pull_policy: never`, `compose.build.yml` builds both and retags nothing, **every
  `${VAR:-…}` in compose.yml must be documented in a live doc**, installer build path intact.
* Stricter option offered but not taken: `${GATEWAY_IMAGE_TAG:?set in .env}` would make an unset
  pin a hard failure. Lead's call; changes behaviour for hosts relying on the `latest` default.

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
6. `APP_IMAGE` in `scripts/install_rag_stack.sh` is a **dead knob** (passed to the generator,
   never used; the generated compose hardcodes `:latest`).
7. The deploy built with the host's `~/rag-project/Dockerfile` while the repo ships
   `Containerfile` — only one is version-controlled, so "built from tag X" isn't reproducible
   from the repo alone.
8. `docs/ops/gl10-stack2-runbook.md` still deploys by retagging `:latest` and never names its
   project directory (`-p`/`-f`) — stale after the pin, and ambiguous about which stack it hits.

## Rules I keep

No task, no work. Claim before starting. Stay inside the brief; report neighbours, don't fix
them. Prove with the full suite and quote the exact line. Never `git push`. Hand back with
`rig queue handoff <id> --to orch-lead@graphraggle --body-file <report>`. Rewrite this file
before any compact/restart/end of session.
