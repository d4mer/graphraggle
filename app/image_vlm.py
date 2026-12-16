"""VLM description client (Plane GRAG-98 / IMG-07) — diagram/chart/screenshot text.

One call: image bytes + the OCR text already read from them -> a short description
(2-4 sentences + visible labels/structure) from an OpenAI-compatible vision endpoint.
Primary is Gemma-3-4B on sigma's llama-server (:2060, the same GPU that serves rerank
and embeddings — hence the process-wide lock: never more than one primary request at a
time, and no concurrency tuning here will change that); fallback is Basalt on deltahome
through the tunnel, default unset = no fallback. Keys are file paths everywhere, values
are read per request and never logged.

The number guard is the product rule from the feasibility run: both models invent
numbers (29 invented numbers across 30 test images EVEN WITH hints), so the OCR text is
authoritative. After the reply, every sentence of the description containing a digit
group that does not appear in this image's OCR text is dropped and counted
(`unsupported_number_sentences`). The OCR text itself is never altered.

Cache: app/image_cache.ImageCache, key = image sha256 + engine id (= the model id of
whichever upstream answered) + version (= PROMPT_VERSION + hash of the OCR hint). A
prompt edit is a PROMPT_VERSION bump; a different OCR hint (e.g. after re-OCR) misses
on its own. Only successes are cached, and an outage never poisons later runs.

Failure vocabulary is the OCR client's (not_configured / unreachable / timeout /
auth_failed / engine_error / bad_response) so IMG-08 writes one kind of marker. Routing:
primary first (or fallback ONLY when the hard-tail confidence rule fires); transport
failures and 5xx after retries move to the fallback; 4xx never retry. Timeouts wait
(900 s default; Basalt measured 12-107 s/image) and retries back off exponentially —
latency is explicitly not the concern, correctness and the 2060's queue are.

Pillow is used for the long-edge downscale ONLY where installed (the dev environment
has it; the gateway/worker images deliberately carry no Pillow — there the original
bytes go out unchanged and the resize is counted as skipped, never an error).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .image_cache import ImageCache

# Part of every cache key: edit the prompt, bump this, old rows become unreachable.
PROMPT_VERSION = "v1"

# Feasibility wording (agents/ops IMG-01 run, scripts/06_vlm_eval.py on sigma) with the
# number-authority clause the guard depends on. Keep short; it goes with every image.
PROMPT_TEMPLATE = (
    "Describe the image in 2-4 sentences and list ALL visible text, labels and numbers "
    "exactly, no guessing. If there is no text in the image, answer exactly: NO TEXT. "
    "Text already read from this image (authoritative for numbers — do not state any "
    "number that does not appear in it):\n{ocr}\n"
)

REASONS = ("not_configured", "unreachable", "timeout", "auth_failed",
           "engine_error", "bad_response")

# One primary request per process, ever: the 2060 also answers production rerank
# (:8083) and embeddings (:8084) with no fail-open, so the queue lives here.
_PRIMARY_LOCK = asyncio.Lock()

_MAX_BACKOFF_WAIT = 60.0
_SENTENCE_SPLIT = re.compile(r"\n+|(?<=[.!?])\s+")
_DIGIT_GROUP = re.compile(r"\d+(?:[.,]\d+)*")


@dataclass
class VlmResult:
    status: str                                    # "ok" | "failed"
    reason: str | None = None
    description: str = ""                          # after the number guard
    ocr_text_used: str = ""
    model_id: str | None = None
    prompt_version: str = PROMPT_VERSION
    upstream: str | None = None                    # "primary" | "fallback"
    unsupported_number_sentences: int = 0
    cache_hit: bool = False

    @property
    def ok(self) -> bool:
        return self.status == "ok"


@dataclass
class _Upstream:
    name: str                                      # "primary" | "fallback"
    url: str
    model: str
    key_file: str
    locked: bool = False

    @property
    def configured(self) -> bool:
        return bool(self.url and self.model)


class VlmClient:
    """describe(image_bytes, ocr_text) -> VlmResult; never raises for service reasons."""

    def __init__(self, *, config: Any = None, cache: ImageCache | None = None,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        settings = config
        if settings is None:
            from .config import settings as settings   # late: tests patch env
        self.primary = _Upstream(
            "primary", getattr(settings, "image_vlm_url", "") or "",
            getattr(settings, "image_vlm_model", "") or "",
            getattr(settings, "image_vlm_key_file", "") or "", locked=True)
        self.fallback = _Upstream(
            "fallback", getattr(settings, "image_vlm_fallback_url", "") or "",
            getattr(settings, "image_vlm_fallback_model", "") or "",
            getattr(settings, "image_vlm_fallback_key_file", "") or "")
        self.timeout = float(getattr(settings, "image_vlm_timeout", 900) or 900)
        self.retries = int(getattr(settings, "image_vlm_retries", 2) or 0)
        self.retry_wait = float(getattr(settings, "image_vlm_retry_wait", 5.0) or 0.0)
        self.hard_tail_confidence = float(
            getattr(settings, "image_vlm_hard_tail_confidence", 0.0) or 0.0)
        self.max_edge = int(getattr(settings, "image_vlm_max_edge", 1600) or 0)
        self.cache = cache
        self._transport = transport
        self.counters = {"calls": 0, "cache_hits": 0, "requests": 0, "ok": 0,
                         "failed": 0, "upstreams": {}, "failures": {},
                         "dropped_number_sentences": 0, "resizes": 0,
                         "resize_skipped_no_pillow": 0}

    # ── entry point ─────────────────────────────────────────────────────────

    async def describe(self, image_data: bytes, ocr_text: str, *,
                       ocr_mean_confidence: float | None = None) -> VlmResult:
        """Describe one image with its OCR text as the authority for numbers."""
        self.counters["calls"] += 1
        if not self.primary.configured:
            return self._fail(VlmResult(status="failed", reason="not_configured",
                                        ocr_text_used=ocr_text))
        image_sha = hashlib.sha256(image_data).hexdigest()
        version = self._cache_version(ocr_text)

        hard_tail = (self.fallback.configured and self.hard_tail_confidence > 0
                     and ocr_mean_confidence is not None
                     and ocr_mean_confidence < self.hard_tail_confidence)
        if hard_tail:
            # Low-quality OCR means the small model will misread too; the measured 100%
            # recall on the hard cases was Basalt. Route straight there and ONLY there.
            order = [self.fallback]
        elif self.fallback.configured:
            order = [self.primary, self.fallback]
        else:
            order = [self.primary]

        last: VlmResult | None = None
        for upstream in order:
            if self.cache is not None:
                cached = self.cache.get(image_sha, upstream.model, version)
                if cached is not None:
                    parsed = self._from_cache(cached, upstream, ocr_text)
                    if parsed is not None:
                        self.counters["cache_hits"] += 1
                        self.counters["ok"] += 1
                        self.counters["upstreams"][upstream.name] = \
                            self.counters["upstreams"].get(upstream.name, 0) + 1
                        return parsed
                    # a corrupt cached blob is a miss, not an error
            last = await self._call_with_retry(upstream, image_data, image_sha, ocr_text)
            if last.ok:
                return self._succeed(last, upstream, image_sha, version, ocr_text)
        return self._fail(last or VlmResult(status="failed", reason="not_configured",
                                            ocr_text_used=ocr_text))

    # ── one upstream ────────────────────────────────────────────────────────

    async def _call_with_retry(self, upstream: _Upstream, image_data: bytes,
                               image_sha: str, ocr_text: str) -> VlmResult:
        payload_image, mime = self._prepare_image(image_data)
        attempt = 0
        while True:
            result = await self._call_once(upstream, payload_image, mime, ocr_text)
            retryable = result.reason in ("unreachable", "timeout", "engine_error")
            if result.ok or not retryable or attempt >= self.retries:
                return result
            wait = min(self.retry_wait * (2 ** attempt), _MAX_BACKOFF_WAIT)
            if wait:
                await asyncio.sleep(wait)
            attempt += 1

    async def _call_once(self, upstream: _Upstream, payload_image: bytes, mime: str,
                         ocr_text: str) -> VlmResult:
        self.counters["requests"] += 1
        body = json.dumps({
            "model": upstream.model,
            "max_tokens": 900,
            "temperature": 0,
            "messages": [{"role": "user", "content": [
                {"type": "text",
                 "text": PROMPT_TEMPLATE.format(ocr=ocr_text[:2000] or "(none)")},
                {"type": "image_url", "image_url": {
                    "url": f"data:{mime};base64,{base64.b64encode(payload_image).decode()}"}}]}],
        }).encode()
        headers = {"content-type": "application/json"}
        key = self._key(upstream)
        if key:
            headers["authorization"] = f"Bearer {key}"
        send = self._send(upstream, headers, body, ocr_text)
        if upstream.locked:
            async with _PRIMARY_LOCK:                 # never two primary requests
                reply = await send
        else:
            reply = await send
        return reply

    async def _send(self, upstream: _Upstream, headers: dict, body: bytes,
                    ocr_text: str) -> VlmResult:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout),
                                         transport=self._transport) as client:
                response = await client.post(f"{upstream.url.rstrip('/')}/v1/chat/completions",
                                             headers=headers, content=body)
        except httpx.TimeoutException:
            return VlmResult(status="failed", reason="timeout")
        except httpx.HTTPError:
            return VlmResult(status="failed", reason="unreachable")
        if response.status_code in (401, 403):
            return VlmResult(status="failed", reason="auth_failed")
        if response.status_code == 400:
            return VlmResult(status="failed", reason="bad_response")
        if response.status_code >= 500:
            return VlmResult(status="failed", reason="engine_error")
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            return VlmResult(status="failed", reason="bad_response")
        if not isinstance(content, str) or not content.strip():
            return VlmResult(status="failed", reason="bad_response")
        description, dropped = guard_numbers(content, ocr_text)
        return VlmResult(status="ok", description=description,
                         unsupported_number_sentences=dropped)

    # ── helpers ─────────────────────────────────────────────────────────────

    def _prepare_image(self, data: bytes) -> tuple[bytes, str]:
        """Downscale above the long edge where Pillow exists; else send as-is."""
        try:
            import io

            from PIL import Image
        except ImportError:
            self.counters["resize_skipped_no_pillow"] += 1
            return data, _sniff_mime(data)
        import io

        try:
            with Image.open(io.BytesIO(data)) as image:
                fmt = (image.format or "").upper()
                if self.max_edge and max(image.size) > self.max_edge:
                    image.thumbnail((self.max_edge, self.max_edge), Image.LANCZOS)
                    buffer = io.BytesIO()
                    image.convert("RGB").save(buffer, "PNG")
                    self.counters["resizes"] += 1
                    return buffer.getvalue(), "image/png"
        except Exception:
            return data, _sniff_mime(data)
        return data, {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif",
                      "WEBP": "image/webp", "TIFF": "image/tiff"}.get(fmt,
                                                                       _sniff_mime(data))

    def _cache_version(self, ocr_text: str) -> str:
        hint = hashlib.sha256(ocr_text.encode("utf-8")).hexdigest()[:16]
        return f"{PROMPT_VERSION}|{hint}"

    def _from_cache(self, cached: dict, upstream: _Upstream, ocr_text: str):
        if not isinstance(cached, dict) or not isinstance(cached.get("description"), str):
            return None
        return VlmResult(status="ok", description=cached["description"],
                         ocr_text_used=ocr_text, model_id=cached.get("model_id")
                         or upstream.model,
                         prompt_version=cached.get("prompt_version", PROMPT_VERSION),
                         upstream=cached.get("upstream", upstream.name),
                         unsupported_number_sentences=int(
                             cached.get("unsupported_number_sentences", 0)),
                         cache_hit=True)

    def _succeed(self, result: VlmResult, upstream: _Upstream, image_sha: str,
                 version: str, ocr_text: str) -> VlmResult:
        result.model_id, result.upstream = upstream.model, upstream.name
        result.ocr_text_used = ocr_text
        if self.cache is not None:
            self.cache.put(image_sha, upstream.model, version, {
                "description": result.description, "model_id": upstream.model,
                "prompt_version": PROMPT_VERSION, "upstream": upstream.name,
                "unsupported_number_sentences": result.unsupported_number_sentences})
        self.counters["ok"] += 1
        self.counters["upstreams"][upstream.name] = \
            self.counters["upstreams"].get(upstream.name, 0) + 1
        self.counters["dropped_number_sentences"] += result.unsupported_number_sentences
        return result

    def _key(self, upstream: _Upstream) -> str:
        try:
            return Path(upstream.key_file).read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _fail(self, result: VlmResult) -> VlmResult:
        if not result.ok:
            self.counters["failed"] += 1
            self.counters["failures"][result.reason or "?"] = \
                self.counters["failures"].get(result.reason or "?", 0) + 1
        return result

    def log_fields(self) -> dict:
        return {"vlm_calls": self.counters["calls"],
                "vlm_cache_hits": self.counters["cache_hits"],
                "vlm_requests": self.counters["requests"],
                "vlm_ok": self.counters["ok"], "vlm_failed": self.counters["failed"],
                "vlm_upstreams": dict(self.counters["upstreams"]),
                "vlm_failures": dict(self.counters["failures"]),
                "vlm_dropped_number_sentences": self.counters["dropped_number_sentences"],
                "vlm_resizes": self.counters["resizes"],
                "vlm_resize_skipped": self.counters["resize_skipped_no_pillow"]}


# ── the number guard ──────────────────────────────────────────────────────────


def digit_groups(text: str) -> set[str]:
    """Every digit group in the text with normalisation variants: '1,250' also yields
    '1250'; plain decimals match themselves. (Two-sided: call for the sentence AND for
    the OCR text, compare sets.)"""
    out: set[str] = set()
    for match in _DIGIT_GROUP.findall(text):
        out.add(match)
        stripped = match.replace(",", "")
        out.add(stripped)
        if stripped.endswith("."):
            out.discard(stripped)
    return out


def guard_numbers(reply: str, ocr_text: str) -> tuple[str, int]:
    """Drop every sentence of the reply that contains a digit group absent from the
    OCR text; return (kept text, dropped count). The OCR text is never modified.
    Comparison is variant-tolerant on both sides: '1,250' matches OCR's '1250'."""
    allowed = digit_groups(ocr_text)
    kept: list[str] = []
    dropped = 0
    for chunk in _SENTENCE_SPLIT.split(reply.strip()):
        chunk = chunk.strip()
        if not chunk:
            continue
        bad = [group for group in _DIGIT_GROUP.findall(chunk)
               if group not in allowed and group.replace(",", "") not in allowed]
        if bad:
            dropped += 1
        else:
            kept.append(chunk)
    return " ".join(kept), dropped


def _sniff_mime(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return "image/tiff"
    return "application/octet-stream"
