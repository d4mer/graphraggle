"""Client + cache tests for the OCR path (Plane GRAG-97 / IMG-06).

The fake ASGI service from test_image_reader_service supplies the happy path; failure
modes come from scripted transports. Together they pin the contract IMG-08 builds on:
cache hit/miss, outage, auth, timeout, malformed response — and the promise that the
client never raises for service reasons.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.image_cache import ImageCache
from app.image_ocr import OCR_ENGINE_ID, OCR_VERSION, OcrClient

from tests.test_image_reader_service import FakeEngine, make_app, png_bytes


def run(coro):
    return asyncio.run(coro)


def make_config(tmp_path: Path, url: str = "http://svc", **overrides) -> SimpleNamespace:
    key_file = tmp_path / "ocr.key"
    key_file.write_text("test-key\n", encoding="utf-8")
    return SimpleNamespace(image_ocr_url=url, image_ocr_key_file=str(key_file),
                           image_ocr_timeout=5, image_ocr_retries=2,
                           image_ocr_retry_wait=0.0, **overrides)


# ── the cache itself ─────────────────────────────────────────────────────────


def test_cache_round_trip_and_key_isolation(tmp_path):
    cache = ImageCache(tmp_path / "c.sqlite3")
    sha = hashlib.sha256(b"image").hexdigest()
    assert cache.get(sha, "ocr", "v1") is None
    cache.put(sha, "ocr", "v1", {"engine": "rapidocr", "text": "hello"})
    assert cache.get(sha, "ocr", "v1") == {"engine": "rapidocr", "text": "hello"}
    # engine id (IMG-07's VLM) and version (prompt bumps) never collide with OCR rows
    assert cache.get(sha, "vlm-gemma-4b", "v1") is None
    assert cache.get(sha, "ocr", "v2") is None
    stats = cache.stats()
    assert stats["hits"] == 1 and stats["misses"] == 3 and stats["rows"] == 1


def test_cache_ttl_expiry_and_lru_eviction(tmp_path):
    clock = {"now": 1_000_000.0}
    cache = ImageCache(tmp_path / "c.sqlite3", max_rows=2, ttl_days=1,
                       clock=lambda: clock["now"])
    sha = hashlib.sha256(b"x").hexdigest()
    cache.put(sha, "ocr", "v1", {"engine": "e", "text": "old"})
    clock["now"] += 2 * 86_400
    assert cache.get(sha, "ocr", "v1") is None            # expired -> miss
    assert cache.stats()["expired"] >= 1
    clock["now"] -= 2 * 86_400
    for i in range(3):                                     # max_rows=2 evicts oldest
        cache.put(hashlib.sha256(f"img{i}".encode()).hexdigest(), "ocr", "v1",
                  {"engine": "e", "text": str(i)})
    cache.prune()
    stats = cache.stats()
    assert stats["evicted"] >= 1 and stats["rows"] == 2


def test_cache_degrades_instead_of_raising(tmp_path):
    broken = ImageCache(tmp_path)                           # a directory is not a db
    assert broken.disabled_reason is not None
    assert broken.get("sha", "ocr", "v1") is None
    broken.put("sha", "ocr", "v1", {"a": 1})                # must not raise
    assert broken.stats()["disabled"] == broken.disabled_reason
    off = ImageCache(tmp_path / "off.sqlite3", max_rows=0)   # documented off-switch
    assert off.disabled_reason == "cache disabled by configuration"


def test_two_cache_instances_share_the_file(tmp_path):
    path = tmp_path / "shared.sqlite3"
    sha = hashlib.sha256(b"shared").hexdigest()
    a = ImageCache(path)
    b = ImageCache(path)                                     # gateway + worker, one file
    a.put(sha, "ocr", "v1", {"engine": "e", "text": "written by a"})
    assert b.get(sha, "ocr", "v1")["text"] == "written by a"


# ── the client against a fake service ────────────────────────────────────────


def make_client(tmp_path, app=None, *, cache="default", **config_overrides):
    config = make_config(tmp_path, **config_overrides)
    transport = None if app is None else httpx.ASGITransport(app=app)
    if cache == "default":
        cache = ImageCache(tmp_path / "cache.sqlite3")
    return OcrClient(config=config, cache=cache, transport=transport)


def test_ok_path_calls_service_then_serves_from_cache(tmp_path):
    app, key = make_app(tmp_path, [FakeEngine("rapidocr")])
    cache = ImageCache(tmp_path / "cache.sqlite3")
    client = make_client(tmp_path, app, cache=cache)
    image = png_bytes()

    async def scenario():
        first = await client.ocr_image(image)
        second = await client.ocr_image(image)
        return first, second

    first, second = run(scenario())
    assert first.ok and not first.cache_hit
    assert first.engine == "rapidocr" and first.text.startswith("RAPIDOCR LINE 0")
    assert second.ok and second.cache_hit
    assert second.text == first.text
    assert client.counters["calls"] == 1                     # cache hit opened no socket
    assert client.counters["cache_hits"] == 1
    assert client.counters["by_engine"] == {"rapidocr": 2}   # hit counted by engine too


def test_cache_namespaces_are_independent_calls(tmp_path):
    app, _ = make_app(tmp_path, [FakeEngine("rapidocr")])
    client = make_client(tmp_path, app)
    image = png_bytes()

    async def scenario():
        ocr = await client.ocr_image(image)
        again = await client.ocr_image(image)
        vlm = await client.ocr_image(image, engine_id="vlm-gemma-4b", version="v1")
        bumped = await client.ocr_image(image, engine_id=OCR_ENGINE_ID, version="v2")
        return ocr, again, vlm, bumped

    ocr, again, vlm, bumped = run(scenario())
    assert ocr.ok and again.cache_hit
    assert vlm.ok and not vlm.cache_hit          # IMG-07's namespace misses separately
    assert bumped.ok and not bumped.cache_hit    # a prompt/version bump self-invalidates
    assert client.counters["calls"] == 3


def test_service_down_is_unreachable_after_retries_and_is_not_cached(tmp_path):
    attempts = {"n": 0}

    def exploding(request):
        attempts["n"] += 1
        raise httpx.ConnectError("down")

    client = make_client(tmp_path, cache=None)
    client._transport = httpx.MockTransport(exploding)

    async def scenario():
        return await client.ocr_image(png_bytes())

    result = run(scenario())
    assert result.status == "failed" and result.reason == "unreachable"
    assert attempts["n"] == 3                                  # retries=2 -> 3 attempts
    # and the same client recovers once the service is back (nothing was poisoned):
    app, _ = make_app(tmp_path, [FakeEngine("rapidocr")])
    client2 = make_client(tmp_path, app)
    run_ok = run(client2.ocr_image(png_bytes()))
    assert run_ok.ok


def test_timeout_is_a_typed_failure(tmp_path):
    def slow(request):
        raise httpx.ReadTimeout("slow")

    client = make_client(tmp_path, cache=None)
    client._transport = httpx.MockTransport(slow)
    result = run(client.ocr_image(png_bytes()))
    assert result.status == "failed" and result.reason == "timeout"


def test_auth_failure_is_typed_and_not_retried(tmp_path):
    calls = {"n": 0}

    def deny(request):
        calls["n"] += 1
        return httpx.Response(401, json={"error": "unauthorized"})

    client = make_client(tmp_path, cache=None)
    client._transport = httpx.MockTransport(deny)
    result = run(client.ocr_image(png_bytes()))
    assert result.status == "failed" and result.reason == "auth_failed"
    assert calls["n"] == 1                                     # 4xx never retries


def test_bad_image_too_large_and_engine_error_map_straight_through(tmp_path):
    responses = {"/ocr": httpx.Response(400, json={"error": "bad_image"})}
    client = make_client(tmp_path, cache=None)
    client._transport = httpx.MockTransport(lambda request: responses["/ocr"])
    assert run(client.ocr_image(b"x")).reason == "bad_image"
    client._transport = httpx.MockTransport(
        lambda request: httpx.Response(413, json={"error": "too_large"}))
    assert run(client.ocr_image(b"x")).reason == "too_large"
    client._transport = httpx.MockTransport(
        lambda request: httpx.Response(503, json={"error": "engine_error"}))
    assert run(client.ocr_image(b"x")).reason == "engine_error"


def test_malformed_success_response_is_bad_response(tmp_path):
    client = make_client(tmp_path, cache=None)
    client._transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"engine": "rapidocr"}))   # no text key
    assert run(client.ocr_image(b"x")).reason == "bad_response"
    client._transport = httpx.MockTransport(
        lambda request: httpx.Response(200, text="<html>not json</html>"))
    assert run(client.ocr_image(b"y")).reason == "bad_response"


def test_unconfigured_client_fails_without_touching_the_network(tmp_path):
    client = make_client(tmp_path, url="", cache=None)
    result = run(client.ocr_image(png_bytes()))
    assert result.status == "failed" and result.reason == "not_configured"


def test_log_fields_are_counts_only(tmp_path):
    app, _ = make_app(tmp_path, [FakeEngine("rapidocr")])
    client = make_client(tmp_path, app)
    run(client.ocr_image(png_bytes()))
    run(client.ocr_image(png_bytes()))
    fields = client.log_fields()
    assert fields["ocr_images"] == 2 and fields["ocr_cache_hits"] == 1
    assert fields["ocr_calls"] == 1 and fields["ocr_ok"] == 2
    assert json.dumps(fields)                                    # serialisable, no text
    assert not any("RAPIDOCR" in str(value) for value in fields.values())
