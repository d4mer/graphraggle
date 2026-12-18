GO enable-images (operator GO 2026-12-18, "go")

ops-runner: start IMG-12 Part B now (GRAG-103). Follow agents/lead/briefs/ops-image-rollout.md Part B (B1..B5) and your standing start in agents/ops/scratch-image-rollout/REPORT.md. Role-file rules apply: backups first, script-file steps, no secrets, no corpus or answer content, one request at a time to macbookm1 (exactly 4 bridge questions), service names with `docker compose up -d --no-deps <service>`.

Context from Hermes' stack2 evaluation (counts only): recommendation ENABLE. Image probes 15/20 correct ON vs 1/20 OFF, text probes 0 regressions, 0 invented specifics. Re-ingest of the 148-page PDF took ~93 min serial on stack2 (OCR ~2 s/image, ~1 min/chunk extraction): plan for it, do not time-cap it, keep a supervisor/purge-retry pattern and do not let poll timeouts trigger retry storms (409 while the pipeline is busy).

Extra checks for this run:
1. Hermes found images in only 5 of the 6 documents the brief named (Upload_Flow, RAC, ECC, OrderBook, IntegrationAnalysis PDF). Before the first delete, identify the 6th from the inventory (names/ids only) and report which it is and whether it really carries images. Re-ingest only documents that carry images; do not touch the others.
2. After the first re-ingest confirm the worker-side lexical index rebuild: /lexical/status rebuilt_at moves and chunks rise consistently with the store (278 before; the stack2 store went to 312 with images).
3. Stop and ask on any deviation; a failed document is restored from backup, never left half-ingested. Rollback per the brief: both flags false and recreate.

Deliverable: agents/ops/scratch-image-rollout/REPORT.md updated (STATUS line 1), numbers and ids only, plus Plane GRAG-103 comments per milestone and In Review at the end (never Done).
