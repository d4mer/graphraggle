"""IMG-08 insertion: OCR/description blocks at the image's document position.

The claims here are the ones the operator rule and the chunker depend on: placement is
the collector's position (PDF page, PPTX slide before [Notes], DOCX body block), the
flag-off path stays byte-identical (no block is ever produced when nothing was read),
a failed image yields the honest `[Image ...: not read]` marker and never the document,
decoration contributes nothing, and when the reader service answered NOTHING for a
document the planner raises instead of letting it in text-only.

Fixtures are the IMG-03 synthetic bundle (tests/image_fixtures.py); every fake speaks
the real OcrResult/VlmResult shapes so a client change breaks here, not in production.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest

from app.docx_extract import DocxExtractError, extract_docx_text
from app.image_collect import STANDALONE_SUFFIXES, collect_images
from app.image_ingest import (
    IMAGE_EXTENSIONS,
    ImageServicesDown,
    ImageStats,
    PlannedBlock,
    RunBudget,
    docx_hook,
    pdf_text_with_images,
    plan_images,
    pptx_lines,
    standalone_image_text,
)
from app.image_ocr import OcrResult
from app.image_vlm import VlmResult
from app.pdf_extract import extract_pdf_text
from app.pptx_extract import extract_pptx_text
from app.validation import classify_file


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def cfg(**over):
    base = {"image_vlm_min_ocr_lines": 12, "image_max_block_chars": 0,
            "worker_pdf_text_backend": "auto"}
    base.update(over)
    return SimpleNamespace(**base)


class FakeOcr:
    """Answers per image sha256: lines -> ok result; reason -> failed result."""

    def __init__(self, lines_by_sha=None, fail_by_sha=None, fail_all=None):
        self.lines_by_sha = lines_by_sha or {}
        self.fail_by_sha = fail_by_sha or {}
        self.fail_all = fail_all
        self.calls: list[str] = []

    async def ocr_image(self, data, *, engine_id="e", version="v"):
        sha = hashlib.sha256(data).hexdigest()
        self.calls.append(sha)
        if self.fail_all:
            return OcrResult(status="failed", reason=self.fail_all)
        if sha in self.fail_by_sha:
            return OcrResult(status="failed", reason=self.fail_by_sha[sha])
        lines = self.lines_by_sha.get(sha, [f"ocr text of {sha[:8]}"])
        return OcrResult(status="ok", lines=[{"text": line} for line in lines],
                         text="\n".join(lines), mean_confidence=0.9)


class FakeVlm:
    def __init__(self, description="A labelled bar chart.",
                 number_drops=0, fail=False):
        self.description = description
        self.number_drops = number_drops
        self.fail = fail
        self.calls: list[tuple[str, str]] = []

    async def describe(self, image_data, ocr_text, *, ocr_mean_confidence=None):
        self.calls.append((hashlib.sha256(image_data).hexdigest(), ocr_text))
        if self.fail:
            return VlmResult(status="failed", reason="unreachable",
                             ocr_text_used=ocr_text)
        return VlmResult(status="ok", description=self.description,
                         ocr_text_used=ocr_text,
                         unsupported_number_sentences=self.number_drops)


def doc(bundle, name):
    return bundle["root"] / "documents" / name


def content_refs(path):
    return [r for r in collect_images(path)
            if not r.decoration and not r.skipped_reason]


# ── PDF: blocks after their own page's text ─────────────────────────────────


def test_pdf_blocks_follow_their_own_page_text(image_bundle):
    path = doc(image_bundle, "report_northwind.pdf")
    refs = content_refs(path)
    assert len(refs) == 4
    ocr = FakeOcr()
    stats = ImageStats()
    text = run(pdf_text_with_images(path, ocr_client=ocr, vlm_client=None,
                                    cfg=cfg(), stats=stats))
    assert text.count("[Image p.") == 4
    for ref in refs:
        marker = f"[Image p.{ref.page}]"
        # the marker sits after its page's text and before the next page's
        assert marker in text
    pages = text.split("[Image p.")
    assert len(pages) == 5                              # four interleavings
    assert stats.found == 10 and stats.decoration == 6 and stats.read == 4
    assert "[Image" not in text.replace("[Image p.", "")   # only page markers


def test_nothing_read_leaves_the_pdf_byte_identical(image_bundle):
    """The flag-ON byte-identity anchor: with every read silent the page-wise text is
    byte-for-byte what the normal extraction stores (IMG-04's join contract)."""
    path = doc(image_bundle, "report_northwind.pdf")
    refs = content_refs(path)
    silent = FakeOcr(lines_by_sha={r.sha256: [] for r in refs})
    text_silent = run(pdf_text_with_images(path, ocr_client=silent,
                                           vlm_client=None, cfg=cfg()))
    assert "[Image" not in text_silent
    assert text_silent == extract_pdf_text(path)


def test_pdf_block_sits_under_its_marker_after_its_page_text(image_bundle):
    path = doc(image_bundle, "report_northwind.pdf")
    from app.pdf_extract import extract_pdf_pages
    pages = extract_pdf_pages(path)
    refs = content_refs(path)
    page_of_first = sorted({r.page for r in refs})[0]
    sha_first = next(r.sha256 for r in refs if r.page == page_of_first)
    ocr = FakeOcr(lines_by_sha={sha_first: ["XYZMARK"]})
    text = run(pdf_text_with_images(path, ocr_client=ocr, vlm_client=None, cfg=cfg()))
    marker_at = text.index(f"[Image p.{page_of_first}]")
    assert 0 < text.index("XYZMARK") - marker_at < 200   # directly under its marker
    assert pages[page_of_first - 1].strip()[:40] in text[:marker_at]


def test_failed_image_gets_an_honest_marker_and_the_document_survives(image_bundle):
    path = doc(image_bundle, "report_northwind.pdf")
    refs = content_refs(path)
    bad = refs[0]
    ocr = FakeOcr(fail_by_sha={bad.sha256: "bad_image"})
    stats = ImageStats()
    text = run(pdf_text_with_images(path, ocr_client=ocr, vlm_client=None,
                                    cfg=cfg(), stats=stats))
    assert f"[Image p.{bad.page}: not read]" in text
    assert stats.failed == 1 and stats.read == len(refs) - 1
    assert text.count("not read") == 1


def test_service_down_for_every_image_raises_instead_of_text_only(image_bundle):
    path = doc(image_bundle, "report_northwind.pdf")
    stats = ImageStats()
    with pytest.raises(ImageServicesDown):
        run(pdf_text_with_images(path, ocr_client=FakeOcr(fail_all="unreachable"),
                                 vlm_client=None, cfg=cfg(), stats=stats))
    assert stats.service_failures == 4 and stats.read == 0
    assert stats.failed == 0                             # no markers for service gaps


def test_partial_service_failure_ingests_without_markers_for_the_gaps(image_bundle):
    path = doc(image_bundle, "report_northwind.pdf")
    refs = content_refs(path)
    ocr = FakeOcr(fail_by_sha={refs[1].sha256: "timeout"})
    stats = ImageStats()
    text = run(pdf_text_with_images(path, ocr_client=ocr, vlm_client=None,
                                    cfg=cfg(), stats=stats))
    assert "not read" not in text
    assert stats.service_failures == 1 and stats.read == len(refs) - 1
    assert text.count("[Image p.") == len(refs) - 1


# ── VLM decision rule ───────────────────────────────────────────────────────


def test_vlm_only_for_images_with_few_ocr_lines(image_bundle):
    path = doc(image_bundle, "report_northwind.pdf")
    refs = content_refs(path)
    chatty = {r.sha256: [f"line {i}" for i in range(12)] for r in refs[2:]}
    quiet = {r.sha256: ["Q3 42 units"] for r in refs[:2]}
    ocr = FakeOcr(lines_by_sha={**chatty, **quiet})
    vlm = FakeVlm()
    stats = ImageStats()
    text = run(pdf_text_with_images(path, ocr_client=ocr, vlm_client=vlm,
                                    cfg=cfg(image_vlm_min_ocr_lines=12), stats=stats))
    assert {sha for sha, _ in vlm.calls} == {r.sha256 for r in refs[:2]}
    assert stats.vlm_runs == 2 and stats.vlm_skipped == 2
    assert stats.number_drops == 0
    assert text.count("(image description, generated: A labelled bar chart.)") == 2


def test_vlm_failure_never_loses_the_ocr_text(image_bundle):
    path = doc(image_bundle, "report_northwind.pdf")
    refs = content_refs(path)
    ocr = FakeOcr(lines_by_sha={r.sha256: ["ONLY OCR"] for r in refs})
    stats = ImageStats()
    text = run(pdf_text_with_images(path, ocr_client=ocr,
                                    vlm_client=FakeVlm(fail=True),
                                    cfg=cfg(image_vlm_min_ocr_lines=12), stats=stats))
    assert stats.vlm_failures == len(refs) and stats.vlm_runs == 0
    assert "generated:" not in text
    assert text.count("ONLY OCR") == len(refs)


# ── DOCX: the collector's body index is the insertion point ─────────────────


def test_docx_markers_land_at_their_body_positions(image_bundle):
    path = doc(image_bundle, "status_memo.docx")
    refs = collect_images(path)
    assert [(r.section_index, r.in_table) for r in refs] == [(2, False), (3, True),
                                                              (5, False)]
    ocr = FakeOcr(lines_by_sha={r.sha256: [f"IMG-{r.section_index}"] for r in refs})
    stats = ImageStats()
    blocks = run(plan_images(path, ocr_client=ocr, vlm_client=None, cfg=cfg(),
                             stats=stats))
    assert [(b.kind, b.key) for b in blocks] == [("docx", 2), ("docx", 3),
                                                  ("docx", 5)]
    text = extract_docx_text(path, image_hook=docx_hook(blocks, stats, cfg()))
    assert text.count("[Image") == 3
    for ref in refs:
        marker_at = text.index(f"IMG-{ref.section_index}")
        table_at = text.index("[Table]")
        rows_end = text.index("|", table_at)            # first pipe row exists
        if ref.in_table:
            # after the table started, never inside a pipe row
            assert marker_at > table_at
            between = text[table_at:marker_at]
            assert between.count("\n|") >= 1 and not text[marker_at - 1] == "|"
        else:
            assert marker_at > table_at or ref.section_index < 3


def test_image_only_docx_becomes_a_document_with_its_image_text(image_bundle):
    path = doc(image_bundle, "picture_only.docx")
    with pytest.raises(DocxExtractError):
        extract_docx_text(path)
    refs = collect_images(path)
    ocr = FakeOcr(lines_by_sha={refs[0].sha256: ["SIGNAL 88"]})
    stats = ImageStats()
    blocks = run(plan_images(path, ocr_client=ocr, vlm_client=None, cfg=cfg(),
                             stats=stats))
    text = extract_docx_text(path, image_hook=docx_hook(blocks, stats, cfg()))
    assert "[Image" in text and "SIGNAL 88" in text


def test_docx_hook_names_the_section_heading_it_sits_under():
    stats = ImageStats()
    blocks = [PlannedBlock("docx", 1, ocr_lines=["line"])]
    hook = docx_hook(blocks, stats, cfg())
    lines = hook(1, ["## Goals", "some paragraph"])
    assert lines == ['[Image under "Goals"]', "line"]
    hook2 = docx_hook(blocks, stats, cfg())
    assert hook2(1, ["no heading here"]) == ["[Image]", "line"]
    assert hook(99, ["## Elsewhere"]) == []


def test_pptx_blocks_sit_before_the_notes(image_bundle):
    deck = doc(image_bundle, "quarterly_deck.pptx")
    refs = [r for r in collect_images(deck) if not r.decoration]
    assert [r.slide for r in refs] == [1, 2, 3]
    ocr = FakeOcr(lines_by_sha={r.sha256: [f"SLIDE-{r.slide} DATA"] for r in refs})
    stats = ImageStats()
    blocks = run(plan_images(deck, ocr_client=ocr, vlm_client=None, cfg=cfg(),
                             stats=stats))
    assert [(b.kind, b.key) for b in blocks] == [("pptx", 1), ("pptx", 2),
                                                  ("pptx", 3)]
    plain = extract_pptx_text(deck)
    with_images = extract_pptx_text(deck, image_lines=pptx_lines(blocks, stats, cfg()))
    assert "[Image" not in plain                        # flag-off shape untouched
    for slide in (1, 2, 3):
        assert f"[Image slide {slide}]" in with_images
        assert f"SLIDE-{slide} DATA" in with_images
    head = with_images.index("## Slide")
    assert head < with_images.index("[Image slide 1]")  # after the slide heading


def test_pptx_image_lines_come_after_the_body_and_before_notes(tmp_path):
    from pptx import Presentation
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Q1"
    slide.placeholders[1].text = "Body line."
    slide.notes_slide.notes_text_frame.text = "Speaker note."
    path = tmp_path / "d.pptx"
    prs.save(str(path))
    text = extract_pptx_text(path, image_lines={1: ["[Image slide 1]", "OCR LINE"]})
    assert text.index("Body line.") < text.index("[Image slide 1]")
    assert text.index("[Image slide 1]") < text.index("[Notes]")
    assert "OCR LINE" in text
    assert "[Image" not in extract_pptx_text(path)       # without lines: byte-identical


# ── block format, truncation, budgets ───────────────────────────────────────


def test_empty_reads_produce_no_block_and_no_noise(image_bundle):
    path = doc(image_bundle, "report_northwind.pdf")
    refs = content_refs(path)
    silent = FakeOcr(lines_by_sha={r.sha256: [] for r in refs})
    stats = ImageStats()
    blocks = run(plan_images(path, ocr_client=silent, vlm_client=None, cfg=cfg(),
                             stats=stats))
    assert blocks == []
    assert stats.read == 4 and stats.empty == 4 and stats.blocks == 0


def test_truncation_cuts_the_tail_and_is_counted():
    block = PlannedBlock("pdf", 3, ocr_lines=[f"line {i} of verbose text"
                                              for i in range(60)])
    lines, truncated = block.render(None, max_chars=200)
    assert truncated and lines[-1] == "[truncated]"
    assert len("\n".join(lines)) <= 200 + len("[truncated]") + 1
    assert lines[0] == "[Image p.3]"                     # the marker never disappears
    full, truncated = block.render(None, 0)
    assert not truncated and len(full) == 61


def test_run_budget_is_shared_across_documents(image_bundle):
    pdf = doc(image_bundle, "report_northwind.pdf")
    docx = doc(image_bundle, "status_memo.docx")
    budget = RunBudget(1)
    stats1 = ImageStats()
    run(plan_images(pdf, ocr_client=FakeOcr(), vlm_client=None, cfg=cfg(),
                    budget=budget, stats=stats1))
    assert len(stats1.as_dict()) and stats1.budget_skipped == 3
    ocr2 = FakeOcr()
    stats2 = ImageStats()
    run(plan_images(docx, ocr_client=ocr2, vlm_client=None, cfg=cfg(),
                    budget=budget, stats=stats2))
    assert ocr2.calls == [] and stats2.budget_skipped == 3
    unlimited = RunBudget(None)
    stats3 = ImageStats()
    run(plan_images(docx, ocr_client=FakeOcr(), vlm_client=None, cfg=cfg(),
                    budget=unlimited, stats=stats3))
    assert stats3.budget_skipped == 0


def test_corrupt_images_get_a_marker_limit_skips_stay_quiet(monkeypatch):
    from pathlib import Path as _Path

    from app import image_ingest

    def fake_ref(reason, sha):
        return SimpleNamespace(source_type="pdf", page=2, slide=None,
                               section_index=None, decoration=False,
                               skipped_reason=reason, sha256=sha,
                               read_bytes=lambda: b"x")

    monkeypatch.setattr(image_ingest, "collect_images",
                        lambda path, config=None: [fake_ref("corrupt", "a"),
                                                   fake_ref("max_pixels", "b")])
    ocr = FakeOcr()
    stats = ImageStats()
    blocks = run(plan_images(_Path("unused.pdf"), ocr_client=ocr, vlm_client=None,
                             cfg=cfg(), stats=stats))
    assert [(b.key, b.failed) for b in blocks] == [(2, True)]   # corrupt only
    assert stats.collector_skipped == 2
    assert ocr.calls == []                                       # never read skipped


# ── standalone images ───────────────────────────────────────────────────────


def test_standalone_image_is_a_one_block_document(image_bundle):
    path = image_bundle["root"] / "images" / "icon_beacon.png"
    ref = collect_images(path)[0]
    ocr = FakeOcr(lines_by_sha={ref.sha256: ["BEACON 9"]})
    stats = ImageStats()
    text = run(standalone_image_text(path, ocr_client=ocr, vlm_client=None,
                                     cfg=cfg(), stats=stats))
    assert text == "[Image]\nBEACON 9"
    assert stats.found == 1 and stats.read == 1


def test_standalone_extensions_match_the_collectors_own_list():
    assert IMAGE_EXTENSIONS == frozenset(STANDALONE_SUFFIXES)


def test_classification_follows_the_flag():
    from unittest.mock import patch

    from app.validation import _SETTINGS   # the exact binding validation reads
    with patch.object(_SETTINGS, "image_ingest_enabled", False):
        assert classify_file("diagram.png") == "unsupported"
        assert classify_file("diagram.bmp") == "unsupported"
    with patch.object(_SETTINGS, "image_ingest_enabled", True):
        assert classify_file("diagram.png") == "binary_office"
        assert classify_file("photo.jpeg") == "binary_office"
        assert classify_file("diagram.bmp") == "unsupported"


# ── counters ────────────────────────────────────────────────────────────────


def test_stats_are_counts_only_and_round_trip_as_json():
    stats = ImageStats(found=10, decoration=6, read=4, vlm_runs=1,
                       number_drops=2, ocr_cache_hits=3)
    blob = json.dumps({"image_ingest": stats.as_dict()})
    parsed = json.loads(blob)["image_ingest"]
    assert parsed["found"] == 10 and parsed["ocr_cache_hits"] == 3
    assert parsed["number_drops"] == 2
    for value in parsed.values():
        assert not isinstance(value, str)                 # counts only, never text
