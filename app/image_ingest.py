"""Image-text insertion at document position (Plane GRAG-99 / IMG-08).

The collector (IMG-04) says WHERE every image is; the OCR client (IMG-06) and the VLM
client (IMG-07) say WHAT it says. This module turns that into text blocks and splices
them into the extracted document at the image's own position, so the existing structure
chunker keeps an image's text with its neighbours and citations point at the right page
or slide. Behind `IMAGE_INGEST_ENABLED` (default OFF): with the flag off none of this
runs and the stored text is byte-identical to before — that is a test, not a hope.

Block format (documented in docs/05; stable, because the chunker and future tooling key
on it):

    [Image p.3]                      PDF (page)  |  [Image slide 4]  PPTX (slide)
    <one line per OCR text line>                   |  [Image] / [Image under "Heading"]
                                                     for DOCX (position carries context)
    (image description, generated: <description>)  only when a VLM description exists

A failed image produces exactly `[Image p.N: not read]` (same shape for slide/DOCX);
decoration images produce NOTHING — not even a marker. Table-cell images land AFTER the
table's pipe rows (the block goes with the table, never inside a cell), which keeps the
chunker's table logic untouched.

Per-image pipeline: collect -> OCR (via its cache) -> VLM only where it pays
(`IMAGE_VLM_MIN_OCR_LINES`: an image whose OCR already returned that many text lines is
a text screenshot; a description would restate it. Charts and diagrams have few OCR
lines, so they get the VLM). Everything sequential, one image at a time.

Failure semantics (operator rule): a per-image failure NEVER fails the document — the
marker and the counters carry it. But if the OCR service failed for EVERY image of a
document and nothing was read, the document is NOT silently ingested text-only: the
caller raises `ImageServicesDown` so the worker writes the retryable
`image_services_unreachable` state instead. Service failures (unreachable/timeout/
engine_error) deliberately produce NO per-image marker — a marker would claim "we tried
this image and it was unreadable" when the truth is "we never got an answer"; the
document-level state says that instead.

Counters (counts only, never text) go on the state row as `worker_updates.image_ingest`
so Hermes can verify a run without reading any content.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .config import settings
from .image_collect import STANDALONE_SUFFIXES, ImageCollectError, collect_images

# The accepted standalone-image extensions (IMG-08's flagged decision to accept them).
IMAGE_EXTENSIONS = frozenset(STANDALONE_SUFFIXES)

# Reasons that mean "the service could not answer" (the document-level rule uses these;
# per-image reasons like bad_image stay per-image).
SERVICE_FAILURE_REASONS = frozenset({"unreachable", "timeout", "engine_error"})

# Collector skips that are honest per-image failures (marker) versus deliberate budget
# omissions (no marker, counted): corrupt bytes and a missing relationship part are the
# document's problem; IMAGE_MAX_* omissions are ours and stay silent by design.
_MARKER_SKIP_REASONS = frozenset({"corrupt", "missing_part"})

_DESC_PREFIX = "(image description, generated: "
_TRUNCATION_LINE = "[truncated]"


class ImageServicesDown(Exception):
    """OCR failed for every image of the document; nothing was read. Retryable state."""


@dataclass
class ImageStats:
    found: int = 0
    decoration: int = 0
    collector_skipped: int = 0
    budget_skipped: int = 0
    read: int = 0
    ocr_cache_hits: int = 0
    failed: int = 0                 # per-image markers (bad_image etc.)
    service_failures: int = 0       # OCR could not answer (no marker)
    vlm_runs: int = 0
    vlm_skipped: int = 0
    vlm_failures: int = 0
    number_drops: int = 0           # sentences the VLM number guard dropped
    empty: int = 0                  # read fine but nothing to add (no OCR text, no
                                    # description): NO block — a bare marker is noise
    truncated: int = 0
    blocks: int = 0                 # blocks actually rendered into the text

    def as_dict(self) -> dict[str, int]:
        return asdict(self)

    @property
    def services_down(self) -> bool:
        """Every OCR attempt failed at the service level and nothing was read."""
        return self.service_failures > 0 and self.read == 0


class RunBudget:
    """IMAGE_MAX_IMAGES_PER_RUN: one object per worker scan; None = unlimited."""

    def __init__(self, remaining: Optional[int]) -> None:
        self.remaining = remaining

    def take(self) -> bool:
        if self.remaining is None:
            return True
        if self.remaining <= 0:
            return False
        self.remaining -= 1
        return True


@dataclass
class PlannedBlock:
    kind: str                    # "pdf" | "pptx" | "docx" | "standalone"
    key: int                     # page number | slide number | DOCX body index | 0
    ocr_lines: list[str] = field(default_factory=list)
    description: Optional[str] = None
    failed: bool = False

    def marker(self, heading: Optional[str] = None) -> str:
        if self.kind == "pdf":
            base = f"[Image p.{self.key}]"
        elif self.kind == "pptx":
            base = f"[Image slide {self.key}]"
        elif self.kind == "docx":
            base = f'[Image under "{heading}"]' if heading else "[Image]"
        else:
            base = "[Image]"
        if self.failed:
            base = base[:-1] + ": not read]"
        return base

    def render(self, heading: Optional[str] = None,
               max_chars: int = 0) -> tuple[list[str], bool]:
        """(lines, truncated?). max_chars bounds the WHOLE block (marker included)."""
        marker = self.marker(heading)
        if self.failed:
            return [marker], False
        lines = [marker, *self.ocr_lines]
        if self.description:
            lines.append(f"{_DESC_PREFIX}{self.description})")
        if max_chars and max_chars > 0 and len("\n".join(lines)) > max_chars:
            body = lines[1:]
            while body and len("\n".join([marker, *body, _TRUNCATION_LINE])) > max_chars:
                body.pop()
            return [marker, *body, _TRUNCATION_LINE], True
        return lines, False


# ── the plan: collect -> OCR -> VLM, in document order, sequentially ─────────


async def plan_images(path: Path, *, ocr_client: Any, vlm_client: Any,
                      cfg: Any = None, budget: Optional[RunBudget] = None,
                      stats: Optional[ImageStats] = None) -> list[PlannedBlock]:
    """Plan the image blocks for one document. Raises nothing for image-level problems;
    raises ImageServicesDown when the OCR service failed for every image (IMG-08's
    document-level rule). Collect failures are counted, not raised."""
    cfg = cfg if cfg is not None else settings
    stats = stats if stats is not None else ImageStats()
    budget = budget if budget is not None else RunBudget(None)
    try:
        refs = collect_images(Path(path), config=cfg)
    except ImageCollectError:
        return []
    stats.found = len(refs)
    blocks: list[PlannedBlock] = []
    for ref in refs:
        kind = {"pdf": "pdf", "pptx": "pptx", "docx": "docx"}.get(ref.source_type,
                                                                   "standalone")
        key = {"pdf": ref.page, "pptx": ref.slide, "docx": ref.section_index}.get(
            kind, 0) or 0
        if ref.decoration:
            stats.decoration += 1
            continue
        if kind == "pptx" and ref.slide is None:
            # A layout/master picture without any slide placement has no position to
            # insert at; the collector marks these decoration in practice.
            stats.collector_skipped += 1
            continue
        if ref.skipped_reason:
            stats.collector_skipped += 1
            if ref.skipped_reason in _MARKER_SKIP_REASONS:
                blocks.append(PlannedBlock(kind=kind, key=key, failed=True))
            continue
        if not budget.take():
            stats.budget_skipped += 1
            continue
        try:
            data = ref.read_bytes()
        except Exception:
            stats.failed += 1
            blocks.append(PlannedBlock(kind=kind, key=key, failed=True))
            continue
        ocr = await ocr_client.ocr_image(data)
        if ocr.cache_hit:
            stats.ocr_cache_hits += 1
        if not ocr.ok:
            if ocr.reason in SERVICE_FAILURE_REASONS:
                stats.service_failures += 1
                continue
            stats.failed += 1
            blocks.append(PlannedBlock(kind=kind, key=key, failed=True))
            continue
        stats.read += 1
        ocr_lines = [str(line.get("text", "")).strip() for line in ocr.lines]
        ocr_lines = [line for line in ocr_lines if line]
        description: Optional[str] = None
        if (vlm_client is not None
                and len(ocr_lines) < int(cfg.image_vlm_min_ocr_lines or 0)):
            vlm = await vlm_client.describe(data, "\n".join(ocr_lines),
                                            ocr_mean_confidence=ocr.mean_confidence)
            if vlm.ok:
                stats.vlm_runs += 1
                description = vlm.description.strip() or None
                stats.number_drops += vlm.unsupported_number_sentences
            else:
                stats.vlm_failures += 1
        else:
            stats.vlm_skipped += 1
        if not ocr_lines and not description:
            # Read fine, said nothing (a photo, a silent diagram with the VLM off):
            # a marker-only block is retrieval noise, so it is counted, not emitted.
            stats.empty += 1
            continue
        blocks.append(PlannedBlock(kind=kind, key=key, ocr_lines=ocr_lines,
                                   description=description))
    stats.blocks = len(blocks)
    if stats.services_down:
        raise ImageServicesDown(
            f"OCR service failed for all {stats.service_failures} image(s)")
    return blocks


# ── splicing: the per-format seams ───────────────────────────────────────────

def _group(blocks: list[PlannedBlock]) -> dict[int, list[PlannedBlock]]:
    out: dict[int, list[PlannedBlock]] = {}
    for block in blocks:
        out.setdefault(block.key, []).append(block)
    return out


def docx_hook(blocks: list[PlannedBlock], stats: ImageStats,
              cfg: Any) -> Callable[[int, list[str]], list[str]]:
    """Hook for extract_docx_text(path, image_hook=...): fires per body block with the
    output so far, so the block can name the section heading it sits under."""
    by_index = _group(b for b in blocks if b.kind == "docx")
    max_chars = int(cfg.image_max_block_chars or 0)

    def hook(block_index: int, out_lines: list[str]) -> list[str]:
        planned = by_index.get(block_index)
        if not planned:
            return []
        heading: Optional[str] = None
        for line in reversed(out_lines):
            stripped = line.strip()
            if stripped.startswith("#"):
                heading = stripped.lstrip("#").strip() or None
                break
        lines: list[str] = []
        for block in planned:
            rendered, truncated = block.render(heading, max_chars)
            stats.truncated += int(truncated)
            lines.extend(rendered)
        return lines

    return hook


def pptx_lines(blocks: list[PlannedBlock], stats: ImageStats,
               cfg: Any) -> dict[int, list[str]]:
    by_slide = _group(b for b in blocks if b.kind == "pptx")
    max_chars = int(cfg.image_max_block_chars or 0)
    out: dict[int, list[str]] = {}
    for slide, planned in by_slide.items():
        lines: list[str] = []
        for block in planned:
            rendered, truncated = block.render(None, max_chars)
            stats.truncated += int(truncated)
            lines.extend(rendered)
        out[slide] = lines
    return out


async def pdf_text_with_images(path: Path, *, ocr_client: Any, vlm_client: Any,
                               cfg: Any, budget: Optional[RunBudget] = None,
                               stats: Optional[ImageStats] = None) -> str:
    """Page-wise PDF text with image blocks after their page's text.

    Byte-identity note: with no blocks this equals extract_pdf_text() for the same
    backend (the IMG-04 contract: pages rejoin with "\\n\\n"); the caller caps/normalises
    exactly as the non-image path does. Never raises pdf_empty — like extract_pdf_pages,
    emptiness is the caller's call (the worker keeps raising it when there is nothing).
    """
    from .pdf_extract import extract_pdf_pages, pdftotext_available

    cfg = cfg if cfg is not None else settings
    stats = stats if stats is not None else ImageStats()
    backend = str(cfg.worker_pdf_text_backend or "auto")
    pages = extract_pdf_pages(Path(path), backend=backend)
    blocks = await plan_images(path, ocr_client=ocr_client, vlm_client=vlm_client,
                               cfg=cfg, budget=budget, stats=stats)
    by_page = _group(b for b in blocks if b.kind == "pdf")
    max_chars = int(cfg.image_max_block_chars or 0)
    out_pages: list[str] = []
    for page_number, page_text in enumerate(pages, start=1):
        parts = [page_text] if page_text.strip() else []
        for block in by_page.get(page_number, []):
            rendered, truncated = block.render(None, max_chars)
            stats.truncated += int(truncated)
            parts.append("\n".join(rendered))
        out_pages.append("\n\n".join(parts) if parts else page_text)
    return "\n\n".join(out_pages)


def pdf_backend_used_label(cfg: Any, backend: Optional[str] = None) -> str:
    """What the row records as structure_extract_backend when the page-wise path ran:
    honest about BOTH the page route and which text backend answered."""
    from .pdf_extract import pdftotext_available

    requested = backend or str((cfg or settings).worker_pdf_text_backend or "auto")
    used = "pypdf" if requested == "pypdf" else (
        "pdftotext" if pdftotext_available() else "pypdf")
    return f"pages:{used}"


async def standalone_image_text(path: Path, *, ocr_client: Any, vlm_client: Any,
                                cfg: Any, budget: Optional[RunBudget] = None,
                                stats: Optional[ImageStats] = None) -> str:
    """A standalone image file becomes a one-block document. With nothing readable and
    nothing failed (empty file? zero refs) the text is empty and the caller decides; a
    failed image still yields its honest `[Image: not read]` marker."""
    cfg = cfg if cfg is not None else settings
    stats = stats if stats is not None else ImageStats()
    blocks = await plan_images(path, ocr_client=ocr_client, vlm_client=vlm_client,
                               cfg=cfg, budget=budget, stats=stats)
    max_chars = int(cfg.image_max_block_chars or 0)
    lines: list[str] = []
    for block in blocks:
        rendered, truncated = block.render(None, max_chars)
        stats.truncated += int(truncated)
        lines.extend(rendered)
    return "\n".join(lines)
