# Worker: IMG-03 synthetic image fixture set (Plane GRAG-94, issue id fe79990c-b25a-40af-96c6-fe701163df8e)

Read agents/lead/briefs/worker-image-common.md first (shared decisions and rules). Plane: set GRAG-94 In Progress, comment per milestone, In Review at hand-back.

## Goal
Deterministic synthetic documents and images, with ground truth, that every later image row (collector, OCR client, VLM client, insertion, citations) tests against. No corpus text, no binaries committed: a generator script builds them into a pytest tmp dir.

## Build
1. `scripts/make_synthetic_images.py` (pattern: scripts/make_synthetic_company.py): seeded, Pillow only (python-docx / python-pptx / reportlab-or-Pillow-PDF only if already in the dev environment; if a PDF with embedded images cannot be written with available libs, tell me which lib to add rather than adding a system dependency silently). Outputs a manifest JSON next to the files with, per image: sha256, document, location (page / slide / paragraph index / table cell), document-order index, expected strings (exact), kind (screenshot, flow diagram, chart, slide, scan, decoration), size.
2. Image kinds (invented content, app-screenshot-like with menus/fields/tables and small fonts, flow diagrams with arrows, a bar chart with values, a slide, a rotated+noisy scan-look page, logos/icons as decoration), sizes 400 to 2000 px.
3. Documents (each with text around the images so position matters): a multi-page PDF (>= 6 pages, images on pages 2, 3 and 5, the same logo repeated on every page, a page with two images); a PDF with NO text layer (page rendered as one image); a DOCX with images in body paragraphs and inside table cells and one image-only DOCX; a PPTX with picture on text slides, a picture-only slide, a picture inside a group shape, and the same logo on every slide layout; standalone PNG / JPEG / TIFF / WEBP files; one corrupt image (truncated bytes) and one very large image (> configured max pixels) for failure tests.
4. A pytest helper/fixtures module (`tests/image_fixtures.py` or conftest fixtures) returning the built paths + manifest, session-scoped so the suite stays fast.
5. Self-tests: generator is deterministic (two runs give identical sha256s), every manifest entry matches the file, the files open with the same libraries the extractors use.

## Done when
Suite green with the new tests only adding; no production code changed; hand-back lists the fixtures and manifest schema (the next rows depend on it).
