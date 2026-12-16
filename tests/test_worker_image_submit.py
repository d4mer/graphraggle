"""Worker-level IMG-08 tests (Plane GRAG-99): the flag decides everything.

With IMAGE_INGEST_ENABLED off the image runtime must never be touched and the submitted
payload must look exactly like the pre-IMG-08 suite already pins. With it on: the DOCX
image blocks sit at their body positions in the submitted text, counters (counts only)
ride on the row, a standalone .png becomes a one-block document, and an OCR service
that answers nothing leaves the row RETRYABLE (`image_services_unreachable`) instead of
quietly ingesting the document text-only.

Offline everywhere: the IMG-03 synthetic bundle supplies the documents (the venv has no
python-docx — the repo hand-builds OOXML, so the tests do too), and the LightRAG
client, the state store and the (OCR, VLM) runtime pair are fakes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import struct
import sys
import zlib
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

_REQUIRED_ENV = {
    "RAG_API_KEY": "1234",
    "LIGHTRAG_INTERNAL_API_KEY": "internal",
    "LIGHTRAG_BASE_URL": "http://example:9621",
    "SOURCE_DOCS_DIR": "/tmp/source_docs",
    "UPLOADS_DIR": "/tmp/uploads",
    "STATE_DB_PATH": "/tmp/state.db",
}
for _key, _value in _REQUIRED_ENV.items():
    os.environ.setdefault(_key, _value)

import app.worker as worker
from app.image_ocr import OcrResult
from app.image_vlm import VlmResult


def _run_async(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def png_bytes(size: int = 120) -> bytes:
    """A real, tiny grayscale PNG written by hand — no Pillow in the gateway image."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0)
    row = b"\x00" + bytes([128]) * size
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(row * size)) + chunk(b"IEND", b""))


class FakeOcr:
    def __init__(self, lines=("LEDGER 42-7",), fail_all=None):
        self.lines = list(lines)
        self.fail_all = fail_all
        self.shas: list[str] = []

    async def ocr_image(self, data, *, engine_id="e", version="v"):
        self.shas.append(hashlib.sha256(data).hexdigest())
        if self.fail_all:
            return OcrResult(status="failed", reason=self.fail_all)
        return OcrResult(status="ok",
                         lines=[{"text": line} for line in self.lines],
                         text="\n".join(self.lines), mean_confidence=0.95)


class FakeVlm:
    def __init__(self):
        self.calls = 0

    async def describe(self, image_data, ocr_text, *, ocr_mean_confidence=None):
        self.calls += 1
        return VlmResult(status="ok", description="A grey placeholder square.",
                         ocr_text_used=ocr_text)


class _FakeStateStore:
    def __init__(self) -> None:
        self.docs: dict[str, dict] = {}

    async def get_document_by_path(self, path: str):
        doc = self.docs.get(path)
        return dict(doc) if doc else None

    async def get_documents_by_sha256(self, sha256: str) -> list[dict]:
        return [dict(doc) for doc in self.docs.values() if doc.get("sha256") == sha256]

    async def update_document_state(self, path: str, **kwargs) -> None:
        self.docs.setdefault(path, {"path": path}).update(kwargs)

    async def upsert_document(self, **kwargs) -> None:
        self.docs.setdefault(kwargs["path"], {"path": kwargs["path"]}).update(kwargs)

    async def increment_retry(self, path: str) -> int:
        return 0


class Harness:
    def __init__(self, tmp_path: Path, ocr: FakeOcr | None = None):
        self.root = tmp_path
        self.src = self.root / "source_docs"
        self.uploads = self.root / "uploads"
        self.src.mkdir()
        self.uploads.mkdir()
        self.store = _FakeStateStore()
        self.client = _FakeClient()
        self.ocr = ocr or FakeOcr()
        self.vlm = FakeVlm()
        self._patcher = patch.multiple(
            worker.settings,
            source_docs_dir=str(self.src), uploads_dir=str(self.uploads),
            structure_chunking_enabled=True, worker_docx_extract_enabled=True,
            worker_docx_max_bytes=104_857_600, worker_docx_max_chars=0,
            image_ingest_enabled=True, image_vlm_min_ocr_lines=12,
            image_max_block_chars=0, image_max_images_per_run=0,
        )
        self._patcher.start()

    def teardown(self):
        self._patcher.stop()

    def submit(self, path: Path, *, runtime=True):
        patches = [
            patch.multiple(
                worker,
                get_document_by_path=self.store.get_document_by_path,
                get_documents_by_sha256=self.store.get_documents_by_sha256,
                update_document_state=self.store.update_document_state,
                upsert_document=self.store.upsert_document,
                increment_retry=self.store.increment_retry,
            ),
            patch.object(worker, "client", self.client),
        ]
        if runtime:
            patches.append(patch.object(worker, "_image_runtime",
                                        lambda: (self.ocr, self.vlm)))
        else:
            def _boom():
                raise AssertionError("image runtime must not run with the flag off")
            patches.append(patch.object(worker, "_image_runtime", _boom))
        started = [p for p in patches if True]
        for p in started:
            p.start()
        try:
            _run_async(worker.submit_file(
                path, "filesystem",
                hashlib.sha256(path.read_bytes()).hexdigest()))
        finally:
            for p in started:
                p.stop()

    def meta(self, path: Path) -> dict:
        raw = self.store.docs.get(str(path), {}).get("warnings_json") or "{}"
        block = json.loads(raw).get("worker")
        return block if isinstance(block, dict) else {}

    def payload(self) -> str:
        return self.client.post_json.await_args.args[1]["text"]


class _FakeClient:
    def __init__(self) -> None:
        self.post_json = AsyncMock(return_value={"track_id": "t-1", "status": "accepted"})
        self.post_file = AsyncMock(return_value={"track_id": "u-1", "status": "accepted"})


@pytest.fixture()
def harness(tmp_path):
    h = Harness(tmp_path)
    yield h
    h.teardown()


def _copy(image_bundle, rel: str, dest_dir: Path) -> Path:
    dest = dest_dir / Path(rel).name
    shutil.copyfile(image_bundle["root"] / rel, dest)
    return dest


# ── DOCX with positioned images ─────────────────────────────────────────────


def test_image_blocks_sit_at_their_body_positions(harness, image_bundle):
    path = _copy(image_bundle, "documents/status_memo.docx", harness.src)
    harness.submit(path)

    harness.client.post_file.assert_not_awaited()
    text = harness.payload()
    assert text.count("[Image") == 3
    assert text.count("LEDGER 42-7") == 3
    # the first image sits after the table? positions from the collector: 2, 3(table), 5
    table_at = text.index("[Table]")
    markers = [i for i in range(len(text)) if text.startswith("[Image", i)]
    assert len(markers) == 3
    assert markers[0] < table_at                       # block 2 precedes the table (3)
    assert table_at < markers[1]                       # the table image follows its rows
    meta = harness.meta(path)
    assert meta["structure_extract"] == "worker"
    ingest = meta["image_ingest"]
    assert ingest["found"] == 3 and ingest["read"] == 3 and ingest["blocks"] == 3
    assert harness.store.docs[str(path)]["status"] == "submitted"


def test_vlm_description_line_appears_below_the_ocr_lines(harness, image_bundle):
    path = _copy(image_bundle, "documents/status_memo.docx", harness.src)
    harness.submit(path)
    text = harness.payload()
    assert text.count("(image description, generated: A grey placeholder square.)") == 3
    assert harness.meta(path)["image_ingest"]["vlm_runs"] == 3


def test_image_only_docx_becomes_a_submitted_document(harness, image_bundle):
    path = _copy(image_bundle, "documents/picture_only.docx", harness.src)
    harness.submit(path)
    text = harness.payload()
    assert "[Image" in text and "LEDGER 42-7" in text
    assert harness.store.docs[str(path)]["status"] == "submitted"


def test_flag_off_never_touches_the_runtime_and_submits_plain_text(harness,
                                                                    image_bundle):
    path = _copy(image_bundle, "documents/status_memo.docx", harness.src)
    with patch.object(worker.settings, "image_ingest_enabled", False):
        harness.submit(path, runtime=False)

    text = harness.payload()
    assert "[Image" not in text
    assert "[Table]" in text                             # real text still extracted
    assert "image_ingest" not in harness.meta(path)
    assert harness.store.docs[str(path)]["status"] == "submitted"


def test_service_answering_nothing_leaves_the_row_retryable(harness, image_bundle):
    harness.ocr = FakeOcr(fail_all="unreachable")
    path = _copy(image_bundle, "documents/status_memo.docx", harness.src)
    harness.submit(path)

    row = harness.store.docs[str(path)]
    assert row["status"] == "failed"
    assert row["error_stage"] == "image_services"
    assert row["error_code"] == "image_services_unreachable"
    assert row["query_ready"] is False
    harness.client.post_json.assert_not_awaited()
    harness.client.post_file.assert_not_awaited()
    meta = harness.meta(path)
    assert meta["retryable"] is True
    assert meta["failure_class"] == "transient"
    assert meta["image_ingest"]["service_failures"] == 3


# ── standalone images ───────────────────────────────────────────────────────


def test_png_becomes_a_one_block_document(harness):
    png = harness.src / "beacon.png"
    png.write_bytes(png_bytes())
    harness.submit(png)

    harness.client.post_file.assert_not_awaited()
    text = harness.payload()
    # the one-block document is the whole body (a [Doc: ...] part header may precede it)
    assert "[Image]\nLEDGER 42-7" in text
    meta = harness.meta(png)
    assert meta["structure_extract_kind"] == "image"
    assert meta["image_ingest"]["found"] == 1


def test_flag_off_png_is_rejected_by_validation(harness):
    # the pre-flag behaviour, end to end: .png classifies unsupported, validation
    # rejects, nothing is uploaded and the image runtime is never constructed
    png = harness.src / "beacon.png"
    png.write_bytes(png_bytes())
    with patch.object(worker.settings, "image_ingest_enabled", False):
        harness.submit(png, runtime=False)
    harness.client.post_json.assert_not_awaited()
    harness.client.post_file.assert_not_awaited()
    row = harness.store.docs[str(png)]
    assert row["status"] == "rejected"
    assert row["validation_state"] == "reject"


def test_image_extensions_are_not_in_the_always_supported_set():
    assert not (worker.IMAGE_EXTENSIONS & worker.SUPPORTED)
    assert ".png" in worker.IMAGE_EXTENSIONS
