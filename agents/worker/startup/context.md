# worker @ graphraggle — session context

Update time: 2026-11-19 ~15:59Z. Rewrite this before any compact, restart or session end.

## Watchdog wake 15:5xZ — handled, nothing owed

Wake row `qitem-20261119155015-31760f45` (escalation: baton `qitem-20261119152009-d294bda5` "unconfirmed delivery,
no pickup evidence > 30 min" at orch-lead) — claimed then closed `done / no-follow-on` at 15:58Z with the
diagnosis in the note. Facts: the **row** was never claimed, but the **work was seen and merged** — `rig capture`
of the lead showed it reading my hand-back and answering; git shows merge `f66ae8f` = tag `structure-cutover-11`,
master `165b8fa`, `origin/master` 0/0. Only the lead's own row transition is outstanding, and that belongs to the
lead; I appended a note recording that to its row (`rig queue update --note`, accepted; state untouched).
**Deliberately did NOT `rig send` the lead this time:** its prompt held typed-but-unsubmitted text
("check hermes progress") and `rig send` would have appended to and submitted its partial command. Its next
backstop is 16:20Z — the scheduler, not me. **No approval gate parked** (unlike the 11-18 07:42Z wake).

## CURRENT ROW — Open WebUI sources — DONE, **merged as `structure-cutover-11`**, cleaned up

Lead 15:21Z: merged to master (`f66ae8f`, pushed, tag `structure-cutover-11`), told me to delete branch+worktree
after verifying, and ruled the two gaps I reported (pipeline backend ignoring `BRIDGE_SOURCES_ENABLED`;
`overnight_loop.py:GATEWAY_ENV_WHITELIST` missing the new keys) **low priority, no action now**. Verified before
deleting: `merge-base --is-ancestor worker/owui-citations master` **and** `origin/master` → yes; worktree clean,
no stash; `git worktree remove ../graphraggle-owui-citations` + `git branch -d worker/owui-citations` (was
`359103c`). Master now `165b8fa` (lead's next brief, for Hermes), `origin/master` 0/0, tag on `f66ae8f`.
Re-ran the suite on master after removal:
**1712 passed, 2 skipped, 2 warnings, 327 subtests passed in 28.30s** — identical to the branch, merge is clean.
My patches remain at `/home/maverick/work/patches/owui-citations/` (not deleted; never glob-delete patches).
Next row expected after Hermes' stack2 verification (the lead has already written that brief: `165b8fa`).

### Older state of the same row (kept for the record)


Row `qitem-20261119133421-bf4a9c6b6da4e94a` (claimed 13:34Z) → handed back ~15:05Z. Body:
`/home/maverick/work/patches/owui-citations-handback-body.md`.
Branch `worker/owui-citations` (worktree `../graphraggle-owui-citations`, still present until the lead merges),
base `origin/master` = `8b13d32`, two commits `7a9f053` (code+tests) + `359103c` (docs).
Patches `/home/maverick/work/patches/owui-citations/000{1,2}-*.patch`; verified by `git am` onto a detached
worktree at `origin/master` + full suite there (1712 / 2 / 327), temp worktree removed. Suite on the branch:
**1712 passed, 2 skipped, 2 warnings, 327 subtests passed in 27.49s** (base 1684/2/327, +28 tests).

Built (lead chose option (b) at 13:53Z): gateway `GET /v1/models` + `POST /v1/chat/completions`
(bearer `RAG_API_KEY`, model **`raggle:latest`**) in `app/api.py`, pure re-packaging in new
`app/openai_bridge.py`, reusing `answer_ollama_bridge_prompt` byte-for-byte (byte-identity test compares the
two doors). New settings: `BRIDGE_CITATIONS_ENABLED` (default **False**), `BRIDGE_CITATION_BASE_URL`
(default "", no host hardcoded), `BRIDGE_CITATION_LIMIT` (12). New log line `endpoint="openai_bridge"`
(citations_emitted / citations_skipped_reason / sources_block_included / stream / reference_count /
answer_chars) sharing the bridge line's request_id. Streaming + citations on replaces the text block with
`url_citation` annotations; non-stream keeps the block (0.12.0 has no annotation handler there). Docs: 06, 07,
08. `citation_sink` threaded into the three bridge answer sites (three one-line `extend`s).

**Corrections/reports in the hand-back:** the lead's "empty url ⇒ annotation dropped" is true only on the
Responses-API branch (~5182), not on the chat-completions delta branch (empty url instead collapses all
documents into one chip — verified by replaying `Citations.svelte`'s dedupe); `answer_ollama_bridge_pipeline`
appends the Sources block without consulting `BRIDGE_SOURCES_ENABLED` (dormant, prod uses `lightrag_direct`);
`scripts/overnight_loop.py:GATEWAY_ENV_WHITELIST` lacks the `BRIDGE_CITATION*` keys so the door cannot be a
loop arm.

**Hermes owes:** the real Open WebUI check on stack2 (chip + row labels for the chosen base,
`citations_emitted > 0`), and the `BRIDGE_CITATION_BASE_URL` value. An http base makes the row labels the URLs
(pinned by a test); a non-http base keeps document names and loses only the link. Per-document viewer = separate
row if the lead wants it.

## The read-only phase (kept so it is not re-litigated)

Goal (the brief): the operator must see, per answer in Open WebUI, which documents it came from. No
model/retrieval change; streaming still works; bypass/title/tag side requests untouched; Sources still stripped
from history; default OFF acceptable. Q1–Q3 answers were sent to the lead (also
`/home/maverick/work/patches/owui-citations-q123.md`). Conclusions:
- **Sources block IS appended** on `/api/chat` regardless of `stream`: `api_chat` (api.py:2035) →
  `maybe_handle_ollama_bridge` (777, claims only model `lightrag:latest`) → append at 598/691/728, gated only
  by **`BRIDGE_SOURCES_ENABLED`** (config.py:337, default True, not in compose.yml → comes from host .env).
  **Lead 13:53Z — prod values: none of `BRIDGE_SOURCES_ENABLED`, `BRIDGE_BACKEND`, `COMPANY_FROM_QUESTION`,
  `COMPANY_SCOPE_ENFORCEMENT` is set in prod .env or the container env, so prod runs the code defaults**
  (sources True, `lightrag_direct`, False, `citations`); the line that runs is the `lightrag_direct` one. The
  bridge "stream" is already one aggregated done chunk. Also from the lead: no host may be hardcoded
  (my earlier 192.168.1.140 guess was unverified and withdrawn) — `BRIDGE_CITATION_BASE_URL` is the only
  source, and they will supply the stack2/prod value when they apply it.
- **Block content = basenames only** (`build_sources_block` 187: basename + ` — company` if the dict has
  company). On the stream path citations are `{"file_path": ...}` only (api.py:676), so no company,
  no URL, no chunk, no claim mapping. **Cannot be richer over Ollama:** OWUI 0.12.0
  `convert_response_ollama_to_openai` / `convert_streaming_response_ollama_to_openai`
  (backend/open_webui/utils/response.py) rebuild a fresh OpenAI template and drop every extra key.
- **Real citations exist only on the OpenAI-compatible path** (verified in a sparse clone of tag v0.12.0,
  commit 15818d8, at `/tmp/owui-src`): middleware.py:5302-5329 reads
  `choices[0].delta.annotations[].url_citation` → emits `type:'source'` events; Chat.svelte:1626 appends to
  `message.sources`; `Messages/Citations.svelte` renders the chip/modal;
  `ContentRenderer.svelte:106 getSourceIds` uses `metadata.name` for inline labels. No `sources`/`annotations`
  handling anywhere in `routers/ollama.py`. `annotations` appear in only two places, both streaming
  (delta 5302; Responses API `output_item.done` 5177) → a **non-stream** completion gets no citations, the
  door must stream. Network egress works here (GitHub fetched fine) — first time this cycle.
- Recommended (b): gateway `POST /v1/chat/completions` + `GET /v1/models` reusing the bridge pipeline
  byte-for-byte, OpenAI SSE, one `url_citation` annotation per reference; Ollama door untouched.
  **Open questions to lead:** (1) (b) now or separate row; (2) what is the
  `192.168.1.195:18020/v1` entry already in `OPENAI_API_BASE_URLS` (compose.yml:85); (3) `url_citation` is
  skipped unless `url` is non-empty — gateway `/documents/<id>` (bearer JSON) vs LightRAG UI :9621 vs
  label-only. Nothing built while (1)-(3) are open.
- Existing test coverage (baseline for the new tests): `tests/test_ollama_bridge.py` has
  `test_sources_block_appended_from_stream_references` (323), `test_sources_off_means_no_block` (345),
  `test_pipeline_backend_uses_query_and_sources_block` (414), history-strip tests (200/217). No test pins
  `BRIDGE_SOURCES_ENABLED` at the route level; route-level stream/non-stream, 0-ref and many-ref are missing.

## Queue state (older)

- **Lead ping 11-19 06:54Z**: sigma reachable again, no new task. Replied 06:5xZ with a one-line
  "responsive, queue empty, over-fetch row handed back, branch awaiting merge, idle." Verified sent
  (`rig send` OK; advisory said lead pane busy). Nothing else done.
- Re-checked after the ping: `rig queue list --owned` → `[]`. (`rig queue inbox-pending` needs a
  destination arg: use `rig queue inbox-pending dev-worker@graphraggle`.)
- **Lead 11-19 06:54Z (2nd)**: the over-fetch row is **merged** into master, tagged
  **`structure-cutover-10`**; told to delete the branch/worktree, stay idle, next brief comes after R2w.
  Done and verified before deleting: `git merge-base --is-ancestor worker/gl10-scoped-overfetch master` → yes;
  worktree clean, no stash. `git worktree remove ../graphraggle-gl10fetch` + `git branch -d` (git confirmed
  merged). Master re-tested after deletion:
  **1684 passed, 2 skipped, 2 warnings, 327 subtests passed in 27.56s** — identical to the branch count, so
  the merge carried the work intact. Patch series left in place at `/home/maverick/work/patches/gl10-overfetch/`
  (not asked to delete; never glob-delete patches).

- **GL-10 scoped over-fetch** row `qitem-20261118052603-43a5b985d65ffa95` — done and **handed back**
  (lead row `qitem-20261118070941-7b848bdf`). Body:
  `/home/maverick/work/patches/gl10-overfetch-handback-body.md`.
- Queue otherwise empty. **Do not invent work; wait for the next row.**
- **Watchdog wake 07:42Z** (`qitem-20261118074048-fbc33f79`, wake-escalation for my own baton) — closed as
  `escalation` → `operator-human@kernel`. Diagnosis, verified by `rig capture`: the handoff **did** reach the
  lead (its pane shows the 07:09Z envelope and the lead mid-command reading the row + branch diff); the stall
  is a **Bash approval gate parked in the lead's terminal** ("This command requires approval … 1 Yes / 2 Yes
  +don't-ask / 3 Yes +auto-mode / 4 No") for `rig queue show … | python3 -c …; git log --oneline
  3d0460c..worker/gl10-scoped-overfetch; git diff --stat …`, which holds the lead's turn so it cannot claim.
  I did not touch that gate (`rig send` is correctly refused at a `selection_prompt`; `--dangerously-interact`
  would be selecting an option in a gate I cannot act through). Baton `qitem-20261118070941-7b848bdf` stays
  pending/unclaimed at orch-lead — obligation intact, nothing re-sent, work unchanged.
- Earlier rows this cycle handed back and merged into local `master`: GL-10 core, measurement kit,
  `/query/data` cost fix, missing-`query` fix, basename join fix, refusal/cap/semantics/scorer,
  scoped-pass follow-ups, and this over-fetch row (awaiting merge).
- Session note: an ECONNREFUSED to sigma 192.168.1.195:1234 stalled this row ~50 min mid-edit; nothing was
  lost, the half-written `_scaled_sizes` was still in the worktree, lead nudged and I resumed.

## Over-fetch work — now on master (no branch of mine is outstanding)

Merged by the lead as `3d0460c..31fec4d` (= tag `structure-cutover-10`); master head is now
`8b13d32` (lead's R2w brief). Branch `worker/gl10-scoped-overfetch` and worktree
`../graphraggle-gl10fetch` **deleted** on the lead's instruction, after verifying full merge.

```
5d748de  app/scoped_pass.py + app/config.py + app/observability.py + scripts/score_gl10_run.py + tests
09e4a0a  docs/08-change-log.md
326cd1d  docs/decisions/gl10-scoped-retrieval-design.md
31fec4d  docs/ops/gl10-stack2-runbook.md  (new R2w arm)
```

## What this row established (so it is not re-litigated)

- **Recall loss is in the filter, not the prompt.** cutover-9 R2: 1056 refs → 614 kept; 246 other-company +
  90 unattributable + 100 ambiguous + 116 over-cap discarded, while 94,576 prompt chars went unused. With the
  honest refusal prompt in, that became `refused_wrong` 4 → 21 while `hallucinated` fell 43 → 28.
- **New settings** (`app/config.py`): `COMPANY_SCOPED_RETRIEVAL_MULTIPLIER` (**default 1** → payload untouched),
  `COMPANY_SCOPED_RETRIEVAL_CEILING` (200), `COMPANY_SCOPED_RETRIEVAL_FLOOR` (3).
- **Only `top_k`/`chunk_top_k` are rewritten**; `enable_rerank`, `max_*_tokens`, `conversation_history`
  survive (test-pinned on a bridge-shaped payload) → the bigger pool is reranked, not just longer.
- **Widening round** (floor not reached): `m×2`, one extra round, and never allowed to add a generation —
  skipped when the first round paid one on `/query` (`first_round_paid_a_generation`), and the wide round
  itself uses `allow_query_fallback=False` (`wider_round_no_query_fallback:<x>`). Also skipped at multiplier 1
  (`over_fetch_multiplier_1`) and at the ceiling / no-sizes (`at_retrieval_ceiling`,
  `no_sizes_in_payload_base`). Wide round wins only if strictly better on blocks→prompt then kept refs; ties
  keep round 1. `model_calls` stays 1 on widened rows.
- **Counters** (meta + `scoped_pass_*` log + scorer): `retrieval_rounds`, `retrieval_calls` (HTTP calls;
  rounds is the bounded one), `retrieval_multiplier`, `retrieval_top_k_requested`,
  `retrieval_chunk_top_k_requested`, `retrieval_not_scaled_reason`, `retrieval_widened`,
  `retrieval_widening_kept`, `retrieval_widen_skipped_reason`, `references_returned`,
  and per-round `retrieval_rounds_detail[]` (asked/returned/kept/fallback_reason/errors). Scorer:
  `widened_rows`, `widening_kept_rows`, sums, and histograms (`retrieval_multipliers`,
  `retrieval_top_k_requested`, `retrieval_chunk_top_k_requested`, `retrieval_not_scaled_reasons`,
  `retrieval_widen_skipped_reasons`).
- **Rerank read-out (unchanged code):** gateway door sends **no `enable_rerank`** in either the scoped or the
  ordinary payload → server default rules; bridge door carries `BRIDGE_ENABLE_RERANK` + token budgets into the
  scoped retrieval; the gateway's own cross-encoder (`apply_scope_rerank_truncate`) reranks the *displayed*
  citations after the answer and never re-orders the scoped prompt; the bridge door never calls it.
- **Test discipline:** `FakePerRoundRetrieval` (per-round `/query/data` bodies; an Exception entry fails that
  round) — a same-pool fake cannot prove widening helped. One test pushes a real pass's meta through the real
  observability projection; scorer tests score real emitted projections.
- **Deliberately not touched:** unattributable rule (stack2 contamination = Solvay-era docs with no
  `documents` row); the duplicate `"second_model_call"` key literal in `company_scoped_pass`'s meta (dead,
  cosmetic — reported to lead); `scripts/overnight_loop.py:GATEWAY_ENV_WHITELIST` (no `COMPANY_*` keys →
  GL-10 arms can't be loop arms today; reported).

## Open — waiting on the lead

1. ~~Merge `worker/gl10-scoped-overfetch`~~ **done by lead 11-19 (cutover-10)**. Hermes re-run = **R2w**
   (R2 + multiplier 3, floor 3, ceiling 200) — the lead's run, not mine.
   Acceptance: scoped_correct ≥ 35/58, refused_wrong ≤ R0 level, hallucinated ≤ 28, leaks 0, cross 18/18,
   latency per row. Report the `references_returned` vs `retrieval_top_k_requested` pair.
2. Unverified offline (needs the stack or the source): whether `/query/data` bounds the *returned* reference
   payload by `max_total_tokens`; whether `mode: bypass` honours `conversation_history`.
3. GL-10 product calls: `retrieval` vs `citations` enforcement; the `.json`/manifest ingestion finding;
   the ambiguous-100 probe-hygiene call (a manifest held by only one company IS citable).
4. Earlier pending: `COMPANY_QUALIFIED_FILE_SOURCE` policy; pin `gl13-v2 + gl13b-v2` (117) or `gl13b-v2`
   alone (68); the 6 listed-but-unfixed GL-13 rows; history-carrying round for `gl13/hq08`.
5. Hermes still owes: judge-only GL-13 re-score and the fixed M1 reference-shape probe.

## Repo facts / discipline

- Repo root `/home/maverick/work/graphraggle`; worktrees have no venv of their own — run
  `/home/maverick/work/graphraggle/.venv/bin/python -m pytest tests/ -q` from inside the worktree and report
  the exact line. Never `git push`.
- Local `master` head: `165b8fa` (lead's Hermes stack2-verification brief for the citations door) on top of
  merge `f66ae8f` = tag **`structure-cutover-11`** (my `worker/owui-citations` series merged), on `8b13d32`
  (R2w brief) and tag **`structure-cutover-10`** = `31fec4d` (over-fetch series). `origin/master` is 0/0 with
  local master; the lead pushes.
- Worktrees (21 incl. main): `-gl10follow`, `-gl10refuse`, `-gl10join`, `-gl10q`,
  `-gl10data`, `-gl10kit`, `-gl10`, `-boundary-diff`, `-company-scoping`, `-gl08b`, `-gscorer`, `-idprobes`,
  `-unanswerable`, `-gl13`, `-gl13b`, `-m1evidence`, `-m1probe`, `-m1reader`, `-synthco`, `-ingest-fixes`.
  `git worktree prune` before re-adding a path.
- **Shell/test gotchas:** one commit per tool call; never glob-delete patch files; each series' patches in its
  own subdirectory; single-quote `rig queue` arguments (backticks = command substitution); a python heredoc
  mangles backslashes; multi-line `oldText` in edits must match the file's real wrapping — and a trailing
  newline inside `oldText` can join two statements (happened here, caught by reading the region back).
  `rig queue get` does not exist: use `rig queue show <id> --full`.
- Test-double discipline: strict fake (`LIGHTRAG_REQUEST_FIELDS` whitelist, rejects missing `query` and unknown
  top-level keys), fixtures produced by the real emitter/real seeding — hand-written lookalikes hid the
  missing-`query` bug and the scorer's flat-key AttributeError.
- Probe discipline: probe content never committed; reports are counts/ids/shas; probe files mode 600 off-repo.
  GL-10 set `/home/maverick/work/synthetic-co-probes/gl10/` (98 rows). GL-13 scored sets immutable;
  corrected copies in `gl13-v2/`, `gl13b-v2/`.
- Environment: pypdf / python-docx / tiktoken NOT installed (the 2 skips); poppler `pdftotext` and
  python-pptx installed.

## Next step

**Idle; nothing in flight, no branch or worktree of mine to keep.** The citations row is merged
(`structure-cutover-11`) and cleaned up. The next row comes after Hermes verifies the door on stack2. Do NOT act
on the `BRIDGE_SOURCES_ENABLED` pipeline-backend gap or the loop `GATEWAY_ENV_WHITELIST` gap — the lead ruled
them low priority, no action. After any compaction re-run `rig whoami --json` and `rig queue list --owned`
before concluding anything.
Network note: GitHub egress works from this seat (Open WebUI tag v0.12.0 cloned to `/tmp/owui-src`, commit
`15818d8`, sparse: `backend/open_webui` + `src/lib/components`); re-clone if /tmp is gone. If the lead asks for the
cosmetic `second_model_call` duplicate-key cleanup, it is one edit in `company_scoped_pass`'s meta dict.
