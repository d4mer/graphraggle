"""VLM client tests (Plane GRAG-98 / IMG-07) — fake OpenAI-compatible servers only.

Both "upstreams" are httpx.MockTransport handlers: the sigma llama-server primary and
the deltahome Basalt fallback. Nothing here touches a model, a GPU, or a socket; the
request shape is asserted on the captured wire body.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from app.image_cache import ImageCache
from app.image_vlm import (PROMPT_TEMPLATE, PROMPT_VERSION, VlmClient,
                           guard_numbers)

PRIMARY = "http://primary"
FALLBACK = "http://fallback"


def run(coro):
    return asyncio.run(coro)


def _origin(url) -> tuple:
    return url.scheme, url.host, url.port


def png(size=(80, 60), color="white") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "PNG")
    return buffer.getvalue()


def reply(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


class UpstreamLog:
    """Records every request a fake upstream saw; answers per a scripted sequence."""

    def __init__(self, url: str, responder) -> None:
        self.url = url
        self.responder = responder
        self.requests: list[httpx.Request] = []
        self.bodies: list[dict] = []
        self.in_flight = 0
        self.peak_in_flight = 0

    async def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.bodies.append(json.loads(request.content))
        self.in_flight += 1
        self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
        try:
            result = self.responder(request, len(self.requests))
            if hasattr(result, "__await__"):
                result = await result
            await asyncio.sleep(0)                    # let concurrency show up
            return result
        finally:
            self.in_flight -= 1


def two_upstreams(primary_responder, fallback_responder=None):
    primary = UpstreamLog(PRIMARY, primary_responder)
    fallback = UpstreamLog(FALLBACK, fallback_responder or
                           (lambda r, n: reply("FALLBACK DESCRIPTION")))
    seen: list[httpx.Request] = []

    async def transport_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if _origin(request.url) == _origin(httpx.URL(PRIMARY)):
            return await primary.handler(request)
        return await fallback.handler(request)

    return primary, fallback, httpx.MockTransport(transport_handler)


def make_client(tmp_path, transport, *, cache="default", primary_url=PRIMARY,
                fallback_url=FALLBACK, **overrides):
    key_file = tmp_path / "vlm.key"
    key_file.write_text("sk-primary-secret\n", encoding="utf-8")
    fb_key_file = tmp_path / "basalt.key"
    fb_key_file.write_text("sk-basalt-secret\n", encoding="utf-8")
    fields = dict(
        image_vlm_url=primary_url, image_vlm_model="gemma-3-4b-it",
        image_vlm_key_file=str(key_file),
        image_vlm_fallback_url=fallback_url,
        image_vlm_fallback_model="basalt-vision" if fallback_url else "",
        image_vlm_fallback_key_file=str(fb_key_file) if fallback_url else "",
        image_vlm_timeout=5, image_vlm_retries=0, image_vlm_retry_wait=0.0,
        image_vlm_hard_tail_confidence=0.0, image_vlm_max_edge=1600)
    fields.update(overrides)
    config = SimpleNamespace(**fields)
    if cache == "default":
        cache = ImageCache(tmp_path / "cache.sqlite3")
    return VlmClient(config=config, cache=cache, transport=transport)


OCR = "Quarterly results | Revenue 1,250 units | Q3 up 12.5 percent"


# ── the number guard itself ──────────────────────────────────────────────────


def test_guard_drops_exactly_the_unsupported_sentences():
    reply_text = ("The chart shows revenue of 1,250 units. "
                  "A second bar reaches 999 units. "
                  "Growth was 12.5 percent in Q3. The layout is a bar chart.")
    kept, dropped = guard_numbers(reply_text, OCR)
    assert dropped == 1
    assert "999" not in kept
    assert "1,250" in kept and "12.5" in kept and "bar chart" in kept


def test_guard_variant_tolerance_and_no_digit_sentences():
    assert guard_numbers("Sales hit 1250 units.", "total was 1,250 units")[1] == 0
    assert guard_numbers("Sales hit 1,250 units.", "total was 1250 units")[1] == 0
    assert guard_numbers("No numbers at all here.", "")[1] == 0
    assert guard_numbers("Invent 42.", "")[1] == 1
    # decimals are not sentence boundaries and multi-line replies keep their parts
    kept, dropped = guard_numbers("Line one 3 items\nLine two 7 items", "3 items")
    assert dropped == 1 and "Line one 3 items" in kept


# ── request shape ────────────────────────────────────────────────────────────


def test_request_shape_model_auth_and_prompt_on_the_wire(tmp_path):
    primary, _fallback, transport = two_upstreams(lambda r, n: reply("ok"))
    client = make_client(tmp_path, transport)
    result = run(client.describe(png(), OCR))
    assert result.ok and result.upstream == "primary"
    assert primary.peak_in_flight == 1
    body = primary.bodies[0]
    assert body["model"] == "gemma-3-4b-it"
    assert body["temperature"] == 0
    text_part, image_part = body["messages"][0]["content"]
    assert "2-4 sentences" in text_part["text"]
    assert OCR in text_part["text"]                     # OCR supplied as the authority
    assert "authoritative" in text_part["text"]
    assert image_part["image_url"]["url"].startswith("data:image/png;base64,")
    sent = base64.b64decode(image_part["image_url"]["url"].split(",", 1)[1])
    assert sent == png()                                  # small image goes unresized
    auth = primary.requests[0].headers["authorization"]
    assert auth == "Bearer sk-primary-secret"
    assert str(primary.requests[0].url) == f"{PRIMARY}/v1/chat/completions"


def test_long_edge_downscale_before_sending(tmp_path):
    primary, _fallback, transport = two_upstreams(lambda r, n: reply("ok"))
    client = make_client(tmp_path, transport)
    big = png((2400, 1800))
    run(client.describe(big, OCR))
    _text, image_part = primary.bodies[0]["messages"][0]["content"]
    sent = base64.b64decode(image_part["image_url"]["url"].split(",", 1)[1])
    with Image.open(io.BytesIO(sent)) as image:
        assert max(image.size) == 1600
    assert image_part["image_url"]["url"].startswith("data:image/png;base64,")
    assert client.counters["resizes"] == 1


def test_resize_can_be_turned_off(tmp_path):
    primary, _fallback, transport = two_upstreams(lambda r, n: reply("ok"))
    client = make_client(tmp_path, transport, image_vlm_max_edge=0)
    big = png((2400, 1800))
    run(client.describe(big, OCR))
    _text, image_part = primary.bodies[0]["messages"][0]["content"]
    sent = base64.b64decode(image_part["image_url"]["url"].split(",", 1)[1])
    assert sent == big


# ── the number guard wired into the client + cache ───────────────────────────


def test_client_guards_and_counts_and_caches_the_guarded_answer(tmp_path):
    primary, _fallback, transport = two_upstreams(
        lambda r, n: reply("Revenue 1,250 units. Bar 999 is invented. Clean sentence."))
    cache = ImageCache(tmp_path / "cache.sqlite3")
    client = make_client(tmp_path, transport, cache=cache)

    async def scenario():
        first = await client.describe(png(), OCR)
        second = await client.describe(png(), OCR)
        return first, second

    first, second = run(scenario())
    assert first.ok and first.unsupported_number_sentences == 1
    assert "999" not in first.description and "1,250" in first.description
    assert second.cache_hit and second.description == first.description
    assert second.unsupported_number_sentences == 1
    assert primary.peak_in_flight == 1 and len(primary.requests) == 1  # hit: no request
    assert client.log_fields()["vlm_dropped_number_sentences"] == 1


def test_cache_key_includes_the_ocr_hint_and_the_model(tmp_path):
    primary, _fallback, transport = two_upstreams(lambda r, n: reply("ok"))
    client = make_client(tmp_path, transport)
    image = png()

    async def scenario():
        await client.describe(image, OCR)
        await client.describe(image, OCR)                 # same hint: hit
        await client.describe(image, "different hint")    # hint changed -> miss
        return len(primary.requests)

    assert run(scenario()) == 2
    # the cache row is keyed by the answering model's id (engine id): a client whose
    # primary is a DIFFERENT model, sharing the same cache file, must miss
    primary2, fallback2, transport2 = two_upstreams(lambda r, n: reply("ok"))
    shared_cache = ImageCache(tmp_path / "cache.sqlite3")
    client2 = make_client(tmp_path, transport2, cache=shared_cache,
                          image_vlm_model="other-vision-model")
    run(client2.describe(image, OCR))
    assert len(primary2.requests) == 1                    # different model: miss
    stats = shared_cache.stats()
    assert stats["rows"] == 3                             # hint x2 + model x1


def test_prompt_version_bump_invalidates_the_cache(tmp_path, monkeypatch):
    primary, _fb, transport = two_upstreams(lambda r, n: reply("ok"))
    client = make_client(tmp_path, transport)
    image = png()
    run(client.describe(image, OCR))
    run(client.describe(image, OCR))                       # hit
    monkeypatch.setattr("app.image_vlm.PROMPT_VERSION", "v2")
    run(client.describe(image, OCR))                       # bumped: miss
    assert len(primary.requests) == 2


# ── routing and failure semantics ────────────────────────────────────────────


def test_primary_outage_falls_back_and_reports_the_upstream(tmp_path):
    def down(request, n):
        raise httpx.ConnectError("llama-server is dead")

    primary, fallback, transport = two_upstreams(down)
    client = make_client(tmp_path, transport, cache=None)
    result = run(client.describe(png(), OCR))
    assert result.ok and result.upstream == "fallback"
    assert fallback.peak_in_flight == 1


def test_without_a_fallback_an_outage_is_a_typed_failure(tmp_path):
    def down(request, n):
        raise httpx.ConnectError("down")

    primary, _fb, transport = two_upstreams(down)
    client = make_client(tmp_path, transport, fallback_url="", cache=None)
    result = run(client.describe(png(), OCR))
    assert result.status == "failed" and result.reason == "unreachable"


def test_primary_5xx_is_retried_then_falls_back(tmp_path):
    def flaky(request, n):
        return httpx.Response(500, text="cuda blew up") if n <= 2 else reply("late ok")

    primary, fallback, transport = two_upstreams(flaky)
    client = make_client(tmp_path, transport, cache=None, image_vlm_retries=2)
    result = run(client.describe(png(), OCR))
    assert result.ok and result.upstream == "primary"      # third attempt worked
    assert len(primary.requests) == 3

    primary2, fallback2, transport2 = two_upstreams(lambda r, n: httpx.Response(503))
    client2 = make_client(tmp_path, transport2, cache=None, image_vlm_retries=1)
    result2 = run(client2.describe(png(), OCR))
    assert result2.ok and result2.upstream == "fallback"
    assert len(primary2.requests) == 2 and len(fallback2.requests) == 1


def test_timeout_is_typed_after_retries(tmp_path):
    def slow(request, n):
        raise httpx.ReadTimeout("model thinking")

    primary, _fb, transport = two_upstreams(slow)
    client = make_client(tmp_path, transport, fallback_url="", cache=None,
                         image_vlm_retries=2)
    result = run(client.describe(png(), OCR))
    assert result.status == "failed" and result.reason == "timeout"
    assert len(primary.requests) == 3


def test_auth_failure_is_not_retried(tmp_path):
    primary, _fb, transport = two_upstreams(
        lambda r, n: httpx.Response(401, json={"error": "bad key"}))
    client = make_client(tmp_path, transport, fallback_url="", cache=None,
                         image_vlm_retries=2)
    result = run(client.describe(png(), OCR))
    assert result.reason == "auth_failed"
    assert len(primary.requests) == 1


@pytest.mark.parametrize("payload", [
    {"choices": [{"message": {"content": "   "}}]},       # empty
    {"choices": []},                                        # garbled
    {"nothing": "here"},                                    # wrong shape
])
def test_bad_replies_are_bad_response(tmp_path, payload):
    primary, _fb, transport = two_upstreams(
        lambda r, n: httpx.Response(200, json=payload))
    client = make_client(tmp_path, transport, fallback_url="", cache=None)
    assert run(client.describe(png(), OCR)).reason == "bad_response"


def test_hard_tail_routing_is_off_by_default(tmp_path):
    primary, fallback, transport = two_upstreams(lambda r, n: reply("primary says ok"))
    client = make_client(tmp_path, transport, cache=None)     # default: 0.0 = off
    result = run(client.describe(png(), OCR, ocr_mean_confidence=0.1))
    assert result.upstream == "primary"
    assert len(fallback.requests) == 0


def test_hard_tail_decides_per_image(tmp_path):
    primary, fallback, transport = two_upstreams(lambda r, n: reply("ok"))
    client = make_client(tmp_path, transport, cache=None,
                         image_vlm_hard_tail_confidence=0.7)
    low = run(client.describe(png((80, 60)), OCR, ocr_mean_confidence=0.5))
    high = run(client.describe(png((70, 50)), OCR, ocr_mean_confidence=0.9))
    assert low.upstream == "fallback"
    assert high.upstream == "primary"
    assert len(fallback.requests) == 1 and len(primary.requests) == 1


def test_unconfigured_primary_never_opens_a_request(tmp_path):
    primary, _fb, transport = two_upstreams(lambda r, n: reply("ok"))
    client = make_client(tmp_path, transport, primary_url="", cache=None)
    result = run(client.describe(png(), OCR))
    assert result.reason == "not_configured"
    assert len(primary.requests) == 0


def test_one_primary_request_at_a_time_even_across_clients(tmp_path):
    async def sleepy(request, n):
        await asyncio.sleep(0.02)
        return reply("ok")

    primary_ref = UpstreamLog(PRIMARY, sleepy)

    async def transport_handler(request):
        if _origin(request.url) == _origin(httpx.URL(PRIMARY)):
            return await primary_ref.handler(request)
        raise httpx.ConnectError("no fallback in this test")

    # ONE shared transport; two separate clients (the worker and the gateway in one
    # process each would be separate processes — the module lock is per process)
    transport = httpx.MockTransport(transport_handler)
    a = make_client(tmp_path, transport, fallback_url="", cache=None)
    b = make_client(tmp_path, transport, fallback_url="", cache=None)

    async def scenario():
        await asyncio.gather(a.describe(png((80, 60)), OCR),
                             b.describe(png((70, 50)), OCR))

    run(scenario())
    assert primary_ref.peak_in_flight == 1


def test_keys_never_appear_in_log_fields(tmp_path):
    primary, _fb, transport = two_upstreams(lambda r, n: reply("ok"))
    client = make_client(tmp_path, transport)
    run(client.describe(png(), OCR))
    blob = json.dumps(client.log_fields())
    assert "sk-primary-secret" not in blob and "sk-basalt-secret" not in blob
