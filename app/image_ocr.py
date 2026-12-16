"""Gateway/worker client for the image reader service (Plane GRAG-97 / IMG-06).

Contract with the caller (IMG-08, the insertion row): ``ocr_image()`` NEVER raises for
service reasons. It returns an ``OcrResult`` with ``status`` "ok" or "failed" plus a
``reason`` from a closed vocabulary so the worker can write a per-image marker and a
retryable document state instead of half-ingesting:

    not_configured  IMAGE_OCR_URL unset — caller should not even have tried
    unreachable     connect/OS error after the retries (service down = NOT cached)
    timeout         read timeout after the retries
    bad_image       the service said the bytes are not a decodable image (400)
    too_large       the service said over its bytes/pixels bound (413)
    auth_failed     401/403 — wrong or rotated key
    engine_error    the service itself failed (5xx) or no engines installed (503)
    bad_response    200 with a body that is not the documented shape

Timeouts wait rather than cut (the brief's "latency is not a concern"): IMAGE_OCR_TIMEOUT
defaults to ten minutes for the whole request, and connection failures wait
IMAGE_OCR_RETRY_WAIT seconds and try IMAGE_OCR_RETRIES more times. Only transport
failures retry — a 400 or a 401 will not fix itself.

The cache (app/image_cache.py) is consulted BEFORE the network with
(image sha256, engine id, version); hits never open a socket. Service failures are never
cached: an outage must not poison later runs of the same image.

Logging stays counts-only: engine mix, cache hits, failure reasons — never image text,
never bytes, never the key. The bearer key is read from IMAGE_OCR_KEY_FILE per client
(the file, not the value, is configured anywhere a human sees).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .image_cache import ImageCache

# Cache namespace for "the OCR service, whichever engine it used". IMG-07 passes its own
# (e.g. "vlm-gemma-4b") into the same cache; the version string is the caller's prompt
# or pipeline version and self-invalidates rows when it changes.
OCR_ENGINE_ID = "ocr"
OCR_VERSION = "v1"

REASONS = ("not_configured", "unreachable", "timeout", "bad_image", "too_large",
           "auth_failed", "engine_error", "bad_response")


@dataclass
class OcrResult:
    status: str                                  # "ok" | "failed"
    reason: str | None = None                    # one of REASONS when failed
    engine: str | None = None                    # engine the SERVICE reports it used
    lines: list[dict] = field(default_factory=list)
    text: str = ""
    mean_confidence: float | None = None
    elapsed_ms: int | None = None
    cache_hit: bool = False

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class OcrClient:
    """Async client + cache in front of the image reader service.

    ``transport`` is injectable so the suite runs the real ASGI service in-process
    (httpx.ASGITransport) and can fake outages with a transport that raises.
    """

    def __init__(self, *, config: Any = None, cache: ImageCache | None = None,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        settings = config
        if settings is None:
            from .config import settings as settings   # late: tests patch env
        self.url = (getattr(settings, "image_ocr_url", "") or "").rstrip("/")
        self.key_file = getattr(settings, "image_ocr_key_file", "") or ""
        self.timeout = float(getattr(settings, "image_ocr_timeout", 600) or 600)
        self.retries = int(getattr(settings, "image_ocr_retries", 2) or 0)
        self.retry_wait = float(getattr(settings, "image_ocr_retry_wait", 5.0) or 0.0)
        self.cache = cache
        self._transport = transport
        self.counters = {"images": 0, "cache_hits": 0, "calls": 0, "ok": 0, "failed": 0,
                         "by_engine": {}, "failures": {}}

    # ── the one entry point ────────────────────────────────────────────────

    async def ocr_image(self, data: bytes, *, engine_id: str = OCR_ENGINE_ID,
                        version: str = OCR_VERSION) -> OcrResult:
        """OCR one image's bytes. Never raises for service reasons; see module docstring."""
        self.counters["images"] += 1
        if not self.url:
            return self._fail(OcrResult(status="failed", reason="not_configured"))
        image_sha = hashlib.sha256(data).hexdigest()
        if self.cache is not None:
            cached = self.cache.get(image_sha, engine_id, version)
            if cached is not None:
                parsed = self._parse(cached, cached=True)
                if parsed.ok:
                    self.counters["cache_hits"] += 1
                    self.counters["ok"] += 1
                    self._count_engine(parsed.engine)
                    return parsed
                # a corrupt cached blob is a miss, not an error: fall through to the wire
        last: OcrResult = OcrResult(status="failed", reason="unreachable")
        for attempt in range(self.retries + 1):
            if attempt:
                await asyncio.sleep(self.retry_wait)
            last = await self._call_once(data)
            if last.reason not in ("unreachable", "timeout"):
                break                       # only transport failures retry; a 400/401
            # or 500 will not fix itself by asking again in five seconds
        if last.ok and self.cache is not None:
            self.cache.put(image_sha, engine_id, version, {
                "engine": last.engine, "lines": last.lines, "text": last.text,
                "mean_confidence": last.mean_confidence, "elapsed_ms": last.elapsed_ms})
        if last.ok:
            self.counters["ok"] += 1
            self._count_engine(last.engine)
        return self._fail(last)

    # ── internals ──────────────────────────────────────────────────────────

    async def _call_once(self, data: bytes) -> OcrResult:
        self.counters["calls"] += 1
        headers = {"content-type": "application/json"}
        key = self._key()
        if key:
            headers["authorization"] = f"Bearer {key}"
        body = json.dumps({"image_b64": base64.b64encode(data).decode("ascii")})
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout),
                                         transport=self._transport) as client:
                response = await client.post(f"{self.url}/ocr", headers=headers,
                                             content=body)
        except httpx.TimeoutException:
            return OcrResult(status="failed", reason="timeout")
        except httpx.HTTPError:
            return OcrResult(status="failed", reason="unreachable")
        if response.status_code == 200:
            try:
                payload = response.json()
            except ValueError:
                return OcrResult(status="failed", reason="bad_response")
            return self._parse(payload)
        if response.status_code == 400:
            return OcrResult(status="failed", reason="bad_image")
        if response.status_code == 413:
            return OcrResult(status="failed", reason="too_large")
        if response.status_code in (401, 403):
            return OcrResult(status="failed", reason="auth_failed")
        return OcrResult(status="failed", reason="engine_error")

    def _parse(self, payload: dict, *, cached: bool = False) -> OcrResult:
        if not isinstance(payload, dict) or "engine" not in payload or "text" not in payload \
                or not isinstance(payload.get("lines", []), list):
            return OcrResult(status="failed", reason="bad_response")
        return OcrResult(status="ok", engine=str(payload["engine"]),
                         lines=list(payload["lines"]), text=str(payload["text"]),
                         mean_confidence=payload.get("mean_confidence"),
                         elapsed_ms=payload.get("elapsed_ms"), cache_hit=cached)

    def _key(self) -> str:
        try:
            return Path(self.key_file).read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _count_engine(self, engine: str | None) -> None:
        if engine:
            self.counters["by_engine"][engine] = self.counters["by_engine"].get(engine, 0) + 1

    def _fail(self, result: OcrResult) -> OcrResult:
        if not result.ok:
            self.counters["failed"] += 1
            self.counters["failures"][result.reason or "?"] = \
                self.counters["failures"].get(result.reason or "?", 0) + 1
        return result

    def log_fields(self) -> dict:
        """Counts-only fields for the worker/gateway log line."""
        return {"ocr_images": self.counters["images"],
                "ocr_cache_hits": self.counters["cache_hits"],
                "ocr_calls": self.counters["calls"],
                "ocr_ok": self.counters["ok"],
                "ocr_failed": self.counters["failed"],
                "ocr_engines": dict(self.counters["by_engine"]),
                "ocr_failures": dict(self.counters["failures"])}
