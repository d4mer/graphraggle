# Worker: IMG-06 OCR reader service + client with cache (Plane GRAG-97, id c7514d17-7059-45af-9c3c-ecc945f74d55)

Depends on IMG-03 and IMG-04 merged. Read agents/lead/briefs/worker-image-common.md first. Plane: In Progress, comments, In Review. (IMG-05, scanned-page rendering, is low priority: the corpus has 0 scanned pages; not in this row.)

## Goal
Turn an image into text: a small CPU OCR service that will run on sigma (the ops row IMG-10 deploys it later), and the gateway-side client with the cache.

## Build
1. **Service** `services/image_reader/` (own requirements file, NOT added to the gateway image): FastAPI/uvicorn (or the lightest stdlib-compatible option; justify), `POST /ocr` multipart or base64 image -> `{engine, lines: [{text, confidence, box}], text, mean_confidence, elapsed_ms}`; `GET /health`. RapidOCR primary; tesseract fallback when RapidOCR returns fewer than `OCR_MIN_STRINGS` strings (config, default from the feasibility run: pick a sensible small number and document it); engine used reported per call. Bearer auth from a key file (path from env), never logged. Bounded: max bytes, max pixels, one request at a time per process (CPU). Imports guarded so the module is importable in tests without rapidocr/tesseract (tests use a fake engine); never touches a GPU.
2. **Client** `app/image_ocr.py`: httpx client for the service; config `IMAGE_OCR_URL`, `IMAGE_OCR_KEY_FILE`, `IMAGE_OCR_TIMEOUT` (generous: latency is not a concern, no cap that halts anything: retry/wait semantics), cache lookup first.
3. **Cache** `app/image_cache.py`: sqlite in the state dir (pattern of `app/rerank_cache.py`), key = sha256 + engine id + prompt/version string, value = result JSON; counts of hits/misses; safe under the worker and gateway sharing the file (WAL, short transactions). The VLM row (IMG-07) reuses this cache with a different engine id.
4. **Failure semantics**: typed errors: `unreachable`, `timeout`, `bad_image`, `engine_error`. The client never raises into the ingest path unexpectedly: it returns a result object with `status` ok/failed + reason so IMG-08 can write a marker. Service down = `unreachable`, not a cached failure.
5. Counts-only logging (images, cache hits, engine mix, failures); no text, no bytes.

## Tests
Fake engine in the service tests (deterministic text), client against the service app in-process (httpx ASGI transport): ok path, cache hit on second call, key changes with engine id/version, fallback to tesseract when the first returns too few strings (fake), unreachable/timeout/bad image mapped, auth required. Real RapidOCR/tesseract are exercised only by ops (IMG-10), not in the suite.
