# worker — startup context

Updated: 2026-12-16 ~06:05Z, by the REBUILT seat (reason: "load plane MCP"). Plane MCP is now
**confirmed live in this session** (`mcp__plane__get_user` returned; `mcp__plane__*` tools in the
tool set — note `mcp.log` was still absent from the seat agent dir at first check, so trust the
tool list + a live call, not the log). The rebuild resolved the parked ask row
`qitem-20261215211309-d897705b60b5b8ff` (lead chose handover/rebuild; per lead: Saturn seats are
not ours, don't copy Prism's token). Status at this update: `rig queue list --owned` → `[]`,
`inbox-pending` → `[]`; idle and standing by. Rebuild note: the declared durable chain
(RECAP.md, LEARNED.md) was EMPTY on disk — this file + role.md were the only priming sources.
Status report was sent to orch-lead (who was mid-compaction when it landed).

(Previous update: 2026-12-15 ~07:10Z, after the lead merged+pushed **bridge-visible-failure** and I
cleaned up the worktree and branch.)

## Identity / first moves after a restart

```bash
rig whoami --json                 # seat: dev.worker @ graphraggle (session dev-worker@graphraggle)
rig queue list --owned
rig queue inbox-pending dev-worker@graphraggle
```

Note `rig queue inbox-pending` now **requires** the destination session argument.

Then read this file. Repo: `/home/maverick/work/graphraggle` (cwd). Venv: `.venv/` (Python
3.14, no tiktoken → our token counter is a conservative overcount).
Tests: `.venv/bin/python -m pytest tests/ -q`.
**Current baseline (`origin/master` == local `master` == `b9c5762`): 1923 passed / 2 skipped /
2 warnings / 346 subtests.** Verify again before comparing numbers after a merge.

## State of play

Nothing in my queue: `rig queue list --owned` → `[]`,
`rig queue inbox-pending dev-worker@graphraggle` → `[]`. Standing by for the next assignment.

* processed folder — merged (older)
* LLM fallback + keyword fix — merged `8f557d0`
* qwen4-35b primary / sigma fallback — merged `119f75e`
* bounded-cost rerank gate — merged `0f242bc`
* bge GPU upstream for the gate — merged `3778f71`
* GPU-runbook docs fix — merged `682aac5`
* Compose image pin — merged `2ccea4b`
* **Visible LLM/keyword failure on the bridge — MERGED and PUSHED as `b9c5762`** (row
  `qitem-20261215062809-804f4001b48b7aea`; my commits `8daf51a` code+tests, `54da1e8` docs).
  Worktree `../graphraggle-bridge-visible` removed and branch `worker/bridge-visible-failure`
  deleted with `git branch -d` (proves the merge). Report kept at
  `/home/maverick/work/patches/bridge-visible/handoff-body.md`. The lead read my finding about
  the order-dependent rewrite test and decided: **no queue row for it, they'll decide later.**
* New on master, not mine: the 2026-12-15 incident handoff `9377731` (embeddings moved to sigma,
  `BRIDGE_MAX_TOTAL_TOKENS=64000` live, the qwen4 outage that produced this row), plus briefs
  for *ops* (`max_total_tokens` 64000 capture, `chunk_top_k=60` sweep, host compose pin) and
  *hermes* (answer-quality judges). If any of those find a code problem it will come here.

## What the visible-failure change is (one paragraph, for the next seat)

2026-12-15 04:33–05:42 CET the answer LLM (qwen4-35b on macbookm1 oMLX) returned HTTP 409
("unavailable after a previous load failure"), the gateway's keyword step exhausted 3/3 attempts
with empty lists, retrieval had nothing, and LightRAG answered **every** question with
`No relevant context found for the query.` at HTTP 200, `reference_count=0` — for ~35 minutes an
outage was indistinguishable from a corpus with nothing relevant. Two bugs: `is_canned_failure`
matched only one of the image's **two** no-context literals, and nothing in the bridge separated
"an LLM failed" from "the corpus is quiet". Now `app/observability.py` has
`NO_CONTEXT_CHAT_RESPONSE` + `CANNED_FAILURE_RESPONSES` (both matched — this also fixed
`canned_failure` on the gateway door's own query line, which computes it there), the bridge line
gained **`llm_unavailable`** and **`failure_stage`** (`keyword`|`answer`|null), `app/keywords.py`
gained `INFRASTRUCTURE_REASONS = {http_error, timeout}` + `is_infrastructure_failure()`, and
`answer_ollama_bridge_direct` / `answer_ollama_bridge_pipeline` substitute
`ANSWER_SERVICE_UNAVAILABLE_MESSAGE` ("The answer service is unavailable right now, so this
question was not answered. Please try again in a few minutes.") when the answer/retrieval call
raised (was `return ""`), when it returned 200 with no answer text after `BRIDGE_EMPTY_RETRIES`
(was `""`), or on keyword `fallback` with an infrastructure reason plus a no-context literal.
**Deliberately unchanged:** quality fallbacks (`no_json_found`, `thought_dump`, `missing_keys`)
keep the honest keyword message; `both_lists_empty` (normal on "say hello") is not an outage; a
successful keyword step plus a literal returns the literal untouched (now `canned_failure=true`);
OpenWebUI task prompts still return `""` so an error sentence cannot land in a chat title; no new
settings, no retries, no timeouts. Docs: `docs/04-troubleshooting.md` "Telling an outage from a
corpus that has nothing" (three-row table + the two `podman logs` counts), `docs/06`, and the
2026-12-15 change-log entry.

## Facts worth keeping (do not re-derive)

* LightRAG v1.5.7 has **two** no-context strings: `PROMPTS["fail_response"]`
  (`Sorry, I'm not able to provide an answer to that question.[no-context]`) and the chat route's
  `No relevant context found for the query.` — per the incident brief the latter is at
  `app/api/routers/query_routes.py` ~:616/:721 in the image (I did not read the image myself).
* `extract_keywords` classifies by exception, and `_http_post_chat` calls `raise_for_status()`, so
  409/5xx, connection refused, DNS and a 200-with-a-broken-body-shape all land in `http_error`.
  `unexpected_error` means *our* code raised around the call (`keyword_source="error"`) and is
  deliberately **not** an infrastructure reason.
* `answer_ollama_bridge_pipeline` (`BRIDGE_BACKEND=gateway_pipeline`, non-default) writes **no
  bridge log line** — read the gateway door's query line for it. A hard failure of the door still
  propagates as a door 500 (loud, left alone).
* The `/query` gateway door does **not** fail on a keyword outage: `ok=true`, `data.answer` = the
  literal, its naive fallback pass not triggered (the literal is non-empty), reasons visible in
  `data.query_scope.keyword_step` (`sources`, `attempts`, `failure_reasons`, `seeded`). Left alone
  on purpose: its callers are programs.
* The gateway **does** call `/query/data` — `app/scoped_pass.py:252` in `retrieve_context`, only
  reached by the company-scoped pass (`COMPANY_FROM_QUESTION` +
  `COMPANY_SCOPE_ENFORCEMENT=retrieval`; production runs `citations`). A 500 there is already
  caught → `retrieval_errors["/query/data"]`, `retrieval_route: "query"`,
  `retrieval_fallback_reason: "query_data_http_500"`, retrieval via `/query`; the widening round
  returns empty with `wider_round_no_query_fallback:query_data_http_500`.

## Gate / rerank facts (still true)

* Gate is **live in production** since 2026-12-14: `local/rag-gateway:rerank-gpu-1`,
  bge-reranker-v2-m3 Q8_0 on sigma's RTX 2060 SUPER (`192.168.1.195:8083`),
  `RERANK_GATE_UPSTREAM_SCORE_TRANSFORM=sigmoid`, `RERANK_GATE_MAX_TOKENS_PER_DOC=7500`,
  `RERANK_GATE_TOTAL_TOKEN_BUDGET=0` (off), `RERANK_GATE_UPSTREAM_TIMEOUT=120` with
  `RERANK_TIMEOUT=180` (LightRAG's must stay the larger), `MIN_RERANK_SCORE=0.0` (must stay at
  0.0), `RERANK_ENABLED=false`. Values as documented in `docs/05-known-good-config.md` (~:514).
* This llama-server **rejects a GPU UUID in `--device`**; pin with
  `Environment=CUDA_VISIBLE_DEVICES=<2060 SUPER UUID>` + `--device CUDA0`. `/v1/rerank` echoes the
  request's `model` field and 401s without the bearer key, so the model id is ours:
  `bge-reranker-v2-m3-Q8_0` in both `RERANK_MODEL` and `RERANK_GATE_MODEL`, never a path.
* `docs/ops/rerank-gpu-runbook.md` §4–6 is the troubleshooting path; the one gate default that is
  not "exactly as before" is `RERANK_GATE_SHRINK_RETRY_ON_500=true`.

## Compose facts (since 2026-12-14, after `worker/compose-pin`)

* Repo `compose.yml` has **no `build:`** for `gateway-api`/`ingest-worker`; their image is
  `local/rag-gateway:${GATEWAY_IMAGE_TAG:-latest}` with `pull_policy: never`. Build on purpose:
  `docker compose -f compose.yml -f compose.build.yml build` from a checkout of the tag.
* Production pins `GATEWAY_IMAGE_TAG` in the host `.env`; retagging `:latest` no longer decides
  what starts. `compose.build.yml` may define builds and **nothing else** — no `image:`, no
  `pull_policy:`. Guard tests in `tests/test_compose_config.py` pin all of this, including that
  every `${VAR:-…}` in `compose.yml` is documented in a live doc, and that the installer's
  generated compose stays byte-identical.

## Open items I reported but did not touch (lead's call)

1. **`TestStandaloneRewriteBridge.test_real_rewrite_skips_without_network` fails on untouched
   master when `tests/test_ollama_bridge.py` runs alone** (`'off' != 'skipped_no_history'`) — a
   settings leak from an earlier class; green only in full-suite order. Reproduce:
   `.venv/bin/python -m pytest tests/test_ollama_bridge.py -q`. **Lead: "queue no work, I will
   decide later."** Do not fix unasked; do mention it if it bites.
2. `RERANK_ENABLED` (gateway citation reranker, `app/rerank.py` → `app/api.py`) reads the **same**
   `RERANK_BINDING_HOST` that must point at the gate. Runbook says leave it `false`; the real fix
   is its own variable.
3. Deploy brief `86b7185` still contradicts the corrected docs: C3 says use "the model id the
   server reports" (can put a **path** in the cache key), A1 says `Restart=on-failure` where the
   runbook documents `always`.
4. `scripts/install_rag_stack.sh` still bakes `LLM_MODEL=qwen3.6-35b`; `APP_IMAGE` in that script
   is a **dead knob**; the deploy built with the host's `~/rag-project/Dockerfile` while the repo
   ships `Containerfile` (only one version-controlled).
5. Structure chunker has no size budget — the permanent fix for 7500-token rerank documents.
6. `docs/ops/gl10-stack2-runbook.md` still deploys by retagging `:latest` and never names its
   project directory (`-p`/`-f`).
7. `is_canned_failure` matches by substring, so an answer that *quotes* either literal counts as
   canned. Pre-existing semantics; now applies to both literals.
8. Stricter compose pin option not taken: `${GATEWAY_IMAGE_TAG:?set in .env}`.

## Plane work tracking (operator standing rule, 2026-12-15)

Work is tracked in Plane project **GRAG** (`bfd4e9a9-1ffb-4813-88f8-e44fc3ddd354`). Read
`agents/plane-workflow.md` — it has the state ids. The queue row stays the work order; the issue is
the record. When a queue row **names an issue** (e.g. GRAG-93):

1. read the issue (`get_issue_using_readable_identifier`) and the row;
2. set it **In Progress** (`45b07a8b-d833-4816-bba2-96e164e217d3`) when I start;
3. `add_issue_comment` at each milestone — counts, ids, branch/commit/report paths. **Never** corpus
   text, quotes from documents or answers, secrets or key values;
4. final comment + move to **In Review** (`9ce509e0-7450-4c47-9003-906eb6ccf749`), then hand back
   through the queue as usual;
5. blocked → comment the blocker, leave it In Progress, the lead resolves.

Never **Done** (`b318940a…`) or Cancelled, never delete or edit another seat's issue, never work
outside GRAG. If Plane is unreachable: say so in the hand-back and keep going — the row is
authoritative and the lead mirrors status.

**Getting the tools (this is the part that bites).** A pi seat run by OpenRig does **not** read
`~/.pi/agent/mcp.json`; it reads `$PI_CODING_AGENT_DIR/mcp.json`, which for me is
`/home/maverick/.openrig/state/pi/dev-worker@graphraggle/agent/`. I created that file (2026-12-15)
with only the `plane` entry (launcher `/home/maverick/.config/plane/run.sh`, key in
`~/.config/plane/env`, nothing secret in the config). Verified with `pi mcp list` from my shell:
`plane: connected, 47 tools`. **No pi seat in the rig has an `mcp.json` except mine**, and Prism is
in the same boat (it lives only in `~/.pi/agent/mcp.json`, with its token inline — I did not copy
it). A server added while a session runs needs `/reload` in that pane or a restart; I cannot type a
slash command into my own prompt, so after a restart check `/mcp` (or that `mcp__plane__*` tools are
in the tool list) before claiming Plane works.

**Lead's decisions (2026-12-16 03:24Z).** ops-runner got the same per-seat `mcp.json` (lead did it);
**Saturn seats are not ours — leave them**; **Prism for pi seats is not needed — do not copy its
token** anywhere.

**Two harness facts I proved the hard way — do not re-derive.**
* A pi seat **cannot be `/reload`ed by `rig send`**. Anything sent to a seat pane arrives as a prompt
  message to the occupant (mine literally arrived as "From: orch-lead@graphraggle … /reload"), so it
  never reaches pi's input line and the slash command never runs. I also cannot type into my own
  prompt. What works: the operator typing `/reload` while physically at the pane, or a seat
  **handover/rebuild** (`rig handover dev-worker@graphraggle --source rebuild --reason "load plane
  MCP (seat-local mcp.json added 2026-12-15)"`) — the route the lead used for ops-runner.
* Evidence a pi session has no MCP loaded: **`mcp.log` is absent** from the seat's agent dir (pi
  writes it on connect) and the tool set is only `read/bash/edit/write`. Never claim Plane from
  `pi mcp list` alone — that proves the *server* works, not that this session has the tools.
* `rig queue resolve` (unparking a row blocked on `external:` / `fold:` / `auth:` or a human seat)
  needs the daemon's **operator bearer token** and refuses a seat without it
  (`"what_failed": "missing Authorization header"`). So a row I park on a typed gate can only be
  resolved by the lead/operator — park knowingly and say so in the note. My parked ask row
  `qitem-20261215211309-d897705b60b5b8ff` (blocked on `external:orch-lead-interactive-prompt`, 45m
  wake armed) is theirs to resolve.

As of 2026-12-16 the **seat itself now has the plane tools** (this session). No Plane write had
happened yet. The reload-vs-restart ask row `qitem-20261215211309-d897705b60b5b8ff` was resolved
by the lead via this rebuild; only the lead/operator can run `rig queue resolve`.

## Rules I keep

No task, no work. Claim before starting. Stay inside the brief; report neighbours, don't fix
them. Prove with the full suite and quote the exact line. Never `git push`. Hand back with
`rig queue handoff <id> --to orch-lead@graphraggle --note "<files, what changed, exact test
line>"` and keep the long report in `/home/maverick/work/patches/<row>/handoff-body.md`.
Docs-only rows stay docs-only. Rewrite this file before any compact/restart/end of session.
