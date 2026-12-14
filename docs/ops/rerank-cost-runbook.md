# Rerank cost runbook — the gate

Audience: whoever operates the stack, and whoever has to explain why an answer was slow
or why a citation moved.

Status: **built, off by default.** Nothing in this change is active until
`RERANK_GATE_ENABLED=true` is set and `RERANK_BINDING_HOST` on the LightRAG container is
pointed at the gateway. With the flag off the code path does not exist: no endpoint
answers, no cache file is created, no behaviour changes.

> **Read [`rerank-gpu-runbook.md`](./rerank-gpu-runbook.md) first for the profile
> production should deploy.** Since this document was written the upstream has changed:
> bge-reranker-v2-m3 on sigma's RTX 2060 SUPER, which measured **ahead of no-rerank** where
> jina-on-macbookm1 measured **behind** it (§5, item 4). This file stays the cost story —
> why one question could make macbookm1 rank hundreds of thousands of tokens, and how the
> gate bounds it — and the macbookm1 profile, which is still the fallback upstream and still
> needs the 20 000-token budget that the GPU profile turns off.

---

## 1. The problem, in production terms

Retrieval asks a reranker to order the candidate chunks. Inside LightRAG v1.5.7 that
request is built by `apply_rerank_if_enabled` (`lightrag/utils.py:6164`) and sent by
`generic_rerank_api` (`lightrag/rerank.py:322-340`), and it has three properties that
matter on a box that also serves embeddings and the answer LLM:

1. **Every candidate, whole, in one POST.** There is no candidate cap and — on the `jina`
   binding production uses — no per-document limit. `enable_chunking` and
   `max_tokens_per_doc` are only ever passed for the `cohere` binding
   (`api/lightrag_server.py:2373-2423`), so `RERANK_MAX_TOKENS_PER_DOC` does nothing here.
   With structure chunking's ~7500-token ceiling, one question can be tens of thousands
   of tokens of ranking work.
2. **Order of operations is rerank → `MIN_RERANK_SCORE` → `CHUNK_TOP_K` → token
   truncation.** The reranker therefore sees everything it will ever rank, before any
   narrowing happens. Retrieval parameters shrink what happens *after* it.
3. **Failure is amplified.** `generic_rerank_api` retries three times on any
   `ClientError`/`ClientResponseError` (`lightrag/rerank.py:232-238`), and
   `RERANK_TIMEOUT` cancels only the client side — macbookm1 keeps ranking. One oMLX 409
   "model busy" became up to three identical 400–700 s jobs on a machine that was already
   saying no.

That is why reranking was switched off on 2026-12-14. This change is what makes it
possible to switch it back on: the amount of ranking a question can buy becomes a number
we set, and a refusal becomes an opinion-free answer instead of three more jobs.

## 2. What the gate is

`RERANK_BINDING_HOST` is, to LightRAG, only a URL handed to `aiohttp.post`
(`api/config.py:894`, `lightrag/rerank.py:349` — verbatim, no path appended). Pointing it
at the gateway's `POST /internal/rerank` puts one of our own components in the middle of
every door that reranks — `/query`, the scoped pass, generation, the GraphRAG door, the
Ollama bridge — without forking or patching LightRAG.

```
Open WebUI → gateway → LightRAG ──POST /internal/rerank──► gateway ──bounded──► oMLX
                                                                        │
                                                                        └── sqlite score cache (state/)
```

Three promises, each with a test behind it (`tests/test_rerank_gate.py`):

| Promise | Mechanism |
|---|---|
| **Never fails upward.** Any upstream problem returns HTTP 200 carrying the caller's own order. | A 5xx here would be retried three times by LightRAG against a busy box; `status=neutral_*` says it happened. |
| **One call at a time.** Two questions never overlap on macbookm1. | A process-wide semaphore (`RERANK_GATE_CONCURRENCY=1`) plus a bounded wait queue: callers past `RERANK_GATE_QUEUE_LIMIT` are answered with "no opinion" instead of lengthening a queue. |
| **A started call is never abandoned.** | The upstream call runs as its own `asyncio.shield`ed task and writes its scores to the cache when it finishes, even if LightRAG stopped waiting at `RERANK_TIMEOUT`. The next attempt is a cache hit, not a second 400 s ranking. |

One pause-and-retry, on 409 only (`RERANK_GATE_RETRY_PAUSE_SECONDS`), then silence.
Everything else is a single attempt.

The bound itself lives in `app/rerank_plan.py`: take the caller's first
`RERANK_GATE_CANDIDATE_CAP` candidates, truncate each to
`RERANK_GATE_MAX_TOKENS_PER_DOC`, then stop adding documents once
`RERANK_GATE_TOTAL_TOKEN_BUDGET` is spent. Tokens are counted with
`app.structure_chunker.token_count` — the same ruler the chunker budgets with (tiktoken
`cl100k_base` when installed, the documented conservative overcount otherwise, and the
request log says which one was used).

## 3. Recommended defaults, and why those numbers

These are the values already in `app/config.py`, so an operator who sets nothing else gets
them. Worst case per question = `min(cap × per-doc, total)` = **min(32 × 768, 20000) =
20 000 tokens of ranking work**, in one request, one at a time.

| Setting | Default | Reasoning | What would change it |
|---|---|---|---|
| `RERANK_GATE_CANDIDATE_CAP` | `32` | The rerank result is only used to choose `CHUNK_TOP_K=20` chunks. Ranking 32 to pick 20 keeps every plausible winner; 64 doubles the cost to reorder things below the cut. It is also above `DEFAULT_TOP_K=40`'s usual yield after dedupe, so on today's retrieval it rarely binds at all. | Measure `dropped_by_cap` in the request log. If it is consistently > 0 *and* the eval's citation order changes when the cap is raised, raise it. |
| `RERANK_GATE_MAX_TOKENS_PER_DOC` | `768` | The production reranker at the time (`jina-reranker-v3-mlx`) accepts long documents, so this was a cost policy, not a model limit. It is above the ~512-token span most cross-encoders are trained on. | **Measured 2026-12-14, and it moved**: on bge-reranker-v2-m3, whole documents scored 90/100 against 88/100 at 768 tokens, for 4× the time (466 s vs 111 s over 100 probes). On a GPU that answers in single-digit seconds the quality is worth buying, so the GPU profile sets this to `7500`. Keep `768` on macbookm1, where the same request took 6.5–16 s. See `documents_truncated`. |
| `RERANK_GATE_UPSTREAM_MAX_DOC_TOKENS` | `7500` | New with the GPU upstream: the **upstream's own** per-document input limit (`llama-server -c 8192` answers HTTP 500 above 8192), with 692 tokens of headroom because our token counter is not the model's tokenizer. It *clamps* the row above — the smaller of the two wins — so a cost policy of `0` ("send whole documents") cannot produce a refused request. Detail: GPU runbook §4. |
| `RERANK_GATE_UPSTREAM_SCORE_TRANSFORM` | `none` | `none` keeps jina's numbers as they arrived. llama.cpp's `--reranking` server returns bge's **raw logit** (measured about -11 … +12), which LightRAG compares against `MIN_RERANK_SCORE`; `sigmoid` re-expresses it in `(0, 1)` strictly monotonically, so the order cannot change. Set it to `sigmoid` for the GPU profile. |
| `RERANK_GATE_SHRINK_RETRY_ON_500` | `true` | If a batch is refused (the oversize case above), resend that batch **once** without its largest document — strictly smaller, so it cannot add load — and give the dropped document no opinion. A second refusal stops; the batch fails open. Timeouts never trigger it. |
| `RERANK_GATE_TOTAL_TOKEN_BUDGET` | `20000` | The number that actually bound the macbookm1 profile: the per-question ceiling on the shared box, keeping the *shape* of today's ranking while capping the worst case. | **Off (`0`) on the GPU profile**, where cap × clamp is the ceiling and *measured* 204 707 tokens took about 15 s on the idle 2060 SUPER. Keep it on macbookm1 and set it from the measured ranking time in §5, not from theory. |
| `RERANK_GATE_BATCH_SIZE` | `0` (one batch) | One request is today's shape, and merging scores across batches is only sound if the reranker scores each (query, document) pair independently. That is a property of `jina-reranker-v3-mlx` we have not measured, so it is off until it is measured. | Measure it: score 20 documents in one request, then in 5 requests of 4, and compare. Equal ⇒ batching is free and lowers oMLX's peak. |
| `RERANK_GATE_CONCURRENCY` | `1` | The point of the change. macbookm1 serves LLM, embeddings and rerank from one process. | Only raise it when the reranker moves to its own host. |
| `RERANK_GATE_QUEUE_LIMIT` | `8` | Past eight waiting questions the box is behind by minutes; a ninth caller deserves an honest opinion-free answer, not another ranking job. | Lower it if the query door's own timeout starts firing. |
| `RERANK_GATE_UPSTREAM_TIMEOUT` | `900` s | Deliberately generous. The operator's rule is that latency alone is not a cap, and a timeout that abandons a running ranking is how duplicate work reaches the box — the shield means we do not need a short timeout for safety. | Lower it only together with LightRAG's `RERANK_TIMEOUT`; ours above theirs, always. |
| `RERANK_CACHE_PATH` | `state/rerank_cache.sqlite3` | `./state` is already mounted into `gateway-api` and `rag-ingest-worker` (`compose.yml`), so a cache that survives a restart needs no new volume. | — |
| `RERANK_CACHE_MAX_ROWS` / `_TTL_DAYS` | `20000` / `30` | Scores are 3 hashes' worth of row: 20 000 rows is a couple of megabytes. Rows are evicted LRU on every write so the cap is a real bound, and unused rows expire after 30 days; a row that is still being asked for is refreshed and kept. | `POST /internal/rerank/stats` reports `rows` and `size_bytes`. |

The cache keys are `sha256(version | query)` and `sha256(version | model | sent text)`.
Neither the question nor the document text is stored, and the model id is in the key, so
swapping the reranker invalidates every score by construction. Changing the truncation
setting changes the sent text, which changes the key: a score earned on a truncated
document can never be read as a score for the whole one.

## 4. Turning it on (Hermes / ops)

Two containers change, and the two tokens must match. Everything below goes in `.env`,
which both containers already read.

**This block is the macbookm1 profile.** For sigma's GPU upstream use the checklist in
[`rerank-gpu-runbook.md`](./rerank-gpu-runbook.md) §5 instead — different host, model id,
`RERANK_GATE_UPSTREAM_SCORE_TRANSFORM=sigmoid`, per-document 7500, budget off, and a
different timeout pair (120 / 180 rather than 900 / 960). The rules are the same on both:
LightRAG's `RERANK_TIMEOUT` larger than ours, and `MIN_RERANK_SCORE=0.0`.

```bash
# ── gateway-api: the gate ────────────────────────────────────────────────
RERANK_GATE_ENABLED=true
RERANK_GATE_TOKEN=<generate one: openssl rand -hex 32>
RERANK_GATE_UPSTREAM_HOST=http://192.168.1.190:1234/v1     # or the full /rerank URL
RERANK_GATE_UPSTREAM_API_KEY=<whatever oMLX needs today, if anything>
RERANK_GATE_MODEL=jina-reranker-v3-mlx        # must equal RERANK_MODEL; it also keys the cache

# ── lightrag-server: point the binding at the gate ───────────────────────
RERANK_BINDING_HOST=http://gateway-api:8000/internal/rerank
RERANK_BINDING_API_KEY=<the same value as RERANK_GATE_TOKEN>
RERANK_MODEL=jina-reranker-v3-mlx
RERANK_BY_DEFAULT=True          # the gate is what makes this affordable again
RERANK_TIMEOUT=960              # LightRAG's patience: must be LARGER than our upstream timeout
```

Then `docker compose up -d` (both services recreate).

Notes that matter:

* **`RERANK_BINDING_API_KEY` is the gate's token, not oMLX's key.** LightRAG sends it as
  the `Authorization` header of its rerank request; the gate authenticates it with
  `RERANK_GATE_TOKEN` and uses `RERANK_GATE_UPSTREAM_API_KEY` for oMLX. If those two are
  confused the symptom is `401` in the LightRAG log and no rerank at all.
* **`RERANK_TIMEOUT` (LightRAG's) must be the larger number.** Ours
  (`RERANK_GATE_UPSTREAM_TIMEOUT`, default 900 s) is how long we let macbookm1 finish;
  theirs is how long LightRAG waits for us. If theirs is smaller, the caller gives up
  before we do and the question pays for a ranking it never reads - which is survivable
  (the shield caches the result) but wasteful, and it is the shape of the incident.
  Prod's current value is 600, so either raise it to 960 or set
  `RERANK_GATE_UPSTREAM_TIMEOUT=540`. Write the pair down together; do not tune one alone.
* **`MIN_RERANK_SCORE` must stay at `0.0`** (it is today). On a fallback the gate returns
  scores in a `[0.5, 1.0]` band that express order and nothing else; a threshold above
  that band would silently discard every chunk on exactly the requests where the reranker
  was unavailable.
* **`RERANK_MAX_TOKENS_PER_DOC` / `RERANK_ENABLE_CHUNKING` stay irrelevant** — they are
  `cohere`-binding-only inside LightRAG. Truncation happens in the gate.
* **Rollback is one line per container**: delete `RERANK_BINDING_HOST` (LightRAG goes
  back to talking to oMLX directly) or set `RERANK_GATE_ENABLED=false` (the endpoint
  returns 404, and LightRAG's own retry behaviour returns — which is why the first option
  is the better rollback).
* Verify with a real question, not a health check:

```bash
curl -s -X POST http://localhost:8020/internal/rerank/stats \
     -H "Authorization: Bearer $RERANK_GATE_TOKEN"
# gate.requests must increase when you ask a question, and the last
# {"event":"rerank_gate",...} line in the gateway log must show status=scored.
```

An unauthenticated `POST /internal/rerank` must return `401`; with
`RERANK_GATE_ENABLED=false` it must return `404`. If it does not, stop and fix that before
reranking anything: the gateway's port is published to the host, so an open gate is an
open spend-button on macbookm1.

## 5. What to measure afterwards

The change moves rerank cost under a number; whether that number is right is a
measurement, and these are the five that decide it.

1. **oMLX ranking time and refusals.** From the oMLX server log: seconds per
   `/v1/rerank` request and the count of 409/overloaded refusals, before vs after. The
   claim being tested is "≤ 20 000 tokens ranks in tens of seconds, not hundreds". If it
   does not, lower `RERANK_GATE_TOTAL_TOKEN_BUDGET` and re-check quality. For comparison,
   the same 100 probes on the GPU upstream took 1.5–10 s per call at up to 240 000 tokens
   — *measured*, and the reason that profile runs with the budget off.
2. **What the bound actually cost**, from the gateway log (`{"event":"rerank_gate",...}`,
   one line per request): `candidates_in` vs `candidates_planned`, `dropped_by_cap`,
   `dropped_by_budget`, `documents_truncated`, `tokens_planned`, `token_counter`. If
   `dropped_by_budget` is 0 on every request, the budget is not binding and the cap is
   doing the work — say so and resize the pair deliberately instead of drifting.
3. **Fail-open rate**: count of `status=neutral_*` over `POST /internal/rerank/stats`
   (`gate.neutral_responses`) against `gate.requests`. Nonzero is not an outage — it is
   the honest answer — but a rising count *is* the capacity signal. On the macbookm1
   profile that used to mean "the box is full and needs a separate reranker host"; the GPU
   profile is that host, so now it means sigma's server or card, and what you get back is
   the pool order, which is the *measured* 87/100 baseline rather than a guess.
4. **Answer and citation quality**: the eval probe set with the gate on vs reranking off,
   plus the citation-order diff. **Answered offline on 2026-12-14** on the 100 answerable
   probes (*measured*, evidence_in_context, same candidate pools): no rerank **87**,
   jina-on-macbookm1 bounded **81** (2 probes gained, 8 lost), bge-on-sigma at 768 **88**,
   bge whole-document **90**, with per-call wall times of 6.5–16 s (jina) against
   0.97–2.24 s (bge-768) and 1.5–10 s (bge whole-document). Two conclusions: the reranker
   mattered more than the budget (`RERANK_GATE_CANDIDATE_CAP` was not the binding quality
   constraint on this probe set), and reranking was not worth having on jina at all. Source:
   `agents/ops/scratch-parity/REPORT.md`, queue `qitem-20261214123325-735291dbc6997fcf`.
   Still owed: the same replay **on production**, which is GPU runbook §6.7.
5. **Cache value**: `cache.hits` / `cache.misses` / `rows` from
   `/internal/rerank/stats`. Expect real hits from Open WebUI re-asking the same question
   with the same retrieval; near-zero means the retrieval layer is not producing repeat
   (query, chunk) pairs and the cache is dead weight that can be turned off with
   `RERANK_CACHE_MAX_ROWS=0`.

Also worth a glance, not a decision: `queue_rejects` (are we turning work away?) and
`internal_errors` (should stay 0; if it moves, that is a bug report, not a tuning input).

## 6. What this is not

* **Not a fix for unbounded chunks.** The structure chunker has no size budget, which is
  the underlying reason a single rerank document can be 7500 tokens. The gate caps what
  the reranker pays for; the chunker is where that cost is created. That is a separate
  change and it is the permanent one.
* **Not a timeout, deadline or retry policy.** There is none, deliberately: latency alone
  is not a cap on this stack, and an abandoned ranking is how the load doubled.
* **Not the citation reranker.** `app/rerank.py` reorders citations after the answer and
  is already bounded (≤ 5 documents, 4 000 characters each, 10 s, failure keeps the
  original order). It is unchanged by this work and does not go through the gate.
* **Not a LightRAG patch.** Nothing in the image is modified; the only change on that side
  is where `RERANK_BINDING_HOST` points.

## 7. Where the code is

| File | What lives there |
|---|---|
| `app/rerank_plan.py` | The bound: cap, per-document truncation, token budget, batching, neutral scores, assembling the response. Pure, no I/O. |
| `app/rerank_cache.py` | The sqlite score cache: keys, LRU + TTL, degrade-to-miss on every failure. |
| `app/rerank_gate.py` | The caller: semaphore, queue limit, shielded calls, one 409 retry, counters, the fail-open rule. |
| `app/api.py` | `POST /internal/rerank`, `POST /internal/rerank/stats`. |
| `app/auth.py` | `require_gate_token` — 404 disabled, 401 unauthenticated. |
| `app/config.py` | Every `RERANK_GATE_*` / `RERANK_CACHE_*` default in one block. |
| `tests/test_rerank_plan.py`, `test_rerank_cache.py`, `test_rerank_gate.py`, `test_rerank_gate_endpoint.py` | The proofs, including "a caller that gives up does not cancel the work". |
