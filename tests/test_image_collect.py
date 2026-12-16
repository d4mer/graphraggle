"""The IMG-04 image collector on the IMG-03 fixtures (Plane GRAG-95).

Every assertion here is a contract the insertion/OCR/citation rows (IMG-06..09) build on:
positions true to the fixture, furniture reported with a reason (never silently dropped),
limits flagged rather than raised, and byte-exact joins back to the manifest's embedded
files. Plus the page-aware PDF text contract, stated exactly.
"""

from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.image_collect import (
    DECORATION_LAYOUT,
    DECORATION_REPEAT,
    ImageCollectError,
    SKIP_CORRUPT,
    SKIP_MAX_IMAGES,
    SKIP_MAX_PIXELS,
    collect_images,
    collect_report,
    is_standalone_image,
)
from app.worker import SUPPORTED

import pytest


@pytest.fixture(scope="module")
def doc_refs(image_bundle) -> dict[str, list]:
    return {doc: collect_images(image_bundle["root"] / doc)
            for doc in image_bundle["manifest"]["documents"]}


# --- positions on the fixtures ----------------------------------------------------


def test_report_pdf_finds_every_image_on_its_page(image_bundle, doc_refs):
    refs = doc_refs["documents/report_northwind.pdf"]
    manifest = image_bundle["manifest"]
    by_page: dict[int, set[str]] = {}
    for placement_page in range(1, 7):
        by_page[placement_page] = set()
    for name, entry in manifest["images"].items():
        for placement in entry["placements"]:
            if placement["document"] == "documents/report_northwind.pdf":
                # PDFs embed re-encoded JPEG bytes: the join key is the placement's
                # embedded_sha256, not the standalone file's sha256
                by_page[placement["location"]["page"]].add(
                    placement.get("embedded_sha256", entry["sha256"]))
    got: dict[int, set[str]] = {}
    for ref in refs:
        got.setdefault(ref.page, set()).add(ref.sha256)
    assert got == {page: shas for page, shas in by_page.items()}
    assert [r.page for r in refs] == sorted(r.page for r in refs)   # document order
    assert [r.order_index for r in refs] == list(range(1, len(refs) + 1))


def test_embedded_bytes_join_to_the_manifest_by_sha256(image_bundle, doc_refs):
    manifest = image_bundle["manifest"]
    for document, refs in doc_refs.items():
        want = {p["embedded_sha256"]
                for entry in manifest["images"].values() for p in entry["placements"]
                if p["document"] == document and "embedded_sha256" in p
                and "slide_layout" not in p["location"]}
        got = {ref.sha256 for ref in refs}
        assert want <= got, document


def test_repeated_logo_is_decoration_with_a_reason_on_every_page(doc_refs):
    refs = [r for r in doc_refs["documents/report_northwind.pdf"]
            if r.decoration]
    assert len(refs) == 6
    assert {r.page for r in refs} == {1, 2, 3, 4, 5, 6}
    assert all(r.decoration_reason == DECORATION_REPEAT for r in refs)
    assert all(not r.skipped_reason for r in refs)      # furniture is reported, not skipped


def test_pptx_positions_include_groups_and_layout_furniture(doc_refs):
    refs = doc_refs["documents/quarterly_deck.pptx"]
    content = [r for r in refs if not r.decoration]
    assert [(r.slide, r.order_index) for r in content] == [(1, 1), (2, 2), (3, 3)]
    furniture = [r for r in refs if r.decoration]
    assert len(furniture) == 11                          # every default layout carries the logo
    assert all(r.decoration_reason == DECORATION_LAYOUT for r in furniture)
    assert all(r.slide is None and r.section_index is not None for r in furniture)
    # the slide-3 picture lives in a group shape: it is still found, still content
    assert any(r.slide == 3 for r in content)


def test_docx_paragraph_and_table_cell_positions(doc_refs):
    refs = doc_refs["documents/status_memo.docx"]
    assert [(r.section_index, r.in_table) for r in refs] == [(2, False), (3, True),
                                                              (5, False)]
    assert [r.order_index for r in refs] == [1, 2, 3]


def test_image_only_docx_returns_images_though_its_text_is_empty(image_bundle, doc_refs):
    from app.docx_extract import DocxExtractError, extract_docx_text

    doc = "documents/picture_only.docx"
    with pytest.raises(DocxExtractError):
        extract_docx_text(image_bundle["root"] / doc)
    refs = doc_refs[doc]
    assert len(refs) == 1 and refs[0].mime == "image/png"


# --- failure fixtures: flagged, never raised ---------------------------------------


def test_corrupt_and_oversized_images_are_flagged_not_raised(image_bundle):
    root = image_bundle["root"]
    corrupt = collect_images(root / "images/corrupt_truncated.png")[0]
    assert corrupt.skipped_reason == SKIP_CORRUPT
    big = collect_images(root / "images/oversize_plate.png")[0]
    assert big.skipped_reason == SKIP_MAX_PIXELS
    assert big.width == 5200 and big.pixels == 5200 * 3900


def test_limits_come_from_config_and_never_break_the_document(image_bundle):
    root = image_bundle["root"]
    tight = SimpleNamespace(image_max_pixels=1_000_000, image_max_per_document=2)
    refs = collect_images(root / "documents/report_northwind.pdf", config=tight)
    assert refs[0].skipped_reason is None and refs[1].skipped_reason is None
    skipped = [r.skipped_reason for r in refs[2:]]
    assert SKIP_MAX_PIXELS in skipped                      # the 1600x900 slide image
    assert all(s in (SKIP_MAX_IMAGES, SKIP_MAX_PIXELS) for s in skipped)


def test_a_bad_document_raises_only_when_the_document_itself_is_unreadable(tmp_path):
    broken = tmp_path / "broken.docx"
    broken.write_bytes(b"not a zip at all")
    with pytest.raises(ImageCollectError):
        collect_images(broken)
    with pytest.raises(ImageCollectError):
        collect_images(tmp_path / "notes.txt")     # unsupported type: caller decides


# --- lazy bytes, formats, standalone -------------------------------------------------


def test_lazy_readers_return_the_same_bytes_that_were_hashed(image_bundle, doc_refs):
    for document, refs in doc_refs.items():
        for ref in refs[:3]:
            data = ref.read_bytes()
            assert hashlib.sha256(data).hexdigest() == ref.sha256, (document, ref.page)


def test_standalone_formats_are_recognised_without_pillow(image_bundle):
    root = image_bundle["root"]
    expected = {"images/chart_routes.webp": ("image/webp", 820, 520),
                "images/diagram_cooling.tiff": ("image/tiff", 1100, 750),
                "images/scan_waybill.jpg": ("image/jpeg", None, None),
                "images/icon_beacon.png": ("image/png", 400, 400)}
    for rel, (mime, width, height) in expected.items():
        ref = collect_images(root / rel)[0]
        assert ref.mime == mime, rel
        if width:
            assert (ref.width, ref.height) == (width, height), rel
    jpeg = collect_images(root / "images/scan_waybill.jpg")[0]
    assert jpeg.width and jpeg.height              # SOF parsing finds the real size


def test_standalone_helper_covers_exactly_the_agreed_suffixes():
    for suffix in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"):
        assert is_standalone_image(Path(f"x{suffix}")), suffix
    assert not is_standalone_image(Path("x.pdf"))
    assert not is_standalone_image(Path("x.bmp"))


def test_the_worker_supported_set_is_untouched_by_this_row():
    # accepting standalone images is IMG-08's flagged decision, not this row's
    assert not ({".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"} & SUPPORTED)


# --- counts-only report ---------------------------------------------------------------


def test_collect_report_counts_and_nothing_else(image_bundle):
    report = collect_report(image_bundle["root"] / "documents/report_northwind.pdf")
    assert report["images_found"] == 10
    assert report["content_bearing"] == 4
    assert report["decoration"] == 6
    assert report["decoration_reasons"] == {DECORATION_REPEAT: 6}
    assert report["skipped"] == 0
    assert report["pages_or_slides_with_images"] == 6
    flat = json.dumps(report)
    assert "ACME" not in flat and "NORTHWIND" not in flat   # counts only, no content


# --- page-aware PDF text (the IMG-08 placement contract) -----------------------------


class PdfPages(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile

        from image_fixtures import load_generator

        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.manifest = load_generator().build_bundle(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def test_page_count_matches_and_join_is_exact(self):
        from app.pdf_extract import extract_pdf_pages, extract_pdf_text

        path = self.root / "documents/report_northwind.pdf"
        pages = extract_pdf_pages(path)
        self.assertEqual(len(pages), 6)
        # the contract, stated exactly: joining with the blank line the page break leaves
        # today reproduces extract_pdf_text BYTE FOR BYTE
        self.assertEqual("\n\n".join(pages), extract_pdf_text(path))
        for number, page in enumerate(pages, start=1):
            self.assertIn(f"NORTHWIND REPORT SECTION {number} OF 6", page)
        self.assertNotIn("SECTION 6", pages[0])       # no bleeding across pages

    def test_scan_without_text_layer_keeps_its_page_and_never_raises_pdf_empty(self):
        from app.pdf_extract import extract_pdf_pages

        pages = extract_pdf_pages(self.root / "documents/scan_only.pdf")
        self.assertEqual(pages, [""])                 # page 1 exists and is empty

    def test_per_page_row_reassembly_survives(self):
        from app.pdf_extract import extract_pdf_pages

        # the fixture pages carry positioned table-ish lines; per-page output must keep
        # every line of the page it belongs to (the join_wrapped_rows pipeline ran)
        pages = extract_pdf_pages(self.root / "documents/report_northwind.pdf")
        for page in pages:
            self.assertIn("STEEL GRADE 2200 MESH FILTER", page)

    def test_unknown_backend_is_rejected_like_the_text_route(self):
        from app.pdf_extract import PdfExtractError, extract_pdf_pages

        with self.assertRaises(PdfExtractError):
            extract_pdf_pages(self.root / "documents/report_northwind.pdf",
                              backend="magic")

    def test_pages_backend_selection_pypdf_reports_library_missing_here(self):
        from app.pdf_extract import PDF_LIB_MISSING, PdfExtractError, extract_pdf_pages

        try:
            import pypdf  # noqa: F401
            self.skipTest("pypdf is installed here; the missing-library path cannot run")
        except ImportError:
            pass
        with self.assertRaises(PdfExtractError) as raised:
            extract_pdf_pages(self.root / "documents/report_northwind.pdf",
                              backend="pypdf")
        self.assertEqual(raised.exception.error_code, PDF_LIB_MISSING)

