# LLM profile runbook — qwen4-35b (primary) ↔ sigma (fallback)

Written 2026-12-03, re-pointed 2026-12-04 for Hermes to execute on the production
Thinkpad. One command to switch, one command to switch back. Nothing here touches the
corpus, the index or the embedding model.

## The two profiles

| `LLM_PROFILE` | Answers from | File | In git? |
| --- | --- | --- | --- |
| `qwen4` (**default**) | **qwen4-35b**, macbookm1 oMLX `http://192.168.1.190:1234/v1` | `.env.llm.qwen4` | yes — model id and host only |
| `sigma` | **sigma qwen3.8-flash**, `http://192.168.1.195:1234/v1` | `.env.llm.sigma` | no — it carries that host's key |

`compose.yml` gives `lightrag-server`, `gateway-api` and `ingest-worker` both files, in
this order, and in Compose the **last file wins** for a repeated key:

```yaml
env_file:
  - .env                            # the stack, and every credential
  - .env.llm.${LLM_PROFILE:-qwen4}  # the profile that overlays it
```

The committed profile names the primary model and host, so **`docker compose up -d` with
nothing in the shell lands on qwen4-35b whatever the host's `.env` says**. That is the
point of the shape: before 2026-12-04 the default profile set nothing, which made the
primary a fact about one untracked file, and a recreate days after an incident switch
returned to it silently. Changing the primary is now a two-line change to a tracked file,
guarded by `tests/test_compose_config.py::TestLlmProfileOverlay`.

The profile files set the model **identity** (`LLM_MODEL`, `LLM_BINDING_HOST`). The
**credential** (`LLM_BINDING_API_KEY`) lives in `.env` for the primary and inside
`.env.llm.sigma` for the fallback — never in git. `EMBEDDING_*` and `RERANK_*` live only
in `.env` and no profile touches them: moving them would change the meaning of the index.

## What this covers, and what it does not

**Since 2026-12-04 the primary answer model is served by the same macbookm1 box that
serves production embeddings (`bge-m3-mlx-fp16`) and the reranker
(`jina-reranker-v3-mlx`).** So the sigma fallback covers a **qwen4 / oMLX model problem**
— a bad answer model, a model that has to be pulled for capacity, a model upgrade gone
wrong — and **nothing else**. If macbookm1 itself is down, the stack cannot embed a query
and no LLM switch will help: that is a different incident with a different remedy. This is
the price of the operator's 2026-12-04 decision and it is written here rather than
discovered during an outage.

While the sigma profile is active the answers move to sigma, but embeddings, rerank and
the index stay on macbookm1. Do not run a bulk reindex on the fallback.

Latency is explicitly **not** a concern (operator, 2026-12-04): this change adds **no
timeout, deadline or retry budget anywhere** that could fail a slow answer. macbookm1
answers slower than sigma; let it.

## Deploy checklist — production host (Hermes), once

Run from `~/rag-project`, the directory holding `compose.yml`. File names and key names
only; no secret values belong in a note, a ticket or the repo.

1. **Pull.** `git pull` (or apply the branch). This brings the new `compose.yml`, the
   committed `.env.llm.qwen4`, the new `.gitignore` rule, and **deletes the old tracked
   `.env.llm.sigma`**, which set nothing. If git refuses because that file was edited on
   the host, move it out of the way first (`mv .env.llm.sigma /tmp/old-sigma-profile`) —
   it had no values worth keeping.
2. **Check `.env`** holds the qwen4 values Hermes wrote on 2026-12-04: `LLM_MODEL`,
   `LLM_BINDING_HOST` (`192.168.1.190`), `LLM_BINDING_API_KEY` (that server's key), and
   unchanged `EMBEDDING_*` / `RERANK_*`. Leave them: the profile overlays model id and host
   anyway, and `.env` stays the home of the credential. Keep them agreeing so the two
   files never tell different stories.
3. **Create the fallback profile**, host-local, mode 600, gitignored:
   ```bash
   cat > .env.llm.sigma <<'EOF'
   # Fallback LLM profile: sigma. Overlays .env (last env_file wins).
   LLM_MODEL=qwen3.8-flash
   LLM_BINDING_HOST=http://192.168.1.195:1234/v1
   LLM_BINDING_API_KEY=<sigma's key — the one .env carried before the qwen4 change>
   EOF
   chmod 600 .env.llm.sigma
   ```
   Three rules for that file: **only LLM keys**; **set `LLM_BINDING_API_KEY` explicitly**
   (otherwise `.env`'s macbookm1 key is inherited and sigma answers with a confusing auth
   error); and add `LLM_BINDING` only if the two servers need different binding values.
4. **Retire the old name.** A host that did the 2026-12-03 procedure may still have
   `.env.llm.fallback` (qwen3.6-35b on macbookm1). Nothing references that file name any
   more — `rm` it, or rename it to `.env.llm.sigma` **and rewrite its values** to sigma's.
5. **Pre-flight, starts nothing:**
   ```bash
   docker compose config | grep -E 'LLM_(MODEL|BINDING_HOST):'
   ```
   Every service must show `qwen4-35b` / `192.168.1.190`. If anything shows sigma, stop:
   the pull did not land, or `LLM_PROFILE=sigma` is sitting in the shell or in `.env`.
6. **Apply** in a deny window as usual — plain `docker compose up -d`. Compose recreates
   only the services whose environment actually changed, which after Hermes' `.env` edit
   should be none or the three LLM readers. Verify as below.

Rolling the whole change back is the same shape: `LLM_PROFILE=sigma docker compose up -d`
gets production answering from sigma again without touching a tracked file; or restore the
`.env` backup Hermes took (`scratch/prod-qwen4/env.pre-qwen4-*`) if the credential itself
must go back.

## Switch to the fallback (one step)

```bash
cd ~/rag-project
LLM_PROFILE=sigma docker compose up -d
```

Compose re-reads both env files and recreates only the services whose environment changed
(`lightrag-server`, `rag-gateway-api`, `rag-ingest-worker`). Open WebUI keeps its session;
no restart there.

## Switch back to the primary (one step)

```bash
cd ~/rag-project
LLM_PROFILE=qwen4 docker compose up -d     # or: docker compose up -d
```

`docker compose restart` is **not** a switch: it keeps the environment the container was
created with — which is what makes an active profile survive a reboot.

**Making a switch stick.** `LLM_PROFILE=…` on the command line applies to that one
invocation; a later plain `docker compose up -d` therefore returns to the primary. During
an incident that is usually what you want to prevent, so record the choice and it becomes
the default for every later invocation, including after a reboot:

```bash
grep -q '^LLM_PROFILE=' .env && sed -i 's/^LLM_PROFILE=.*/LLM_PROFILE=sigma/' .env \
  || printf 'LLM_PROFILE=sigma\n' >> .env
docker compose up -d
```

Delete that line (or set it back to `qwen4`) to hand the stack back to the primary.
`docker compose config | grep -E 'LLM_(MODEL|BINDING_HOST):'` renders the truth in either
state, and takes a second.

## Which profile is running right now

```bash
docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' lightrag-server \
  | grep -E '^LLM_(MODEL|BINDING_HOST)='
```

`qwen4-35b` / `192.168.1.190` is the primary; `qwen3.8-flash` / `192.168.1.195` is the
fallback. `docker logs --tail 20 lightrag-server` also names the LLM binding at startup.
Check all three services — a split stack (answers on one model, keyword calls and ingests
on the other) is exactly what keeping the profile on all three services prevents.

## Verify after switching (2 minutes)

1. `curl -s localhost:8020/health` → ok.
2. One known-good question through the door you actually use, and read the answer:
   ```bash
   curl -s -X POST localhost:8020/query -H "Authorization: Bearer $RAG_API_KEY" \
     -H 'Content-Type: application/json' \
     -d '{"query":"<a question you know the answer to>"}' \
     | python3 -c 'import json,sys; d=json.load(sys.stdin)["data"]; print(d["answer"][:400]); print(d["query_scope"]["keyword_step"])'
   ```
   `keyword_step.supplied_passes` must equal `keyword_step.passes` (normally `1`/`1`).
   If it is `0`, the gateway keyword step is not supplying and LightRAG is extracting its
   own keywords again — see the defect at the end before blaming the new model.
3. The gateway log line for that request: `keyword_source` should be `llm`, or
   `fallback` if the model's keyword answer was rejected (which is fine, the retrieval is
   still protected). `keyword_seeded: true` is rare and means the question had no
   extractable terms at all.
4. `grep -c 'Keyword extraction payload is not a JSON object' ` on `lightrag-server`'s log
   since the recreate must be **0** — that line means a model in the stack is answering
   the keyword call with a JSON list, and it is the exact defect the 2026-12-02 A/B
   measured.

Switching `LLM_MODEL` also partitions LightRAG's LLM cache: the cache key includes the
model id (`utils.py:840-862` in `lightrag_hku` 1.5.7, `get_llm_cache_identity`), so a
profile switch replays nothing from the other model's keyword or answer cache. The first
answers after a switch are therefore cold, and that is expected.

## What the switch does not change, and what it costs

Embeddings, reranking, the index and the corpus are untouched: a profile switch moves the
answering model and the gateway's own keyword/rewrite calls. Retrieval quality should not
move with it (`evidence in context%` on the same probes); the answer wording does. The
2026-12-02 stack2 A/B measured macbookm1's qwen3.6-35b at 81/100 against sigma's 85/100
and 9/10 usable mix-mode questions; **qwen4-35b has not been measured through this stack
yet** — the stack2 S-gw run is the measurement, and switching production ahead of it is
the operator's call.

New since 2026-12-04 and worth knowing during an incident: **ingest follows the profile**.
While the fallback is active, entity extraction for any ingest that runs uses sigma; the
lead accepted that existing-graph/new-extraction model drift for the qwen4 switch. A bulk
reindex on the fallback is a way to make that drift larger than intended.

The gateway keyword step is one extra LLM call per KG-mode retrieval pass, on whichever
profile is active. Production runs `MULTI_QUERY_ENABLED=true`, so a question the first pass
finds weak pays up to `1 + MULTI_QUERY_REWRITE_COUNT` (currently 3) keyword calls before it
is answered — on macbookm1, alongside embeddings, rerank and now the answers too. The
`keyword_step` counts above are how you see it per request.

## Why the keyword step had to be widened (the finding this rests on)

The 2026-12-02 A/B's defect was not the fallback model's fault. LightRAG 1.5.7 extracts
query keywords itself with one `response_format={"type":"json_object"}` call and **no
retry** (`operate.py:5039`). oMLX accepts that field without enforcing it, and about 2%
of draws with qwen3.6-35b come back as a JSON **list**. LightRAG then logs
`Keyword extraction payload is not a JSON object: list` (`operate.py:4958-4965`), both
keyword sets are empty, and `operate.py:4652-4660` decides the outcome: under 50
characters it forces `low_level_keywords` to the raw query and degrades to bare chunk
retrieval; at 50 characters or more it returns the canned no-context answer. **Any model
served by oMLX can do this, including qwen4-35b — which is now the primary**, and why the
gateway's own keyword supply has to cover every door rather than one.

The gateway has supplied its own validated keywords since issue-08 to prevent exactly
this, but that supply was wired into **one function** (`answer_ollama_bridge_direct`,
`app/api.py`), so it covered `/api/chat`, `/api/generate` and `/v1/chat/completions`
only. The bearer `/query` door — the one `scripts/eval_run.sh` and the GL-10 stack2
runbook use, and the door the A/B went through — built its own payload and sent no
keywords at all, as did the company-scoped pass, the multi-query rewrite passes and
`/generate-document`. Left alone deliberately: `scripts/overnight_loop.py:2358` posts its
retrieval-recall probes straight to LightRAG with no keyword keys, because that metric is
meant to measure the stack as configured — so on a stack whose keyword supply is off, the
probes show the degradation while answers asked through the gateway do not. That gap is the
fastest way to tell a retrieval problem from a door problem.

What is in place (`KEYWORD_SUPPLY`, alias of the existing `BRIDGE_KEYWORD_SUPPLY`, default
on):

- every KG-mode retrieval (`local`/`global`/`hybrid`/`mix`) at every door asks the
  gateway's keyword step first, including each multi-query rewrite separately;
- `naive` and `bypass` passes send nothing extra — LightRAG never extracts keywords there
  (`naive_query`, and bypass skips retrieval), so paying a model call for them would be
  pure cost;
- the payload can never be `[], []`: LightRAG skips its own extraction only when at least
  one supplied list is non-empty (`operate.py:4866`), so if the fallback term-extraction
  finds nothing, the question itself is seeded as the low-level keyword (LightRAG's own
  last resort, applied by the gateway at every length instead of failing at ≥50 chars);
- list-shaped keyword answers are unwrapped whenever an element carries both keyword keys
  (`[obj]`, `[junk, obj]`, `[[obj]]`), which is what the A/B actually saw; tool-call-shaped
  arrays stay rejected;
- supplied keywords are clamped inside LightRAG's own request limits (64 items, 512
  chars) so a long quoted phrase cannot turn the retrieval into an HTTP 422;
- `/query` answers carry `query_scope.keyword_step` and the query log line carries
  `keyword_passes` / `keyword_supplied_passes` / `keyword_sources` / `keyword_seeded`, so
  "was this request protected?" is answerable from the log instead of by reasoning.

## Evidence for the Compose shape (offline, 2026-12-04)

Verified with local Docker Compose 29.10 against a throwaway fixture directory —
`docker compose config` only, no containers, nothing on the network:

1. `.env` naming **sigma** and no `LLM_PROFILE` → all three services render
   `qwen4-35b` / `192.168.1.190`: the committed profile, not the host file, decides the
   primary. This is the requirement the old shape could not meet.
2. `LLM_PROFILE=sigma` with a host-only `.env.llm.sigma` → `qwen3.8-flash` /
   `192.168.1.195` and sigma's key, on all three services.
3. `LLM_PROFILE=qwen4` == the default.
4. `LLM_PROFILE=sigma` written into `.env` → a **plain** `docker compose up -d` renders
   sigma: the recorded switch is durable.
5. `LLM_PROFILE=sigma` with no such file → compose fails loudly
   (`env file … .env.llm.sigma not found`), it does not silently fall back to the primary.
6. In every case `EMBEDDING_MODEL` stayed `bge-m3-mlx-fp16`.

That proves the YAML and the interpolation. The live hosts are Hermes'.
