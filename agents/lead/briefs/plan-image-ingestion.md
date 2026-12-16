# Plan: ingest PDFs, DOCX, PPTX with images, and standalone images (operator request 2026-12-15)

Operator decisions (2026-12-15): images that matter = diagrams / charts / slides AND scanned pages / text in pictures. Image reading runs on the 2060 SUPER on sigma; fallback = Basalt on deltahome. Latency is not a concern. Only Hermes reads corpus content.

## Today (read from the repo)
- Text extraction exists for PDF (pdftotext, pypdf), DOCX (python-docx / stdlib), PPTX (python-pptx / stdlib) in app/*_extract.py, fed to the structure chunker by the ingest worker (app/worker.py, SUPPORTED at :45). Images are ignored: image-only DOCX -> docx_empty, scanned PDF -> empty text, picture-only slides -> title only, image files not in SUPPORTED.
## Design
Image -> text at ingest, then the existing chunker / embedder / citation path unchanged.
1. Collect: embedded images from PDF/DOCX/PPTX with page/slide number and document position; drop decoration (size, aspect, repeat count: logos/icons); standalone .png/.jpg/.jpeg/.tif/.webp; render pages of PDFs with no text layer.
2. Read: OCR for text-heavy images/scans; vision-language model (VLM) for diagrams/charts/slides: short description + all visible text and numbers, labelled as image-derived. Output stored as text with source page/slide.
3. Insert: at the image's position in document order, marked like the existing [Table] rows ([Image p.N] ...), so the chunker keeps it with its neighbours. Citations point at the right page/slide.
4. Cache by image sha256 (+ model id + prompt version): re-ingest and repeated logos cost nothing.
5. Failure: per-image failure = a marker, the document still ingests; model outage never fails a file (gets a retryable status). Flag-gated like WORKER_PDF_EXTRACT_ENABLED (ships off).
6. Honesty: image text is generated; mark it so answers/citations can show "from image"; Hermes checks it for invented specifics (the 64000 judge found two).
## Phases (each = brief -> worker row -> ops step; production only on operator GO)
- P0 feasibility (no corpus, no production change): which OCR and VLM fit the 2060 SUPER (8 GB; prod rerank 0.6 GB + embed 0.6 GB already resident, budget ~6 GB) and run on synthetic images; deltahome Basalt fallback reachable and what it serves. Output: model choice, VRAM, speed, quality on synthetic probes.
- P0b inventory (Hermes, counts only): how many of the 47 source docs have embedded images / scanned pages / slides with picture-only content, by type. Sizes the work; shows where text-only ingest already loses content.
- P1 OCR path: scanned PDF pages + standalone images + embedded images through OCR (worker extractors, cache, flag, tests with synthetic fixtures).
- P2 VLM path: diagrams/charts/slides description with sigma primary and deltahome fallback; same hooks.
- P3 evaluation (Hermes): re-ingest a sample on stack2, probes about image-only facts, judge invented specifics; compare retrieval baseline (82/100 bridge-equivalent) for regressions.
- P4 production rollout: backup, re-ingest affected docs only, operator GO.
## Constraints
- 2060 SUPER also serves prod rerank (:8083) and embeddings (:8084, no fail-open): any model load there must prove it leaves them healthy; stop rule on OOM. Never touch the 5060 Ti / 4060 Ti (Basalt LLM) on sigma.
- macbookm1 is not used for image work.
- Worker tests use synthetic images only (scripts/make_synthetic_company.py pattern); no corpus in repo.

## Deferred (operator 2026-12-16)
- Docling (docling-project/docling) as image/page collector: bake-off postponed until prod is stable. Build our own collector (IMG-04) meanwhile; no extractor swap.
