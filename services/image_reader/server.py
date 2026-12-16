"""The image reader service (Plane GRAG-97 / IMG-06) — CPU OCR for the ingest path.

Deploys on sigma as its own venv (ops row IMG-10 runs it as a systemd user unit); the
gateway and the ingest worker only ever speak HTTP to it, so neither image gains a heavy
dependency. One process answers one OCR at a time (asyncio lock around the CPU engines);
scale is more units behind the existing tunnel, not threads.

Why FastAPI/uvicorn: it is the framework this codebase already runs (the gateway is
FastAPI), the team's tests exercise ASGI apps in-process through httpx, and uvicorn on
one worker gives the one-request-at-a-time property for free. An stdlib http.server
would re-implement multipart parsing for no gain.

Endpoints
- `GET  /health`  — open (no auth): {"status": "ok", "engines": [ids]} counts only.
- `POST /ocr`     — Bearer auth (key from IMAGE_READER_KEY_FILE, read per request, never
  logged). Body: multipart field "file" OR JSON {"image_b64": ...}. Responds
  {"engine", "lines": [{"text","confidence","box"}], "text", "mean_confidence",
  "elapsed_ms"}; the engine that produced the accepted lines is reported.

Limits (env): OCR_MAX_IMAGE_BYTES (default 25,000,000), OCR_MAX_PIXELS (default
40,000,000 — above the gateway collector's 16M on purpose: the service answers for other
callers too), OCR_MIN_STRINGS (default 3: fewer usable lines from RapidOCR -> tesseract
tries; chosen from the feasibility run where the failure mode was whole pages of scan
returning 1-2 strings). Engine crash after fallbacks -> 500 {"error": "engine_error"};
undecodable image -> 400 {"error": "bad_image"}; over limit -> 413 {"error": "too_large"}.

The module imports with NO OCR libraries installed (engines are constructed lazily and
create_engines() simply returns what exists), which is what lets the suite test it with
fake engines via create_app(engines=...).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, Request  # top-level, not function-local: the routes below
from fastapi.responses import JSONResponse  # are annotated with these and FastAPI must
                                            # resolve the string annotations here (PEP 563)

ENGINE_ORDER_NOTE = "rapidocr then tesseract; first engine reaching OCR_MIN_STRINGS wins"


class ServiceConfig:
    def __init__(self, env: dict | None = None) -> None:
        source = os.environ if env is None else env
        self.key_file = source.get("IMAGE_READER_KEY_FILE", "")
        self.min_strings = int(source.get("OCR_MIN_STRINGS", "3"))
        self.max_image_bytes = int(source.get("OCR_MAX_IMAGE_BYTES", "25000000"))
        self.max_pixels = int(source.get("OCR_MAX_PIXELS", "40000000"))


def create_app(engines: list | None = None, config: ServiceConfig | None = None):
    """Build the ASGI app. `engines` is injectable for tests; production passes None and
    gets engines.create_engines() on the first request (import-safe without the libs)."""
    from engines import EngineError, create_engines  # same-directory import

    cfg = config or ServiceConfig()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    state: dict = {"engines": list(engines) if engines is not None else None,
                   "lock": asyncio.Lock()}

    def _engines() -> list:
        if state["engines"] is None:
            state["engines"] = create_engines()
        return state["engines"]

    def _key() -> str:
        # Read per request: rotation without restart, and the key never enters a log.
        try:
            return Path(cfg.key_file).read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok", "engines": [e.id for e in _engines()]}

    @app.post("/ocr")
    async def ocr(request: Request):
        auth = request.headers.get("authorization", "")
        key = _key()
        if (not key or not auth.startswith("Bearer ")
                or not secrets.compare_digest(auth.removeprefix("Bearer ").strip(), key)):
            return JSONResponse(status_code=401, content={"error": "unauthorized"})
        content_type = request.headers.get("content-type", "")
        if content_type.startswith("application/json"):
            try:
                body = json.loads(await request.body())
                data = base64.b64decode(body.get("image_b64", ""), validate=True)
            except (binascii.Error, ValueError, UnicodeDecodeError):
                return JSONResponse(status_code=400, content={"error": "bad_image"})
        else:
            form = await request.form()
            upload = form.get("file")
            if upload is None or isinstance(upload, str):
                return JSONResponse(status_code=400, content={"error": "bad_image"})
            data = await upload.read()
        if len(data) > cfg.max_image_bytes:
            return JSONResponse(status_code=413, content={"error": "too_large"})
        size = _image_size(data)
        if size is None:
            return JSONResponse(status_code=400, content={"error": "bad_image"})
        if size[0] * size[1] > cfg.max_pixels:
            return JSONResponse(status_code=413, content={"error": "too_large"})
        available = _engines()
        if not available:
            return JSONResponse(status_code=503, content={"error": "engine_error",
                                                          "detail": "no engines installed"})
        started = time.monotonic()
        best: tuple | None = None
        errors = 0
        async with state["lock"]:                    # one OCR at a time per process
            for engine in available:
                try:
                    lines = await asyncio.to_thread(engine.run, data, size)
                except EngineError:
                    errors += 1
                    continue
                usable = [line for line in lines if line["text"].strip()]
                if best is None or len(usable) > len(best[1]):
                    best = (engine, usable)
                if len(usable) >= cfg.min_strings:
                    return _response(engine, usable, started)
        if best is not None:                          # every engine ran; best count wins
            return _response(best[0], best[1], started)
        return JSONResponse(status_code=500, content={"error": "engine_error",
                                                      "detail": f"{errors} engine(s) failed"})

    def _response(engine, lines: list[dict], started: float) -> dict:
        text = "\n".join(line["text"] for line in lines)
        mean = (sum(line["confidence"] for line in lines) / len(lines)) if lines else 0.0
        # counts-only log line: never the text, never the bytes
        print(f"[image-reader] engine={engine.id} lines={len(lines)} "
              f"elapsed_ms={int((time.monotonic() - started) * 1000)}", flush=True)
        return {"engine": engine.id, "lines": lines, "text": text,
                "mean_confidence": round(mean, 4),
                "elapsed_ms": int((time.monotonic() - started) * 1000)}

    return app


def _image_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) when the bytes decode as an image; None = bad_image.

    Pillow is in the service's own requirements; if it is somehow absent we cannot
    verify pixels, and refusing every image because of a missing optional library is
    worse than skipping the pixel bound (bytes bound still applies). (0, 0) means
    "unverifiable, skip the pixels check" - never a real image's size.
    """
    try:
        import io

        from PIL import Image
    except ImportError:
        return (0, 0)
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            return image.size
    except Exception:
        return None


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(create_app(), host="127.0.0.1", port=8090, workers=1)
