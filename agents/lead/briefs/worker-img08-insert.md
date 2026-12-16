# Worker: IMG-08 insert image text at document position, flag-gated, default OFF (Plane GRAG-99, id 812a18b3-a9d2-4fd1-84c4-ffed14023e58)

Depends on IMG-04, IMG-06, IMG-07 merged. Read agents/lead/briefs/worker-image-common.md first. Plane: In Progress, comments, In Review.

## Goal
With `IMAGE_INGEST_ENABLED` on, the worker adds each content image's OCR text and description to the document text at the image's position, so the existing structure chunker, embedder and citations carry it. With the flag off the stored text, the ingest path and all existing tests are byte-identical to today.

## Build
1. **Block format** (one block per image, exact shape documented in docs): 
   `[Image p.N] ` (PDF) / `[Image slide N]` (PPTX) / `[Image]` (DOCX, plus the section heading it sits under if any), then the OCR text lines, then `(image description, generated: <description>)` when present, then nothing else. A failed image: `[Image p.N: not read]`. Decoration images produce nothing. Table-cell images: keep the table's pipe-row shape (the block goes after the table row, not inside a cell) so the chunker's table logic is undisturbed.
2. **Position**: PDF = after the text of the page it sits on (use IMG-04 `extract_pdf_pages`); PPTX = within the slide's block after its text, before `[Notes]`; DOCX = at the paragraph/table position (document order). Standalone images = a document whose whole text is one block (add the image extensions to the worker's `SUPPORTED`/routing only when the flag is on).
3. **Pipeline per image**: collect (IMG-04) -> OCR via cache (IMG-06) -> VLM via cache (IMG-07) only for images that need it (config: skip the VLM when OCR text is long and the image is text-like, `IMAGE_VLM_MIN_OCR_STRINGS`? choose a simple rule and document it; diagrams/charts/low OCR text get the VLM). Sequential, one image at a time.
4. **Failure semantics (operator rule)**: a per-image failure never fails the document: marker + counter. If the OCR service and VLM are both unreachable for the whole document, the document is NOT ingested as text-only silently: use the existing retryable mechanism if the worker has one (investigate `document_states` statuses/error codes and reuse it, e.g. a distinct `error_code`), else report what is missing. Image-only DOCX no longer ends in `docx_empty` when the flag is on and images were read.
5. **Budgets**: max images per document and per run (config), cap on inserted characters per image, a counts-only summary line per document (images found, read, from cache, failed, skipped as decoration, unsupported-number drops). `state` row gets the counts so Hermes can verify without reading text.
6. Config documented in a live doc (tests/test_compose_config.py rules apply to compose variables); a section in docs/05-known-good-config.md or a new docs/ops doc: flags, block format, failure handling, rollback = flag off + re-ingest.
7. **Marking**: the stored text must make image-derived content identifiable (the `[Image ...]` marker and the "(image description, generated:" wrapper); the chunker must keep a block with its neighbours (test it).

## Tests
Flag off: existing suite untouched and green, plus an explicit equivalence test on the fixtures (text identical to today's). Flag on with fake clients: PDF page placement, PPTX slide placement, DOCX table-cell image, image-only DOCX, picture-only slide, decoration omitted, failure marker, both-services-down behaviour, caps, chunker keeps the block adjacent to its page text, standalone image path.
