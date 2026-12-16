"""Shared fixtures for the image-ingest rows (Plane GRAG-94 / IMG-03 and everything after it).

``image_bundle`` builds the deterministic synthetic set from scripts/make_synthetic_images.py
once per test session into a throwaway directory and returns:

    {"root": Path, "manifest": dict}   # manifest == the written manifest.json, in memory

The manifest (schema_version 1) is the contract the later image rows test against:
``documents`` maps a relative path to {type, expected_strings, image_placements, ...};
``images`` maps a name to {file, format, kind, sha256, bytes, width, height,
expected_strings, placements}; each placement is {document, location,
document_order_index, embedded_file?, embedded_sha256?}. ``location`` is one of
{"page": n} / {"slide": n} / {"slide_layout": n} / {"paragraph": n} /
{"table_cell": {"table": t, "row": r, "column": c}}, plus "group_shape": true when the
picture sits inside a group. ``embedded_file`` is the EXACT byte sequence inside the
document, written out beside the bundle under embedded/ so a collector's extraction can be
matched by sha256. Standalone images have ``placements: []``; the corrupt and oversized
images carry ``corrupt: true`` / ``oversized: true``.

Nothing is committed as a binary: everything is generated at test time from the seed.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
GENERATOR_PATH = REPO_ROOT / "scripts" / "make_synthetic_images.py"


def load_generator():
    """Import scripts/make_synthetic_images.py as a module (it is not on sys.path)."""
    spec = importlib.util.spec_from_file_location("make_synthetic_images", GENERATOR_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def bundle_tree(root: Path) -> dict[str, str]:
    """{relative posix path: sha256} for every file in a built bundle."""
    return {
        str(p.relative_to(root).as_posix()): sha256_file(p)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


@pytest.fixture(scope="session")
def image_bundle(tmp_path_factory) -> dict:
    root = tmp_path_factory.mktemp("synthetic_image_bundle")
    generator = load_generator()
    manifest = generator.build_bundle(root)
    assert json.loads((root / "manifest.json").read_text(encoding="utf-8")) == manifest
    return {"root": root, "manifest": manifest}
