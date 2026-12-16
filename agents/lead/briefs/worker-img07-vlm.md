# Worker: IMG-07 VLM description client (Plane GRAG-98, id 0680016a-c78b-4f11-be6f-a6f32fb80669)

Depends on IMG-06 merged (cache, client pattern). Read agents/lead/briefs/worker-image-common.md first. Plane: In Progress, comments, In Review.

## Goal
Short description of a diagram/chart/screenshot plus its visible text, from Gemma-3-4B on sigma's llama-server fed the OCR text as hints, with Basalt as the fallback, and the invented-number guard.

## Build
1. `app/image_vlm.py`: client for an OpenAI-compatible `/v1/chat/completions` with the image as an `image_url` data URI. Two upstreams from config: primary (sigma llama-server) `IMAGE_VLM_URL`, `IMAGE_VLM_MODEL`, `IMAGE_VLM_KEY_FILE`; fallback (Basalt on deltahome) `IMAGE_VLM_FALLBACK_URL`, `..._MODEL`, `..._KEY_FILE`, default unset = no fallback. Key files only, never printed or logged.
2. Prompt (versioned string, part of the cache key): describe the image in 2-4 sentences and list the visible labels, steps and structure; the OCR text is supplied as "text already read from this image" and the model must NOT restate numbers that are not in it. Use the feasibility test's wording as the starting point (agents/ops/scratch-image-feasibility/ has the report; the exact prompt is in ~/rag-vision/scripts on sigma, which you cannot read: write your own and keep it short).
3. **Number guard**: after the reply, drop every sentence of the description containing a digit group that is not in this image's OCR text; keep a count (`unsupported_number_sentences`) in the result. The OCR text itself is never altered.
4. Output object: `description` (post-guard), `ocr_text_used`, `model_id`, `prompt_version`, `upstream` (primary/fallback), `status` and reason. Cached through app/image_cache.py (key = sha256 + model id + prompt version + hash of the OCR hint).
5. Routing: primary first; on `unreachable`/`timeout`/5xx use the fallback if configured; optional `IMAGE_VLM_HARD_TAIL_CONFIDENCE` (default off): OCR mean confidence below it routes straight to the fallback. Image size: downscale above a configured long edge (feasibility: up to 2000 px worked on gemma; default 1600) before sending.
6. Never concurrent against the primary (one request at a time; the 2060 also serves production). Generous timeouts, retries with backoff, no halting caps (latency is not a concern).

## Tests
Fake OpenAI-compatible server (httpx mock/ASGI): request shape (image_url part, hints in the prompt), number guard drops exactly the unsupported sentence and counts it, cache hit, fallback on primary failure, hard-tail routing off by default, key never in logs, bad reply (empty/garbled) -> failed with reason. No real model in the suite.
