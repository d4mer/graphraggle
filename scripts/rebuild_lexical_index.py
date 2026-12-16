#!/usr/bin/env python3
"""Rebuild the gateway's lexical (BM25) index from LightRAG's text-chunk store (GRAG-104).

The ingest worker refreshes this index automatically when a document reaches ``ingested``.
This command is the operator's lever for the other cases: first enablement (build the index
before turning ``BRIDGE_LEXICAL_ENABLED`` on), recovery after a suspected stale or corrupt
index, and any host where the worker and the gateway were restarted across a crash.

Reads ``LEXICAL_CHUNKS_DIR/kv_store_text_chunks.json`` READ-ONLY and writes the FTS5 index to
``LEXICAL_INDEX_PATH`` atomically (a sibling file, then a rename), so it is safe to run while
the gateway is answering. Never writes into the LightRAG directory. Prints counts only
(chunks, documents, tokens, when) — no chunk text, ever.

Usage (repo root, or inside the gateway/worker container):

    .venv/bin/python scripts/rebuild_lexical_index.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import lexical  # noqa: E402


def main() -> int:
    try:
        summary = lexical.rebuild_index()
    except lexical.LexicalError as exc:
        print(f"lexical rebuild failed: {exc.reason}", file=sys.stderr)
        return 2
    print(f"lexical index rebuilt: {summary.get('chunks')} chunks / "
          f"{summary.get('documents')} documents / {summary.get('tokens')} tokens "
          f"(source mtime {summary.get('source_mtime')}, rebuilt {summary.get('rebuilt_at')})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
