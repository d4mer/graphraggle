"""OCR engines for the image reader service (Plane GRAG-97 / IMG-06).

Two engines, one order: RapidOCR (onnxruntime, CPU) primary, tesseract fallback. That is
the feasibility finding from the ops run (agents/ops/scratch-image-feasibility/REPORT.md,
summarised in agents/lead/briefs/worker-image-common.md): RapidOCR won on screenshots
(91 vs 62 strings), tesseract won on rotated/noisy scans (90 vs 15). The fallback
decision (fewer than OCR_MIN_STRINGS usable lines -> try the next engine) lives in
server.py, not here; this module only produces lines or raises EngineError.

Every heavy import is guarded: this module must import on a machine that has neither
rapidocr nor the tesseract binary (the gateway dev environment, the test suite), so
constructors raise EngineUnavailable and create_engines() simply omits what is missing.
Nothing here touches a GPU: onnxruntime is pinned CPU-only by the service requirements
and tesseract is a subprocess.

Line contract (what server.py returns to the client):
    {"text": str, "confidence": float, "box": [[x,y] x4] | None}
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path


class EngineError(Exception):
    """The engine ran and failed (model crash, unreadable array, CLI error)."""


class EngineUnavailable(Exception):
    """The engine is not installed here; create_engines() skips it."""


class RapidOcrEngine:
    """RapidOCR on onnxruntime, CPU. Construction loads the models once per process."""

    id = "rapidocr"

    def __init__(self) -> None:
        try:
            from rapidocr_onnxruntime import RapidOCR    # noqa: PLC0415 - guarded
        except ImportError as exc:
            raise EngineUnavailable(f"rapidocr_onnxruntime is not installed: {exc}") from exc
        try:
            self._ocr = RapidOCR()
        except Exception as exc:                          # model files, onnxruntime init
            raise EngineError(f"RapidOCR could not start: {type(exc).__name__}: "
                              f"{str(exc)[:160]}") from exc

    def run(self, image_bytes: bytes, size: tuple[int, int]) -> list[dict]:
        try:
            import numpy as np                            # noqa: PLC0415
            from PIL import Image                         # noqa: PLC0415
            import io
            image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            array = np.asarray(image)
            result, _elapse = self._ocr(array)
        except Exception as exc:
            raise EngineError(f"RapidOCR failed: {type(exc).__name__}: "
                              f"{str(exc)[:160]}") from exc
        lines: list[dict] = []
        for row in result or []:
            box, text, confidence = row[0], str(row[1]), float(row[2])
            lines.append({"text": text, "confidence": confidence,
                          "box": [[float(x), float(y)] for x, y in box]})
        return lines


class TesseractEngine:
    """The tesseract CLI (no pytesseract dependency: the CLI is what ops installs)."""

    id = "tesseract"

    def __init__(self) -> None:
        self._binary = shutil.which("tesseract")
        if not self._binary:
            raise EngineUnavailable("the tesseract binary is not on PATH")

    def run(self, image_bytes: bytes, size: tuple[int, int]) -> list[dict]:
        with tempfile.TemporaryDirectory(prefix="ocr-") as tmp:
            stem = Path(tmp) / "page"
            stem.with_suffix(".png").write_bytes(image_bytes)
            try:
                proc = subprocess.run(
                    [self._binary, str(stem.with_suffix(".png")), str(stem), "tsv"],
                    capture_output=True, timeout=300, check=False)
                tsv = Path(str(stem) + ".tsv").read_text(encoding="utf-8",
                                                          errors="replace")
            except Exception as exc:
                raise EngineError(f"tesseract failed: {type(exc).__name__}: "
                                  f"{str(exc)[:160]}") from exc
            if proc.returncode != 0:
                raise EngineError("tesseract exited "
                                  f"{proc.returncode}: "
                                  f"{proc.stderr.decode('utf-8', 'replace')[:160]}")
        return _lines_from_tsv(tsv)


def _lines_from_tsv(tsv: str) -> list[dict]:
    """Word rows of tesseract's TSV (level,page,block,par,line,word,l,t,w,h,conf,text)
    become lines: a line ends when (block, par, line) changes."""
    lines: list[dict] = []
    current: list[str] = []
    confs: list[float] = []
    group = None
    for row in tsv.splitlines()[1:]:
        parts = row.split("\t")
        if len(parts) < 12 or parts[0] != "5":            # only word rows
            continue
        try:
            conf = float(parts[10])
        except ValueError:
            conf = -1.0
        text = parts[11]
        next_group = tuple(parts[1:5])
        if group is not None and next_group != group and current:
            lines.append({"text": " ".join(current),
                          "confidence": sum(confs) / len(confs) / 100.0 if confs else 0.0,
                          "box": None})
            current, confs = [], []
        group = next_group
        if text and text != "-1":
            current.append(text)
            confs.append(max(conf, 0.0))
    if current:
        lines.append({"text": " ".join(current),
                      "confidence": sum(confs) / len(confs) / 100.0 if confs else 0.0,
                      "box": None})
    return lines


def create_engines() -> list:
    """Engines installed HERE, in preference order. Empty list is a valid answer: the
    service then answers 503 engine_error without crashing at import."""
    engines = []
    for cls in (RapidOcrEngine, TesseractEngine):
        try:
            engines.append(cls())
        except EngineUnavailable:
            continue
    return engines
