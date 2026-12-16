"""Marking image-derived text where an answer's evidence is shown (Plane GRAG-100 / IMG-09).

IMG-08 inserts OCR/VLM text into stored documents behind `[Image p.N]` / `[Image slide N]`
/ `[Image]` markers. That text is MODEL-GENERATED (OCR engine plus, for charts and
diagrams, a VLM) and the feasibility measurement found it stating numbers that were not
in the image. A reader of a Sources block cannot currently tell it from ordinary document
text. This module turns the markers into display annotations: a citation that carries
`image_source` renders with a short position note ("(image text p.3)") and the door's
annotation title carries the same note.

Two honest strengths, matching exactly what each path can see:

* **Chunk evidence** (lexical leg, company-scoped pass): the gateway holds the chunk
  text, so positions come from the markers in that chunk — page/slide numbers are the
  ones the worker wrote, never guessed. `[Image]` without a position is annotated as
  image text WITHOUT a number; a `: not read]` marker carries no generated text and is
  not counted.
* **Document evidence** (the streamed bridge path): the references payload carries only
  file paths (investigation, GRAG-100), so the strongest honest form is the state row's
  IMG-08 counters: "this document contains N blocks of text read from images". No
  positions, because the gateway does not know them there.

All helpers are pure; every call site stands behind `IMAGE_CITATION_NOTES_ENABLED`
(default OFF), so with the flag off no citation ever carries the field and every Sources
block, annotation and prompt is byte-identical to today. Log fields are counts only.
"""

from __future__ import annotations

import json
import re
from typing import Any

# The marker grammar app/image_ingest.py writes. `: not read]` is deliberately NOT in
# this pattern: a failed image contributed no generated text, and annotating it would
# claim model-derived content where there is none.
_MARKER_RE = re.compile(r"\[Image(?: p\.(\d+)| slide (\d+)| under \"[^\"]*\")?\]")

# How many positions a single note names before collapsing to "+N". Sources lines are
# one line per document; a 20-image appendix must not turn it into a paragraph.
MAX_POSITIONS = 3


def marker_summary(text: str | None) -> dict[str, Any] | None:
    """{pages, slides, unpositioned} counts from one chunk's text; None when no markers.

    Positions are deduped and sorted: a chunk quoting page 3 twice annotates p.3 once.
    """
    if not text:
        return None
    pages: set[int] = set()
    slides: set[int] = set()
    unpositioned = 0
    for match in _MARKER_RE.finditer(text):
        page, slide = match.group(1), match.group(2)
        if page:
            pages.add(int(page))
        elif slide:
            slides.add(int(slide))
        else:
            unpositioned += 1
    if not (pages or slides or unpositioned):
        return None
    return {"pages": sorted(pages), "slides": sorted(slides),
            "unpositioned": unpositioned}


def merge_summary(base: dict[str, Any] | None, extra: dict[str, Any] | None
                  ) -> dict[str, Any] | None:
    """Union two chunk summaries for the same document (Sources lists a file once)."""
    if base is None:
        return dict(extra) if extra else None
    if extra is None:
        return dict(base)
    return {"pages": sorted(set(base["pages"]) | set(extra["pages"])),
            "slides": sorted(set(base["slides"]) | set(extra["slides"])),
            "unpositioned": base["unpositioned"] + extra["unpositioned"]}


def has_image_markers(text: str | None) -> bool:
    return marker_summary(text) is not None


def annotate_from_chunk(citation: dict[str, Any], content: str | None) -> dict[str, Any]:
    """Attach `image_source` parsed from this chunk's own text (merging onto an existing
    one). Returns the citation unchanged when the chunk carries no markers."""
    summary = marker_summary(content)
    if summary is None:
        return citation
    out = dict(citation)
    out["image_source"] = merge_summary(out.get("image_source")
                                        if isinstance(out.get("image_source"), dict)
                                        else None, summary)
    return out


def image_ingest_counts(warnings_json: Any) -> dict[str, Any] | None:
    """The IMG-08 counters from a state row's warnings_json; None when absent/unparsable."""
    if not isinstance(warnings_json, str) or not warnings_json.strip():
        return None
    try:
        parsed = json.loads(warnings_json)
    except json.JSONDecodeError:
        return None
    worker = parsed.get("worker") if isinstance(parsed, dict) else None
    counts = worker.get("image_ingest") if isinstance(worker, dict) else None
    return counts if isinstance(counts, dict) else None


def annotate_from_document(citation: dict[str, Any],
                           document: dict[str, Any] | None) -> dict[str, Any]:
    """Document-level note (streamed path): the state row says the stored text contains
    image blocks. Only when the row actually read something (read > 0)."""
    if not isinstance(document, dict):
        return citation
    counts = image_ingest_counts(document.get("warnings_json"))
    if not counts or int(counts.get("read") or 0) <= 0:
        return citation
    out = dict(citation)
    out["image_source"] = {"document": True, "read": int(counts["read"])}
    return out


def note_text(image_source: Any) -> str:
    """The suffix rendered after a Sources entry (leading space included). A document
    note never invents positions; a chunk note never invents a position it did not read.

        {"document": true, "read": 4}     -> " (contains text read from images)"
        {"pages": [3], ...}               -> " (image text p.3)"
        {"pages": [1,2,3,4,5]}            -> " (image text p.1, p.2, p.3 +2)"
        {"slides": [2], "pages": [1]}     -> " (image text p.1, slide 2)"
        {"unpositioned": 2}               -> " (image text)"
    """
    if not isinstance(image_source, dict):
        return ""
    if image_source.get("document"):
        return " (contains text read from images)"
    parts = [f"p.{int(page)}" for page in image_source.get("pages") or []
             if isinstance(page, int)]
    parts += [f"slide {int(slide)}" for slide in image_source.get("slides") or []
              if isinstance(slide, int)]
    if not parts:
        return " (image text)" if int(image_source.get("unpositioned") or 0) > 0 else ""
    shown = ", ".join(parts[:MAX_POSITIONS])
    extra = len(parts) - MAX_POSITIONS
    return f" (image text {shown}{' +' + str(extra) if extra > 0 else ''})"


def count_annotated(citations: Any) -> int:
    """Log helper: how many citations carry image evidence. Counts only, never text."""
    return sum(1 for citation in citations or []
               if isinstance(citation, dict) and isinstance(citation.get("image_source"),
                                                            dict))
