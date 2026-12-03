# LLM fallback runbook — sigma ↔ qwen3.6-35b on macbookm1

Written 2026-12-03 for Hermes to execute on the production Thinkpad. One command to
switch, one command to roll back. Nothing here touches the corpus, the index or the
embedding model.

## What this covers, and what it does not

Production answers from **sigma qwen3.8-flash**, a shared model that has had outages.
The fallback is **qwen3.6-35b on macbookm1's oMLX** (`http://192.168.1.190:1234/v1`),
which the 2026-12-02 stack2 A/B measured at 81/100 against sigma's 85/100, 9/10 usable
mix-mode questions, and — after the keyword fix in this same change — no keyword-shape
defect.

**The limit, plainly: macbookm1 also serves production embeddings
(`bge-m3-mlx-fp16`) and the reranker (`jina-reranker-v3-mlx`).** This fallback therefore
covers a **sigma-side outage only**. If macbookm1 is down, the stack cannot embed a
query and no LLM switch will help — that is a different incident and a different
decision.

While the fallback is active, macbookm1 carries the LLM as well as embeddings, rerank
and the gateway's keyword/rewrite calls. Expect slower answers than sigma, and do not
run a bulk reindex on the fallback unless macbookm1 is idle.

## One-time setup (once per host, before the first switch)

Create the overlay file next to `.env`, in the same directory as `compose.yml`:

```bash
cd ~/rag-project            # the directory that holds compose.yml and .env
test -f .env.llm.sigma      # shipped by the repo; sets nothing, see the file
cat > .env.llm.fallback <<'EOF'
# Fallback LLM profile: macbookm1 oMLX. Overlays .env (last env_file wins).
LLM_MODEL=qwen3.6-35b
LLM_BINDING_HOST=http://192.168.1.190:1234/v1
LLM_BINDING_API_KEY=<the oMLX key, or empty if this server takes none>
EOF
chmod 600 .env.llm.fallback   # it can hold a key; it is gitignored, keep it out of the repo
```

Three rules for that file:

1. **Only the LLM keys.** `EMBEDDING_*` and `RERANK_*` stay in `.env` — the embeddings
   and the reranker do not change when the answer model changes, and moving them would
   change the index's meaning.
2. **Set `LLM_BINDING_API_KEY` explicitly, even to empty.** `.env`'s value is otherwise
   inherited, and sending sigma's key to macbookm1 (or the reverse) fails as a confusing
   auth error on the answer call.
3. If the two stacks need different `LLM_BINDING` values (`openai` vs `ollama`), put
   `LLM_BINDING` in the profile too. If they are the same, leave it out.

`.env.llm.sigma` is committed and **sets nothing on purpose**: the primary stays exactly
where it has always been, in `.env`. That is what makes the default mode identical to
every measured run in `docs/08-change-log.md`.

Pre-flight, any time (renders the merged environment for every service; starts nothing):

```bash
cd ~/rag-project && docker compose config | grep -E 'LLM_(MODEL|BINDING_HOST):'
```

The profile mechanism was verified offline on 2026-12-03 with Docker Compose 29.10 against a
two-file fixture (a `.env` naming a sigma-shaped model, plus a `.env.llm.fallback` naming
`qwen3.6-35b` / `192.168.1.190`): `docker compose config` rendered the sigma values with no
`LLM_PROFILE` set and with `LLM_PROFILE=sigma`, and the macbookm1 values for all three
services with `LLM_PROFILE=fallback`, while `EMBEDDING_MODEL` stayed `bge-m3-mlx-fp16` in
every case. That proves the Compose semantics; it says nothing about the live hosts, which is
what the verification below is for.

## Switch to the fallback (one step)

```bash
cd ~/rag-project
LLM_PROFILE=fallback docker compose up -d
```

Compose re-reads both env files and recreates only the services whose environment
actually changed (`lightrag-server`, `gateway-api`, `ingest-worker`). Open WebUI keeps
its session; no restart is needed there.

## Roll back (one step)

```bash
cd ~/rag-project
LLM_PROFILE=sigma docker compose up -d
```

Because the default is `sigma`, plain `docker compose up -d` is also a rollback. Note
that `docker compose restart` is **not** a switch: it keeps the environment the container
was created with, which is what makes an active fallback survive a reboot.

To make a profile stick across later `up -d` invocations, add `LLM_PROFILE=fallback` to
`.env` (Compose reads `.env` for interpolation) and delete that line to go back to the
default. Without it, a later `docker compose up -d` that forgets the variable quietly
returns the stack to sigma — which is the safe direction, but check with the command
below if you are not sure which one you are on.

## Which profile is running right now

```bash
docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' lightrag-server \
  | grep -E '^LLM_(MODEL|BINDING_HOST)='
```

`qwen3.6-35b` / `192.168.1.190` means the fallback is active; anything else is sigma.
`docker logs --tail 20 lightrag-server` at startup also names the LLM binding.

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
   own keywords again — see the defect below before blaming the new model.
3. The gateway log line for that request: `keyword_source` should be `llm`, or
   `fallback` if the model's keyword answer was rejected (which is fine, the retrieval is
   still protected). `keyword_seeded: true` is rare and means the question had no
   extractable terms at all.
4. Answers on the fallback are shorter or vaguer than sigma on some questions — that is
   the measured -4, not a new failure. `evidence in context%` should not move, because
   retrieval did not change.

Switching `LLM_MODEL` also partitions LightRAG's LLM cache: the cache key includes the
model id (`utils.py:840-862` in `lightrag_hku` 1.5.7, `get_llm_cache_identity`), so a
profile switch replays nothing from the other model's keyword or answer cache. The first
answers after a switch are therefore cold, and that is expected.

## What the switch does not change, and what it costs

Embeddings, reranking, the index and the corpus are untouched: a profile switch moves the
answering model only. Retrieval quality should not move with it (`evidence in context%` on
the same probes); the answer wording does, which is what the A/B's 81/100 vs 85/100 is
about.

The gateway keyword step is one extra LLM call per KG-mode retrieval pass, on whichever
profile is active. Production runs `MULTI_QUERY_ENABLED=true`, so a question the first pass
finds weak pays up to `1 + MULTI_QUERY_REWRITE_COUNT` (currently 3) keyword calls before it
is answered — on macbookm1, alongside embeddings and rerank. That is the cost of the
protection, and it is the same cost the bridge has been paying since issue-08; the
`keyword_step` counts above are how you see it per request.

## Why the keyword step had to be widened (the finding this change rests on)

The 2026-12-02 A/B's defect was not the fallback model's fault. LightRAG 1.5.7 extracts
query keywords itself with one `response_format={"type":"json_object"}` call and **no
retry** (`operate.py:5039`). oMLX accepts that field without enforcing it, and about 2%
of draws with qwen3.6-35b come back as a JSON **list**. LightRAG then logs
`Keyword extraction payload is not a JSON object: list` (`operate.py:4958-4965`), both
keyword sets are empty, and `operate.py:4652-4660` decides the outcome: under 50
characters it forces `low_level_keywords` to the raw query and degrades to bare chunk
retrieval; at 50 characters or more it returns the canned no-context answer.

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

What is now in place (`KEYWORD_SUPPLY`, alias of the existing `BRIDGE_KEYWORD_SUPPLY`,
default on):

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
- `/query` answers now carry `query_scope.keyword_step` and the query log line carries
  `keyword_passes` / `keyword_supplied_passes` / `keyword_sources` / `keyword_seeded`, so
  "was this request protected?" is answerable from the log instead of by reasoning.
