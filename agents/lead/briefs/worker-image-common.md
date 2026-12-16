# Image ingestion: decisions every worker brief shares (operator GO 2026-12-16 "use gemma and brief the image worker rows")

Read first: agents/lead/briefs/plan-image-ingestion.md (design, constraints), agents/plane-workflow.md (Plane rules). Evidence: ops-runner REPORT agents/ops/scratch-image-feasibility/REPORT.md (synthetic images only), Hermes inventory (counts only, summarised below). You never read corpus content: synthetic images only; Hermes validates on real documents later.

## Decisions
- **OCR**: RapidOCR (onnxruntime, CPU) primary; tesseract 5 fallback when RapidOCR returns few strings (configurable threshold; tesseract won on rotated/noisy scans 90 vs 15, RapidOCR on screenshots 91 vs 62). No GPU for OCR.
- **VLM**: Gemma-3-4B-it Q4_K_M + mmproj-f16 served by llama-server (OpenAI-compatible `/v1/chat/completions` with `image_url` parts) on sigma's 2060 SUPER, fed the OCR text as hints. Measured on synthetic images: recall 85.5% with hints (61% alone), 3.06 s/image. Licence = Gemma Terms of Use (operator accepted). Qwen2.5-VL is NOT used (being deleted).
- **Numbers**: both models still invent numbers (29 across 30 test images even with hints). OCR text is authoritative; the VLM output is description only. Post-filter: drop any description sentence containing a number (a digit group) that does not appear in that image's OCR text, count the drops (`unsupported_number_sentences`).
- **Hard tail**: Basalt on deltahome (OpenAI-compatible, `--vision`, 12-107 s/image, 100% recall on 3 samples) is the fallback when the primary fails, and optionally for low-OCR-confidence images (config, default off). Reached from sigma through the existing tunnel; read-only for us, never reconfigured; key from a file, never printed.
- **Where code runs**: the gateway and ingest-worker images get NO new heavy dependency. A small reader service on sigma (CPU venv with rapidocr + tesseract; started later as a systemd user unit by the ops row IMG-10) exposes `POST /ocr` (bearer auth). VLM = llama-server directly. Gateway side = httpx clients only, base URLs and key files from env (same pattern as the rerank gate: `RERANK_GATE_UPSTREAM_*`). Unreachable service = per-image failure marker, never a failed document.
- **Cache**: sqlite in the gateway's state dir, key = image sha256 + engine/model id + prompt version; repeated logos and re-ingest cost nothing.
- **Honesty**: image text is generated; it is always marked in the stored text so answers/citations can say "from image".
- **Flags (all default OFF; flag off = byte-identical output and behaviour to today)**: `IMAGE_INGEST_ENABLED` plus per-type switches if useful. Never on in production without operator GO.
- **GPU constraint** (for anything that ever touches sigma): the 2060 also serves production rerank :8083 and embeddings :8084 (no fail-open). You do not touch sigma or production here; code and tests only.

## Corpus facts (counts only, from the Hermes inventory)
6 of 47 documents have images: 1 PDF (148 pages, 59 unique images, 385 placements, a text layer on every page = NO scanned pages), 3 DOCX (40 / 8 / 4 media; 23 placements inside tables in one), 1 PPTX (26 slides, 11 picture placements on 8 slides, 1 picture-only slide). About 130 content-bearing images (text-in-picture SAP-like screenshots, flow diagrams) and about 19 decoration (icons/logos). None is in the knowledge base today.

## Known code facts (verified 2026-12-16)
- `app/pdf_extract.py` turns page breaks into newlines (`_PAGE_BREAK.sub`): PDF text carries NO page numbers today. Page-aware extraction is needed first (IMG-04).
- `app/pptx_extract.py` emits `## Slide N:` headings and has no picture branch in `_shape_lines`; `app/docx_extract.py` has no picture handling and raises `docx_empty` for image-only files; `pdf_empty` exists for no text layer.
- Worker `SUPPORTED` set at `app/worker.py:45`; extractor error codes written to `document_states.error_code`.

## Rules (every row)
Full suite green: `.venv/bin/python -m pytest tests/ -q` (baseline now 1971 passed / 2 skipped / 346 subtests; quote your exact line). Work in your own worktree/branch; never push; I merge. Synthetic data only, no corpus. Docs-only rows stay docs-only. Hand back with `rig queue handoff <id> --to orch-lead@graphraggle --note "<files, test line>"`, long report in /home/maverick/work/patches/<row>/handoff-body.md. Plane: In Progress on start, a comment per milestone (counts/ids/paths, no corpus text, no secrets), In Review at hand-back, never Done.
