"""Self-tests for the synthetic image fixture set (Plane GRAG-94 / IMG-03).

These do not test product code: they pin the CONTRACT every later image row (collector,
OCR client, VLM client, insertion, citations) builds on — the generator is deterministic,
the manifest describes the files exactly, the documents are real enough for the same
libraries the extractors use, and the failure fixtures fail the way they claim to.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image, UnidentifiedImageError

from image_fixtures import bundle_tree, load_generator

IMAGE_NAMES_HAVE_NO_TEXT = {"icon_beacon"}  # deliberately text-free decoration


@pytest.fixture(scope="session")
def root(image_bundle) -> Path:
    return image_bundle["root"]


@pytest.fixture(scope="session")
def manifest(image_bundle) -> dict:
    return image_bundle["manifest"]


def test_two_runs_are_byte_identical(tmp_path: Path):
    first, second = tmp_path / "a", tmp_path / "b"
    generator = load_generator()
    generator.build_bundle(first)
    generator.build_bundle(second)
    assert bundle_tree(first) == bundle_tree(second)


def test_manifest_is_valid_json_on_disk(manifest: dict, root: Path):
    on_disk = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    assert on_disk == manifest
    assert manifest["schema_version"] == 1


def test_no_absolute_paths_anywhere_in_the_manifest(manifest: dict, root: Path):
    text = (root / "manifest.json").read_text(encoding="utf-8")
    assert str(root) not in text


def test_image_entries_match_the_files_on_disk(manifest: dict, root: Path):
    for name, entry in manifest["images"].items():
        path = root / entry["file"]
        assert path.is_file(), name
        assert entry["sha256"] == bundle_tree(root)[entry["file"]], name
        assert entry["bytes"] == path.stat().st_size, name
        if entry.get("corrupt"):
            continue
        with Image.open(path) as image:
            assert (image.width, image.height) == (entry["width"], entry["height"]), name


def test_every_kind_in_the_vocabulary_appears(manifest: dict):
    kinds = {entry["kind"] for entry in manifest["images"].values()}
    assert kinds == set(manifest["kind_vocabulary"])


def test_expected_strings_are_exact_and_nonempty_except_the_icon(manifest: dict):
    for name, entry in manifest["images"].items():
        if name in IMAGE_NAMES_HAVE_NO_TEXT:
            assert entry["expected_strings"] == [], name
        else:
            assert entry["expected_strings"], name
        for s in entry["expected_strings"]:
            assert s == s.strip() and s


def test_embedded_files_match_their_placements(manifest: dict, root: Path):
    checked = 0
    for entry in manifest["images"].values():
        for placement in entry["placements"]:
            if "embedded_file" not in placement:
                continue
            data = (root / placement["embedded_file"]).read_bytes()
            import hashlib
            assert hashlib.sha256(data).hexdigest() == placement["embedded_sha256"]
            checked += 1
    assert checked >= 20  # the whole point: extractions must join back by sha256


def test_placements_reference_manifest_documents(manifest: dict):
    for name, entry in manifest["images"].items():
        for placement in entry["placements"]:
            assert placement["document"] in manifest["documents"], name


def test_document_order_indexes_are_unique_and_complete_per_document(manifest: dict):
    by_document: dict[str, list[int]] = {}
    for entry in manifest["images"].values():
        for placement in entry["placements"]:
            index = placement["document_order_index"]
            if index is not None:
                by_document.setdefault(placement["document"], []).append(index)
    for document, indexes in by_document.items():
        declared = manifest["documents"][document]["image_placements"]
        flow_indexes = [i for i in indexes]
        assert sorted(flow_indexes) == list(range(1, len(flow_indexes) + 1)), document
        assert len(flow_indexes) <= declared, document


def test_report_pdf_text_is_extractable_by_poppler(manifest: dict, root: Path):
    from app.pdf_extract import pdftotext_available

    if not pdftotext_available():
        pytest.skip("poppler's pdftotext is not installed here")
    doc = "documents/report_northwind.pdf"
    out = subprocess.run(["pdftotext", "-layout", str(root / doc), "-"],
                         capture_output=True, text=True, check=True).stdout
    for expected in manifest["documents"][doc]["expected_strings"]:
        assert expected in out
    # the repeated logo is on all six pages, and page 3 carries two images
    pages = {p["location"]["page"] for p in
             manifest["images"]["logo_acme"]["placements"]
             if p["document"] == doc}
    assert pages == {1, 2, 3, 4, 5, 6}
    page_three = [p for p in
                  (q for name in ("diagram_orderflow", "chart_throughput")
                   for q in manifest["images"][name]["placements"])
                  if p["document"] == doc and p["location"] == {"page": 3}]
    assert len(page_three) == 2


def test_scan_only_pdf_has_no_text_layer(manifest: dict, root: Path):
    from app.pdf_extract import pdftotext_available

    if not pdftotext_available():
        pytest.skip("poppler's pdftotext is not installed here")
    out = subprocess.run(
        ["pdftotext", str(root / "documents/scan_only.pdf"), "-"],
        capture_output=True, text=True, check=True).stdout
    assert out.strip() == ""


def test_status_memo_docx_opens_with_the_docx_extractor(manifest: dict, root: Path):
    from app.docx_extract import extract_docx_text

    doc = "documents/status_memo.docx"
    text = extract_docx_text(root / doc)
    for expected in manifest["documents"][doc]["expected_strings"]:
        assert expected in text
    cell = next(p for p in manifest["images"]["chart_throughput"]["placements"]
                if p["document"] == doc)
    assert cell["location"] == {"table_cell": {"table": 0, "row": 0, "column": 2}}


def test_picture_only_docx_raises_docx_empty_like_the_extractor_claims(root: Path):
    from app.docx_extract import DOCX_EMPTY, DocxExtractError, extract_docx_text

    with pytest.raises(DocxExtractError) as raised:
        extract_docx_text(root / "documents/picture_only.docx")
    assert getattr(raised.value, "code", DOCX_EMPTY) == DOCX_EMPTY


def test_deck_carries_pictures_in_slides_groups_and_layouts(manifest: dict, root: Path):
    from pptx import Presentation

    from app.pptx_extract import extract_pptx_text

    doc = "documents/quarterly_deck.pptx"
    text = extract_pptx_text(root / doc)
    for expected in manifest["documents"][doc]["expected_strings"]:
        assert expected in text
    prs = Presentation(root / doc)
    assert len(prs.slides) == manifest["documents"][doc]["slides"]
    pictures_on_layouts = sum(1 for layout in prs.slide_layouts
                              for shape in layout.shapes
                              if shape.shape_type == 13)
    assert pictures_on_layouts == manifest["documents"][doc]["layouts_with_logo"]
    group = next(s for s in prs.slides[2].shapes if s.shape_type == 6)
    assert any(s.shape_type == 13 for s in group.shapes)
    slide_two_pictures = [s for s in prs.slides[1].shapes if s.shape_type == 13]
    assert len(slide_two_pictures) == 1  # the picture-only slide


def test_standalone_formats_are_all_actually_that_format(manifest: dict, root: Path):
    wanted = {"PNG", "JPEG", "TIFF", "WEBP"}
    seen = set()
    for entry in manifest["images"].values():
        with Image.open(root / entry["file"]) as image:
            if entry.get("corrupt"):
                continue
            assert image.format == entry["format"], entry["file"]
            seen.add(entry["format"])
    assert wanted <= seen


def test_corrupt_image_fails_to_load_and_oversized_one_is_really_oversized(
        manifest: dict, root: Path):
    corrupt = manifest["images"]["corrupt_truncated"]
    assert corrupt["corrupt"] is True
    with pytest.raises((OSError, UnidentifiedImageError)):
        with Image.open(root / corrupt["file"]) as image:
            image.load()
    big = manifest["images"]["oversize_plate"]
    assert big["oversized"] is True
    with Image.open(root / big["file"]) as image:
        assert image.width * image.height == big["pixels"]
    assert big["pixels"] > 12_000_000  # far above any plausible max-pixels setting


def test_standalone_images_have_no_placements_and_documented_ones_do(manifest: dict):
    standalone = [name for name, entry in manifest["images"].items()
                  if not entry["placements"]]
    assert {"diagram_cooling", "chart_routes", "scan_waybill", "corrupt_truncated",
            "oversize_plate"} <= set(standalone)
    for name in ("screenshot_ledger", "logo_acme", "chart_throughput",
                 "diagram_orderflow", "slide_summary", "scan_invoice",
                 "screenshot_bridge", "icon_beacon"):
        assert manifest["images"][name]["placements"], name


def test_every_document_in_the_manifest_exists(manifest: dict, root: Path):
    assert manifest["documents"]
    for rel, entry in manifest["documents"].items():
        assert (root / rel).is_file(), rel
        assert entry["type"] in {"pdf", "docx", "pptx"}
