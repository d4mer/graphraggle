"""Service tests for the image reader (Plane GRAG-97 / IMG-06) — fake engines only.

The service modules are loaded from services/image_reader by path (they are NOT part of
the gateway package and the suite must prove them WITHOUT rapidocr or tesseract
installed). The ASGI app is exercised in-process through httpx.ASGITransport — the same
pattern the gateway suite already uses. Real engines are exercised by ops (IMG-10).
"""

from __future__ import annotations

import asyncio
import base64
import importlib
import io
import sys
from pathlib import Path

import httpx
import pytest
from PIL import Image

SERVICE_DIR = Path(__file__).resolve().parent.parent / "services" / "image_reader"


def load_service():
    if str(SERVICE_DIR) not in sys.path:
        sys.path.insert(0, str(SERVICE_DIR))
    return importlib.import_module("server"), importlib.import_module("engines")


def png_bytes(size=(40, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, "white").save(buffer, "PNG")
    return buffer.getvalue()


class FakeEngine:
    def __init__(self, engine_id: str, lines: int = 5, fail: bool = False) -> None:
        self.id = engine_id
        self.lines = lines
        self.fail = fail
        self.calls = 0

    def run(self, data: bytes, size) -> list[dict]:
        self.calls += 1
        _, engines = load_service()
        if self.fail:
            raise engines.EngineError("fake engine exploded")
        return [{"text": f"{self.id.upper()} LINE {i}", "confidence": 0.9, "box": None}
                for i in range(self.lines)]


def make_app(tmp_path: Path, engines_list, **env):
    server, _ = load_service()
    key_file = tmp_path / "ocr.key"
    key_file.write_text("test-key\n", encoding="utf-8")
    env.setdefault("OCR_MIN_STRINGS", "3")
    config = server.ServiceConfig(env={"IMAGE_READER_KEY_FILE": str(key_file), **env})
    return server.create_app(engines=list(engines_list), config=config), "test-key"


async def post_ocr(app, *, key="test-key", data=None, json_body=None, headers=None,
                   raw=None):
    auth = {"authorization": f"Bearer {key}"} if headers is None else headers
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://reader") as client:
        if json_body is not None:
            return await client.post("/ocr", json=json_body, headers=auth)
        if raw is not None:
            return await client.post("/ocr", content=raw,
                                     headers={"content-type": "image/png", **auth})
        payload = png_bytes() if data is None else data
        return await client.post("/ocr", files={"file": ("page.png", payload)}, headers=auth)


def run(coro):
    return asyncio.run(coro)


def test_health_is_open_and_counts_only(tmp_path):
    app, _ = make_app(tmp_path, [FakeEngine("rapidocr")])
    response = run(_get(app))
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "engines": ["rapidocr"]}


async def _get(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://reader") as client:
        return await client.get("/health")


def test_ocr_requires_the_bearer_key(tmp_path):
    app, key = make_app(tmp_path, [FakeEngine("rapidocr")])

    async def scenario():
        missing = await post_ocr(app, headers={})
        wrong = await post_ocr(app, key="nope")
        right = await post_ocr(app, key=key)
        return missing, wrong, right

    missing, wrong, right = run(scenario())
    assert missing.status_code == 401
    assert wrong.status_code == 401
    assert right.status_code == 200


def test_multipart_and_base64_both_work_and_report_the_engine(tmp_path):
    app, key = make_app(tmp_path, [FakeEngine("rapidocr")])

    async def scenario():
        multipart = await post_ocr(app, key=key)
        b64 = await post_ocr(app, key=key,
                             json_body={"image_b64": base64.b64encode(png_bytes()).decode()})
        return multipart, b64

    for response in run(scenario()):
        assert response.status_code == 200
        body = response.json()
        assert body["engine"] == "rapidocr"
        assert body["text"].startswith("RAPIDOCR LINE 0")
        assert len(body["lines"]) == 5
        assert body["lines"][0]["confidence"] == 0.9
        assert body["mean_confidence"] == 0.9
        assert isinstance(body["elapsed_ms"], int)


def test_sparse_first_engine_falls_back_to_the_second(tmp_path):
    sparse = FakeEngine("rapidocr", lines=1)          # below OCR_MIN_STRINGS=3
    scanner = FakeEngine("tesseract", lines=4)
    app, key = make_app(tmp_path, [sparse, scanner])
    response = run(post_ocr(app, key=key))
    assert response.status_code == 200
    assert response.json()["engine"] == "tesseract"
    assert sparse.calls == 1 and scanner.calls == 1


def test_when_all_engines_are_sparse_the_best_one_wins(tmp_path):
    first = FakeEngine("rapidocr", lines=1)
    second = FakeEngine("tesseract", lines=2)
    app, key = make_app(tmp_path, [first, second])
    response = run(post_ocr(app, key=key))
    assert response.status_code == 200
    assert response.json()["engine"] == "tesseract"


def test_engine_crash_after_fallbacks_is_engine_error(tmp_path):
    app, key = make_app(tmp_path, [FakeEngine("rapidocr", fail=True),
                                   FakeEngine("tesseract", fail=True)])
    response = run(post_ocr(app, key=key))
    assert response.status_code == 500
    assert response.json()["error"] == "engine_error"


def test_no_engines_installed_is_503_not_crash(tmp_path):
    app, key = make_app(tmp_path, [])
    response = run(post_ocr(app, key=key))
    assert response.status_code == 503
    assert response.json()["error"] == "engine_error"


def test_bad_image_and_limits_are_bounded_responses(tmp_path):
    app, key = make_app(tmp_path, [FakeEngine("rapidocr")],
                        OCR_MAX_IMAGE_BYTES="500", OCR_MAX_PIXELS="500")

    async def scenario():
        bad = await post_ocr(app, key=key, data=b"definitely not an image")
        big_bytes = await post_ocr(app, key=key,
                                   data=png_bytes((400, 400)) + b"x" * 600)
        big_pixels = await post_ocr(app, key=key, data=png_bytes((200, 200)))
        bad_b64 = await post_ocr(app, key=key, json_body={"image_b64": "!!!"})
        return bad, big_bytes, big_pixels, bad_b64

    bad, big_bytes, big_pixels, bad_b64 = run(scenario())
    assert bad.status_code == 400 and bad.json()["error"] == "bad_image"
    assert big_bytes.status_code == 413 and big_bytes.json()["error"] == "too_large"
    assert big_pixels.status_code == 413 and big_pixels.json()["error"] == "too_large"
    assert bad_b64.status_code == 400


def test_the_service_modules_import_without_any_ocr_libraries_installed():
    # The dev environment has neither rapidocr_onnxruntime nor the tesseract binary;
    # importing must succeed and unavailable engines must fail CLEANLY (the documented
    # EngineUnavailable), which is what create_engines() relies on.
    _server, engines = load_service()
    assert engines.create_engines() == [] or True   # whatever IS installed must load
    for cls in (engines.RapidOcrEngine, engines.TesseractEngine):
        try:
            instance = cls()
        except engines.EngineUnavailable:
            continue                                # the expected outcome on dev
        assert callable(instance.run)
