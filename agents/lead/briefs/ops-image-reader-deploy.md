# ops-runner: deploy the image reader services on sigma (IMG-10 / GRAG-101) — DRAFT, queue only after the lexical deploy has reported

Gate: operator said "go" on the IMG-10 brief 2026-12-17. The lexical deploy (ops-deploy-lexical.md) must have reported APPLIED first: never two production-adjacent changes at once, and this row touches the 2060 that serves production rerank and embeddings.
Plane: issue GRAG-101 (In Progress at start, a comment per milestone, In Review at hand-back; never Done). Role-file rules apply (script-file steps, backups first, no secrets printed, stop and ask on deviation).

What this does: two systemd user units on sigma, nothing in production changes. The gateway and ingest-worker stay on their current images and `.env`; `IMAGE_INGEST_ENABLED` stays false. IMG-12 (separate row, separate GO) wires production to these units.
1. **Reader service**: `services/image_reader/` (FastAPI, CPU only) in its own venv, `POST /ocr` with bearer key, `GET /health` open. Code from the repo tag/commit the lead names in the queue note (clone, never ~/rag-project).
2. **VLM**: llama-server (system /usr/bin build) serving Gemma-3-4B-it Q4_K_M + `mmproj-gemma-3-4b-f16.gguf` from ~/rag-vision/models (verify `sha256sum -c SHA256SUMS` first), pinned to the 2060 SUPER like the rerank unit (`CUDA_VISIBLE_DEVICES=<2060 UUID>` plus `--device CUDA0`), `-np 1`, context sized for one image plus the OCR hints (the feasibility run used `-c 4608`; take the value from ~/rag-vision/REPORT.md), port 8085, bearer key from a 0600 file.

## A: preflight (read-only)
A1. Baseline: `rag-rerank-bge` and `rag-embed-bge` active, NRestarts 0, health 200; 2060 memory used; 5060 Ti and 4060 Ti numbers (never touch them); sigma `/home` free space (97% used: the Gemma files are already there, the venv needs about 1 GB, stop if less than 3 GB free); free RAM.
A2. Ports 8085 and the reader port (use 8087) are free.
A3. Tesseract binary present (`tesseract --version`); if not, report instead of installing system packages.

## B: reader service
B1. Create the venv from `services/image_reader/requirements.txt` (CPU onnxruntime, not onnxruntime-gpu). Key file 0600 under ~/rag-vision or the units' existing key location; never print it.
B2. systemd user unit `rag-image-reader` (pattern of `rag-rerank-bge`: Restart=on-failure, no GPU env, `IMAGE_READER_KEY_FILE`, uvicorn single worker). Bind to the same interface the rerank unit uses so the Thinkpad containers can reach it later.
B3. Verify: `/health` 200; one OCR of a synthetic image from ~/rag-vision/images through the real endpoint (lines count and elapsed only); a request without the key gets 401.

## C: VLM unit (VRAM guard)
C1. Guard script run before every start: abort if the 2060 already uses more than about 1.8 GB beyond the baseline (rerank + embed) or if either production unit is unhealthy.
C2. systemd user unit `rag-image-vlm` as above. Start it; after load record peak 2060 memory (expected about 5.5 GB, hard stop if above 7.2 GB: stop the unit and report).
C3. Verify: production health after the load (rerank :8083 and embed :8084 answer, NRestarts 0, one real embedding call and one rerank call by script, counts and status only); the VLM answers one synthetic image with its OCR text as hints (chars and seconds only); one request at a time.
C4. Soak: send the 30 synthetic images one at a time through the VLM, then confirm production rerank and embeddings still answer. Any production health failure: stop `rag-image-vlm` immediately, verify production, report STOPPED.

## D: docs
Write the unit files' paths, ports, key locations and stop/start commands into docs/ops (extend an existing runbook or add `docs/ops/image-reader-runbook.md`) in the hand-back report; the lead merges docs.

## Rollback
`systemctl --user stop rag-image-vlm rag-image-reader` and disable them; production is untouched, so verify it and report.

## Deliverable
`agents/ops/scratch-image-reader-deploy/REPORT.md` (STATUS line 1: APPLIED / STOPPED), numbers and ids only: ports, unit names, peak VRAM, per-image seconds, production health before and after. No corpus text; synthetic images only.
