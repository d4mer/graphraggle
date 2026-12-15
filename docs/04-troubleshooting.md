# Troubleshooting

## Document stuck at `auto_split`

Symptom: document has `validation_state: auto_split`, `status: rejected`, and `error_message` says the file is too large.

Cause: file exceeds the 500 KB automatic-split threshold.

Fix:
1. Split the file into smaller parts (< 500 KB each)
2. Re-upload each part separately
3. Check `warnings_json` on the original document for details

## Document stuck at `reject`

Symptom: document has `validation_state: reject`, `status: failed`.

Check `error_stage` and `error_code` to understand the failure point:

```bash
curl -s http://localhost:8000/ingest/status \
  -H "Authorization: Bearer $RAG_API_KEY" | \
  jq '.documents[] | select(.status=="failed") | {
    document_id,
    error_stage,
    error_code,
    error_message,
    error_detail
  }'
```

Common `error_stage` values:
- `validate` — failed pre-ingest validation gate
- `submit` — failed when submitting to LightRAG (transient)
- `track` — LightRAG rejected the track submission

Common `error_code` suffixes:
- `_transient` — temporary failure; safe to reindex
- `_terminal` — permanent failure; fix the root cause first

If `error_stage` is `submit` and `error_code` ends in `_transient`, reindexing will retry:

```bash
curl -i -X POST http://localhost:8000/ingest/reindex \
  -H "Authorization: Bearer $RAG_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"document_id":"YOUR-DOC-ID","force":true}'
```

## Duplicate rejection

Symptom: upload returns HTTP 409 or document has `error_code: duplicate_content`.

Cause: SHA-256 content hash matches a previously uploaded document.

Fix: either use the existing document, or rename and re-upload if you need a separate copy.

## `GET /ingest/status` returns 401

Cause: the route is bearer-guarded (`Depends(require_bearer)`, `app/api.py`) and has
been since at least commit `3284cc5` (2026-05-05), long before rc-2. A missing or wrong
`Authorization` header is the usual answer:

```bash
curl -s http://localhost:8020/ingest/status -H "Authorization: Bearer $RAG_API_KEY"
```

Verify the **auth you use and the port you hit**: production publishes the gateway on
host `8020` → container `8000`, while several older examples in these docs use
`:8000`, which only resolves from inside the compose network (or against an older
mapping).

One caveat worth recording: during the rc-2 acceptance run on 2026-10-15 an
unauthenticated request was reported returning **200**. The cause was never
established. Treat "it answered without a token" as a reason to check *what you are
pointed at* (another service, a proxy, an older container) rather than as evidence
that the guard is optional.

## The ingest worker logs nothing on a clean scan

Symptom: `docker logs rag-ingest-worker` shows nothing new and you cannot tell whether
the worker is alive.

Cause: this is expected. The worker emits **no** output for a scan that finds nothing
to do. The only lines it ever writes are `WARNING: ...` on stderr and the lifecycle
refusals from the `gateway.state_store` logger (`refused status transition …`).
Silence means "nothing to do", not "dead".

Check liveness with any of:

```bash
docker stats --no-stream rag-ingest-worker      # a scan costs CPU; periodic activity
docker inspect -f '{{.State.Status}} {{.State.StartedAt}}' rag-ingest-worker
stat -c %y ~/rag-project/state/ingest.db        # mtime moves when the worker writes
```

Or make it do work and watch the effect: `POST /reindex`, then watch
`GET /ingest/status` → `summary.by_status` and the rows' `updated_at` move.

Two kinds of silence that are also normal: a row whose bytes match the recorded
`sha256` and whose status is already terminal (`ingested`, `rejected`, `skipped`, or
flagged `auto_split`) is returned before any retry bookkeeping, and so is a row that hit a
non-retryable submit failure (`submit_terminal_failed`) at the `INGEST_MAX_RETRIES`
limit — its `retry_count` stays where it was and nothing further happens until the next
`/reindex`. If you see `refused status transition` in the logs, the worker **is**
running but a write is being blocked by the lifecycle guard — see
`decisions/0001-lifecycle-model.md` for that log format.

## `podman compose` tries to use Docker Compose

Symptom:

```text
Executing external compose provider ... docker-compose
```

Cause:
1. Podman is delegating to Docker Compose

Fix used during setup:
1. remove Docker credential helper dependency from `~/.docker/config.json`

## LightRAG image tag not found

Symptom:

```text
manifest unknown
```

Cause:
1. wrong image tag

Correct image:

```yaml
image: ghcr.io/hkuds/lightrag:v1.4.15
```

## Local app image pull denied

Symptom:

```text
denied: requested access to the resource is denied
```

Cause:
1. compose tried to pull a `local/rag-gateway:<tag>` that is not present on the host. Since
   2026-12-14 `compose.yml` reads `image: local/rag-gateway:${GATEWAY_IMAGE_TAG:-latest}`, so
   the usual causes are `GATEWAY_IMAGE_TAG` naming a tag that was never built on this host, or
   being unset while no `:latest` exists

Fix:
1. `docker compose config | grep image:` — see which tag `gateway-api` and `ingest-worker` ask
   for
2. `docker images local/rag-gateway` — the tag must already exist locally. Build it per
   `ops/rerank-gpu-runbook.md` §5 (from a tagged clone/bundle), or point `GATEWAY_IMAGE_TAG` at a
   tag that exists, then recreate the named services
3. both services must keep `pull_policy: never`, so compose never reaches for a registry. They
   deliberately **no longer carry `build:`** in `compose.yml`; the build definition is in
   `compose.build.yml` and is applied only when named. Do not treat putting `build:` back, or
   running `--build` in the live tree, as the fix: that is exactly how a gateway missing the
   deployed feature gets started and passes its health check

## Gateway health upstream error

Symptom:

```json
"message":"All connection attempts failed"
```

Cause:
1. LightRAG not reachable or crash-looping

Checks:

```bash
podman logs lightrag-server --tail=200
podman exec rag-gateway-api curl -i http://lightrag-server:9621/health
```

## Wrong embedding model

Symptom:

```text
Model 'bge-m3-mlx' not found
```

Correct value:

```bash
EMBEDDING_MODEL=bge-m3-mlx-fp16
```

## Upload ingests only one line of text

Cause:
1. text files were being sent through the binary upload path

Fix:
1. text files must go through LightRAG `POST /documents/text`
2. binary docs continue using `POST /documents/upload`

## Text file ingestion fails with Unicode decode errors

Symptom:

```text
'utf-8' codec can't decode byte ... invalid start byte
```

Cause:
1. the text file is not UTF-8 encoded
2. common examples are Windows-1252 or Latin-1 transcripts

Fix:
1. worker should try decoding text files with fallbacks:
   - `utf-8`
   - `utf-8-sig`
   - `cp1252`
   - `latin-1`
2. text-like files should still be sent through LightRAG `POST /documents/text`

Operational recovery:

```bash
cd ~/rag-project
# recreate from the pinned image. Do not add --build here: this tree is not the tag the stack
# runs (ops/rerank-gpu-runbook.md section 5)
podman compose up -d --no-deps gateway-api ingest-worker
```

Then re-upload the failed file and recheck:

```bash
curl -i http://localhost:8000/ingest/status \
  -H "Authorization: Bearer $RAG_API_KEY"
```

## Duplicate upload records

Cause:
1. worker was processing LightRAG internal `__enqueued__` files

Fix:
1. ignore `source_docs/__enqueued__`
2. keep uploads only in `uploads/`

## Query returns no relevant context

Checks:

```bash
curl -i http://localhost:8000/ingest/status \
  -H "Authorization: Bearer $RAG_API_KEY"
```

Make sure target docs are `ingested` and `query_ready: true`.

If you scoped the query by company, confirm the target docs have matching `company`:

```bash
curl -s http://localhost:8000/ingest/status \
  -H "Authorization: Bearer $RAG_API_KEY" | \
  jq '.summary.by_company'
```

Unscoped documents are excluded from company-scoped queries. If a document was uploaded without a company and you later query with `company=...`, it will not appear in results.

## Answers come back near-empty or "No relevant context found"

If LightRAG's log shows:

```
Keyword extraction payload is not a JSON object: list
```

then the retrieval ran with **empty keyword sets**: LightRAG extracts query keywords itself
with one `response_format={"type": "json_object"}` call and no retry, and an oMLX-served
model answers that call with a JSON list roughly 2% of the time. Short queries then survive
on bare chunk retrieval; queries of 50 characters or more get the canned no-context answer.

The gateway prevents it by extracting and validating the keywords itself and sending them as
`hl_keywords`/`ll_keywords` (`KEYWORD_SUPPLY`, on by default, every door since 2026-12-03).
To check one request:

```bash
curl -s -X POST localhost:8020/query -H "Authorization: Bearer $RAG_API_KEY" \
  -H 'Content-Type: application/json' -d '{"query":"<your question>"}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["query_scope"]["keyword_step"])'
```

`supplied_passes` must equal `passes`. If it does not, `KEYWORD_SUPPLY` is off, or
`keyword_failure_reasons` in the query log names why the gateway's own keyword answer was
rejected. Full background and the LLM switch: `docs/ops/llm-profiles-runbook.md`.

### Telling an outage from a corpus that has nothing

Before 2026-12-15 these two looked identical, in the UI and in the log. On 2026-12-15 between
04:33 and 05:42 CET the answer LLM was returning HTTP 409 ("unavailable after a previous load
failure"), so the gateway's keyword step exhausted all three attempts with empty keyword lists,
retrieval had nothing to work with, and LightRAG answered **every** question with
`No relevant context found for the query.` at HTTP 200 and `reference_count=0`. That reads as
"the corpus has nothing relevant" and it is not. Only two lines in the whole log said why.

Now the user is told, and the log says which half broke:

| What the user sees | When |
| --- | --- |
| `The answer service is unavailable right now, so this question was not answered. Please try again in a few minutes.` | The answer/retrieval call raised (4xx/5xx, connection failure), or it returned 200 with no answer text at all after `BRIDGE_EMPTY_RETRIES`, or the keyword step exhausted every attempt on `http_error`/`timeout` and retrieval then found nothing. |
| `I couldn't retrieve context for that question (the keyword step failed). Please try rephrasing or ask again.` | Unchanged: the keyword step fell back for a **quality** reason (`no_json_found`, `thought_dump`, `missing_keys`) and retrieval found nothing. A model answering badly is not an outage and is not reported as one. |
| `No relevant context found for the query.` | Unchanged: the keyword step succeeded and the corpus really had nothing for that question. |

The two log fields that make it countable in one line:

- **`llm_unavailable`** — `true` exactly when the user was given the "unavailable" sentence.
- **`failure_stage`** — `"keyword"` (the gateway's own keyword step exhausted its attempts on
  an infrastructure reason) or `"answer"` (the retrieval/answer call raised, or came back with
  no answer text). `null` when nothing of ours failed.

`canned_failure` also became trustworthy: LightRAG has **two** no-context literals
(`PROMPTS["fail_response"]` and the chat route's `No relevant context found for the query.`)
and only the first was matched, so the incident's answers logged `canned_failure=false`.
Both are matched now, which is also why `canned_failure=true` on its own still needs the two
fields above to say whether anything was wrong.

The bridge line goes to the gateway's stdout, so it is read with the container logs:

```bash
podman logs rag-gateway-api 2>&1 | grep -c '"llm_unavailable": true'   # how many users were told
podman logs rag-gateway-api 2>&1 \
  | grep '"canned_failure": true' | grep -c '"llm_unavailable": false'  # genuinely nothing-in-corpus
```

The answer model itself is a separate service. Check it directly (a 401 without the key is
correct; a refusal, a hang, or a 409 on a completion is not), and see
`docs/ops/llm-profiles-runbook.md` for switching to the fallback profile:

```bash
curl -s -o /dev/null -w '%{http_code}\n' "$LLM_BINDING_HOST/models"
```

On the non-default `BRIDGE_BACKEND=gateway_pipeline` the same three sentences apply, but that
path writes no bridge line of its own: read the gateway door's **query** line instead, whose
`query_scope.keyword_step` carries `sources`, `attempts` and `failure_reasons`.

## Document is ingested but `query_ready` is false

Check `readiness_reason`:

```bash
curl -s http://localhost:8000/ingest/status \
  -H "Authorization: Bearer $RAG_API_KEY" | \
  jq '.documents[] | select(.query_ready==false) | {
    document_id,
    status,
    readiness_reason,
    supersedes_document_id
  }'
```

Common `readiness_reason` values:
- `upstream_failed` — LightRAG ingestion failed; reindex may resolve
- `superseded` — document was replaced by a newer version; check `supersedes_document_id`
- `duplicate_content` — `status: skipped`. The worker refused to submit these bytes
  because an ACTIVE row already carries them. `warnings_json.duplicate_of.path` names
  the copy that was indexed, and `worker.duplicate_match_paths` lists them all. This is
  terminal: the row is not stuck and no reindex is needed unless the original is
  removed, in which case the next scan resubmits this one.
- `skipped` — `status: skipped` with `error_code: skipped_by_name`: the filename is on
  `INGEST_SKIP_BASENAMES` (default `manifest.json`), so it was never a document.
- `blocked` — blocked by another condition; check other fields

## A document fails with `Chunk token length N exceeds chunk_token_size M`

That `M` is **our own number**, not a LightRAG setting: the worker sizes each document as
`ceil(largest_piece x STRUCTURE_CHUNKING_CHUNK_TOKEN_SAFETY) + STRUCTURE_CHUNKING_FIT_MARGIN_TOKENS`,
capped at `STRUCTURE_CHUNKING_CHUNK_TOKEN_CEILING`. A configured LightRAG limit would be one number
for every document; these differ per document, which is how you can tell.

Read the row's `warnings_json.worker` block before changing anything:

```bash
jq '.worker | {structure_chunking_chunk_token_size,
               structure_chunking_chunk_token_safety,
               structure_chunking_chunk_token_largest_piece,
               structure_chunking_chunk_token_basis,
               structure_chunking_chunk_token_ceiling,
               structure_chunking_chunk_token_uncapped,
               structure_chunking_chunk_token_capped,
               structure_chunking_embedder_tokens_max,
               structure_chunking_fit_basis}' <state-export.json>
```

- `structure_chunking_chunk_token_basis: conservative-overcount` means the size was priced by the
  stand-in counter, not by LightRAG's tokenizer (tiktoken is not in `requirements.txt`). That counter
  under-prices table, number-run and punctuation-dense text — which is what the safety factor pays
  for. If one document still overflows, the factor was not enough for *that* text: raise
  `STRUCTURE_CHUNKING_CHUNK_TOKEN_SAFETY` for the store, or land the proper fix (count in
  LightRAG's tokenizer family). Do **not** fix it by raising `..._FIT_MARGIN_TOKENS`: the shortfall is
  relative to the piece, so a constant cannot bound it.
- `structure_chunking_chunk_token_capped: true` means the ceiling bound the request. The limit could
  not go higher without asking LightRAG to accept a chunk larger than the embedder window, so treat
  that document as oversized rather than as mis-sized: the window check
  (`structure_chunking_embedder_tokens_max` against `STRUCTURE_CHUNKING_EMBED_WINDOW_TOKENS`) is the
  gate that should have caught it.
- `structure_chunking_chunk_token_payload_gap` shows the plan and the payload disagreed; the payload
  number is the one LightRAG sees.
