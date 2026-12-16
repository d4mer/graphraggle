# API Reference

## Auth

Gateway uses:

```http
Authorization: Bearer <RAG_API_KEY>
```

## Health

```bash
curl -i http://localhost:8000/health
```

## Upload

```bash
curl -i -X POST http://localhost:8000/upload \
  -H "Authorization: Bearer $RAG_API_KEY" \
  -F "file=@/path/to/file"
```

Packet 07 additions:

1. Optional multipart field `company` still stays supported.
2. Upload responses now include `company_source` and `company_source_detail`.
3. Uploads without `company` remain allowed and persist as `company=null`, `company_source="unscoped"`.

Important:

1. If the file path contains spaces, keep the whole `-F` argument quoted
2. Do not escape spaces with `\` inside that quoted string

Correct example:

```bash
curl -i -X POST http://localhost:8000/upload \
  -H "Authorization: Bearer $RAG_API_KEY" \
  -F "file=@/Users/imac/Desktop/GSK/Logistics/ArneNotes16-04.docx"
```

## Batch Upload Through The API

Use the helper script:

```bash
cd /Users/imac/Documents/Programming/graphrag-implementation
export RAG_API_KEY='your-gateway-key'
./scripts/upload_batch.sh "/Users/imac/Desktop/GSK/Logistics"
```

Or use a shell loop directly:

```bash
find "/Users/imac/Desktop/GSK/Logistics" -type f \( \
  -iname '*.txt' -o \
  -iname '*.md' -o \
  -iname '*.html' -o \
  -iname '*.htm' -o \
  -iname '*.json' -o \
  -iname '*.csv' -o \
  -iname '*.pdf' -o \
  -iname '*.docx' -o \
  -iname '*.pptx' -o \
  -iname '*.xlsx' \
\) -print0 | while IFS= read -r -d '' file; do
  curl -i -X POST http://localhost:8000/upload \
    -H "Authorization: Bearer $RAG_API_KEY" \
    -F "file=@${file}"
done
```

## Batch Ingestion Through `source_docs`

If you prefer filesystem-based ingestion instead of API uploads:

```bash
cp -R "/Users/imac/Desktop/GSK/Logistics" ~/rag-project/source_docs/
```

The worker scans `source_docs/` recursively.

Packet 07 filesystem company inference rule:

1. The first directory under `source_docs/` becomes the document `company`.
2. Example: `source_docs/GSK/Logistics/notes.txt` persists as `company="GSK"`, `company_source="path_inferred"`.
3. A file placed directly under `source_docs/` remains unscoped with `company=null`, `company_source="unscoped"`.

Then monitor:

```bash
curl -i http://localhost:8000/ingest/status \
  -H "Authorization: Bearer $RAG_API_KEY"
```

## Ingest Status

```bash
curl -i http://localhost:8000/ingest/status \
  -H "Authorization: Bearer $RAG_API_KEY"
```

Packet 06 additions:

1. Each document now exposes `query_ready` and `readiness_reason`
2. Status summary now includes `by_readiness_reason`

Packet 07 additions:

1. Each document now exposes `company_source` and `company_source_detail`.
2. Status summary now includes `by_company_source`.
3. Filesystem rows infer `company` from the first directory under `source_docs/`.

Example not-ready shape:

```json
{
  "document_id": "...",
  "status": "failed",
  "validation_state": "accept",
  "query_ready": false,
  "readiness_reason": "upstream_failed",
  "error_stage": "submit",
  "error_code": "submit_transient_failed"
}
```

## Reindex

Reindex now marks documents for worker-handled resubmission. It does not bypass validation or submit directly to LightRAG.

Reindex one document by path:

```bash
curl -i -X POST http://localhost:8000/ingest/reindex \
  -H "Authorization: Bearer $RAG_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"path":"/app/uploads/YOUR-FILE.txt"}'
```

Reindex failed documents by status:

```bash
curl -i -X POST http://localhost:8000/ingest/reindex \
  -H "Authorization: Bearer $RAG_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"status":"failed"}'
```

Forced reindex for blocked or already-ingested documents:

```bash
curl -i -X POST http://localhost:8000/ingest/reindex \
  -H "Authorization: Bearer $RAG_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"document_id":"YOUR-DOC-ID","force":true}'
```

Supported reindex selectors:

1. `document_id`
2. `path`
3. `status`
4. `validation_state`
5. `company`
6. `source_type`

The response distinguishes `queued_documents` from `blocked_documents` and records whether `force` was used.

## Query

```bash
curl -i -X POST http://localhost:8000/query \
  -H "Authorization: Bearer $RAG_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"query":"What does the document say?"}'
```

Packet 12 retrieval defaults and fallback behavior:

1. If `mode` is omitted, the gateway defaults to `hybrid`.
2. If first-pass retrieval is weak, the gateway performs a one-time fallback query in `naive` mode.
3. Transcript-like prompts are automatically given deeper retrieval settings by the gateway.
4. Client guidance: use explicit speaker/date terms and short quote fragments when querying meeting transcripts.

Packet 07 scoping behavior:

1. `company` is optional on `/query`.
2. If `company` is provided, the gateway only returns citations whose persisted `company` exactly matches that value.
3. Unscoped documents are excluded from company-scoped query responses.
4. If `company` is omitted, the gateway returns all upstream citations, including unscoped documents.
5. The response now includes `query_scope`, plus company provenance fields on each returned citation.
6. This is explicit gateway-side scoping, not a claim of hard multi-tenant isolation inside LightRAG.

Company-scoped example:

```bash
curl -i -X POST http://localhost:8000/query \
  -H "Authorization: Bearer $RAG_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"query":"What changed in the logistics plan?","company":"Acme QA"}'
```

## Generate Document

```bash
curl -i -X POST http://localhost:8000/generate-document \
  -H "Authorization: Bearer $RAG_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"query":"Draft a memo summarizing this document","document_type":"memo"}'
```

## Internal LightRAG Track Status

```bash
podman exec rag-gateway-api curl -i \
  -H "X-API-Key: $LIGHTRAG_API_KEY" \
  http://lightrag-server:9621/documents/track_status/YOUR_TRACK_ID
```

## Internal LightRAG Version

```bash
podman exec rag-gateway-api curl -i \
  -H "X-API-Key: $LIGHTRAG_API_KEY" \
  http://lightrag-server:9621/api/version
```

## Open WebUI Doors (Ollama and OpenAI-compatible)

The Ollama door is unauthenticated today and answers model `lightrag:latest`:

```bash
curl -i -X POST http://localhost:8020/api/chat \
  -H "Content-Type: application/json" \
  -d '{"model":"lightrag:latest","stream":false,"messages":[{"role":"user","content":"What does the document say?"}]}'
```

The OpenAI-compatible door carries the gateway bearer key and exists because it
is the only Open WebUI path that can carry citations:

```bash
curl -i http://localhost:8020/v1/models -H "Authorization: Bearer $RAG_API_KEY"

curl -i -N -X POST http://localhost:8020/v1/chat/completions \
  -H "Authorization: Bearer $RAG_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"raggle:latest","stream":true,"messages":[{"role":"user","content":"What does the document say?"}]}'
```

It advertises one model, `raggle:latest`, and produces the same answer as the
Ollama door. With `BRIDGE_CITATIONS_ENABLED=True` and
`BRIDGE_CITATION_BASE_URL` set, a streaming response carries
`choices[0].delta.annotations[]` `url_citation` entries (one per document) and the
text `**Sources**` block is dropped from the body; otherwise the block stays.
A non-streaming response keeps the block and attaches the annotations to
`choices[0].message.annotations`, because Open WebUI 0.12.0 reads annotations
only on a streaming completion. See `docs/07-openwebui-guide.md`

**Image-derived text says so (GRAG-100, `IMAGE_CITATION_NOTES_ENABLED`, default off).**
When the worker ingested a document with `IMAGE_INGEST_ENABLED` on, parts of its stored
text were read from pictures by an OCR/vision model (marked `[Image p.N]` / `[Image slide N]`
/ `[Image]` blocks — see `docs/05-known-good-config.md`). With `IMAGE_CITATION_NOTES_ENABLED`
on, a Sources entry for such a document says so: a document cited through the streamed
bridge path gets ` (contains text read from images)` — that path's references carry only
file paths, so it never claims a page — while paths that see the chunk text (the lexical
leg, the company-scoped retrieval pass) get the actual positions from the markers
themselves: ` (image text p.3)`, ` (image text slide 1, slide 4)`, ` (image text)` when
the marker carried no position, and `+N` when more than three positions exist. Door
`url_citation` titles carry the same note (and with it the synthetic annotation URL).
On the lexical generation path the model is also instructed, only when the material
actually carries markers, to attribute image text as image text. A `[Image …: not read]`
marker contributes no generated text and is never annotated. Flag off: no citation ever
carries the field and every Sources block and annotation is byte-identical to before.
The bridge log line gained `image_cited` (count only, never text).

**When the answer model fails, the completion is still a completion.** Since 2026-12-15 both
doors return HTTP 200 with a real assistant message —
`The answer service is unavailable right now, so this question was not answered. Please try
again in a few minutes.` — when the retrieval/answer call raised or came back with no answer
text. They do not return an empty completion, and they do not return LightRAG's
`No relevant context found for the query.` in that case: that literal now only survives when
the corpus genuinely had nothing. `docs/04-troubleshooting.md` names the two log fields
(`llm_unavailable`, `failure_stage`) that say which half failed.

## Example Smoke-Test Query

```bash
curl -i -X POST http://localhost:8000/query \
  -H "Authorization: Bearer $RAG_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"query":"What does the smoke test document say about deployment?"}'
```
