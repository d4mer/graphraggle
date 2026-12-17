# ops-runner: give the Thinkpad stack2 the image-service keys and prove it can reach them (IMG-11 prelude, GRAG-102; operator GO 2026-12-17 "go ahead")

Small, no production change: stack2 (the Thinkpad test stack) will read images through the sigma units you deployed in IMG-10. Hermes cannot fetch the keys itself, so you place them.
Rules: script-file steps, no key value printed or in any log/Plane comment (sha8 only), stop and ask on deviation. Do NOT touch prod containers, prod .env/compose, or the sigma units.

1. Copy the reader key (`~/rag-vision/reader/.key_reader_8087`) and the VLM key (`~/rag-rerank/.key_image_vlm_8085`) to the Thinkpad as 0600 files owned by maverick: `~/rag-project/scratch/image-eval/keys/reader.key` and `vlm.key` (create the dir 0700). Verify sha8 matches sigma's (print sha8 only).
2. Reachability from the Thinkpad host: `GET /health` on :8087 and :8085 (expect 200, open), and an authenticated tiny call to each with the copied key file (one synthetic image from ~/rag-vision/images through :8087 `/ocr`: print status, line count, ms; one text-only `/v1/chat/completions` to :8085 with `max_tokens 8`: status only). Without the key both must give 401.
3. Reachability from INSIDE a stack2 container (the stack2 gateway/worker container name from `docker ps`, read-only `docker exec` curl of the two `/health` URLs; stack2 only). If a container cannot reach sigma:8087/8085 where the host can, report it (that is a Docker network question for Hermes/lead), change nothing.
4. Production check before and after: :8083 and :8084 health 200, rerank/embed unit NRestarts 0.
Deliverable: `agents/ops/scratch-image-eval-keys/REPORT.md` (STATUS line 1), numbers/ids only; hand back with the stack2 container name and the exact URLs (host/port) Hermes should use.
