"""Image collector for the image-ingest rows (Plane GRAG-95 / IMG-04).

``collect_images(path, config=...)`` answers one question and nothing else: WHICH images a
document holds, WHERE each one sits, and whether it is content or furniture. It never reads
image content into text, never touches the network or a model, and never mutates the
document. The insertion row (IMG-08) consumes ``ImageRef``; the OCR/VLM rows consume the
lazily-read bytes. Nothing here is wired into the worker yet: importing this module changes
no behaviour, which is what "flag off == byte-identical" means for this row.

Backends (choice and why, per the brief):
- PDF images: poppler's ``pdfimages`` — poppler-utils is already in the worker image and is
  the default PDF TEXT backend (``pdf_extract.py``), so this adds NO dependency; ``-j``
  copies embedded JPEG streams byte-for-byte (verified: sha256 of the extracted file equals
  the sha256 recorded in the IMG-03 manifest), and page numbers come straight from ``-p``.
  pypdf was rejected for this job because it is optional at install time here (the dev
  environment does not have it, so tests could not prove the primary path).
- DOCX: stdlib ZIP + ElementTree, the same trade as ``extract_docx_with_stdlib`` — works
  without python-docx; block iteration mirrors ``_iter_blocks`` (direct body children in
  document order) so ``section_index`` matches what the text extractor walks.
- PPTX: python-pptx (already a hard dependency) walking shapes in ``_reading_order`` —
  literally importing it — so image order matches the text extractor's reading order,
  recursing into group shapes.
- Dimensions and format: read from the image HEADER by this module (PNG/JPEG/GIF/BMP/
  WEBP/TIFF), no Pillow dependency added to the gateway/worker images; when the header
  cannot be read the image is flagged ``skipped_reason="corrupt"``, never raised.

Every limit yields a flagged ``ImageRef`` with ``skipped_reason``, never an exception:
a corrupt image, an oversized one, or a 1000-image PDF must not fail the document.
"""

from __future__ import annotations

import hashlib
import io
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

PDF_SOURCE = "pdf"
DOCX_SOURCE = "docx"
PPTX_SOURCE = "pptx"
IMAGE_SOURCE = "image"

STANDALONE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}

DECORATION_SMALL = "small"
DECORATION_ASPECT = "aspect_ratio"
DECORATION_REPEAT = "repeated_logo"
DECORATION_LAYOUT = "layout_or_master"

SKIP_MAX_IMAGES = "max_images_per_document"
SKIP_MAX_PIXELS = "max_pixels"
SKIP_MAX_BYTES = "max_image_bytes"
SKIP_CORRUPT = "corrupt"

# Defaults; each is overridable through settings (aliases IMAGE_*) or an explicit config.
DEFAULT_MIN_SIDE = 100                 # anything smaller is furniture
DEFAULT_MAX_ASPECT_RATIO = 10.0        # banner strips and hairline rules are furniture
DEFAULT_LOGO_MIN_PLACEMENTS = 3        # same sha on >= 3 distinct pages/slices = a logo
DEFAULT_MAX_IMAGES_PER_DOCUMENT = 200
DEFAULT_MAX_PIXELS = 16_000_000        # the IMG-03 oversized fixture (20.3 MP) must exceed
DEFAULT_MAX_IMAGE_BYTES = 25_000_000

# The PDF text/limits errors stay in their own modules; the collector only fails at the
# document level when the FILE itself cannot be opened.
class ImageCollectError(Exception):
    """The document could not be opened at all (bad zip, unreadable file)."""


@dataclass(eq=False)
class ImageRef:
    """One image inside (or being) a document, with its position and its verdicts.

    ``page`` is 1-based (PDF), ``slide`` is 1-based (PPTX; None for layout/master images,
    whose index is in ``section_index``), ``section_index`` is the 0-based top-level block
    index for DOCX and PPTX layout/master images. ``order_index`` is the 1-based position
    among images in document order. ``decoration`` is the furniture verdict (reason set),
    ``skipped_reason`` the limit verdict (``max_pixels`` ...) — a skipped image is never
    read later. ``read_bytes`` re-opens the source lazily; bytes are not held.
    """

    sha256: str
    mime: str
    width: int | None
    height: int | None
    byte_size: int
    source_type: str
    order_index: int
    page: int | None = None
    slide: int | None = None
    section_index: int | None = None
    in_table: bool = False
    decoration: bool = False
    decoration_reason: str | None = None
    skipped_reason: str | None = None
    location_label: str = ""
    _reader: Callable[[], bytes] = field(default=None, repr=False, compare=False)

    def read_bytes(self) -> bytes:
        if self._reader is None:
            raise ImageCollectError("this ImageRef carries no byte reader")
        return self._reader()

    @property
    def pixels(self) -> int | None:
        if self.width is None or self.height is None:
            return None
        return self.width * self.height

    @property
    def aspect_ratio(self) -> float | None:
        if not self.width or not self.height:
            return None
        return max(self.width, self.height) / min(self.width, self.height)


# --- image header readers (no Pillow; the worker/gateway images gain nothing) ---

def _sniff_header(data: bytes) -> tuple[str, int | None, int | None]:
    """(mime, width, height) from the file magic; height/width None when unparseable."""
    try:
        if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
            w, h = struct.unpack(">II", data[16:24])
            return "image/png", w, h
        if data.startswith(b"\xff\xd8"):
            return _sniff_jpeg(data)
        if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
            w, h = struct.unpack("<HH", data[6:10])
            return "image/gif", w, h
        if data[:2] in (b"BM",) and len(data) >= 26:
            w, h = struct.unpack("<ii", data[18:26])
            return "image/bmp", abs(w), abs(h)
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return _sniff_webp(data)
        if data[:4] in (b"II*\x00", b"MM\x00\x2a"):
            return _sniff_tiff(data)
        if data[:2] == b"P6" and len(data) > 4:
            nums = re.findall(rb"\d+", data[:64])
            if len(nums) >= 2:
                return "image/x-portable-pixmap", int(nums[0]), int(nums[1])
    except Exception:               # any parsing surprise = unreadable header, never raise
        pass
    return "application/octet-stream", None, None


def _sniff_jpeg(data: bytes) -> tuple[str, int | None, int | None]:
    pos = 2
    n = len(data)
    while pos + 9 < n:
        if data[pos] != 0xFF:
            pos += 1
            continue
        marker = data[pos + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        if marker == 0xFF:
            pos += 1
            continue
        (seg_len,) = struct.unpack(">H", data[pos + 2:pos + 4])
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            h, w = struct.unpack(">HH", data[pos + 5:pos + 9])
            return "image/jpeg", w, h
        pos += 2 + seg_len
    return "image/jpeg", None, None


def _sniff_webp(data: bytes) -> tuple[str, int | None, int | None]:
    if len(data) >= 30 and data[12:16] == b"VP8X":
        w = int.from_bytes(data[24:27], "little") + 1
        h = int.from_bytes(data[27:30], "little") + 1
        return "image/webp", w, h
    if len(data) >= 30 and data[12:16] == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        w = (bits & 0x3FFF) + 1
        h = ((bits >> 14) & 0x3FFF) + 1
        return "image/webp", w, h
    if len(data) >= 30 and data[12:16] == b"VP8 ":
        w = struct.unpack("<H", data[26:28])[0] & 0x3FFF
        h = struct.unpack("<H", data[28:30])[0] & 0x3FFF
        return "image/webp", w, h
    return "image/webp", None, None


def _sniff_tiff(data: bytes) -> tuple[str, int | None, int | None]:
    little = data[:2] == b"II"
    endian = "<" if little else ">"
    (ifd_offset,) = struct.unpack(endian + "I", data[4:8])
    if ifd_offset + 2 > len(data):
        return "image/tiff", None, None
    (count,) = struct.unpack(endian + "H", data[ifd_offset:ifd_offset + 2])
    dims: dict[int, int] = {}
    for i in range(count):
        entry = ifd_offset + 2 + i * 12
        if entry + 12 > len(data):
            break
        tag, typ = struct.unpack(endian + "HH", data[entry:entry + 4])
        if tag in (256, 257):
            raw = data[entry + 8:entry + 12]
            value = (struct.unpack(endian + "H", raw[:2])[0] if typ == 3
                     else struct.unpack(endian + "I", raw)[0])
            dims[tag] = value
    if 256 in dims and 257 in dims:
        return "image/tiff", dims[256], dims[257]
    return "image/tiff", None, None


# --- config plumbing -------------------------------------------------------------

def _limits(config: Any) -> dict[str, float]:
    def pick(name: str, default):
        value = getattr(config, name, None) if config is not None else None
        return default if value is None else value
    return {
        "min_side": pick("image_min_side", DEFAULT_MIN_SIDE),
        "max_aspect": pick("image_max_aspect_ratio", DEFAULT_MAX_ASPECT_RATIO),
        "logo_min": pick("image_logo_min_placements", DEFAULT_LOGO_MIN_PLACEMENTS),
        "max_images": pick("image_max_per_document", DEFAULT_MAX_IMAGES_PER_DOCUMENT),
        "max_pixels": pick("image_max_pixels", DEFAULT_MAX_PIXELS),
        "max_bytes": pick("image_max_image_bytes", DEFAULT_MAX_IMAGE_BYTES),
    }


def _classify(refs: list[ImageRef], limits: dict[str, float]) -> list[ImageRef]:
    """Apply decoration and limit verdicts to raw finds. Pure."""
    occurrences: dict[str, set] = {}
    for ref in refs:
        if not ref.sha256:
            continue
        where = (ref.page, ref.slide, ref.section_index)
        occurrences.setdefault(ref.sha256, set()).add(where)
    for index, ref in enumerate(refs, start=1):
        ref.order_index = index
        if ref.width is not None and ref.height is not None:
            if min(ref.width, ref.height) < limits["min_side"]:
                ref.decoration, ref.decoration_reason = True, DECORATION_SMALL
            elif (ref.aspect_ratio or 0) >= limits["max_aspect"]:
                ref.decoration, ref.decoration_reason = True, DECORATION_ASPECT
        if not ref.decoration and len(occurrences[ref.sha256]) >= limits["logo_min"]:
            ref.decoration, ref.decoration_reason = True, DECORATION_REPEAT
        if ref.skipped_reason is None:
            if ref.byte_size > limits["max_bytes"]:
                ref.skipped_reason = SKIP_MAX_BYTES
            elif ref.pixels is not None and ref.pixels > limits["max_pixels"]:
                ref.skipped_reason = SKIP_MAX_PIXELS
            elif index > limits["max_images"]:
                ref.skipped_reason = SKIP_MAX_IMAGES
    return refs


def _container_intact(mime: str, data: bytes) -> bool:
    """Cheap structural tail check: a header can parse on a file cut mid-stream (the
    IMG-03 corrupt fixture is exactly that), so the container end must be there too."""
    if mime == "image/png":
        return data[-8:-4] == b"IEND"
    if mime == "image/jpeg":
        return data.rstrip(b"\x00").endswith(b"\xff\xd9")
    if mime == "image/gif":
        return data.endswith(b"\x3b")
    if mime == "image/webp":
        declared = struct.unpack("<I", data[4:8])[0] + 8 if len(data) >= 8 else -1
        return declared == len(data)
    if mime == "image/bmp":
        declared_size = struct.unpack("<I", data[2:6])[0] if len(data) >= 6 else -1
        return declared_size <= len(data)
    return True  # tiff/ppm: header parse already requires offsets inside the file


def _make_ref(data: bytes, source_type: str, *, reader: Callable[[], bytes],
              page: int | None = None, slide: int | None = None,
              section_index: int | None = None, in_table: bool = False,
              forced_mime: str | None = None) -> ImageRef:
    mime, width, height = _sniff_header(data)
    if forced_mime:
        mime = forced_mime
    ref = ImageRef(
        sha256=hashlib.sha256(data).hexdigest(),
        mime=mime, width=width, height=height, byte_size=len(data),
        source_type=source_type, order_index=0, page=page, slide=slide,
        section_index=section_index, in_table=in_table,
        location_label=_location_label(source_type, page, slide, section_index, in_table),
        _reader=reader,
    )
    if width is None or not _container_intact(mime, data):
        ref.skipped_reason = SKIP_CORRUPT
    return ref


def _location_label(source_type: str, page: int | None, slide: int | None,
                    section_index: int | None, in_table: bool) -> str:
    if page is not None:
        return f"page {page}"
    if slide is not None:
        return f"slide {slide}"
    if source_type == PPTX_SOURCE:
        return f"slide layout {section_index}"
    if section_index is not None:
        return f"block {section_index}" + (" (table)" if in_table else "")
    return "file"


# --- PDF ------------------------------------------------------------------------

_PDFIMAGES_STEM = re.compile(r"-(\d+)-(\d+)\.(jpg|png)$")


def pdfimages_available() -> bool:
    return bool(shutil.which("pdfimages"))


def _collect_pdf(path: Path, config: Any) -> list[ImageRef]:
    if not pdfimages_available():
        raise ImageCollectError("pdfimages (poppler-utils) is not on PATH")
    with tempfile.TemporaryDirectory(prefix="image-collect-") as tmp:
        prefix = str(Path(tmp) / "img")
        proc = subprocess.run(["pdfimages", "-q", "-j", "-png", "-p", str(path), prefix],
                              capture_output=True, timeout=120, check=False)
        if proc.returncode != 0:
            raise ImageCollectError(
                f"pdfimages exited {proc.returncode}: "
                f"{(proc.stderr or b'').decode('utf-8', 'replace').strip()[:160]}")
        found: list[tuple[int, int, str]] = []
        page_seq: dict[int, int] = {}
        for file in sorted(Path(tmp).iterdir()):
            match = _PDFIMAGES_STEM.search(file.name)
            if not match:
                continue
            page_number = int(match.group(1))
            # NNN counts images across the WHOLE document in an unbounded run, so it cannot
            # be replayed per page; index the images page-locally and re-extract by index.
            index_on_page = page_seq.get(page_number, 0)
            page_seq[page_number] = index_on_page + 1
            found.append((page_number, index_on_page, file.name))
        refs: list[ImageRef] = []
        for page_number, index_on_page, _name in sorted(found):
            data = (Path(tmp) / _name).read_bytes()  # hashed here, then dropped with the dir
            refs.append(_make_ref(
                data, PDF_SOURCE, page=page_number,
                reader=lambda page=page_number, idx=index_on_page:
                _extract_pdf_image(path, page, idx)))
    return refs


def _extract_pdf_image(path: Path, page: int, index_on_page: int) -> bytes:
    """Lazy re-extraction of one PDF image: re-run pdfimages for that page only and take
    the index-th file (names are invocation-dependent, sorted order is not)."""
    with tempfile.TemporaryDirectory(prefix="image-collect-") as tmp:
        prefix = str(Path(tmp) / "img")
        subprocess.run(["pdfimages", "-q", "-j", "-png", "-p",
                        "-f", str(page), "-l", str(page), str(path), prefix],
                       capture_output=True, timeout=120, check=False)
        files = sorted(f for f in Path(tmp).iterdir()
                       if _PDFIMAGES_STEM.search(f.name))
        if index_on_page >= len(files):
            raise ImageCollectError(f"PDF image #{index_on_page} (page {page}) could not "
                                    "be re-extracted")
        return files[index_on_page].read_bytes()


# --- DOCX (stdlib; block order mirrors app.docx_extract._iter_blocks) -----------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_DOC_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _docx_rels(archive: zipfile.ZipFile) -> dict[str, str]:
    rels: dict[str, str] = {}
    try:
        root = ET.fromstring(archive.read("word/_rels/document.xml.rels"))
    except KeyError:
        return rels
    for rel in root.findall(f"{_REL}Relationship"):
        target = rel.get("Target") or ""
        if not target:
            continue
        if target.startswith("/"):
            part = target.lstrip("/")
        else:
            part = "word/" + target
        rels[rel.get("Id") or ""] = part
    return rels


def _docx_blip_rids(element: ET.Element) -> list[str]:
    rids: list[str] = []
    for blip in element.iter(f"{_A}blip"):
        rid = blip.get(f"{_DOC_REL}embed") or blip.get(f"{_DOC_REL}link")
        if rid:
            rids.append(rid)
    for imagedata in element.iter():            # legacy v:imagedata r:id
        if element_tag_ends(imagedata.tag, "imagedata"):
            rid = imagedata.get(f"{_DOC_REL}id")
            if rid:
                rids.append(rid)
    return rids


def element_tag_ends(tag: str, suffix: str) -> bool:
    return tag.endswith(":" + suffix) or tag.endswith("}" + suffix)


def _collect_docx(path: Path, config: Any) -> list[ImageRef]:
    try:
        archive = zipfile.ZipFile(str(path))
    except (zipfile.BadZipFile, OSError) as exc:
        raise ImageCollectError(f"DOCX could not be opened: {exc}") from exc
    refs: list[ImageRef] = []
    with archive:
        try:
            root = ET.fromstring(archive.read("word/document.xml").decode(
                "utf-8", errors="replace"))
        except KeyError:
            raise ImageCollectError("DOCX archive has no word/document.xml") from None
        except ET.ParseError as exc:
            raise ImageCollectError(f"DOCX document.xml is not well-formed: {exc}") from exc
        rels = _docx_rels(archive)
        body = root.find(f"{_W}body")
        blocks = list(body) if body is not None else []
        table_index = 0
        for block_index, block in enumerate(blocks):
            if block.tag == f"{_W}p":
                for rid in _docx_blip_rids(block):
                    _add_docx_ref(refs, archive, rels, rid, block_index, in_table=False)
            elif block.tag == f"{_W}tbl":
                for row_index, row in enumerate(block.findall(f"{_W}tr")):
                    for column_index, cell in enumerate(row.findall(f"{_W}tc")):
                        for rid in _docx_blip_rids(cell):
                            _add_docx_ref(refs, archive, rels, rid, block_index,
                                          in_table=True)
                table_index += 1
    return refs


def _add_docx_ref(refs: list[ImageRef], archive: zipfile.ZipFile, rels: dict[str, str],
                  rid: str, block_index: int, *, in_table: bool) -> None:
    part = rels.get(rid)
    if not part:
        return
    source = archive.filename                       # the file on disk, for lazy readers

    def reader(part: str = part, source: str = source) -> bytes:
        with zipfile.ZipFile(source) as reopen:
            return reopen.read(part)

    try:
        data = archive.read(part)
    except KeyError:
        refs.append(ImageRef(
            sha256="", mime="application/octet-stream", width=None, height=None,
            byte_size=0, source_type=DOCX_SOURCE, order_index=0,
            section_index=block_index, in_table=in_table, skipped_reason="missing_part",
            location_label=""))
        return
    refs.append(_make_ref(data, DOCX_SOURCE, reader=reader, section_index=block_index,
                          in_table=in_table))


# --- PPTX (python-pptx, same reading order as app.pptx_extract) ------------------

def _collect_pptx(path: Path, config: Any) -> list[ImageRef]:
    try:
        from pptx import Presentation          # noqa: PLC0415 - hard dep, late import ok
    except ImportError as exc:
        raise ImageCollectError("python-pptx is not installed") from exc
    from .pptx_extract import _reading_order   # same traversal as the text extractor
    try:
        prs = Presentation(str(path))
    except Exception as exc:
        raise ImageCollectError(f"PPTX could not be opened: {type(exc).__name__}: "
                                f"{str(exc)[:160]}") from exc
    refs: list[ImageRef] = []

    def walk(shapes: Any, slide_no: int | None, section_index: int | None) -> None:
        for shape in _reading_order(shapes):
            child_shapes = getattr(shape, "shapes", None)
            type_name = str(getattr(getattr(shape, "shape_type", None), "name", "") or "")
            if child_shapes is not None and "GROUP" in type_name:
                walk(child_shapes, slide_no, section_index)
                continue
            if "PICTURE" not in type_name:
                continue
            _add_pptx_ref(refs, shape, slide_no, section_index)

    for slide_no, slide in enumerate(prs.slides, start=1):
        walk(slide.shapes, slide_no, None)
    for layout_index, layout in enumerate(prs.slide_layouts):
        walk(layout.shapes, None, layout_index)
    for slide_master in prs.slide_masters:
        walk(slide_master.shapes, None, None)
    # layout/master pictures carry no slide: they are furniture by decision, with a reason
    for ref in refs:
        if ref.slide is None and ref.page is None:
            ref.decoration = True
            ref.decoration_reason = DECORATION_LAYOUT
    return refs


def _add_pptx_ref(refs: list[ImageRef], shape: Any, slide_no: int | None,
                  section_index: int | None) -> None:
    try:
        blob = shape.image.blob
    except Exception:
        return
    refs.append(_make_ref(blob, PPTX_SOURCE, reader=lambda blob=blob: blob,
                          slide=slide_no, section_index=section_index))


# --- standalone image files ------------------------------------------------------

def is_standalone_image(path: Path) -> bool:
    """True for the single-image inputs. NOTE: these are deliberately NOT in the worker's
    SUPPORTED set yet — accepting them is IMG-08's flagged decision, not this row's."""
    return Path(path).suffix.lower() in STANDALONE_SUFFIXES


def _collect_standalone(path: Path, config: Any) -> list[ImageRef]:
    data = path.read_bytes()

    def reader(path: Path = path) -> bytes:
        return Path(path).read_bytes()

    mime, width, height = _sniff_header(data)
    ref = ImageRef(sha256=hashlib.sha256(data).hexdigest(), mime=mime, width=width,
                   height=height, byte_size=len(data), source_type=IMAGE_SOURCE,
                   order_index=0, location_label="file", _reader=reader)
    if width is None or not _container_intact(mime, data):
        ref.skipped_reason = SKIP_CORRUPT
    return _classify([ref], _limits(config))


# --- entry points -----------------------------------------------------------------

_COLLECTORS = {".pdf": (PDF_SOURCE, _collect_pdf),
               ".docx": (DOCX_SOURCE, _collect_docx),
               ".pptx": (PPTX_SOURCE, _collect_pptx)}


def collect_images(path: Path, *, config: Any = None) -> list[ImageRef]:
    """Every image in (or being) a document, in document order, with position and verdicts.

    Never raises for an individual bad image: corrupt, oversized and over-count images come
    back as refs with ``skipped_reason``. Raises ImageCollectError only when the document
    itself cannot be opened. Returns refs unclassified for unknown extensions? No: an
    unsupported suffix raises ImageCollectError too — the caller decides what is supported.
    ``config`` is anything attribute-shaped (``app.config.settings`` or a stand-in); the
    knobs are ``image_min_side``, ``image_max_aspect_ratio``, ``image_logo_min_placements``,
    ``image_max_per_document``, ``image_max_pixels``, ``image_max_image_bytes``.
    """
    path = Path(path)
    suffix = path.suffix.lower()
    limits = _limits(config)
    if suffix in _COLLECTORS:
        _, collector = _COLLECTORS[suffix]
        refs = collector(path, config)
    elif is_standalone_image(path):
        return _collect_standalone(path, config)
    else:
        raise ImageCollectError(f"unsupported document type {suffix!r}")
    return _classify(refs, limits)


def collect_report(path: Path, *, config: Any = None) -> dict:
    """Counts-only summary for ops/Hermes: what a collector run found, no content, no
    paths beyond the file that was asked about."""
    refs = collect_images(path, config=config)
    decoration_reasons: dict[str, int] = {}
    skipped_reasons: dict[str, int] = {}
    for ref in refs:
        if ref.decoration:
            decoration_reasons[ref.decoration_reason or "?"] = \
                decoration_reasons.get(ref.decoration_reason or "?", 0) + 1
        if ref.skipped_reason:
            skipped_reasons[ref.skipped_reason] = skipped_reasons.get(
                ref.skipped_reason, 0) + 1
    return {
        "file": Path(path).name,
        "source_type": refs[0].source_type if refs else (
            Path(path).suffix.lower().lstrip(".") or "unknown"),
        "images_found": len(refs),
        "content_bearing": sum(1 for r in refs if not r.decoration and not r.skipped_reason),
        "decoration": sum(1 for r in refs if r.decoration),
        "decoration_reasons": decoration_reasons,
        "skipped": sum(1 for r in refs if r.skipped_reason),
        "skipped_reasons": skipped_reasons,
        "pages_or_slides_with_images": len({(r.page, r.slide) for r in refs
                                            if r.page or r.slide}),
    }
