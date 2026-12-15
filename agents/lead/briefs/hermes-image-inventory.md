# Hermes: inventory of images, scanned pages and picture-only content in the 47 source documents (Plane GRAG-93 / IMG-02; operator GO 2026-12-15 "yes, queue IMG-02")

Start this AFTER you finish the context-width test (do not interrupt it). Read-only; counts and labels only. No LLM calls on macbookm1, no model calls at all (this is file inspection with the libraries already on the Thinkpad or in the gateway image: python-docx, python-pptx, pypdf, pdftotext/pdfimages if present; if a tool is missing, say so rather than installing anything).
Context: ingest today extracts text only (app/pdf_extract.py, docx_extract.py, pptx_extract.py). Images inside documents are ignored: image-only DOCX is rejected as docx_empty, scanned PDFs give empty text, picture-only slides keep their title only. We plan OCR (scanned pages, text in pictures) and a vision model (diagrams, charts, slides) on sigma's 2060 SUPER. Question for the operator: how much content is actually in images in the Solvay corpus, of which kind, and in which documents, so the work is sized and prioritised.

Rules: you may read corpus files. VERDICT.md carries NO corpus text, no file names that reveal client content beyond the existing ids/doc ids used in earlier verdicts, no image content: document ids, counts, sizes, types, labels only. Script files only under ~/rag-project/scratch/image-inventory/, one short command per step, no python3 -c, no chains. No production change.

## Steps
1. Document list: the 47 processed source documents by their ids/ext (pdf, docx, pptx, others: say how many of each; xlsx/csv/txt have no images and are listed only as a count).
2. Per document, by script: number of embedded images; of those, decoration vs content using simple rules (pixel size below ~64 px on a side, or a very small share of the page, or the same image hash repeated on many pages = decoration/logo); for PDFs: pages with no or almost no extractable text (scanned pages) and whether the page has a full-page image; for PPTX: slides whose only content is pictures, and slide count vs slides with picture content; for DOCX: image-only paragraphs/pages.
3. Classify the content images in abstract terms by size/shape/colour statistics only (you may open a small sample to label the type: diagram, chart, slide graphic, text-in-picture, photo, screenshot). Do not describe what any image shows. Report counts per type; sample at most 30 images in total and keep the sample list and labels in DETAIL-operator-only.md (0600).
4. Text loss estimate: for the documents with content images, how many pages/slides have images but little text next to them (picture-heavy), per document id; and the totals: documents affected, content images in total, scanned pages in total, picture-only slides in total.
5. Sizing for the plan: a table of document ids x {content images, scanned pages, picture-only slides} (counts), the total number of images a first full pass would need to read (after dropping decoration and duplicates by hash), and the largest image dimensions/bytes seen (for GPU memory planning, no model needed).
6. One-line conclusion for the operator: which image type dominates, which 5 documents carry most of the image content (ids), and whether scanned pages (OCR) or diagrams/charts/slides (vision model) is the bigger share.

## Deliverables
- ~/rag-project/scratch/image-inventory/VERDICT.md (STATUS line 1: INVENTORIED / STOPPED), counts and labels only.
- ~/rag-project/scratch/image-inventory/DETAIL-operator-only.md (0600) for the operator; the lead will not read it.
- Final line of your hand-back: totals (documents affected, content images, scanned pages, picture-only slides) and the dominant type.
