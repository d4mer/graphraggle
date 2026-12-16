# Worker: IMG-04 image collector + page-aware PDF extraction (Plane GRAG-95, id d6ff54ad-9229-4e6c-a854-c91c1202368f)

Depends on IMG-03 (fixtures merged). Read agents/lead/briefs/worker-image-common.md first. Plane: In Progress, comments, In Review.

## Goal
Find the images inside PDF/DOCX/PPTX (and standalone image files) with where they sit, skip decoration, and give the insertion step what it needs. Nothing reads images yet and nothing changes the stored text: this row only collects.

## Build
1. `app/image_collect.py`: `collect_images(path, *, config) -> list[ImageRef]`, pure and bounded (no network, no models). `ImageRef`: sha256, mime, width, height, byte size, a way to read the bytes lazily, `source_type` (pdf/docx/pptx/image), `page` (PDF page) or `slide` (PPTX) or `section_index` (DOCX has no pages: use document order), `order_index` (position among blocks in document order), `in_table`, `decoration` (bool) and `decoration_reason`.
2. Position: PDF per page (pdftotext/pdfimages from poppler, already in the worker image, or pypdf; choose and justify; page number must be right on the 6-page fixture); PPTX picture shapes incl. inside groups, reading order consistent with `app/pptx_extract.py` `_reading_order`; DOCX drawings in body paragraph order and inside table cells (use the same block iteration as `app/docx_extract.py` `_iter_blocks`).
3. Decoration rules (configurable, defaults from the inventory): smaller than 100 px on either side, extreme aspect ratio, or the same sha256 appearing on >= 3 pages/slides (logo on every page). Layout/master images on PPTX are decoration. Decoration is reported with a reason, not silently dropped.
4. Limits: max images per document, max pixels, max bytes per image (config); over-limit images are returned flagged `skipped_reason` (not read later), a corrupt image never raises out of the collector.
5. **Page-aware PDF text**: add `extract_pdf_pages(path) -> list[str]` (one string per page, same cleaning as today) without changing `extract_pdf_text` / `extract_pdf_payload*` output (flag off must stay byte-identical; existing tests untouched). The insertion row (IMG-08) will use it to place `[Image p.N]` at the right page. Keep the row reassembly (`join_wrapped_rows`) working per page.
6. Standalone images: a helper to treat `.png .jpg .jpeg .tif .tiff .webp` as a one-image document (do NOT add them to the worker's `SUPPORTED` yet; that is IMG-08 behind the flag).
7. Counts-only report function for ops/Hermes: per document images found / decoration / skipped, no content. (Hermes will run it on the 6 real documents later.)

## Tests (synthetic fixtures)
Right page/slide/order for every fixture image; table-cell images flagged `in_table`; repeated logo = decoration; group-shape picture found; corrupt and oversize images flagged not raised; the image-only DOCX returns images though its text is empty; `extract_pdf_pages` page count matches and joined output equals today's `extract_pdf_text` modulo page separators (state exactly how).
