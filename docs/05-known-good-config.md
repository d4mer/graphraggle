# Known-Good Config

Production runs on the **Thinkpad** in `~/rag-project`. Everything in the
"Production Runtime", "Validated URLs", "Validated Models" and "Production `.env`"
sections was read off that host on **2026-10-09** (rc1). Lines that replaced older
values are marked **(changed 2026-10-09)**; the older text described the earlier
podman/macmini setup and was wrong for what runs now.

## Validated Architecture

1. `lightrag-server` is the internal graph/index/query engine
2. `gateway-api` is the external API surface
3. `rag-ingest-worker` handles ingestion orchestration
4. `open-webui` is the conversational frontend
5. `rag-chromadb` is the vector-store container that runs alongside them

## Production Runtime (verified 2026-10-15)

Runtime is **Docker** (`docker compose`) — **not podman**. **(changed 2026-10-09)**

| Container | Image | Note |
|---|---|---|
| `rag-gateway-api` | `local/rag-gateway:rc2` (image `d0f31398fec5`) | **(changed 2026-10-15)** built from tag `rc-2` = commit `11b1833`; previous image `4629dcab0bea` (`p24` = rc-1) is tagged `local/rag-gateway:pre-rc2` for rollback |
| `lightrag-server` | `ghcr.io/hkuds/lightrag:v1.5.7` | unchanged since **2026-10-09**; the repo `compose.yml` was reconciled to this tag on **2026-10-11** (packet-26) |
| `open-webui` | `ghcr.io/open-webui/open-webui:0.12.0` | **(changed 2026-10-14)** canary on a data copy, then cutover; DB migrated (6 revisions), **downgrade unsupported**, rollback = restore the backup tarball. Pinned tag, not `main` |
| `rag-chromadb` | `chromadb/chroma:latest` | |
| `rag-ingest-worker` | `local/rag-gateway:rc2` (image `d0f31398fec5`) | **(changed 2026-10-15)** same image as the gateway. Correcting the stale note that used to sit here: the worker was **not** on a pre-packet-18 build (`d9d9ce2307a2`) — it has run rc-1 (`4629dcab0bea`) since **2026-10-10**, so packet-18's dedupe hardening was already live. Worker rollback uses `compose.rollback-rc2.yml`, not a retag — that override file lives on the Thinkpad and is **not** committed in this repo (see `08-change-log.md`) |

**Both gateway containers are pinned by tag, and the repo compose no longer builds them**
**(2026-12-14** — production now runs `local/rag-gateway:rerank-gpu-1`, the tag of the
rerank-gate deploy; the row above is the 2026-10-15 record, left as it was written**)**:

```bash
# .env on the Thinkpad. compose.yml reads:
#   image: local/rag-gateway:${GATEWAY_IMAGE_TAG:-latest}
GATEWAY_IMAGE_TAG=rerank-gpu-1
```

Why it exists: `gateway-api` and `ingest-worker` used to carry `build: {context: .,
dockerfile: Containerfile}` right in `compose.yml`, and the Thinkpad's `~/rag-project` is **not**
a checkout of the tag it runs. So `docker compose build` or `up --build` there builds a gateway
from whatever is on disk — on 2026-12-14 that would have quietly produced a gateway **without**
the rerank gate production had just started running. The build definition now lives in
`compose.build.yml` and is applied only when named on purpose, from a checkout of the tag you
mean; `pull_policy: never` stays, so compose must never reach for a registry for a local image.
Rule, commands and rollback: [`ops/rerank-gpu-runbook.md`](./ops/rerank-gpu-runbook.md) §5.

Host ports (production):

1. LightRAG — `9621:9621` on the host **(changed 2026-10-09)**; the repo
   `compose.yml` now maps `9621` too **(reconciled 2026-10-11**, it used to map `9622`**)
2. Gateway — host `8020` → container `8000` **(changed 2026-10-09)**
3. Open WebUI — host `3010` → container `8080` **(changed 2026-10-09)**

Health check: `GET http://localhost:8020/health`. **Do not** use LightRAG's
`pipeline_status` as a health check — it hangs.

## Validated URLs (production)

1. Gateway API docs: `http://localhost:8020/docs`
2. Gateway health: `http://localhost:8020/health`
3. Open WebUI: `http://localhost:3010`
4. LightRAG Web UI (admin/debug): `http://localhost:9621`

## Validated Models

The embeddings model, the reranker **and since 2026-12-04 the primary LLM** are served by
the **oMLX** server at `192.168.1.190:1234` (macbookm1). **(changed 2026-10-09; the LLM
joined on 2026-12-04)** Older docs put embeddings and reranking on a **different host**;
that is wrong for production. The exact binding strings are in the production `.env` and
`.env.llm.qwen4` (not copied here beyond the model id and host above). One box now carries
all three: read the profile limit below before assuming an LLM switch buys availability.

LLM (**changed 2026-12-04**, operator decision): production answers from
**qwen4-35b**, served by the same oMLX server at `192.168.1.190:1234`, and
**sigma qwen3.8-flash** (`192.168.1.195:1234`, the host Open WebUI also points at) is
the one-step fallback. The model id is exactly `qwen4-35b`; both strings live in
`.env.llm.qwen4` and the host-local `.env.llm.sigma` respectively, which is where they
were verified from on 2026-12-04.

```bash
LLM_MODEL=qwen4-35b            # macbookm1 oMLX — the primary, since 2026-12-04
LLM_BINDING_HOST=http://192.168.1.190:1234/v1
```

qwen4-35b is **not yet measured through this stack**: the operator moved production to it
on 2026-12-04 while the stack2 S-gw validation run was still going. What has been
measured is its neighbour on the same server — qwen3.6-35b at 81/100 against sigma's
85/100 in the 2026-12-02 A/B — so treat the answer quality as pending, and treat
`docker compose config` (below) as the source of truth for what is actually running.

### LLM profiles: primary and fallback (changed 2026-12-04)

`compose.yml` loads `.env` and then `.env.llm.${LLM_PROFILE:-qwen4}` for
`lightrag-server`, `gateway-api` and `ingest-worker`, so the LLM can be switched and
switched back in one command each:

```bash
LLM_PROFILE=sigma docker compose up -d      # sigma qwen3.8-flash takes the answers
LLM_PROFILE=qwen4 docker compose up -d      # back to the primary (plain `up -d` too)
```

`.env.llm.qwen4` is committed and carries the primary's model id and host, so **a plain
`docker compose up -d` lands on qwen4-35b whatever the host's `.env` says** — the primary
is a tracked, reviewable fact instead of a fact about one untracked file. `.env.llm.sigma`
is host-local and gitignored, because it carries that server's key; the credential of the
primary (`LLM_BINDING_API_KEY`) stays in `.env`, and `EMBEDDING_*` / `RERANK_*` are in
`.env` alone. Setup, the deploy checklist, the `docker inspect` check for which profile is
live, how to make a switch survive later `up -d` invocations, and the known limit —
**on qwen4, macbookm1 serves the LLM *and* the embeddings *and* the reranker, so the
sigma fallback covers a model problem, not a macbookm1 outage** — are in
`docs/ops/llm-profiles-runbook.md`.

Embeddings:

```bash
EMBEDDING_MODEL=bge-m3-mlx-fp16   # dimension 1024, real window 8192 tokens
# same oMLX server: 192.168.1.190:1234
```

BGE-M3 is the only embedder since 2026-10-18 (operator decision). mxbai-embed-large-v1 is
retired: its 512-token window is what made 1200-token chunks fail silently. Nothing in the
stack should name mxbai any more; older change-log entries keep the name because they
describe what was measured at the time.

Structure chunking (the worker cuts, LightRAG obeys) — **code defaults as shipped**, read from
the `Field(default=...)` in `app/config.py` (verified 2026-10-21). Every enable flag in this
feature ships **false**: out of the box the worker submits text and uploads exactly as it did
before the chunker existed. `tests/test_docs_defaults_match_config.py` fails if this block and
the code drift apart again.

```bash
STRUCTURE_CHUNKING_ENABLED=false           # off as shipped - see "to turn it on" below
STRUCTURE_CHUNKING_MAX_PIECE_TOKENS=7500   # window minus margin; NOT a size target
STRUCTURE_CHUNKING_MIN_PIECE_TOKENS=150    # merge floor: a smaller unit welds to its neighbour
STRUCTURE_CHUNKING_MERGE_UNTIL=floor       # floor: one natural unit per piece; window: pack to 7500
STRUCTURE_CHUNKING_EMBED_WINDOW_TOKENS=8192 # BGE-M3's window, used for the fit check
STRUCTURE_CHUNKING_FIT_MARGIN_TOKENS=64    # headroom added to chunk_token_size
STRUCTURE_CHUNKING_CHUNK_TOKEN_SAFETY=3.2  # relative headroom on that same number
STRUCTURE_CHUNKING_CHUNK_TOKEN_CEILING=8192 # never ask for a limit above the embedder window; 0 = no cap
STRUCTURE_CHUNKING_EMBED_TOKENIZER_PATH=   # BGE-M3 tokenizer.json dir; empty = conservative over-count
STRUCTURE_CHUNKING_EMBED_URL=              # empty by default = NO topic pass (deterministic fallback)
STRUCTURE_CHUNKING_EMBED_MODEL=bge-m3-mlx-fp16
STRUCTURE_CHUNKING_EMBED_API_KEY_ENV=OMLX_API_KEY  # the NAME of the variable, never the key
STRUCTURE_CHUNKING_TOPIC_THRESHOLD=0.30    # TextTiling depth that counts as a topic change
```

`chunk_token_size` is not a budget: it is the limit we ask LightRAG to enforce over pieces it is
not allowed to re-cut, and it is computed per document as
`ceil(largest_piece_in_our_units x SAFETY) + FIT_MARGIN`, capped at `CHUNK_TOKEN_CEILING` and never
below the pre-factor `largest + FIT_MARGIN`. The **safety factor** exists because the counter that
prices a piece (`conservative-overcount`, since `requirements.txt` carries no tiktoken)
under-prices the shapes a PDF/DOCX extraction produces. Measured against a cl100k pre-tokenizer
lower bound (`tests/test_pdf_chunk_token_overflow.py`): prose 0.62x (safe), JSON-ish text 1.04x,
code 1.55x, PDF pipe tables 1.94x, dotted number runs 3.00x; the two stack2 rejections sat at 1.21x
and 1.145x. 3.2 is the worst measured ratio plus headroom, and because those ratios are *lower*
bounds it bounds the cases we measured, not every case there is. The shapes in that list are
fixtures in the test file and reproduce here; the two stack2 figures were measured on the GL-07/08
source PDFs, which are not in this repo - re-measure them with `pdftotext` plus a cl100k
pre-tokenizer if those files are on hand. **Counting in LightRAG's own
tokenizer family (install tiktoken, or vendor cl100k) remains the proper fix**; the factor is the
interim. The factor moves no piece boundary — the submitted bytes are byte-identical with it on or
off, pinned by sha256 in that test file. On the row, `structure_chunking_chunk_token_safety`,
`..._largest_piece`, `..._ceiling`, `..._uncapped` and `..._capped` say what was applied, so a later
`ChunkTokenLimitExceededError` is readable without a re-run.

**To turn it on** — recommended for production, **not** defaults; these go in the production
`.env` (and only `STRUCTURE_CHUNKING_ENABLED` is the chunker itself):

```bash
STRUCTURE_CHUNKING_ENABLED=true
WORKER_PDF_EXTRACT_ENABLED=true      # false as shipped; only reached when chunking is on
WORKER_DOCX_EXTRACT_ENABLED=true     # false as shipped; same condition
STRUCTURE_CHUNKING_EMBED_URL=http://192.168.1.190:1234/v1   # topic cuts; empty = no topic pass
```

`WORKER_PPTX_EXTRACT_ENABLED` is the odd one out: it ships **true**, so with
`STRUCTURE_CHUNKING_ENABLED=true` the worker already extracts `.pptx` itself with no extra
flag, while `.pdf` and `.docx` stay on the `/documents/upload` route until their flags are set.
Any extraction failure falls back to `/documents/upload` - a document is never lost to a parser.

Reranker:

```bash
RERANK_MODEL=jina-reranker-v3-mlx
# same oMLX server: 192.168.1.190:1234
RERANK_ENABLED=true
RERANK_BY_DEFAULT=True
RERANK_TIMEOUT=240
```

**As of 2026-12-14 production reranks nothing** (`RERANK_BY_DEFAULT=False`,
`BRIDGE_ENABLE_RERANK=false`), and the measurement case for turning it back on with *this*
reranker is against it: 81/100 with jina-on-macbookm1 against 87/100 with pool order, at
6.5–16 s a call. The recommended replacement — bge-reranker-v2-m3 on sigma's GPU, 90/100 at
1.5–10 s — including its model id, host and port, is
[`ops/rerank-gpu-runbook.md`](./ops/rerank-gpu-runbook.md).

## Validated LightRAG Image

```yaml
image: ghcr.io/hkuds/lightrag:v1.5.7   # production, changed 2026-10-09
```

The repo `compose.yml` now pins the same tag **(reconciled 2026-10-11**, packet-26**)**.

## LightRAG Input Directory — the 409 / "legacy source file not found" cause (2026-10-11)

LightRAG v1.5.7 uses **two different settings for one directory**, and they must be
equal:

1. the **`--input-dir` CLI argument** — where `/documents/upload` **writes** the file
2. the **`INPUT_DIR` environment variable** — where the **parser looks the file up**
   (image default: `/app/data/inputs`)

When they differ, every uploaded binary fails in the parser with:

```
Parse worker failed (native): legacy source file not found
```

The input dir must also be **separate from the folder the ingest worker scans**
(`source_docs/`). If it is the same folder, `/documents/upload` refuses the file with:

```
HTTP 409 — Input directory already contains a file with the same canonical basename
```

Production therefore runs LightRAG with its **own** input dir, and the repo
`compose.yml` now matches:

```yaml
environment:
  INPUT_DIR: /data/lightrag_inputs     # MUST equal --input-dir below
command:
  - --input-dir
  - /data/lightrag_inputs
volumes:
  - ./lightrag_inputs:/data/lightrag_inputs
  - ./source_docs:/data/source_docs    # still mounted for the worker's dedupe/state view
```

Operator facts about `lightrag_inputs/`:

1. The host directory **must exist before the first start** and be **world-writable
   (`777`)** — LightRAG runs as a non-root user inside the container and uploads fail
   with a permission error otherwise:
   `mkdir -p ~/rag-project/lightrag_inputs && chmod 777 ~/rag-project/lightrag_inputs`
2. It is a runtime directory and is **gitignored** (`lightrag_inputs/`), like
   `source_docs/`.
3. **Removing and recreating the host directory leaves the bind mount stale** — the
   running container keeps pointing at the deleted inode. Restart `lightrag-server`
   after doing that.
4. Canary `.docx` and `.pdf` both ingest after this change (verified on production
   2026-10-11).

## Open WebUI — HyperQwen connection (non-secret values in `compose.yml`)

`compose.yml` carries `OPENAI_API_BASE_URLS`, `OPENCLAW_BRIDGE_STATE_DIR` and
`extra_hosts: host.docker.internal:host-gateway` for the HyperQwen endpoints. The key
itself is **never** in the repo:

```yaml
OPENAI_API_KEYS: "${OPENWEBUI_OPENAI_API_KEYS:-}"
```

Set **`OPENWEBUI_OPENAI_API_KEYS`** in the host `.env` file (the same file as every
other secret). There is no `.env.example` in this repo, so the variable is documented
here and in the change log only.

> **Known drift, accepted (2026-10-15):** the live `compose.yml` on the Thinkpad
> currently **inlines** the Open WebUI OpenAI key value instead of using the `${...}`
> reference shown above. The repo form stays parameterised, which is what
> `tests/test_compose_config.py` enforces. The operator has accepted the difference as
> a risk (single-user machine on a LAN) and is not scheduling a rotation. No key value
> belongs in this repo or in any doc.

## Production `.env` Settings (non-secret, verified 2026-10-09)

```bash
REQUEST_TIMEOUT_SECONDS=1800
TIMEOUT=1800
LLM_TIMEOUT=1800
WORKER_TIMEOUT=1800
WORKERS=2
MAX_ASYNC=1
MAX_PARALLEL_INSERT=1
LLM_MODEL_MAX_ASYNC=1
EMBEDDING_FUNC_MAX_ASYNC=1
RERANK_TIMEOUT=240
RERANK_BY_DEFAULT=True
RERANK_ENABLED=true
MULTI_QUERY_ENABLED=true
MULTI_QUERY_LONG_QUERY_WORDS=20
MULTI_QUERY_REWRITE_COUNT=2
GRAPH_EXPANSION_ENABLED=false
BRIDGE_REWRITE_NO_THINK=true
```

Gateway defaults that are **in force without being written in `.env`**:

1. `BRIDGE_EMPTY_RETRIES=1` (packet-23)
2. `BRIDGE_TASK_MAX_CHARS=0` — task-prompt cap **off** (packet-24, operator decision)
3. `BRIDGE_REWRITE_SEED_LL` off (GRAG-41 seed not deployed)
4. `BRIDGE_TASK_SHORTCIRCUIT` on (GRAG-12)
5. `KEYWORD_SUPPLY` on — alias of `BRIDGE_KEYWORD_SUPPLY`, **one setting, both names**
   (2026-12-03). The gateway extracts and validates query keywords itself and sends them
   as `hl_keywords`/`ll_keywords`, so LightRAG skips its own keyword call — which matters
   because an oMLX-served LLM answers that call with a JSON list about 2% of the time and
   LightRAG then retrieves with empty keyword sets. Since 2026-12-03 this covers the
   `local`/`global`/`hybrid`/`mix` retrievals at **every** door (Ollama bridge,
   `/v1/chat/completions`, the bearer `/query` door including each multi-query rewrite and
   the company-scoped pass, and `/generate-document`); it used to be the bridge only, which
   is why the 2026-12-02 A/B still hit the defect. Cost: one LLM call per KG-mode
   retrieval pass, so with `MULTI_QUERY_ENABLED=true` a weak question pays up to
   `1 + MULTI_QUERY_REWRITE_COUNT` keyword calls before it is answered. `naive`/`bypass`
   passes send nothing extra. Turn it off with `KEYWORD_SUPPLY=false` only to A/B the
   mechanism; `query_scope.keyword_step` (and `keyword_passes` /
   `keyword_supplied_passes` in the query log) says per request whether it ran and whether
   it supplied.

## Settings Shipped Dark (default off, operator decision to enable)

1. `COMPANY_AWARE_DEDUPE=false` (default). The duplicate rule is company-blind: a
   document whose SHA-256 matches any active row is skipped as `duplicate_content`,
   even when that row belongs to another company, so a company-scoped upload of
   identical bytes is silently never submitted and can never be cited by its owner.
   Set `true` to let a company-scoped document through when the only SHA match
   belongs to another company (or is unscoped). Company comparison is strip-only,
   no case folding, exactly as query scoping does it.
   **Do NOT enable.** The live probe (2026-10-14; full report on the Thinkpad at
   `~/rag-project/docs/ops/runs/company-dedupe-probe.md`, run reports are not
   versioned) showed LightRAG v1.5.7 dedupes by
   content hash globally: an identical-bytes second submit under another filename
   returns HTTP 200 with a new track, but creates a `dup-*` FAILED placeholder
   (0 chunks, never PROCESSED) and does not index the content again. With this
   flag on, a company-B upload of company-A's bytes would end as a visible
   `failed` row and every retry would add another junk `dup-*` row upstream. It
   does not make the document queryable by company B. The correct fix is
   attribution at query time (one indexed copy serving every company that owns
   identical bytes), tracked as its own item.
   The probe also showed that submitting **different** bytes under an already-used
   `file_source` returns a synchronous **HTTP 409** ("Document storage already
   contains ... Delete the existing record before re-inserting"). The worker sends
   `file_source=<full path>` and never deletes upstream documents, so editing a
   source file in place is expected to hit this 409 and stay stuck as
   `submit_terminal_failed` until an operator reindex (inferred from the probe and
   the code, not yet reproduced end to end).

2. `GROUNDING_CHECK_ASKED_IDENTIFIER=false` (default). When on, the gateway records in
   `query_scope.grounding` whether the identifier the **question** named appears verbatim
   (token match) in the references of the pass that produced the answer, and mirrors the
   counts into the query log (`grounding_verdict`, `grounding_asked`,
   `grounding_unsupported`, `grounding_evidence_pass`,
   `grounding_references_without_content`, `grounding_references_with_content`,
   `grounding_references_content_shapes` - the last two count references by the shape their content
   arrived in: `string`, `list`, `empty`, `absent`). Evidence is read the way the reranker and the
   graph scanner read it (`app/citation_text.py`: `content`/`text`/`chunk_text`/`body`, string or
   list), so the guard cannot be narrower than the readers around it. **Flag only**: it never changes the answer, the
   citation list or the status code, and with the flag off the response and the upstream
   payload are byte-identical to before it existed. It exists because the GL-08 synthetic
   baseline answered 8 of 12 unanswerable probes with an outcome for a code that is in no
   document, while similarity scores of answerable and unanswerable probes overlap and
   cannot separate them. On the GL-08 stack2 run (2026-11-09; that run's export was an
   off-repo artefact and is not versioned, so these two figures are quoted from the handback
   report, not reproducible from this repo): the rule would have fired on 4 of the 8
   hallucinations and on **0** of the 43 answerable probes, because no answerable probe names
   an identifier in its question. It cannot therefore cost scoped or cross-company recall -
   and it also says nothing about those probes. What IS reproducible in-repo is the corpus
   half of the finding (`python scripts/unanswerable_grounding.py <generated corpus>`): 0 of
   12 unanswerable codes appear in any document chunk while all 12 appear in `manifest.json`,
   712 same-company lookalikes per probe, and chunker line-wrapping that makes identifier-
   level (not sentence-level) matching the only durable evidence test. Off until one measured
   run on the real probe sets decides whether it ever acts on the verdict.
   **Measuring it:** set `GROUNDING_CHECK_ASKED_IDENTIFIER=true` plus `QUERY_LOG_PATH` for the
   run, then `python scripts/score_grounding_run.py --manifest <company manifest.json>...
   --results <the runner's *.results.jsonl> --log <that query-log capture>`. It prints counts
   only — no question text, no answers, no reference content — and its headline guard is
   `would_newly_refuse_answerable`, which must be 0. It refuses to score rather than guess: an
   export row it cannot join, a label it does not recognise, a repeated question with no
   `request_id` to disambiguate, or a run with no query log all stop it. Note that the GL-08
   55-row run is only 41 distinct questions because generated scoped probes repeat a question
   text within a company (several facts share one topic label); the scorer reports rows and
   distinct questions separately so no rate hides that.
3. `COMPANY_FROM_QUESTION=false` and `COMPANY_ALIASES=""` (defaults). With the flag on, a company
   named in the question text scopes the query the same way the explicit `company` request field
   does, and an explicit field still wins. The known-company list is `SELECT DISTINCT company`
   over the gateway's own `documents` rows, so only a company the store actually has documents for
   can scope anything; `COMPANY_ALIASES` maps what a person types to that directory name
   (`Northwind Chemicals=nwind,north wind;Contoso Pharma=contoso`) and aliases naming a company
   with no rows are ignored rather than trusted. Matching is case- and punctuation-insensitive and
   whole-phrase, longest name first; a one-word company whose name is also an ordinary English
   word only matches when the question capitalises it, because "what did the target say" must not
   scope to a company called Target. A question naming an organisation the store does not know
   stays unscoped (today's behaviour) and records what it saw as `company_candidates` in the log
   line, which is how the operator finds out what to alias.
   `COMPANY_SCOPE_ENFORCEMENT` decides how far the scope reaches:
   - `citations` (default) restricts the citations the gateway returns and the Sources block the
     user sees. The answer is still whatever LightRAG produced from everything it retrieved.
   - `retrieval` answers from the named companies' material only: retrieve with chunk content, drop
     every reference whose `documents` row is not one of the named companies, and generate again
     from what is left (`app/scoped_pass.py`, `mode: bypass` - the retrieve-then-generate pattern
     `app/generation.py` already ships). The evidence-adding stages (multi-query, naive fallback,
     graph expansion) are skipped while that pass runs, because they would put the other companies'
     material back in.
   The retrieval leg uses LightRAG's retrieval-only `POST /query/data`, so `retrieval` does **not**
   cost an extra model call - one retrieval plus one generation, like an unscoped question. If
   `/query/data` is unavailable or returns no usable chunk text the pass falls back to retrieving
   through `/query` (which does force a discarded generation) and logs
   `scoped_pass_retrieval_route` / `..._retrieval_fallback_reason` / `..._model_calls` so the route is
   visible rather inferred. If **both** retrieval routes are rejected by LightRAG the request is not
   failed: the pass reports `scoped_pass_declined_reason=retrieval_routes_failed:<codes>` and logs
   `scoped_pass_retrieval_errors` (status code plus the server's validation message, never document
   text), and the answer is served the way `citations` enforcement serves it — the ordinary answer with
   the company filter still applied to the citations. Which of `data.references` or `data.chunks` carries the chunk text,
   and under which key, has not been observed on this stack: both are read, chunk items are grouped by
   document path, and the counts of each are logged (`scoped_pass_retrieval_shape`).
   The citation→document join is shared by every door (`app/document_identity.py`) and is ordered:
   the recorded `documents.submitted_source`, then exact `path`, then `filename` /
   `original_filename`, then the citation's **basename** against those columns and the tail of `path`,
   then content-hash widening. The basename step is not a convenience: LightRAG strips directories from
   `file_source`, so a citation's `file_path` is a bare filename while `documents.path` is absolute —
   an exact-path join attributed nothing on the filesystem door (stack2 R0: 815 citations, company set
   on 0). One stored name holding **different bytes for different companies** is never attributed: the
   citation is dropped and counted (`scoped_pass_references_ambiguous`,
   `ambiguous_citation_count` on a citation scope) because guessing here credits one company with
   another's document.
   `COMPANY_QUALIFIED_FILE_SOURCE` (default false) makes that case impossible for **new** ingests: the
   text door submits `<company-slug>--<basename>` and records it in `documents.submitted_source`, the
   key the join prefers. It changes no bytes, no chunk boundaries and no chunker header (a test submits
   the same file with the flag on and off and compares the payload); the upload door already stores a
   unique `<uuid>--<name>`, and its name is now recorded rather than inferred. Treat it as a policy for
   future files: re-submitting an existing document under a new name creates a second LightRAG document,
   and every existing row keeps resolving through the basename rule.
   `scripts/gl10_basename_audit.py` counts the cases apart over a corpus or a state database, which is
   how you decide whether a corpus needs that re-ingest or the join alone is enough.
   The cap is `COMPANY_SCOPED_CONTEXT_MAX_CHARS` (default 12000 characters) and it binds: a stack2 run
   dropped 100 kept references to it. The kept set is a **prefix of the retrieval order** — the first
   block that does not fit closes the fill — so a lower-ranked chunk is never in the prompt while a
   higher-ranked one from the same retrieval is withheld. Only the highest-ranked block may be cut to
   the budget, and the cut is marked in the text so it cannot be quoted as complete evidence. The log
   reports `scoped_pass_context_blocks_kept`, `..._context_chars`, `..._context_unused_chars`,
   `..._context_truncated_blocks` and `..._context_first_dropped_index` (where the ranked list stopped
   being kept), which is how you tell "the cap is too small" from "retrieval found the wrong things".
   `COMPANY_SCOPED_HARD_REFUSAL` (default **false**) refuses without asking the model when the question
   names an identifier (a code like `NC-3617`) that appears nowhere in the material the pass chose to
   send. It reuses the shipped `app/grounding.py` identifier and verbatim-token rules and reports the M1
   vocabulary (`scoped_pass_hard_refusal_verdict=no_support_for_asked_identifier`), never the code or
   the chunk text. Off by default because that classifier's false-refusal rate was measured on synthetic
   probes and never on a dev set of answerable questions: measure it on a stack run before letting it
   decide what a person reads.
   `COMPANY_KEYWORD_HINT` (default false) is a separate opt-in that names the company in the
   `hl_keywords`/`ll_keywords` of that retrieval; it changes recall, never the guarantee.
   **The trade-off that remains is the operator's call.** On the Open WebUI bridge `retrieval` loses
   the token stream (the answer arrives at the end, not
   progressively). It is also only as good as attribution: a reference is kept only when its
   `file_path` joins a `documents` row, and upload-door citations carry a basename that can never
   equal the stored path, so on an upload-ingested corpus they are dropped as `unattributable` and a
   scoped answer can come back "I could not find it". That count is in the log line
   (`scoped_pass_references_unattributable`) precisely so a run can be read without guessing.
   `COMPANY_SCOPED_CONTEXT_MAX_CHARS` (default 12000) caps the second call's prompt by dropping
   whole references, never part of one.
   The query log line carries `company_scope` (companies matched, where from, candidates) and the
   scoped-pass counts, so a stack2 run can be scored for scoping before anything else changes. The
   open questions that could make this cheaper - does v1.5.7 `/query` accept a document/path filter,
   or support per-company workspaces - are listed in
   `docs/decisions/gl10-company-from-question-map.md`; nothing in this packet assumes an answer.

## Rerank cost gate (the bounded path to the reranker) — **code defaults as shipped**, read
from the `Field(default=...)` in `app/config.py` (verified 2026-12-14, including the bge
upstream settings added the same day). The whole feature ships dark: `RERANK_GATE_ENABLED=false`
means the endpoint answers 404 and no cache file is created, so an unconfigured host reranks
exactly as it did before. `tests/test_docs_defaults_match_config.py` fails if this block and
the code drift apart - in either direction. Full reasoning for each number, and the
measurement behind it: `ops/rerank-gpu-runbook.md` (the profile production should use) and
`ops/rerank-cost-runbook.md` (the macbookm1 cost story that made the gate necessary).

```bash
RERANK_GATE_ENABLED=false              # dark: endpoint 404s, no cache file, no behaviour change
RERANK_GATE_TOKEN=                     # no default on purpose: enabled-but-unset refuses everything
RERANK_GATE_UPSTREAM_HOST=             # where the real reranker is; unset means "no opinion", never a guess
RERANK_GATE_UPSTREAM_API_KEY=          # the reranker's own key, separate from the gate's token
RERANK_GATE_MODEL=                     # empty = RERANK_MODEL; the model id also keys the cache
RERANK_GATE_CANDIDATE_CAP=32           # ceiling on candidates, taken in the caller's order
RERANK_GATE_MAX_TOKENS_PER_DOC=768     # per-document truncation, longest prefix that fits
RERANK_GATE_TOTAL_TOKEN_BUDGET=20000   # the number that actually binds: worst case per question
RERANK_GATE_BATCH_SIZE=0               # 0 = one request, today's shape; batching needs a measurement first
RERANK_GATE_UPSTREAM_MAX_DOC_TOKENS=7500 # the upstream's own per-document input limit; it clamps the policy above
RERANK_GATE_UPSTREAM_SCORE_TRANSFORM=none # `sigmoid` when the upstream returns a raw logit (bge on llama.cpp)
RERANK_GATE_SHRINK_RETRY_ON_500=true   # one smaller resend when a batch is refused; false = fail the batch open
RERANK_GATE_UPSTREAM_TIMEOUT=900       # generous on purpose; must be SMALLER than LightRAG's RERANK_TIMEOUT
RERANK_GATE_RETRY_PAUSE_SECONDS=15     # one pause-and-retry, on HTTP 409 only
RERANK_GATE_CONCURRENCY=1              # two questions never overlap on macbookm1
RERANK_GATE_QUEUE_LIMIT=8              # past this, callers get "no opinion" instead of a longer queue
RERANK_CACHE_PATH=state/rerank_cache.sqlite3  # ./state is already mounted in both gateway containers
RERANK_CACHE_MAX_ROWS=20000            # enforced on every write (0 = cache off)
RERANK_CACHE_TTL_DAYS=30               # unused rows expire; a row still being asked for is kept
```

**To turn it on** — production values, **not** defaults, and they span two containers. The
profile below is the one the 2026-12-14 measurements recommend: bge-reranker-v2-m3 on
sigma's RTX 2060 SUPER, which beat both jina-on-macbookm1 and no-rerank on the 100-probe
replay (90 vs 81 vs 87 evidence-in-context). Server unit, deploy checklist, the
`MIN_RERANK_SCORE` rule and rollback: `ops/rerank-gpu-runbook.md`.

```bash
# gateway-api
RERANK_GATE_ENABLED=true
RERANK_GATE_TOKEN=<openssl rand -hex 32>
RERANK_GATE_UPSTREAM_HOST=http://192.168.1.195:8083/v1/rerank
RERANK_GATE_UPSTREAM_API_KEY=<the server's --api-key-file value>
RERANK_GATE_MODEL=bge-reranker-v2-m3-Q8_0    # OUR label: the server echoes whatever `model` we send, so never copy it off the server, and never use the GGUF path - it keys the score cache
RERANK_GATE_UPSTREAM_SCORE_TRANSFORM=sigmoid  # llama.cpp answers with a raw logit, not 0..1
RERANK_GATE_MAX_TOKENS_PER_DOC=7500           # the best-scoring arm sent whole documents; the clamp is the bound
RERANK_GATE_TOTAL_TOKEN_BUDGET=0              # off: cap x clamp is the ceiling, and the GPU spends ~4 s on it
RERANK_GATE_UPSTREAM_TIMEOUT=120              # sigma is fast; keep it below LightRAG's RERANK_TIMEOUT
# lightrag-server — the same token, because this is the header LightRAG sends to the gate
RERANK_BINDING_HOST=http://gateway-api:8000/internal/rerank
RERANK_BINDING_API_KEY=<the same value as RERANK_GATE_TOKEN>
RERANK_MODEL=bge-reranker-v2-m3-Q8_0         # same label as RERANK_GATE_MODEL, chosen by us
RERANK_BY_DEFAULT=true
RERANK_TIMEOUT=180                             # always the LARGER of the two timeouts
MIN_RERANK_SCORE=0.0                           # not optional; the runbook says why
```

## The lexical (BM25) retrieval leg (GRAG-104) — shipped dark, default OFF

**What it is.** A second candidate source for the Ollama bridge. The stable misses in the
2026-12 bridge baseline (82/100) were lost at *candidate generation*: the evidence chunk never
enters the pool, so widening context flips nothing (Hermes measured both). The lever is a BM25
list — SQLite FTS5 (unicode61; Porter stemming optional via `LEXICAL_STEMMER`, see below) over
LightRAG's own text chunks — fused with the dense pool by Reciprocal Rank Fusion (rank-based,
`LEXICAL_RRF_K=60`), pool capped at
`BRIDGE_CHUNK_TOP_K`. Offline it flipped 9 of 18 stable misses with zero regressions
(82 → 91/100 upper bound; probes were authored from source text, so treat 91 as an upper
bound — a paraphrase run decides rollout). Design, code: `app/lexical.py`, `app/api.py`
(`answer_ollama_bridge_direct`), tests `tests/test_lexical_{index,fusion,bridge}.py`.

**Shape when on.** The bridge retrieves twice-in-one: `POST /query/data` (retrieval-only, no
LLM) for the dense list + the BM25 index for the lexical list, then ONE generation with
`mode: bypass` and a grounded prompt (same pattern as the company-scoped pass). Net LLM calls:
one, like today. The BM25 query is the user/rewritten wording only — never the LLM keywords.
The rerank gate is untouched: LightRAG reranks its own pool inside LightRAG; BM25 chunks enter
by BM25 rank and are not reranked. Citations are the files of the chunks actually put in the
prompt. With `COMPANY_FROM_QUESTION=true`, or while the keyword step is in an outage, the
lexical leg stands down and the request takes the shipped path.

**Fail-safe.** Any lexical failure falls back to today's `/query/stream` path and only changes
the log reason: `index_missing`, `lexical_query_failed`, `no_lexical_candidates`,
`dense_retrieval_failed`, `dense_no_chunks`, `fusion_empty`, `context_empty`,
`generation_failed`, `generation_empty`, `generation_declined`, `keyword_outage`,
`company_scoping_active`, `index_tokenizer_mismatch`. A request never fails because of this leg.

**Settings** (all default-off/default-value; `BRIDGE_LEXICAL_ENABLED` is the only switch):

```bash
BRIDGE_LEXICAL_ENABLED=false   # the whole feature; rollback = set it back to false
LEXICAL_RRF_K=60               # RRF constant; 60 is the canonical value and what was measured
LEXICAL_TOP_N=40               # BM25 depth before fusion (pool cap still bounds what enters)
LEXICAL_INDEX_PATH=state/lexical_index.sqlite3   # gateway-owned state, never LightRAG's dir
LEXICAL_CHUNKS_DIR=lightrag_store                # READ-ONLY source: kv_store_text_chunks.json
LEXICAL_STEMMER=none             # none (default) or porter — see the stemmer note below
# ── generation (GRAG-106) — see the generation note below ──
LEXICAL_MAX_CONTEXT_CHARS=60000  # hard char cap on a LightRAG-routed generation prompt
LEXICAL_INCLUDE_KG_CONTEXT=true  # send the /query/data graph half with the chunks
LEXICAL_KG_MAX_CHARS=8000        # cap on that section (whole lines, never halves)
LEXICAL_LLM_BASE_URL=            # unset = the profile's LLM_BINDING_HOST (recommended)
LEXICAL_LLM_MODEL=               # unset = LLM_MODEL
LEXICAL_LLM_API_KEY=             # unset = LLM_BINDING_API_KEY
LEXICAL_LLM_TIMEOUT=300          # per attempt; LEXICAL_LLM_RETRIES after transport failure
LEXICAL_LLM_RETRIES=1
LEXICAL_LLM_RETRY_WAIT=10
LEXICAL_MAX_TOKENS=4096          # completion cap for the direct call
LEXICAL_NO_THINK=false
LEXICAL_PROMPT_VERSION=v2        # v1 = original wording, v2 = softened decline (logged)
```

**Stemmer (`LEXICAL_STEMMER`, GRAG-105).** The FTS5 tokenizer is baked into the index at
build time, so it is a build- *and* query-time setting: `none` (default) builds with plain
`unicode61` — literal matching; `porter` builds with `porter unicode61`, which folds
plurals/verb forms on both sides. Hermes' offline comparison on 30 source-avoiding
paraphrases measured `none` ahead (BM25 hit@20 14 vs 10; original wording 24 vs 23), which
is why the default flipped from the always-on Porter of the first ship. The index records
which tokenizer it was built with; if the setting and the built index disagree, the lexical
leg does **not** guess — it falls back with reason `index_tokenizer_mismatch` until you
rebuild (`POST /lexical/rebuild` or the script). Indexes built before this setting existed
are treated as `porter`, so after upgrading, switching to `none` takes effect on the next
rebuild (the ingest worker rebuilds on the next ingested document anyway).

**Generation (GRAG-106).** Hermes' phase-2 measurement on real data: the leg's retrieval
wins reproduced (81 -> 93, zero regressions), but EVERY lexical generation was a 422 — the
context was built to the 64000-TOKEN budget while LightRAG's `/query` request model caps the
query string at 65536 CHARACTERS — so the feature silently fell back on every question. And
with the cap respected (real chunks average ~13k chars) only 5–12 of 20 fused chunks fit and
16 of 38 generations declined: 10 with the evidence trimmed out, 6 with the evidence IN the
context (the chunks-only bypass prompt lacked the graph side the streamed path has). Three
fixes, all inside the flag:

1. **Direct generation.** The gateway generates the answer itself with one
   OpenAI-compatible chat call to the profile's own answer LLM (`LLM_BINDING_HOST` /
   `LLM_MODEL` / `LLM_BINDING_API_KEY`, per-step `LEXICAL_LLM_*` overrides — exactly the
   layering the keyword and rewrite steps use), so there is no 65536-char request cap and
   no LightRAG image change. Still exactly one generation per question; retries happen only
   after a *transport* failure of that call, an empty completion is never retried. If no
   endpoint resolves, the generation stays LightRAG-routed (see 2).
2. **Budgets in the right unit.** The direct route builds context to
   `BRIDGE_MAX_TOTAL_TOKENS` as before; a LightRAG-routed generation is additionally capped
   in characters: the full prompt is built to stay within `LEXICAL_MAX_CONTEXT_CHARS`
   (default 60000 — under the 65536 cap with margin), trimming WHOLE blocks from the TAIL
   in strict fused-rank order, so the top-ranked evidence is never dropped to squeeze a
   smaller tail neighbour in. A 422 from this leg is now structurally impossible.
3. **KG context + softer decline.** `LEXICAL_INCLUDE_KG_CONTEXT` (default on) adds the
   `entities`/`relationships` the `/query/data` response already returned beside the chunks
   — the one context difference from the streamed mix path — as a bounded, clearly labelled
   section (`LEXICAL_KG_MAX_CHARS`, whole lines). `LEXICAL_PROMPT_VERSION=v2` answers
   whenever the material or the graph says anything relevant and names precisely what is
   missing; it declines (via the shared refusal sentence, which still falls back to the
   full streamed path) only when the context is irrelevant. `v1` keeps the original strict
   wording for A/B. Grounding is not relaxed: identifiers must appear in the material or
   the graph, and the image-text rule (IMG-09) is untouched.

`compose.yml` mounts `./lightrag_store` into `gateway-api` and `ingest-worker` **read-only**
for this; the index itself is written into `./state`. The ingest worker rebuilds the index
automatically when a document reaches `ingested` (a re-index ends the same way; the full
rescan also heals drift). Manual rebuild and inspection:

```bash
python scripts/rebuild_lexical_index.py                      # counts only, atomic, safe live
curl -H "Authorization: Bearer <RAG_API_KEY>" http://<gateway>:8020/lexical/status
# POST /lexical/rebuild does the same as the script over the API.
```

**Reading the bridge log line** (counts only, on every line): `lexical_enabled` (the flag),
`lexical_candidates` (BM25 list size), `fused_pool_size` (pool after RRF and the cap),
`lexical_only_chunks` (pool entries the dense list did not contain — the leg's actual
contribution), `lexical_fallback` (null when the pass answered; otherwise one reason from the
list above), and since GRAG-106 `lexical_generation_route` (`direct`/`lightrag`),
`lexical_context_chunks_used` / `lexical_context_trimmed` (what survived the budget — if
`trimmed` is large on a direct-routed run, `BRIDGE_MAX_TOTAL_TOKENS` is the knob),
`lexical_prompt_version` (which decline wording answered). A successful lexical answer
carries `status="lexical_pass"`. If
`lexical_only_chunks` is 0 on most rows the leg adds nothing and can go back off; Hermes'
offline run is the reference for what "adding" looks like (9 flips).

## Image ingestion: OCR + description text at document position (GRAG-99 / IMG-08) — shipped dark, default OFF

`IMAGE_INGEST_ENABLED=false` (default). With it off nothing in `app/image_ingest.py`
runs, image files stay `unsupported_extension`, and stored document text is
byte-identical to before — that is pinned by tests, not by hope. With it on the worker
runs, per document, the already-shipped pieces: the collector (IMG-04) finds images and
their positions, the OCR client (IMG-06) reads them through its cache, the VLM client
(IMG-07) describes the ones where OCR text is thin, and the block text is spliced into
the extracted document **at the image's own position** so the structure chunker keeps an
image's text with its neighbours and citations point at the right page or slide.

The block format (stable — chunkers and future tooling key on it):

    [Image p.3]                      PDF page       |  [Image slide 4]      PPTX slide
    one line per OCR text line                       |  [Image] or           DOCX position
    (image description, generated: ...)  only when a VLM description exists   (heading-named)

Rules that decide what appears:

* **Decoration produces nothing.** The collector's furniture verdict (running logos,
  layout pictures) means no block, no marker.
* **A failed image never fails the document.** It gets exactly
  `[Image p.N: not read]` (same shape for slide/DOCX). Reader-service gaps
  (unreachable/timeout/engine_error) get NO per-image marker — the truth there is
  "we never asked", not "this image is unreadable".
* **Answering nothing is a document-level failure, not a silent text-only ingest.**
  If OCR failed at the service level for EVERY image of a document, the row is written
  `failed / image_services / image_services_unreachable`, transient and retryable —
  when the service is back the existing retry path picks it up.
* **Read but silent produces no block.** An image whose OCR says nothing and gets no
  description would contribute a bare marker — retrieval noise; it is counted, not
  emitted.
* **VLM where it pays**: a description runs only when OCR returned fewer than
  `IMAGE_VLM_MIN_OCR_LINES` (default 12 — a text screenshot's description would just
  restate it; charts and diagrams have few OCR lines and DO get the description).

Settings (all env, worker): `IMAGE_INGEST_ENABLED` (false), `IMAGE_VLM_MIN_OCR_LINES`
(12), `IMAGE_MAX_BLOCK_CHARS` (4000 — caps one block, tail cut with `[truncated]` and
counted), `IMAGE_MAX_IMAGES_PER_RUN` (1000 — OCR'd images per worker scan across all
documents; per-document bound stays `IMAGE_MAX_IMAGES_PER_DOC`). The clients keep their
IMG-06/07 settings (`IMAGE_OCR_URL/_KEY_FILE`, `IMAGE_VLM_URL/_MODEL/_KEY_FILE` +
fallbacks); results come from the shared `IMAGE_CACHE_PATH` cache, so re-ingestion after
enabling the flag costs no OCR/VLM calls for images already read once.

Counters, counts only, land on the row (`warnings_json.worker.image_ingest`):
`found, decoration, collector_skipped, budget_skipped, read, ocr_cache_hits, failed,
service_failures, vlm_runs, vlm_skipped, vlm_failures, number_drops, empty, truncated,
blocks`. A run with `read` 0 and `service_failures` 0 means the documents had nothing
worth inserting — the right answer for a text corpus.

One chunker interaction was found and fixed while wiring this: the chunker's
running-furniture filter drops short repeated fragment lines (that is how running
headers go), and three pictures under one heading are three identical `[Image]` lines.
`[Image …]` markers and `(image description, generated: …)` lines are now recognised as
structure, like headings and bullets, and are never furniture.

Enabling for real is an operator decision with a consequence to weigh: stored text
changes, so documents must be re-ingested (delete + rescan) for image text to appear,
and the OCR reader service (sigma, `services/image_reader/`) must be reachable from the
worker container. Nothing is deployed dark here.

Its companion flag, `IMAGE_CITATION_NOTES_ENABLED` (default OFF, GRAG-100), makes the
Sources block and the OpenAI-door annotations SAY when cited text came from an image —
document-level on the streamed bridge path (from the counters above), exact page/slide
where the gateway sees chunk text (lexical leg, company-scoped pass). Vocabulary and
rules: `docs/06-api-reference.md`.

## oMLX Behaviour Notes (measured 2026-10-09)

1. The `tps` oMLX reports for **non-streaming** requests includes prefill, so it is
   misleading for tiny calls. Streaming requests report decode-only.
2. Bridge answers: ~32.5k prompt tokens, ~58 tps decode, ~46 s median time to first
   token (prefill ~450 tok/s).

## Quality Baseline (rc1, 36 probes × 3 draws, automatic scoring)

1. single-fact `1.00`
2. multi-fact `0.83`
3. follow-up `0.89`
4. cross-document `0.56`
5. unanswerable-refusal `0.67`
6. 0 empty answers; median latency 178 s

## Validated Worker Rules

1. uploads stay in `uploads/` — until `PROCESSED_DOCS_DIR` is set, after which a finished upload
   moves to the same relative path under the processed folder, exactly like a source file
2. a finished source file (`status=ingested`) moves out of `source_docs/` to
   `PROCESSED_DOCS_DIR/<its relative path>`; `documents.path` keeps the original path as the row's
   key, `documents.processed_path` says where the bytes are, and the name submitted upstream (and
   therefore every existing citation) does not change. Empty `PROCESSED_DOCS_DIR` (default) moves
   nothing. Failed, duplicate, skipped and needs-attention files stay where they are.
3. `source_docs/__enqueued__` is ignored
3. text-like files ingest through `/documents/text`
4. binary docs ingest through `/documents/upload`
5. `INGEST_SKIP_BASENAMES` (default `manifest.json`) is never submitted. The rule
   matches the whole basename, case-insensitively, and never an extension, so a real
   `orders.json` still ingests. A refused file gets a terminal `skipped` row naming
   the rule - visible to an operator, not a failure row and not silence. Added for
   GL-07/08: every synthetic company folder carries a harness `manifest.json`, and in
   every folder it was submitted and failed on chunk size.
   **Limit:** `/upload` stages files as `<id>--<name>`, so an API-uploaded
   `manifest.json` is not matched by a basename rule and is ingested like any other
   document. Only the filesystem scan door is covered.

## Text Extensions Sent Through `/documents/text`

1. `.txt`
2. `.md`
3. `.html`
4. `.htm`
5. `.json`
6. `.csv`

## Binary/Office Extensions Sent Through `/documents/upload`

1. `.pdf`
2. `.docx`
3. `.pptx`
4. `.xlsx`

## Validated Smoke-Test Behavior

The system successfully:

1. uploaded `rag-smoke.txt`
2. ingested the full file body
3. retrieved grounded content
4. returned citations containing the full text

## Gateway Bridge Setting Added In Packet-24

1. `BRIDGE_TASK_MAX_CHARS=0` (default = off; set e.g. `24000` to enable) caps the OpenWebUI `### Task:` prompt the bridge forwards to LightRAG `mode=bypass` — 24000 chars is about 6k tokens, which protects the LLM prefix cache and decode speed. Normal (non-task) requests are never affected. The bridge log line always reports `prompt_chars`, plus `forwarded_chars` on task requests, so the size population is visible with the cap off — lengths only, never prompt text.

## Drills Verified 2026-10-09

1. **Reboot:** all 20 containers on the host (RAG stack + Plane + others) came back
   by themselves ~1 min after boot, 0 restarts (restart policies
   `unless-stopped`/`always`, Docker enabled at boot). The Hermes agent seat is
   **not** restored automatically — see `11-first-5-minutes-after-reboot.md`.
2. **Backup/restore:** SQLite online-backup API for `state/ingest.db` + a quiescent
   copy of `lightrag_store/` (218 MB in 3 s) + a sha256 manifest; restored into a
   scratch dir and verified (manifest 0 mismatches, 272 documents, 12 store files
   equal). Backups live in `~/rag-project/backups/`.
