# worker — startup context

Updated: 2026-12-16 ~13:05Z, GRAG-104 + GRAG-94 **merged** (worktrees cleaned); GRAG-95
**handed back, awaiting merge**.

## Identity / first moves after a restart

```bash
rig whoami --json                 # seat: dev.worker @ graphraggle (session dev-worker@graphraggle)
rig queue list --owned
rig queue inbox-pending dev-worker@graphraggle
```

Then read this file. Repo: `/home/maverick/work/graphraggle` (cwd). Venv: `.venv/` (Python
3.14). Tests: `.venv/bin/python -m pytest tests/ -q`.
**Baseline: 1989 passed / 2 skipped / 2 warnings / 346 subtests** on local master (now
includes GRAG-104 lexical + GRAG-94 img03 fixtures); the open img04 branch measures
**2008 / 2 / 346**. Verify before comparing numbers after a merge.

## State of play

1. GRAG-104 lexical BM25 leg — **MERGED by the lead** (was `4780e36`); worktree and branch
   removed. Report: /home/maverick/work/patches/qitem-20261216092407/handoff-body.md
2. GRAG-94 IMG-03 synthetic image fixtures — **MERGED by the lead** (was `f75652b`);
   worktree/branch removed. Report: /home/maverick/work/patches/qitem-20261216101500/handoff-body.md
3. GRAG-95 IMG-04 image collector — branch `worker/image-collector` @ `202695d`, worktree
   `/home/maverick/work/graphraggle-img04` (from master `c2addda`). Plane In Review.
   Report: /home/maverick/work/patches/qitem-20261216113130/handoff-body.md
After each merge I remove its worktree + branch (`git worktree remove`, `git branch -d`) and
refresh this file. Suite on the img03 branch (which contains lexical): **1989 passed / 2
skipped / 2 warnings / 346 subtests**.

## What IMG-04 is (contract the later image rows consume)
`app/image_collect.py`: `collect_images(path, config=...)` → ImageRef(sha256, mime, w/h,
byte_size, lazy read_bytes(), source_type, page 1-based | slide 1-based | section_index
(DOCX body block / pptx layout idx), order_index, in_table, decoration+reason
{small, aspect_ratio, repeated_logo, layout_or_master}, skipped_reason
{max_images_per_document, max_pixels, max_image_bytes, corrupt, missing_part},
location_label). PDF images: poppler `pdfimages -j -png -p` (JPEG byte-exact → manifest
embedded_sha256 joins; lazy reader = per-page re-extract by page-local INDEX because NNN
numbering is invocation-dependent). DOCX stdlib ZIP/XML in _iter_blocks order (blip +
v:imagedata); PPTX uses pptx_extract._reading_order incl. groups; dims/corrupt from header
parsers (PNG/JPEG/GIF/BMP/WEBP/TIFF) + container-tail (no Pillow added).
`collect_report()` = counts-only for Hermes. Config: IMAGE_MIN_SIDE 100,
IMAGE_MAX_ASPECT_RATIO 10.0, IMAGE_LOGO_MIN_PLACEMENTS 3, IMAGE_MAX_IMAGES_PER_DOC 200,
IMAGE_MAX_PIXELS 16M (< the 20.28M oversized fixture), IMAGE_MAX_IMAGE_BYTES 25M — NO
wiring, worker SUPPORTED unchanged (test pins); IMG-08 activates.
`app/pdf_extract.extract_pdf_pages(path)` → list[str] per page, same per-page cleaning +
join_wrapped_rows; pinned: "\n\n".join(pages) == extract_pdf_text(path) byte-exact; scan
pages kept as ""; never raises pdf_empty.

## What IMG-03 is (for the next seat — the later image rows test against this)
`scripts/make_synthetic_images.py`: seeded generator (Pillow + python-pptx only; PDFs
hand-built bytes + DCTDecode JPEG XObjects — no reportlab/pypdf needed) → 5 documents
(`report_northwind.pdf` logo-on-all-6-pages + images p2/3/5 + two-image p3; `scan_only.pdf`
no text layer; `status_memo.docx` paragraph+table-cell images; `picture_only.docx` →
docx_empty today; `quarterly_deck.pptx` slide/picture-only/grouped pictures + logo on all 11
LAYOUTS via layout XML injection), 11 images over the 6 kinds (PNG/JPEG/TIFF/WEBP),
corrupt + 20.3MP oversized, `embedded/` exact in-document bytes (join by `embedded_sha256`).
Manifest schema v1 = the contract (see GRAG-94 Plane comments + report): locations
page/slide/slide_layout/paragraph/table_cell + group_shape, document_order_index,
expected_strings. pytest: session fixture `image_bundle` (tests/image_fixtures.py, registered
in tests/conftest.py tail) → {"root","manifest"}. Determinism trap fixed: `Image.effect_noise`
uses the process-global C rand state → seeded `randbytes` noise instead.

## What GRAG-104 is (one paragraph for the next seat)

Second candidate source for the bridge, **flag OFF** (`BRIDGE_LEXICAL_ENABLED=false`). New
`app/lexical.py`: SQLite **FTS5** (`porter unicode61 remove_diacritics 2`) index over
LightRAG's `kv_store_text_chunks.json` read **read-only** (new `./lightrag_store:...:ro` mounts
on gateway-api + ingest-worker; `LEXICAL_CHUNKS_DIR`), index written to gateway state
(`LEXICAL_INDEX_PATH`, default `state/lexical_index.sqlite3`) atomically (tmp + `os.replace`);
worker rebuilds on `ingested_written` (same trigger as the processed-move); CLI
`scripts/rebuild_lexical_index.py`; routes `POST /lexical/rebuild`, `GET /lexical/status`
(counts only). On the flag the bridge answers via: BM25 (user/rewritten wording only, OR-ed
quoted tokens) + dense list from `POST /query/data` (same payload/keywords, chunk-level
`data.chunks` wins over the `references` view, never merged) → **RRF K=60** (`LEXICAL_RRF_K`)
capped at `BRIDGE_CHUNK_TOP_K`, dense-first tie-breaks, dedup by LightRAG chunk id or
whitespace-normalized content hash → ONE `mode=bypass` generation with a grounded prompt
(reuses scoped_pass `REFUSAL_SENTENCE` + `history_block`), chunks whole-or-absent under
`BRIDGE_MAX_TOTAL_TOKENS`. Fail-open everywhere → today's `/query/stream` path with one enum
`lexical_fallback` (12 values incl. caller-side `keyword_outage`, `company_scoping_active`); a
*declining* bypass answer falls back rather than refusing. Bridge line gains
`lexical_enabled/lexical_candidates/fused_pool_size/lexical_only_chunks/lexical_fallback`
(counts+enum, never text); lexical success logs `status="lexical_pass"`. Chose (a) RRF over
(b) append: (b) is impossible on `/query/stream` without a LightRAG change, costs the same once
split, and grows the pool past 20. BM25 chunks are NOT reranked (gate stays inside LightRAG for
its own pool). Deviations: `LEXICAL_APPEND_TOP` not shipped; added `LEXICAL_CHUNKS_DIR`.
Reported-not-touched: installer's generated compose lacks the new mount; no product delete path
exists so no delete hook (full rescan heals drift).

## Rebuild facts for the worktree

`.venv` in a worktree: `ln -s ../graphraggle/.venv .venv` (do NOT `git add` it — `.gitignore`
only matches `.venv/` with a slash, the symlink shows up as a file).

## Older state (condensed)

bridge-visible-failure merged `b9c5762`; processed-folder, LLM fallback, qwen4/sigma, rerank
gate + GPU upstream, compose pin — all merged earlier. Plane MCP confirmed live in this seat
(`mcp__plane__*` tools; verified by a live call after the 2026-12-16 rebuild). Plane GRAG:
In Progress `45b07a8b-d833-4816-bba2-96e164e217d3`, In Review
`9ce509e0-7450-4c47-9003-906eb6ccf749`, never Done. GRAG-104 = issue
`d6bf4812-e947-4aee-a965-701882c22645` (now In Review).

Open items I reported but did not touch (lead's call) are unchanged from the 2026-12-15/16
versions of this file: the order-dependent rewrite test; `RERANK_ENABLED` sharing
`RERANK_BINDING_HOST`; deploy-brief `86b7185` doc contradictions; installer `LLM_MODEL`/
`APP_IMAGE`/Dockerfile-vs-Containerfile; structure-chunker size budget; gl10-stack2 runbook
`:latest`; substring `is_canned_failure`; `${GATEWAY_IMAGE_TAG:?...}` option not taken. NEW:
the installer's generated compose has no `lightrag_store:ro` mount (matters only if a fresh
install turns the lexical flag on).

## Rules I keep

No task, no work. Claim before starting. Stay inside the brief; report neighbours, don't fix
them. Prove with the full suite and quote the exact line. Never `git push`. Hand back with
`rig queue handoff <id> --to orch-lead@graphraggle --note "<files, what changed, exact test
line>"` and keep the long report in `/home/maverick/work/patches/<row>/handoff-body.md`.
Docs-only rows stay docs-only. Plane per agents/plane-workflow.md. Rewrite this file before any
compact/restart/end of session.
