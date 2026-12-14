# Rerank on sigma's GPU — the bge profile

Audience: whoever starts the reranker, whoever edits the production `.env`, and whoever has
to explain why an answer's citations moved after a reranker swap.

Status: **the operator gave GO on 2026-12-14 and the deploy is in flight** — sigma's reranker
running as a systemd user service (proved), gateway images moving to `rerank-gpu-1` (repo
master `3778f71`). Ask the ops seat's report for what is actually live; this file says what to
run and what to check. The gate itself — `app/rerank_gate.py`, endpoint `POST /internal/rerank`
— and why it exists are covered by
[`rerank-cost-runbook.md`](./rerank-cost-runbook.md); this document is about the upstream it
now talks to: **bge-reranker-v2-m3 on sigma's RTX 2060 SUPER**, because that is what the
measurements favour.

Everything marked *measured* came from the ops seat's offline replay of the 100 answerable
probes on stack2 (`agents/ops/scratch-parity/REPORT.md`, queue
`qitem-20261214123325-735291dbc6997fcf`, 2026-12-14) and its speed test
(`~/rag-rerank/REPORT.md` on sigma).

> **Corrected the same day, from the deploy.** Sections 2 and 3 originally told you to pin the
> GPU with `--device <GPU UUID>`. That is **wrong for this llama-server** — it answers
> `invalid device: GPU-…` and, under `Restart=always`, restart-loops. The working form is
> `Environment=CUDA_VISIBLE_DEVICES=<UUID>` plus `--device CUDA0`, and it is what is running on
> sigma. The model-id note was corrected in the same pass: llama.cpp echoes the request's
> `model` field, so the id is ours to choose, not the server's to report. Both corrections came
> from the ops seat proving it on the machine, not from this file.

---

## 1. Why the upstream is changing, in one table

*measured*, evidence_in_context over the same 100 probes, same candidate pools:

| method | score | wall per call (min / median / max) |
|---|---|---|
| no rerank (pool order) | **87 / 100** | — (no call) |
| jina-reranker-v3-mlx on macbookm1, bounded input (cap 32, 768 tok/doc) | **81 / 100** | 6.50 / 8.81 / 16.33 s |
| bge-reranker-v2-m3 on sigma, same bounded input (bge-768) | **88 / 100** | 0.97 / 1.10 / 2.24 s |
| bge-reranker-v2-m3 on sigma, whole documents (bge-full: cap 32, 7500 tok/doc, no total budget) | **90 / 100** | 1.46 / 4.44 / 9.96 s |

Three things follow, and they are the reason for this change:

1. **jina reranking was worse than not reranking** (81 vs 87): on this probe set it moved
   evidence *out* of the top 20 more often than it moved evidence in (gained 2, lost 8).
2. **bge is ahead of the baseline**, and ahead of jina, at roughly a fifth of the time.
3. **Truncating documents to 768 tokens costs about 2 points** (88 → 90) and saves about
   4× the time (111 s vs 466 s for 100 calls). On a GPU that answers in single-digit
   seconds, the quality is the thing worth buying.

Pool sizes over those probes: min 32, **median 60**, max 60 — so `RERANK_GATE_CANDIDATE_CAP=32`
is doing real work on most questions, and that is worth watching after deploy (§6).

## 2. The server

Sigma has three GPUs. The 4060 Ti and 5060 Ti serve the LLM and must not be touched; the
**2060 SUPER (8 GB) is the reranker's**.

**Pin the GPU by restricting enumeration, not by llama.cpp's label.** This is the corrected
form; the first version of this runbook said `--device <GPU UUID>`, and the ops seat proved
during the 2026-12-14 deploy that **this llama-server rejects it** — `invalid device:
GPU-…` — which under `Restart=always` is a restart loop rather than a clean failure.
What works, as tested on sigma:

* restrict the process to one card with the driver's own variable:
  `CUDA_VISIBLE_DEVICES=<2060 SUPER GPU UUID>`;
* then say `--device CUDA0`, which inside that restricted view **is** the 2060 SUPER.

That keeps the property the label form was reaching for and drops its fragility: llama.cpp's
`CUDA0/CUDA1/CUDA2` numbering follows enumeration order, so `--device CUDA2` (what the speed
test ran, and what `llama-server --list-devices` reported for the 2060 that day) silently
means a different card after a driver update or a GPU hotplug change. Under
`CUDA_VISIBLE_DEVICES` there is exactly one card to number, so `CUDA0` cannot drift onto an
LLM GPU.

```bash
nvidia-smi --query-gpu=index,name,memory.used,memory.total,gpu_uuid --format=csv
# record the UUID of the NVIDIA GeForce RTX 2060 SUPER; re-check `memory.used` afterwards
```

Model, as downloaded and verified by the ops seat:

| | |
|---|---|
| Repository | `gpustack/bge-reranker-v2-m3-GGUF` (Hugging Face) |
| File | `bge-reranker-v2-m3-Q8_0.gguf`, about 0.6 GB |
| Path on sigma | `~/rag-rerank/models/bge-reranker-v2-m3-Q8_0.gguf` |
| sha256 | `a43c7c9b…aa1d3` — **abbreviated here; take the full value from `~/rag-rerank/REPORT.md` on sigma and record it in the production change note.** It was verified there against the Hugging Face LFS oid. Do not deploy against a sha you cannot complete. |
| License | Apache-2.0 (from the model card, recorded in that report) |
| Model id label | `bge-reranker-v2-m3-Q8_0` — **ours, not the server's.** The ops seat confirmed on sigma that `/v1/rerank` echoes whatever the request's `model` field says (and falls back to the loaded file path when the field is omitted), so the id you see on the wire is not a fact to copy from the server. It is a label, and the only thing it must match is the other place we write it: `RERANK_MODEL` and `RERANK_GATE_MODEL`, because that string keys the gate's score cache. **Do not use the file path**: the same label then silently changes the moment somebody moves the GGUF, and every stored score is invalidated for no reason. One label, chosen once, in both containers. |

Run it (interactive/manual start — the unit in §3 is the same command with the pin in `Environment=`):

```bash
CUDA_VISIBLE_DEVICES=<2060 SUPER GPU UUID> /usr/bin/llama-server \
  --device CUDA0 \
  --reranking --pooling rank \
  -m ~/rag-rerank/models/bge-reranker-v2-m3-Q8_0.gguf \
  -ngl 99 -c 8192 -b 8192 -ub 8192 -np 1 \
  --host 0.0.0.0 --port 8083 \
  --api-key-file ~/rag-rerank/.key          # chmod 600; never on the command line
```

Two flags are load-bearing and are the source of the two limits the gate now enforces:

* **`-c 8192` is a per-document input limit.** One document longer than 8192 tokens is
  answered **HTTP 500**. Total request tokens are *not* limited: *measured* 100 × 2500 =
  204 707 tokens in about 15 s on the idle card.
* **`-np 1`** means one slot: the server serialises requests internally, so the gate's
  `RERANK_GATE_CONCURRENCY=1` costs nothing and keeps the queue where we can see and count
  it.

`--api-key-file` is what makes the bearer key work; the gate sends
`Authorization: Bearer <RERANK_GATE_UPSTREAM_API_KEY>`. **A request without the key gets
HTTP 401** (confirmed on sigma — the endpoint is not open just because it is on the LAN), and
so does a wrong one. The gate answers a 401 from the upstream with the caller's own order
(fail-open), so a key mistake looks like "reranking did nothing" rather than an error — check
`gate.status` in the log (§6) if citations stop moving.

## 3. Keeping it up: a systemd user unit

`~/rag-rerank/.key` stays `chmod 600`. The unit deliberately does not put the key in
`ExecStart`.

`~/.config/systemd/user/rag-rerank-bge.service` — as deployed on sigma on 2026-12-14, except
for the UUID, which is per-machine:

```ini
[Unit]
Description=bge-reranker-v2-m3 rerank server on the RTX 2060 SUPER (sigma)
After=network-online.target

[Service]
Type=simple
# The pin: only the 2060 SUPER is enumerable, so CUDA0 below is that card and nothing else,
# whatever order the other two come up in later. Paste this machine's UUID
# (nvidia-smi --query-gpu=index,name,gpu_uuid --format=csv). Do NOT put a UUID in --device:
# this llama-server rejects it with "invalid device: GPU-…", and with Restart=always that is
# a restart loop, not a failure.
Environment=CUDA_VISIBLE_DEVICES=12345678-abcd-0000-1111-222233334444
ExecStart=/usr/bin/llama-server \
  --device CUDA0 \
  --reranking --pooling rank \
  -m /home/maverick/rag-rerank/models/bge-reranker-v2-m3-Q8_0.gguf \
  -ngl 99 -c 8192 -b 8192 -ub 8192 -np 1 \
  --host 0.0.0.0 --port 8083 \
  --api-key-file /home/maverick/rag-rerank/.key
Restart=always
RestartSec=5
Nice=10

[Install]
WantedBy=default.target
```

`Restart=always` with `RestartSec=5` and `Nice=10` are the deployed settings: always, because
the box is shared and a crash should not need a human; 5 s between attempts, so a bad flag
shows up as `NRestarts` climbing in `systemctl status` — visible, and not a busy-loop hammering
the driver, which is how the rejected `--device <UUID>` announces itself; `Nice=10` so a
ranking burst never outranks the LLM serving the answer.

```bash
systemctl --user daemon-reload
systemctl --user enable --now rag-rerank-bge
loginctl enable-linger "$USER"          # this is what makes it survive a reboot/logout
systemctl --user status rag-rerank-bge  # check NRestarts stays at 0 for a few minutes
nvidia-smi --query-gpu=index,name,memory.used --format=csv   # only the 2060 SUPER grew
```

Verify the *behaviour*, not just the process — including that the key is enforced:

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8083/v1/rerank \
  -H 'Content-Type: application/json' -d '{"query":"x","documents":["a"]}'      # expect 401

curl -s -X POST http://127.0.0.1:8083/v1/rerank \
  -H "Authorization: Bearer $(cat ~/rag-rerank/.key)" \
  -H 'Content-Type: application/json' \
  -d '{"query":"what is the demurrage rate?","documents":["alpha bravo charlie","delta echo fox"]}'
```

Expect `{"model":…,"object":"list","usage":{"prompt_tokens":…,"total_tokens":…},
"results":[{"index":…,"relevance_score":…},…]}`, **sorted best first**, each `index` being a
position in the `documents` array you sent, and `relevance_score` a **raw logit** — for this
model roughly `-11 … +12`, not `0 … 1`. The gate turns that into `(0, 1)` (§4).

The `model` in that response tells you nothing about the server: it is the label **you** sent,
or the loaded file path when the request omits `model` (§2). Read it back as a check on your own
request, never as the server's identity.

## 4. What the gate does differently for this upstream

All four are in `app/rerank_gate.py` / `app/rerank_plan.py`; all are covered by tests.

| Setting | For bge on llama.cpp | Why |
|---|---|---|
| `RERANK_GATE_UPSTREAM_SCORE_TRANSFORM=sigmoid` | **required** | The upstream returns logits. LightRAG feeds `relevance_score` to `MIN_RERANK_SCORE` comparisons and into its sort, and a logit of `-3` against a threshold of `0.0` is not the same statement as a probability of `0.05` against `0.0`. `sigmoid` maps to `(0, 1)` strictly monotonically, so **the order cannot change** — only the scale. It also keeps the neutral tail inside `(0, 1)`: unscored documents are squeezed under the lowest real score without going negative, so `MIN_RERANK_SCORE=0.0` cannot filter away the documents the gate had no opinion about. `none` keeps jina's behaviour. |
| `RERANK_GATE_UPSTREAM_MAX_DOC_TOKENS=7500` | clamp | 8192 is what the server refuses above (`-c 8192`), and 7500 leaves 692 tokens of headroom for the fact that our token counter is not the model's tokenizer. It **clamps** `RERANK_GATE_MAX_TOKENS_PER_DOC`: the smaller of the two wins, so setting the cost policy to `0` ("send whole documents") cannot produce an oversized request. |
| `RERANK_GATE_SHRINK_RETRY_ON_500=true` | backstop | If a document still gets the batch refused, the gate resends that batch **once, without its largest document** — a smaller payload than the one just refused, so it cannot add load — and the dropped document comes back with no opinion in the caller's own order. A second refusal stops the attempts; the batch fails open. Timeouts never trigger this (a timeout says nothing about the documents). |
| `usage` accounting | observation | The response's `usage.total_tokens` is logged as `upstream_total_tokens`, next to our own `tokens_planned`. That is the calibration between the two tokenizers, on one line, per request. |

**The cache stores the upstream's number, not the transformed one.** A score is a fact about
(query, document, model); how we express it is ours to change. Switching `none` → `sigmoid`
on a running host therefore does not need the cache flushed, and the two expressions of the
same score cannot mix.

## 5. Deploy checklist (production `.env`)

Both containers read the same `.env`. One command at the end; no image rebuild needed for a
`.env`-only change (`docker compose up -d` recreates what changed — and since 2026-12-14 the
compose file cannot rebuild the gateway images at all, which is the point of the next subsection).

- [ ] sigma's server is up under the GPU-restricted unit (`Environment=CUDA_VISIBLE_DEVICES=
      <2060 UUID>` + `--device CUDA0`), `NRestarts` is 0, only the 2060's memory grew, and it
      answered a synthetic `/v1/rerank` — and 401 without the key (§3).
- [ ] `RERANK_GATE_ENABLED=true`
- [ ] `RERANK_GATE_TOKEN=<openssl rand -hex 32>` — and the **same value** in
      `RERANK_BINDING_API_KEY`. This is the header LightRAG sends to the gate; it is *not*
      the reranker's key. Mixing them up is the most likely deploy error, and the two
      mistakes look different:
      * wrong **gate** token → the gate answers 401, LightRAG retries three times
        (`rerank.py`: 4 s then 8 s), then logs `Error during reranking: …, using original
        chunks`. So the answer survives, un-reranked, and every question pays ~12 s. The
        symptom is LightRAG logging a rerank error and **no `{"event":"rerank_gate"…}` line
        in the gateway log at all** — the request never got in.
      * wrong **upstream** key → the gate gets the 401 from llama.cpp and fails open: a
        `rerank_gate` line with `"status":"neutral_upstream_failed"`,
        `"fallback_reason":"http_401"`. Looks like "reranking did nothing".
- [ ] `RERANK_GATE_UPSTREAM_HOST=http://192.168.1.195:8083/v1/rerank`
- [ ] `RERANK_GATE_UPSTREAM_API_KEY=<the --api-key-file contents>`
- [ ] `RERANK_GATE_MODEL=bge-reranker-v2-m3-Q8_0` **and** `RERANK_MODEL=<same>`: one label,
      chosen by us, not read off the server (it echoes the request's `model` field) and not a
      file path. The id keys the cache: renaming it invalidates every stored score, which is
      correct but worth knowing when the first questions all miss — and a path silently does
      the same thing whenever somebody moves the file.
- [ ] `RERANK_GATE_UPSTREAM_SCORE_TRANSFORM=sigmoid`
- [ ] `RERANK_GATE_MAX_TOKENS_PER_DOC=7500`, `RERANK_GATE_TOTAL_TOKEN_BUDGET=0` (off) —
      the measured-best profile. Worst case is then cap × clamp = 32 × 7500 = 240 000
      tokens, and *measured* 204 707 tokens took about 15 s on that card.
- [ ] The timeout pair, together: `RERANK_GATE_UPSTREAM_TIMEOUT=120`,
      `RERANK_TIMEOUT=180`. **LightRAG's must be the larger**, or the caller abandons a
      ranking that is still running and the question pays for work it never reads.
- [ ] `MIN_RERANK_SCORE=0.0` — and it must **stay** there. Two reasons, both silent:
      a positive threshold can drop the neutral band the gate returns when it has no opinion
      (a wholly failed batch answers with strictly descending scores in `[0.5, 1.0]`; a
      partially scored batch puts its unscored tail just under the lowest real score), and
      sigmoid scores are not probabilities in any useful sense: a bge logit of `-0.4` — mild
      dislike, still ranked above a `-3` — becomes `0.40`, and LightRAG's *own* default
      (`min_rerank_score`, 0.5 in 1.5.7) would delete it. Leaving the variable unset is
      therefore not the safe option; setting it to `0.0` is.
- [ ] `RERANK_BY_DEFAULT=true`, `BRIDGE_ENABLE_RERANK=true` — the doors the operator wants
      reranking again.
- [ ] `RERANK_ENABLED`: **leave `false`.** See the decision below.
- [ ] After `docker compose up -d`: ask one real question, then read the last
      `{"event":"rerank_gate",…}` line in the gateway log. It must say `"status":"scored"`,
      `"score_transform":"sigmoid"`, `upstream_total_tokens` present, and `cache_misses` > 0
      on the first ask, `cache_hits` > 0 if you ask it twice.
- [ ] Unauthenticated probe: `curl -s -o /dev/null -w '%{http_code}\n' -X POST http://localhost:8020/internal/rerank`
      → `401`. With the token → `200`.
- [ ] **The image is the code you think it is** (new since 2026-12-14, and the item that nearly
      cost this deploy its own feature): `GATEWAY_IMAGE_TAG=<tag>` in `.env`, the tag exists on
      the host (`docker images local/rag-gateway`), `docker compose config | grep image:` shows
      that tag for `gateway-api` **and** `ingest-worker`, and nobody has run `--build` in
      `~/rag-project`. Details and the build command: the next subsection.

**`RERANK_ENABLED` — the decision, and why it stays off.** `RERANK_ENABLED` is the gateway's
own *citation* reranker (`app/rerank.py`, reordering the answer's citations, bounded at 5 ×
4000 characters with a 10 s ceiling). It reads **the same `RERANK_BINDING_HOST` /
`RERANK_BINDING_API_KEY`** that must now point at the gate — both containers read the same
`.env`. Turning it on with the gate's URL in place makes rag-gateway POST to itself, then on
to sigma: it works, but it costs a self-hop, and it competes for the gate's single upstream
slot with the retrieval rerank it is meant to complement. So: leave it off, and if citation
reranking is wanted later it should get its own variable rather than inherit this one.
Reported rather than changed here because the gateway's citation path is outside this brief.

### The image tag rule: never `--build` in the host's working tree

Three lines, and they exist because of a real near-miss:

1. **Build images from a tagged clone or bundle**, never from whatever tree happens to be on the
   deployment host.
2. **Pin the tag** — `GATEWAY_IMAGE_TAG=<tag>` in the host `.env`, which `compose.yml` reads as
   `image: local/rag-gateway:${GATEWAY_IMAGE_TAG:-latest}`.
3. **Never `docker compose build` / `up --build` in `~/rag-project`.**

The deploy that produced this runbook nearly lost a feature to rule 3 (ops report
`~/rag-project/scratch/rerank-gpu/REPORT.md`, deviation 4). `~/rag-project` on the Thinkpad is a
working directory, **not a git checkout of master** — its `app/` did not contain
`rerank_gate.py`. `compose.yml` used to carry `build: {context: ., dockerfile: Containerfile}`
for `gateway-api` and `ingest-worker`, so an ordinary `up --build` there would have built and
started a gateway **without the rerank gate production was about to depend on**, with a green
`up`. Nothing errors, because nothing is wrong with the command — it faithfully builds the wrong
tree.

What the repo does about it now:

* `compose.yml` has **no `build:` block** for either gateway service, and its tag is the
  variable above. `pull_policy: never` stays, so compose will not go looking in a registry for a
  local image.
* The build definition lives in **`compose.build.yml`**, which compose only reads when you name
  it — that is how you build on purpose, from a checkout of the tag you mean:

  ```bash
  cd ~/rag-project/scratch/<tag-checkout>
  docker compose -f compose.yml -f compose.build.yml build
  ```

* `tests/test_compose_config.py` pins all of this: no `build:` in `compose.yml`, the tag is the
  variable, `pull_policy: never` intact, `compose.build.yml` defines the builds and retags
  nothing, and the installer keeps its own build path on purpose.

The safety property is that the failure becomes loud. With no build block, a stray `--build` is
ignored, and if the pinned tag is not present on the host, `pull_policy: never` makes compose
**refuse to start the service**. A refused start is recoverable; a silently older gateway is not
— it answers health checks while missing the thing you came to deploy.

How this deploy actually built its image (Thinkpad, tag `rerank-gpu-1` = repo master
`3778f71`; brief `agents/lead/briefs/ops-deploy-bge-rerank.md` Part B, bundle verified with
`git bundle verify` there):

```bash
git clone --branch rerank-gpu-1 ~/rag-project/rerank-gpu-1.bundle \
    ~/rag-project/scratch/rerank-gpu/src
docker build -f ~/rag-project/Dockerfile \
    -t local/rag-gateway:rerank-gpu-1 ~/rag-project/scratch/rerank-gpu/src
```

Then pin it and recreate only the named services (never whole-stack):

```bash
grep -n '^GATEWAY_IMAGE_TAG=' ~/rag-project/.env         # rerank-gpu-1
docker compose config | grep -n 'image:'                 # shows the tag that will be used
docker compose up -d --no-deps gateway-api ingest-worker
docker inspect rag-gateway-api --format '{{.Config.Image}} {{.Image}}'   # tag + image id
```

Two things to know about those commands. The build used the **host's** `~/rag-project/Dockerfile`
while this repo ships `Containerfile`; they are meant to describe the same image, and only one of
them is under version control — worth closing, but it is not closed today. And retagging
`:latest` to roll back (the old habit, still in older sections of the change log) now fights the
pin: to roll back, point `GATEWAY_IMAGE_TAG` at a tag that exists on the host, or set `image:`
directly, then recreate. `pull_policy: never` means the tag has to be there already — old images
were kept on purpose.

### Rollback

In order of preference:

1. **`RERANK_BY_DEFAULT=false`** (and `BRIDGE_ENABLE_RERANK=false`) — retrieval stops asking
   for reranking at all. Nothing else changes, and the pool-order behaviour you get back is
   the *measured* 87/100 baseline, not a guess.
2. **Delete `RERANK_BINDING_HOST`** on `lightrag-server` — LightRAG goes back to talking to
   its own binding directly (with its 3× retry behaviour, so this is the "the gate itself is
   the problem" escape, and it should be rare).
3. `RERANK_GATE_ENABLED=false` — the endpoint 404s. Prefer 1 or 2: this one leaves
   LightRAG's own retry loop in play if it still has a binding host configured.

Doing nothing is also a valid state: with sigma's server down the gate returns **the
caller's incoming order**, which for a mix-mode query *is* the pool order, i.e. the 87/100
baseline. That is the point of fail-open, and it is counted (`neutral_responses`) rather than
hidden.

## 6. Measure after deploy

The numbers come from one place: the gateway log line `{"event":"rerank_gate",…}`, one per
request, plus `POST /internal/rerank/stats`.

1. **Did it actually score?** `gate.status` should be `scored`; `cache_only` on repeats;
   `neutral_*` only when something failed. `gate.requests` and `gate.neutral_responses` from
   `/internal/rerank/stats` give the fail-open rate — a *rising* count is sigma being busy
   or down, and the fix is the server, not a bigger budget.
2. **Rerank time for one question**, from the gateway's stage timings, against the *measured*
   1.5–4.4 s median. If production is far above that, look at whether the GPU is shared
   (`nvidia-smi`) before touching any budget.
3. **Is the cap binding?** `candidates_in` vs `candidates_planned`, `dropped_by_cap`. With
   *measured* pool sizes around 60 and a cap of 32, expect `dropped_by_cap ≈ 28` on most
   questions. That is deliberate — but if you want to know whether 60 candidates score better
   than 32, that is the knob, and the probe set is the test.
4. **Token calibration**: `tokens_planned` (ours, and in this venv a *conservative
   overcount*, since nothing pins tiktoken) vs `upstream_total_tokens` (llama.cpp's own).
   Our number above theirs is expected; a number **below** theirs would mean our counter is
   under-counting for that content, which is the case the 692-token margin and the 500
   shrink-retry exist to cover.
5. **Did the 500 path fire?** `oversized_retry`, `documents_dropped_oversized` in stats.
   Nonzero means real chunks are bigger than the limit thinks they are — read
   `oversized_dropped_indices` against the request and decide whether to lower
   `RERANK_GATE_UPSTREAM_MAX_DOC_TOKENS` or fix the chunker.
6. **Did the config drift?** `scores_out_of_band` in stats is nonzero when reported scores
   left `[0, 1]`, which almost always means the transform is set to `none` against a logit
   upstream — someone swapped the reranker and not the config.
7. **Quality**, once: the same probe replay the ops seat ran, on production, with reranking
   on. The claim being tested is not "90/100 in the lab" but "bge-on is at least as good as
   the 87 you are running now".

## 7. What this change is not

* **Not written from a live machine.** The gate code and the first version of this runbook
  were built offline (1897 tests) with no call to sigma, macbookm1 or the Thinkpad — which is
  precisely why two instructions here were wrong until the deploy proved them (§2's GPU pin,
  §3's model-id label). What the server does is now the ops seat's observation on sigma,
  recorded here; what the *stack* does under load is §6 and the deploy report, not this file.
* **Not a per-request token limit for this upstream.** sigma does not have one, and with
  `RERANK_GATE_TOTAL_TOKEN_BUDGET=0` neither do we — the cap and the per-document clamp are
  the bound. The macbookm1 profile keeps the 20 000-token budget for a reason; see
  [`rerank-cost-runbook.md`](./rerank-cost-runbook.md).
* **Not the fix for chunk size.** The structure chunker still has no size budget, which is
  why a single chunk can be thousands of tokens. That remains the permanent fix.
* **Not a quality claim about bge.** The 90 vs 87 vs 81 numbers are one offline replay of 100
  probes on stack2 with a particular pool-fetch configuration. They are strong enough to
  choose an upstream and to set defaults; they are not a production measurement, and §6.7 is
  where that gets one.
