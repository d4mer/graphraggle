# Admin Operations

## Start

```bash
cd ~/rag-project
podman compose up -d
```

## Rebuild

**Not from `~/rag-project`.** That directory is a working copy, not a checkout of the tag the
stack runs, so a rebuild there builds whatever is on disk — on 2026-12-14 that would have
quietly produced a gateway **without the rerank gate** production had just started using. The
repo `compose.yml` no longer has a `build:` block for the two gateway services for exactly this
reason; the build definition is in `compose.build.yml` and is used only when you name it.

```bash
# 1. build from a checkout/bundle clone of the tag you mean (never from the live tree)
cd ~/rag-project/scratch/<tag-checkout>
podman compose -f compose.yml -f compose.build.yml build

# 2. pin that tag on the host, then recreate the named services only
grep -n '^GATEWAY_IMAGE_TAG=' ~/rag-project/.env      # e.g. rerank-gpu-1
podman compose config | grep -n 'image:'              # shows what will actually run
podman compose up -d --no-deps gateway-api ingest-worker
```

`pull_policy: never` means the tag must already exist on the host; if it does not, the start
**fails**, which is the point — a refused start beats a silently older gateway. Rule, the exact
build command from the last deploy and rollback: `ops/rerank-gpu-runbook.md` §5. (Production runs
on `docker`; the verbs below are the same either way — see `05-known-good-config.md`.)

If nothing changed except configuration, you do not need a rebuild: `podman compose up -d` (or
`restart`) recreates from the pinned image.

## Stop

```bash
cd ~/rag-project
podman compose down
```

## Service Status

```bash
cd ~/rag-project
podman compose ps
```

## Gateway Health

```bash
curl -i http://localhost:8000/health
```

## Logs

Gateway:

```bash
podman logs rag-gateway-api --tail=200
```

Worker:

```bash
podman logs rag-ingest-worker --tail=200
```

LightRAG:

```bash
podman logs lightrag-server --tail=200
```

Open WebUI:

```bash
podman logs open-webui --tail=200
```

## Check Ingest Status

```bash
curl -i http://localhost:8000/ingest/status \
  -H "Authorization: Bearer $RAG_API_KEY"
```

## Pending and Processed Folders

`PROCESSED_DOCS_DIR` (empty by default) decides whether a finished source file leaves the folder
the scanner watches:

1. Empty (shipped default): every file stays in `source_docs/` and `uploads/` forever. Nothing in
   this section applies.
2. Set (intended prod value `/app/processed_docs`, host dir `./processed_docs`): the moment a row
   reaches `ingested`, its file moves to the same relative path under that folder. `source_docs/`
   then shows only what is pending, failed, duplicated or otherwise needs a look, and
   `processed_docs/` is the record of what is done.

What does NOT change when a file moves:

1. `documents.path` in `state/ingest.db` stays the original path - it is the key the citation join,
   company attribution and every listing read. The new column `documents.processed_path` says
   where the bytes are now (`NULL` means the file is still at `path`).
2. The company, inferred from the first directory under the source folder.
3. The name LightRAG stores, so answers and citations for existing documents are unchanged. A
   reindex of a moved document re-reads it from `processed_path` and re-submits it under the same
   name.
4. Failure, duplicate, skipped and needs-attention rows keep their files in `source_docs/` - those
   are the files an operator still has to look at.

Backfill the documents ingested before the setting existed (dry run first):

Run it inside the worker container: `documents.path` holds container paths (`/app/source_docs/...`),
so a host run would record paths the worker cannot resolve. `run --rm` starts a one-off container
with the same mounts while the worker itself stays stopped:

```bash
docker compose stop ingest-worker
docker compose run --rm ingest-worker python scripts/move_processed.py
docker compose start ingest-worker
```

If the dry run shows what you expected, apply it with the worker stopped again:

```bash
docker compose stop ingest-worker
docker compose run --rm ingest-worker python scripts/move_processed.py --apply --worker-stopped
docker compose start ingest-worker
```

With the paths already in `.env` the script needs no arguments; pass `--db`, `--source-docs`,
`--uploads`, `--processed-docs` only when pointing it somewhere else.

The script refuses to run while rows are in flight (`validating`/`accepted`/`submitted`/
`processing`) unless you pass `--worker-stopped`, re-hashes each file after moving it, updates the
row only when the digest matches, is idempotent, and writes
`state/move_processed_manifest.json` (`old_path`, `new_path`, `sha256`) so a move can be undone by
hand. A name clash in the processed folder never overwrites: both files are kept and the newcomer
gets a short sha suffix, which the run logs.

## Query Readiness Check

```bash
curl -s http://localhost:8000/documents \
  -H "Authorization: Bearer $RAG_API_KEY"
```

Inspect `query_ready` and `readiness_reason` for operator-facing searchability state.

## Reindex Failed Documents

```bash
curl -i -X POST http://localhost:8000/ingest/reindex \
  -H "Authorization: Bearer $RAG_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"status":"failed"}'
```

## Force Reindex One Document

```bash
curl -i -X POST http://localhost:8000/ingest/reindex \
  -H "Authorization: Bearer $RAG_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"document_id":"YOUR-DOC-ID","force":true}'
```

Use `force=true` only when intentionally replacing an in-flight, rejected, split-required, or already-ingested row through the normal worker path.

## Reindex SCT / Workshop GSK Files

Dry-run selection (default behavior):

```bash
./scripts/reindex_sct_docs.sh \
  --endpoint http://localhost:8000 \
  --token "$RAG_API_KEY"
```

Apply reindex calls:

```bash
./scripts/reindex_sct_docs.sh \
  --endpoint http://localhost:8000 \
  --token "$RAG_API_KEY" \
  --apply
```

Optional flags:

1. `--company` defaults to `GSK` and controls `source_docs/<company>` path matching.
2. `--force` forwards `force=true` into each `/ingest/reindex` request.
3. Selector matches filenames/paths containing `SCT`, `Workshop`, `Apr 30`, or `May`.

## Query Defaults And Transcript Guidance

1. Gateway defaults `/query` mode to `hybrid` when mode is omitted.
2. If first retrieval is weak, gateway performs a bounded one-time fallback to `naive`.
3. For transcripts, queries work best when they include a speaker name, time/date clue, and 3-8 exact words from the target passage.

## Find Track IDs

```bash
curl -s http://localhost:8000/ingest/status \
  -H "Authorization: Bearer $RAG_API_KEY" | grep -o '"track_id":"[^"]*"'
```

## Inspect LightRAG Track Status

```bash
podman exec rag-gateway-api curl -i \
  -H "X-API-Key: $LIGHTRAG_API_KEY" \
  http://lightrag-server:9621/documents/track_status/YOUR_TRACK_ID
```

## Direct Internal LightRAG Health

```bash
podman exec rag-gateway-api curl -i http://lightrag-server:9621/health
```

## Direct Internal LightRAG Ollama Version

```bash
podman exec rag-gateway-api curl -i \
  -H "X-API-Key: $LIGHTRAG_API_KEY" \
  http://lightrag-server:9621/api/version
```

## LightRAG Web UI (Admin / Debug Surface)

The native LightRAG Web UI is intentionally exposed on a dedicated port for admin and debugging tasks.

### Access

```bash
open http://macmini.local:9622
```

Or from another machine on the trusted LAN:

```bash
open http://<macmini-ip>:9622
```

### Intended Use

1. Browse ingestion state visually (documents, tracks, processing status)
2. Inspect track status and internal LightRAG health
3. Debug ingestion failures without constructing curl commands
4. Verify that the graph store and input directory are mounted correctly

### What Not To Do Here

1. Do not use the LightRAG Web UI for primary document ingestion — use the gateway API (`POST /upload`) or filesystem placement in `source_docs/`.
2. Do not use it for conversational research — use Open WebUI (`http://macmini.local:3000`).
3. Do not use it for document generation — use the gateway API (`POST /generate-document`).

### Security Note

- The LightRAG Web UI is accessible to any machine on the trusted LAN.
- No separate login is configured for first rollout; security relies on the LAN boundary.
- Internal API paths still require `X-API-Key: $LIGHTRAG_API_KEY` except for `/health`.
- If the LAN is ever untrusted, add a reverse-proxy auth layer before relying on this surface.
