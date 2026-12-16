# Worker: IMG-09 show that a passage comes from an image (Plane GRAG-100, id c6c3767a-4436-44c1-b19f-77e5df6e4c98)

Depends on IMG-08 merged. Read agents/lead/briefs/worker-image-common.md first. Plane: In Progress, comments, In Review.

## Goal
When an answer relies on a chunk that came from an image, the Sources block and/or the answer say so ("from image on page N" / "slide N") instead of presenting generated image text as ordinary document text.

## Investigate first (report before building)
How are citations built today for the bridge (`build_sources_block`, `citation_sink`, `extract_stream_references`, the lexical path in app/lexical.py which has the chunk text)? Does a citation know which chunk, and its text, or only a file path? Is a page/slide number available anywhere? Say exactly what the gateway can see WITHOUT changing the LightRAG image.

## Build (smallest that works, flag off = unchanged)
1. If the chunk text is visible to the gateway (lexical/bypass path, `/query/data` chunks): derive `image_source` (page/slide, kind) from the `[Image ...]` markers in the chunk and annotate the Sources entry. 
2. If only file paths are visible (streamed LightRAG path): the honest minimum is a per-document note in Sources for documents ingested with image text ("contains text read from images") using the state row counts from IMG-08; and a short grounded-prompt instruction where the gateway controls the prompt. Say which you did and why the stronger form is not possible without LightRAG changes.
3. Never invent a page number: if unknown, say "image text" without one.
4. Config flag (default off), docs, counts-only log fields.

## Tests
Synthetic chunks with and without markers: annotation present/absent, multiple images in one chunk, unknown page, flag off byte-identical, OpenAI-door annotations unchanged unless the flag is on.
