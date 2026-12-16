#!/usr/bin/env python3
"""Deterministic synthetic image fixture set for the image-ingest rows (Plane GRAG-94 / IMG-03).

Everything a later image row (collector, OCR client, VLM client, insertion, citations) needs to
test against, built from nothing but a seed: documents (PDF/DOCX/PPTX) with images at known
positions, standalone image files in four formats, one corrupt image, one oversized image, and a
ground-truth manifest (schema_version 1) with, per image: sha256, document, location,
document-order index, expected strings (exact), kind, size.

No corpus text, no committed binaries: the files are generated into an output directory (the
test suite builds them into a tmp dir once per session). Two runs with the same seed produce
byte-identical files (the self-tests assert it), which is why every randomness source is a
local random.Random(seed), Pillow saves are made with fixed options, OOXML zips are rewritten
with fixed timestamps, and the core properties of the deck are pinned.

Usage:  python scripts/make_synthetic_images.py --out DIR [--seed 20261216]

Libraries: Pillow only, plus python-pptx for the deck (both already pinned for the app). A
PDF with embedded images is written by this script itself (the same hand-built approach as
tests/test_document_extract.py, extended with image XObjects) — no reportlab, no new system
dependency.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import random
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

SEED = 20261216
SCHEMA_VERSION = 1

# Every drawn string in the set. A manifest entry lists the subset OCR is expected to find.
# Font: Pillow's built-in default (FreeType, same bytes on every host with the same Pillow).
def font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.load_default(size=size)

WHITE, BLACK, GREY = (255, 255, 255), (16, 16, 16), (112, 112, 112)
BLUE = (32, 86, 140)
RED = (168, 42, 42)
GREEN = (42, 122, 66)
YELLOW = (214, 170, 40)
PALETTE = [BLUE, RED, GREEN, YELLOW, (96, 64, 132)]

KINDS = ("screenshot", "flow_diagram", "chart", "slide", "scan", "decoration")


def _rng(seed: int = SEED) -> random.Random:
    return random.Random(seed)


def _text(draw: ImageDraw.ImageDraw, x: int, y: int, s: str, size: int = 16,
          fill=BLACK) -> None:
    draw.text((x, y), s, font=font(size), fill=fill)


def _menu_bar(draw: ImageDraw.ImageDraw, w: int, labels: list[str]) -> None:
    draw.rectangle([0, 0, w, 34], fill=(232, 232, 232))
    x = 12
    for label in labels:
        _text(draw, x, 8, label, 16)
        x += 24 + 10 * len(label)


def _grid(draw: ImageDraw.ImageDraw, x0: int, y0: int, col_w: int, row_h: int,
          rows: list[str], cols: list[list[str]]) -> None:
    for r, row in enumerate(cols):
        for c, cell in enumerate(row):
            draw.rectangle([x0 + c * col_w, y0 + r * row_h, x0 + (c + 1) * col_w,
                            y0 + (r + 1) * row_h], outline=GREY)
            _text(draw, x0 + c * col_w + 8, y0 + r * row_h + 8, cell, 15)
    _ = rows


def _arrow(draw: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int) -> None:
    draw.line([x0, y0, x1, y1], fill=BLACK, width=3)
    import math
    ang = math.atan2(y1 - y0, x1 - x0)
    for da in (2.6, -2.6):
        draw.line([x1, y1, x1 - 14 * math.cos(ang + da), y1 - 14 * math.sin(ang + da)],
                  fill=BLACK, width=3)


# --- image kinds -------------------------------------------------------------

def _noise(size: tuple[int, int], seed: int) -> Image.Image:
    """Deterministic uniform noise. NOT Image.effect_noise: that one draws from the
    process-global C rand() state, so a second build inside the same process differs."""
    rng = _rng(seed)
    data = rng.randbytes(size[0] * size[1])
    return Image.frombytes("L", size, data)


def image_screenshot_ledger() -> tuple[Image.Image, list[str]]:
    img = Image.new("RGB", (900, 600), WHITE)
    d = ImageDraw.Draw(img)
    _menu_bar(d, 900, ["FILE", "EDIT", "LEDGER", "HELP"])
    _text(d, 20, 52, "ACME MONTHLY LEDGER", 26)
    _text(d, 20, 92, "PERIOD SEPTEMBER", 16, GREY)
    _text(d, 20, 118, "STATUS POSTED", 16, GREEN)
    _grid(d, 20, 160, 210, 44, [], [
        ["ACCOUNT", "REGION", "AMOUNT"],
        ["4471-N", "NORTH", "38.250"],
        ["4472-S", "SOUTH", "21.400"],
        ["4473-E", "EAST", "47.900"],
    ])
    return img, ["ACME MONTHLY LEDGER", "PERIOD SEPTEMBER", "STATUS POSTED",
                 "4471-N", "38.250", "4473-E", "47.900"]


def image_diagram_orderflow() -> tuple[Image.Image, list[str]]:
    img = Image.new("RGB", (1200, 700), WHITE)
    d = ImageDraw.Draw(img)
    _text(d, 30, 20, "ORDER PIPELINE REV 7", 24)
    boxes = ["INTAKE", "VALIDATE", "FULFIL", "SHIP"]
    x = 60
    for i, label in enumerate(boxes):
        d.rectangle([x, 260, x + 200, 340], outline=BLACK, width=3)
        _text(d, x + 40, 288, label, 20)
        if i + 1 < len(boxes):
            _arrow(d, x + 200, 300, x + 260, 300)
        x += 260
    d.rectangle([320, 430, 560, 500], outline=RED, width=3)
    _text(d, 350, 456, "ESCALATE", 20, RED)
    _arrow(d, 520, 340, 470, 430)
    _text(d, 30, 640, "OWNER OPS LEAD", 18, GREY)
    return img, ["ORDER PIPELINE REV 7", "INTAKE", "VALIDATE", "FULFIL", "SHIP",
                 "ESCALATE", "OWNER OPS LEAD"]


def image_chart_throughput() -> tuple[Image.Image, list[str]]:
    img = Image.new("RGB", (1000, 640), WHITE)
    d = ImageDraw.Draw(img)
    _text(d, 30, 16, "REGIONAL THROUGHPUT", 24)
    _text(d, 30, 52, "UNITS PER DAY", 15, GREY)
    data = [("NORTH", 38), ("SOUTH", 21), ("EAST", 47), ("WEST", 12)]
    for i, (label, value) in enumerate(data):
        x = 90 + i * 210
        h = value * 8
        d.rectangle([x, 520 - h, x + 130, 520], fill=PALETTE[i])
        _text(d, x + 40, 530, label, 16)
        _text(d, x + 45, 505 - h, str(value), 18)
    d.line([60, 520, 950, 520], fill=BLACK, width=2)
    return img, ["REGIONAL THROUGHPUT", "UNITS PER DAY", "NORTH", "38", "SOUTH",
                 "21", "EAST", "47", "WEST", "12"]


def image_slide_summary() -> tuple[Image.Image, list[str]]:
    img = Image.new("RGB", (1600, 900), (246, 246, 250))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 1600, 120], fill=BLUE)
    _text(d, 60, 40, "H1 BUDGET REVIEW", 34, WHITE)
    for i, line in enumerate(["REVISION BASIS ACTUALS", "HEADCOUNT FLAT 2 PERCENT",
                              "CAPEX GATE PENDING", "NEXT CHECKPOINT NOVEMBER"]):
        d.ellipse([70, 260 + i * 90, 90, 280 + i * 90], fill=BLUE)
        _text(d, 120, 258 + i * 90, line, 26)
    _text(d, 60, 830, "SLIDE 12", 16, GREY)
    return img, ["H1 BUDGET REVIEW", "REVISION BASIS ACTUALS", "CAPEX GATE PENDING",
                 "NEXT CHECKPOINT NOVEMBER", "SLIDE 12"]


def image_scan_invoice() -> tuple[Image.Image, list[str]]:
    img = Image.new("L", (1200, 1600), (238,))
    d = ImageDraw.Draw(img)
    _text(d, 120, 140, "INVOICE 88231", 34, (30,))
    _text(d, 120, 220, "ORBIT CARGO LTD", 26, (40,))
    _text(d, 120, 300, "DUE 14 OCT", 22, (60,))
    _text(d, 120, 360, "TOTAL 9.760 EUR", 24, (30,))
    _text(d, 120, 430, "BANK TRANSFER ONLY", 20, (70,))
    for y in range(520, 1300, 46):
        d.line([120, y, 1080, y], fill=(190,), width=1)
    noise = _noise((1200, 1600), SEED + 11)
    img = Image.blend(img, noise, 0.10)
    img = img.rotate(3, expand=True, fillcolor=(228,))
    return img, ["INVOICE 88231", "ORBIT CARGO LTD", "DUE 14 OCT",
                 "TOTAL 9.760 EUR", "BANK TRANSFER ONLY"]


def image_logo() -> tuple[Image.Image, list[str]]:
    img = Image.new("RGB", (512, 400), WHITE)
    d = ImageDraw.Draw(img)
    d.polygon([(60, 320), (256, 60), (452, 320)], outline=BLUE, width=12)
    d.line([140, 240, 372, 240], fill=RED, width=10)
    _text(d, 176, 344, "ACME", 40, BLACK)
    return img, ["ACME"]


def image_icon_beacon() -> tuple[Image.Image, list[str]]:
    img = Image.new("RGBA", (400, 400), (255, 255, 255, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([80, 80, 320, 320], outline=BLUE, width=14)
    d.ellipse([170, 170, 230, 230], fill=RED)
    d.line([200, 20, 200, 70], fill=GREY, width=8)
    return img, []  # deliberately text-free decoration: no expected strings


# --- standalone variants (same kinds, different content, different formats) ---

def image_screenshot_bridge() -> tuple[Image.Image, list[str]]:
    img = Image.new("RGB", (1024, 640), WHITE)
    d = ImageDraw.Draw(img)
    _menu_bar(d, 1024, ["FILE", "VIEW", "CONFIG"])
    _text(d, 24, 56, "BRIDGE STATUS BOARD", 26)
    _text(d, 24, 100, "PORT 8080", 18)
    _text(d, 24, 132, "UPSTREAM ONLINE", 18, GREEN)
    _grid(d, 24, 180, 300, 44, [], [
        ["QUEUE", "DEPTH"],
        ["INTAKE", "3"],
        ["RETRY", "17"],
    ])
    return img, ["BRIDGE STATUS BOARD", "PORT 8080", "UPSTREAM ONLINE",
                 "INTAKE", "RETRY", "17"]


def image_diagram_cooling() -> tuple[Image.Image, list[str]]:
    img = Image.new("RGB", (1100, 750), WHITE)
    d = ImageDraw.Draw(img)
    _text(d, 30, 20, "COOLING LOOP SCHEMATIC", 24)
    for i, label in enumerate(["PUMP A", "HEAT EX", "RETURN"]):
        x = 90 + i * 320
        d.rectangle([x, 320, x + 220, 400], outline=BLACK, width=3)
        _text(d, x + 46, 350, label, 20)
        if i < 2:
            _arrow(d, x + 220, 360, x + 320, 360)
    _arrow(d, 930, 400, 200, 320)
    _text(d, 30, 700, "FLOW 62 LPM", 18, GREY)
    return img, ["COOLING LOOP SCHEMATIC", "PUMP A", "HEAT EX", "RETURN",
                 "FLOW 62 LPM"]


def image_chart_routes() -> tuple[Image.Image, list[str]]:
    img = Image.new("RGB", (820, 520), WHITE)
    d = ImageDraw.Draw(img)
    _text(d, 24, 14, "DELIVERY ROUTES LIVE", 22)
    data = [("ALPHA", 27), ("BRAVO", 9), ("DELTA", 33)]
    for i, (label, value) in enumerate(data):
        x = 70 + i * 230
        h = value * 9
        d.rectangle([x, 420 - h, x + 150, 420], fill=PALETTE[i])
        _text(d, x + 36, 430, label, 16)
        _text(d, x + 58, 406 - h, str(value), 17)
    return img, ["DELIVERY ROUTES LIVE", "ALPHA", "27", "DELTA", "33"]


def image_scan_waybill() -> tuple[Image.Image, list[str]]:
    img = Image.new("L", (1000, 1400), (234,))
    d = ImageDraw.Draw(img)
    _text(d, 100, 120, "WAYBILL 70114", 32, (28,))
    _text(d, 100, 200, "CARGO NORTH", 24, (44,))
    _text(d, 100, 268, "SEAL 5502", 22, (60,))
    _text(d, 100, 330, "WEIGH 1180 KG", 22, (40,))
    for y in range(430, 1200, 52):
        d.line([100, y, 900, y], fill=(196,), width=1)
    noise = _noise((1000, 1400), SEED + 12)
    img = Image.blend(img, noise, 0.12)
    img = img.rotate(-4, expand=True, fillcolor=(224,))
    return img, ["WAYBILL 70114", "CARGO NORTH", "SEAL 5502", "WEIGH 1180 KG"]


# --- builders: image files ----------------------------------------------------

PNG_KW = dict(compress_level=6)
JPG_KW = dict(quality=82, optimize=False, progressive=False, subsampling=0)


class Builder:
    """Builds the bundle under a root directory and assembles the manifest."""

    def __init__(self, root: Path, seed: int = SEED):
        self.root = root
        self.seed = seed
        self.rng = _rng(seed)
        self.manifest = {
            "schema_version": SCHEMA_VERSION,
            "seed": seed,
            "generator": "scripts/make_synthetic_images.py",
            "kind_vocabulary": list(KINDS),
            "location_vocabulary": ["page", "slide", "slide_layout", "paragraph",
                                    "table_cell", "group_shape"],
            "documents": {},
            "images": {},
        }
        self._img_cache: dict[str, tuple[Image.Image, list[str]]] = {}

    # -- image registry: each named image is built once, used everywhere --
    def image(self, name: str) -> tuple[str, Image.Image, list[str]]:
        """Return (kind, image, expected_strings) for a named synthetic image."""
        if name in self._img_cache:
            kind, img, strings = self._img_cache[name]
            return kind, img, strings
        builders = {
            "screenshot_ledger": ("screenshot", image_screenshot_ledger, "PNG", PNG_KW),
            "diagram_orderflow": ("flow_diagram", image_diagram_orderflow, "PNG", PNG_KW),
            "chart_throughput": ("chart", image_chart_throughput, "PNG", PNG_KW),
            "slide_summary": ("slide", image_slide_summary, "PNG", PNG_KW),
            "scan_invoice": ("scan", image_scan_invoice, "JPEG", JPG_KW),
            "logo_acme": ("decoration", image_logo, "PNG", PNG_KW),
            "icon_beacon": ("decoration", image_icon_beacon, "PNG", PNG_KW),
            "screenshot_bridge": ("screenshot", image_screenshot_bridge, "PNG", PNG_KW),
            "diagram_cooling": ("flow_diagram", image_diagram_cooling, "TIFF", {}),
            "chart_routes": ("chart", image_chart_routes, "WEBP", {"quality": 90}),
            "scan_waybill": ("scan", image_scan_waybill, "JPEG", JPG_KW),
        }
        kind, fn, fmt, kw = builders[name]
        img, strings = fn()
        ext = {"PNG": "png", "JPEG": "jpg", "TIFF": "tiff", "WEBP": "webp"}[fmt]
        mode = "RGB" if (img.mode == "RGBA" and fmt in ("JPEG", "TIFF", "WEBP")) else img.mode
        save_img = img.convert(mode) if img.mode != mode else img
        rel = f"images/{name}.{ext}"
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        save_img.save(path, fmt, **kw)
        entry = {
            "file": rel,
            "format": fmt,
            "kind": kind,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "bytes": path.stat().st_size,
            "width": save_img.width,
            "height": save_img.height,
            "expected_strings": strings,
            "placements": [],
        }
        self.manifest["images"][name] = entry
        self._img_cache[name] = (kind, img, strings)
        return kind, img, strings

    def jpeg_bytes(self, name: str) -> bytes:
        """The exact bytes embedded into hand-built PDFs (also written to embedded/)."""
        _, img, _ = self.image(name)
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "JPEG", **JPG_KW)
        return buf.getvalue()

    def png_bytes(self, name: str) -> bytes:
        _, img, _ = self.image(name)
        buf = io.BytesIO()
        img.save(buf, "PNG", **PNG_KW)
        return buf.getvalue()

    def raw_file_bytes(self, name: str) -> bytes:
        rel = self.manifest["images"][name]["file"]
        return (self.root / rel).read_bytes()

    def add_placement(self, image_name: str, document: str, location: dict,
                      order_index: int | None, embedded_file: str | None = None) -> None:
        placement = {"document": document, "location": location,
                     "document_order_index": order_index}
        if embedded_file:
            placement["embedded_file"] = embedded_file
            placement["embedded_sha256"] = hashlib.sha256(
                (self.root / embedded_file).read_bytes()).hexdigest()
        self.manifest["images"][image_name]["placements"].append(placement)

    def write_embedded(self, rel_name: str, data: bytes) -> str:
        rel = f"embedded/{rel_name}"
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return rel

    def add_document(self, name: str, **fields) -> None:
        self.manifest["documents"][name] = fields


# --- builders: DOCX (hand-zipped WordprocessingML with inline drawings) -------

WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"


def _docx_drawing(rid: str, docpr_id: int, name: str, w_emu: int, h_emu: int) -> str:
    return (
        '<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
        f'<wp:extent cx="{w_emu}" cy="{h_emu}"/><wp:effectExtent cx="0" cy="0" r="0" b="0"/>'
        f'<wp:docPr id="{docpr_id}" name="{name}"/>'
        '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        f'<pic:nvPicPr><pic:cNvPr id="{docpr_id}" name="{name}"/><pic:cNvPicPr/>'
        '</pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch>'
        '</pic:blipFill>'
        f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{w_emu}" cy="{h_emu}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        '</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')


def _px_emu(px: int) -> int:
    return px * 9525  # 96 dpi


def build_docx(path: Path, blocks: list[dict], media: dict[str, tuple[bytes, str]]) -> None:
    """blocks: [{"text": s} | {"image": name, "px": (w, h)}] in document order;
    a block may also be {"table": [[cell, ...], ...]} where a cell is text or
    {"image": name, "px": (w, h)}. media maps name -> (bytes, ext)."""
    body: list[str] = []
    rels: list[tuple[str, str]] = []
    rid_n = 100
    docpr_n = 1
    for block in blocks:
        if "text" in block:
            body.append('<w:p><w:r><w:t xml:space="preserve">%s</w:t></w:r></w:p>'
                        % _xml_escape(block["text"]))
        elif "image" in block:
            rid_n += 1
            docpr_n += 1
            rid = f"rId{rid_n}"
            name = block["image"]
            rels.append((rid, f"media/{name}.{media[name][1]}"))
            w, h = block["px"]
            body.append("<w:p>" + _docx_drawing(rid, docpr_n, name,
                                                _px_emu(w), _px_emu(h)) + "</w:p>")
        else:  # table
            rows = []
            for row in block["table"]:
                cells = []
                for cell in row:
                    if isinstance(cell, str):
                        cells.append('<w:tc><w:p><w:r><w:t xml:space="preserve">%s</w:t>'
                                     '</w:r></w:p></w:tc>' % _xml_escape(cell))
                    else:
                        rid_n += 1
                        docpr_n += 1
                        rid = f"rId{rid_n}"
                        name = cell["image"]
                        rels.append((rid, f"media/{name}.{media[name][1]}"))
                        w, h = cell["px"]
                        cells.append("<w:tc><w:p>" + _docx_drawing(
                            rid, docpr_n, name, _px_emu(w), _px_emu(h)) + "</w:p></w:tc>")
                rows.append("<w:tr>" + "".join(cells) + "</w:tr>")
            body.append('<w:tbl><w:tblPr><w:tblW w:type="auto" w:w="0"/></w:tblPr>'
                        + "".join(rows) + "</w:tbl>")
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document '
                'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/'
                'relationships" '
                f'xmlns:wp="{WP_NS}">'
                "<w:body>" + "".join(body) + "</w:body></w:document>")
    rel_items = ['<Relationship Id="rId1" Target="document.xml" Type="http://schemas.'
                 'openxmlformats.org/officeDocument/2006/relationships/document"/>']
    for rid, target in rels:
        rel_items.append(f'<Relationship Id="{rid}" Target="{target}" '
                         'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                         'relationships/image"/>')
    document_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                     '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
                     '2006/relationships">' + "".join(rel_items) + "</Relationships>")
    ext_overrides = "".join(
        f'<Default Extension="{ext}" ContentType="{ct}"/>' for ext, ct in
        {"png": "image/png", "jpg": "image/jpeg", "tiff": "image/tiff",
         "webp": "image/webp"}.items())
    content_types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                     '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
                     'content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.'
                     'openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="xml" ContentType="application/xml"/>'
                     + ext_overrides +
                     '<Override PartName="/word/document.xml" ContentType="application/'
                     'vnd.openxmlformats-officedocument.wordprocessingml.document.'
                     'main+xml"/></Types>')
    root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/'
                 '2006/relationships"><Relationship Id="rId1" Target="word/document.xml" '
                 'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                 'relationships/document"/></Relationships>')
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED) as archive:
        # fixed timestamps: two runs must produce identical bytes
        def put(name: str, data: str) -> None:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
        put("[Content_Types].xml", content_types)
        put("_rels/.rels", root_rels)
        put("word/document.xml", document)
        put("word/_rels/document.xml.rels", document_rels)
        for name, (data, ext) in media.items():
            info = zipfile.ZipInfo(f"word/media/{name}.{ext}", date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)


def _xml_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


# --- builders: PDF (hand-built bytes, pattern of tests/test_document_extract.py) ---

def _pdf_escape(text: str) -> str:
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def build_pdf(path: Path, pages: list[dict], images: dict[str, bytes]) -> None:
    """Write a real multi-page PDF: Helvetica text runs + JPEG image XObjects.

    Each page dict: {"text": [(x, y, size, s)], "images": [(name, x, y, w, h)]}.
    ``images`` maps a name to exact JPEG bytes (the same bytes the manifest records under
    embedded/). Object numbering is deterministic; pdftotext extracts the text.
    """
    page_count = len(pages)
    image_ids = {name: 3 + 2 * page_count + i for i, name in enumerate(sorted(images))}
    font_id = 3 + 2 * page_count + len(images)
    objects: list[str | bytes] = ["<< /Type /Catalog /Pages 2 0 R >>", ""]
    for index in range(page_count):
        page = pages[index]
        if page["images"]:
            xobjs = " ".join(f"/Im{i} {image_ids[name]} 0 R"
                             for i, (name, *_rest) in enumerate(page["images"]))
            res_x = f" /XObject << {xobjs} >>"
        else:
            res_x = ""
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                       f"/Contents {3 + page_count + index} 0 R "
                       f"/Resources << /Font << /F1 {font_id} 0 R >>{res_x} >> >>")
    for page in pages:
        lines = ["BT"]
        for (x, y, size, text) in page["text"]:
            lines.append(f"/F1 {size} Tf 1 0 0 1 {x} {y} Tm ({_pdf_escape(text)}) Tj")
        lines.append("ET")
        for i, (name, x, y, w, h) in enumerate(page["images"]):
            lines.append(f"q {w} 0 0 {h} {x} {y} cm /Im{i} Do Q")
        stream = "\n".join(lines).encode("latin-1")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode("latin-1")
                       + stream + b"\nendstream")
    for name in sorted(images):
        data = images[name]
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
        objects.append((f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} "
                        f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode "
                        f"/Length {len(data)} >>\nstream\n").encode("latin-1")
                       + data + b"\nendstream")
    objects.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
                   "/Encoding /WinAnsiEncoding >>")
    kids = " ".join(f"{3 + i} 0 R" for i in range(page_count))
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {page_count} >>"

    out = [b"%PDF-1.4\n"]
    position = len(out[0])
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(position)
        chunk = f"{number} 0 obj\n".encode("latin-1") + (
            body if isinstance(body, bytes) else body.encode("latin-1")) + b"\nendobj\n"
        out.append(chunk)
        position += len(chunk)
    out.append(f"xref\n0 {len(objects) + 1}\n".encode("latin-1"))
    out.append(b"0000000000 65535 f \n")
    out.extend(f"{offset:010d} 00000 n \n".encode("latin-1") for offset in offsets)
    out.append(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n"
               f"{position}\n%%EOF\n".encode("latin-1"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(out))


def build_report_pdf(self: Builder) -> None:
    """Multi-page report: text on every page, logo on every page, images on pages 2, 3, 5;
    page 3 carries two images."""
    doc = "documents/report_northwind.pdf"
    plan = [(1, []),
            (2, [("screenshot_ledger", 72, 420, 340, 227)]),
            (3, [("diagram_orderflow", 72, 470, 300, 175),
                 ("chart_throughput", 320, 120, 240, 154)]),
            (4, []),
            (5, [("slide_summary", 72, 380, 400, 225)]),
            (6, [])]
    pages = []
    order = 0
    for section, placed in plan:
        text = [(72, 740, 14, f"NORTHWIND REPORT SECTION {section} OF 6"),
                (72, 716, 10, f"PARAGRAPH ONE FOR SECTION {section}"),
                (72, 700, 10, "STEEL GRADE 2200 MESH FILTER")]
        page_images = [("logo_acme", 480, 730, 60, 47)]
        order += 1
        emb = self.write_embedded(f"report_northwind_p{section}_logo.jpg",
                                  self.jpeg_bytes("logo_acme"))
        self.add_placement("logo_acme", doc, {"page": section}, order, emb)
        for name, x, y, w, h in placed:
            page_images.append((name, x, y, w, h))
            order += 1
            emb = self.write_embedded(f"report_northwind_p{section}_{name}.jpg",
                                      self.jpeg_bytes(name))
            self.add_placement(name, doc, {"page": section}, order, emb)
        pages.append({"text": text, "images": page_images})
    images = {"logo_acme": self.jpeg_bytes("logo_acme")}
    for _, placed in plan:
        for name, *_rest in placed:
            images[name] = self.jpeg_bytes(name)
    build_pdf(self.root / doc, pages, images)
    self.add_document(doc, type="pdf", pages=6, text_layer=True,
                      expected_strings=[f"NORTHWIND REPORT SECTION {s} OF 6"
                                        for s in (1, 2, 3, 4, 5, 6)],
                      notes="logo repeated on every page; page 3 carries two images",
                      image_placements=sum(1 + len(p) for _, p in plan))


def build_scan_pdf(self: Builder) -> None:
    """One full-page scan image, no text operators at all: pdftotext finds nothing."""
    doc = "documents/scan_only.pdf"
    data = self.jpeg_bytes("scan_invoice")
    emb = self.write_embedded("scan_only_p1_full.jpg", data)
    self.add_placement("scan_invoice", doc, {"page": 1}, 1, emb)
    build_pdf(self.root / doc, [{"text": [], "images": [("_full", 0, 0, 612, 792)]}],
              {"_full": data})
    self.add_document(doc, type="pdf", pages=1, text_layer=False,
                      expected_strings=[], notes="no text layer at all",
                      image_placements=1)


# --- builders: DOCX documents --------------------------------------------------

def _media_entry(self: Builder, name: str) -> tuple[bytes, str]:
    self.image(name)  # ensure the standalone file exists and is registered
    rel = self.manifest["images"][name]["file"]
    ext = rel.rsplit(".", 1)[1]
    return (self.root / rel).read_bytes(), ext


def build_status_docx(self: Builder) -> None:
    """Body paragraphs with inline images plus a table whose cell (0, 2) holds an image."""
    doc = "documents/status_memo.docx"
    blocks = [
        {"text": "MEMORANDUM NORTHFIELD OPS 44"},
        {"text": "BOARD APPROVAL PENDING FOR Q4"},
        {"image": "icon_beacon", "px": (400, 400)},
        {"table": [["HISTORY", "REGION MIX", "NOTE"]]},  # cell (0, 2) gets an image below
        {"text": "SEE ATTACHED PIPELINE SKETCH"},
        {"image": "diagram_orderflow", "px": (600, 350)},
    ]
    blocks[3]["table"][0][2] = {"image": "chart_throughput", "px": (300, 192)}
    media = {}
    for name in ("icon_beacon", "chart_throughput", "diagram_orderflow"):
        media[name] = _media_entry(self, name)
    build_docx(self.root / doc, blocks, media)
    order = 0
    for name, location in (("icon_beacon", {"paragraph": 2}),
                           ("chart_throughput", {"table_cell": {"table": 0, "row": 0,
                                                                 "column": 2}}),
                           ("diagram_orderflow", {"paragraph": 5})):
        order += 1
        data, ext = media[name]
        emb = self.write_embedded(f"status_memo_{name}.{ext}", data)
        self.add_placement(name, doc, location, order, emb)
    self.add_document(doc, type="docx", paragraphs=6, tables=1, text_layer=True,
                      expected_strings=["MEMORANDUM NORTHFIELD OPS 44",
                                        "BOARD APPROVAL PENDING FOR Q4",
                                        "SEE ATTACHED PIPELINE SKETCH", "HISTORY"],
                      notes="image in body paragraph 2 and 5; table cell image at r0c2",
                      image_placements=3)


def build_picture_docx(self: Builder) -> None:
    """A DOCX whose only content is one inline picture: extract_docx_text raises
    docx_empty on it today, which is exactly what later rows must handle."""
    doc = "documents/picture_only.docx"
    blocks = [{"image": "screenshot_bridge", "px": (1024, 640)}]
    media = {"screenshot_bridge": _media_entry(self, "screenshot_bridge")}
    build_docx(self.root / doc, blocks, media)
    data, ext = media["screenshot_bridge"]
    emb = self.write_embedded(f"picture_only_screenshot_bridge.{ext}", data)
    self.add_placement("screenshot_bridge", doc, {"paragraph": 0}, 1, emb)
    self.add_document(doc, type="docx", paragraphs=1, tables=0, text_layer=False,
                      expected_strings=[], notes="image-only DOCX (docx_empty today)",
                      image_placements=1)


# --- builders: PPTX (python-pptx; layout logo via XML, deterministic zip) -----

def _stable_zip(data: bytes) -> bytes:
    """Rewrite an OOXML package with fixed entry timestamps (python-pptx stamps now())."""
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            info = zipfile.ZipInfo(item.filename, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            dst.writestr(info, src.read(item.filename))
    return out.getvalue()


_PIC_XML = (
    '<p:pic xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
    '<p:nvPicPr><p:cNvPr id="{shape_id}" name="{name}"/><p:cNvPicPr>'
    '<a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr>'
    '<p:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
    '<p:spPr><a:xfrm><a:off x="9300000" y="700000"/><a:ext cx="900000" cy="700000"/>'
    '</a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>')


def build_deck(self: Builder) -> None:
    """Deck: picture on a text slide, a picture-only slide, a picture inside a group
    shape, and the same logo injected into every slide layout (python-pptx has no
    layout add_picture API; the layout shape tree is XML-editable, which is what this uses).
    """
    from lxml import etree
    from pptx import Presentation
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.util import Emu

    doc = "documents/quarterly_deck.pptx"
    prs = Presentation()
    fixed = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    cp = prs.core_properties
    cp.created = cp.modified = fixed
    cp.author = cp.last_modified_by = "synthetic-generator"
    cp.title = "SYNTHETIC ONLY"
    cp.revision = 1

    def add_slide_picture(slide, name: str, x, y, cx, cy, left=None, top=None):
        data = self.png_bytes(name)
        pic = slide.shapes.add_picture(io.BytesIO(data), left or Emu(x), top or Emu(y),
                                       Emu(cx), Emu(cy))
        return pic

    s1 = prs.slides.add_slide(prs.slide_layouts[5])
    s1.shapes.title.text = "QUARTERLY OPERATIONS DECK"
    add_slide_picture(s1, "screenshot_ledger", 0, 1800000, 4000000, 2667000)
    s2 = prs.slides.add_slide(prs.slide_layouts[6])
    add_slide_picture(s2, "chart_throughput", Emu(300000), Emu(300000),
                      Emu(7000000), Emu(4480000))
    s3 = prs.slides.add_slide(prs.slide_layouts[6])
    group = s3.shapes.add_group_shape()
    group.left, group.top = Emu(600000), Emu(1200000)
    group.width, group.height = Emu(6000000), Emu(4000000)
    data = self.png_bytes("diagram_orderflow")
    group.shapes.add_picture(io.BytesIO(data), Emu(0), Emu(0), Emu(6000000), Emu(3500000))
    s4 = prs.slides.add_slide(prs.slide_layouts[1])
    s4.shapes.title.text = "CLOSING"
    s4.shapes.placeholders[1].text_frame.text = "ATTENTION CARRYOVER RISK"

    # Layout-level logo: one shared image part, injected into every layout's shape tree.
    logo_pic = add_slide_picture(s1, "logo_acme", 8500000, 100000, 800000, 625000)
    image_part = s1.part.related_part(logo_pic._element.blip_rId)
    logo_pic._element.getparent().remove(logo_pic._element)  # slide-1 helper shape removed
    for layout_index, layout in enumerate(prs.slide_layouts):
        rid = layout.part.relate_to(image_part, RT.IMAGE)
        xml = _PIC_XML.format(shape_id=900 + layout_index, name="layoutlogo", rid=rid)
        layout.shapes._spTree.append(etree.fromstring(xml))

    logo_emb = self.write_embedded("quarterly_deck_layout_logo.png",
                                   self.png_bytes("logo_acme"))
    orders = {"screenshot_ledger": 1, "chart_throughput": 2, "diagram_orderflow": 3}
    for slide_no, (name, extra) in enumerate(
            [("screenshot_ledger", {}), ("chart_throughput", {}),
             ("diagram_orderflow", {"group_shape": True})], start=1):
        loc = {"slide": slide_no}
        loc.update(extra)
        data = self.png_bytes(name)
        emb = self.write_embedded(f"quarterly_deck_s{slide_no}_{name}.png", data)
        self.add_placement(name, doc, loc, orders[name], emb)
    for layout_index in range(len(prs.slide_layouts)):
        self.add_placement("logo_acme", doc, {"slide_layout": layout_index}, None,
                           None)
        self.manifest["images"]["logo_acme"]["placements"][-1]["embedded_file"] = logo_emb
        self.manifest["images"]["logo_acme"]["placements"][-1]["embedded_sha256"] = \
            self.manifest["images"]["logo_acme"]["sha256"]

    buf = io.BytesIO()
    prs.save(buf)
    path = self.root / doc
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_stable_zip(buf.getvalue()))
    self.add_document(doc, type="pptx", slides=4, text_layer=True,
                      layouts_with_logo=len(prs.slide_layouts),
                      expected_strings=["QUARTERLY OPERATIONS DECK", "CLOSING",
                                        "ATTENTION CARRYOVER RISK"],
                      notes="slide 3 picture is inside a group shape; logo lives on every "
                            "slide layout; slide 2 is picture-only",
                      image_placements=3 + len(prs.slide_layouts))


# --- extras: standalone-only files, corrupt and oversized images --------------

def add_extras(self: Builder) -> None:
    for name in ("screenshot_bridge", "diagram_cooling", "chart_routes", "scan_waybill",
                 "icon_beacon"):
        self.image(name)  # ensures the standalone files exist even if unused elsewhere
    # corrupt: valid PNG bytes cut short (deterministic truncation point)
    good = io.BytesIO()
    plate = Image.new("RGB", (300, 300), WHITE)
    _text(ImageDraw.Draw(plate), 40, 140, "CORRUPT MARKER FRAME", 18)
    plate.save(good, "PNG", **PNG_KW)
    truncated = good.getvalue()[: len(good.getvalue()) * 45 // 100]
    rel = "images/corrupt_truncated.png"
    (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
    (self.root / rel).write_bytes(truncated)
    self.manifest["images"]["corrupt_truncated"] = {
        "file": rel, "format": "PNG", "kind": "screenshot", "corrupt": True,
        "sha256": hashlib.sha256(truncated).hexdigest(), "bytes": len(truncated),
        "width": 300, "height": 300,
        "expected_strings": ["CORRUPT MARKER FRAME"], "placements": [],
    }
    # oversized: far above any max-pixels setting a later row will define
    big = Image.new("RGB", (5200, 3900), (250, 248, 240))
    _text(ImageDraw.Draw(big), 2500, 1900, "OVERSIZED TEST PLATE MARKER 77", 30)
    rel = "images/oversize_plate.png"
    big.save(self.root / rel, "PNG", **PNG_KW)
    path = self.root / rel
    self.manifest["images"]["oversize_plate"] = {
        "file": rel, "format": "PNG", "kind": "screenshot", "oversized": True,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "bytes": path.stat().st_size,
        "width": 5200, "height": 3900, "pixels": 5200 * 3900,
        "expected_strings": ["OVERSIZED TEST PLATE MARKER 77"], "placements": [],
    }


# --- entry point ---------------------------------------------------------------

def build_bundle(root: Path, seed: int = SEED) -> dict:
    root = Path(root)
    bundle = Builder(root, seed)
    build_report_pdf(bundle)
    build_scan_pdf(bundle)
    build_status_docx(bundle)
    build_picture_docx(bundle)
    build_deck(bundle)
    add_extras(bundle)
    (root / "manifest.json").write_text(json.dumps(bundle.manifest, indent=2,
                                                   sort_keys=True) + "\n",
                                        encoding="utf-8")
    return bundle.manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    manifest = build_bundle(args.out, args.seed)
    print(json.dumps({
        "root": str(args.out),
        "documents": len(manifest["documents"]),
        "images": len(manifest["images"]),
        "placements": sum(len(entry["placements"]) for entry in
                          manifest["images"].values()),
    }, indent=2))


if __name__ == "__main__":
    main()
