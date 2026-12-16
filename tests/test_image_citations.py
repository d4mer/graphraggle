"""IMG-09 (GRAG-100): image-derived text is labelled where sources are shown.

Three layers, matching the investigation's two honest strengths:
the pure parsers (`app/image_citations.py`), the lexical leg (chunk text is visible ->
real positions in the Sources note and the generation prompt's image rule), and the
streamed path (only file paths are visible -> document-level notes from the state row's
IMG-08 counters, never page numbers). With `IMAGE_CITATION_NOTES_ENABLED` off no citation
ever carries the field: Sources blocks, door annotations and prompts are byte-identical.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import app.api as api
from app.image_citations import (
    annotate_from_chunk,
    annotate_from_document,
    count_annotated,
    has_image_markers,
    image_ingest_counts,
    marker_summary,
    merge_summary,
    note_text,
)
from app.openai_bridge import citation_annotations


def _run_async(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ── the pure parsers ────────────────────────────────────────────────────────


def test_marker_summary_reads_positions_and_never_invents_them():
    text = ("Body.\n[Image p.3]\nLEDGER 42-7\nBody 2.\n[Image p.3]\nagain\n"
            "[Image slide 2]\nchart\n[Image]\n[Image under \"Goals\"]\n")
    assert marker_summary(text) == {"pages": [3], "slides": [2], "unpositioned": 2}


def test_failed_image_markers_do_not_annotate():
    # `[Image p.9: not read]` contributed NO generated text; claiming image content
    # there would be its own kind of invention.
    assert marker_summary("[Image p.9: not read]\n") is None
    assert marker_summary("no markers at all") is None
    assert marker_summary("") is None and marker_summary(None) is None


def test_merge_unions_positions_per_document():
    a = marker_summary("[Image p.3]\ntext")
    b = marker_summary("[Image p.1]\ntext\n[Image]\n")
    merged = merge_summary(a, b)
    assert merged == {"pages": [1, 3], "slides": [], "unpositioned": 1}
    assert merge_summary(None, None) is None


def test_annotate_from_chunk_adds_or_leaves_alone():
    citation = {"file_path": "a.pdf"}
    out = annotate_from_chunk(citation, "[Image p.2]\nOCR")
    assert out["image_source"] == {"pages": [2], "slides": [], "unpositioned": 0}
    assert citation == {"file_path": "a.pdf"}          # input never mutated
    assert annotate_from_chunk(citation, "plain text") is citation


def test_annotate_from_document_uses_the_worker_counters():
    row = {"warnings_json": json.dumps(
        {"worker": {"image_ingest": {"read": 4, "blocks": 3}}})}
    out = annotate_from_document({"file_path": "d.pdf"}, row)
    assert out["image_source"] == {"document": True, "read": 4}
    zero = {"warnings_json": json.dumps({"worker": {"image_ingest": {"read": 0}}})}
    assert annotate_from_document({"file_path": "d.pdf"}, zero) == {"file_path": "d.pdf"}
    assert annotate_from_document({"file_path": "d.pdf"}, None) == {"file_path": "d.pdf"}
    broken = {"warnings_json": "not json"}
    assert "image_source" not in annotate_from_document({"f": 1}, broken)
    assert image_ingest_counts(None) is None


def test_note_text_vocabulary_is_fixed():
    assert note_text(None) == ""
    assert note_text({"document": True, "read": 2}) == " (contains text read from images)"
    assert note_text({"pages": [3], "slides": [], "unpositioned": 0}) == " (image text p.3)"
    assert note_text({"pages": [1], "slides": [2], "unpositioned": 0}) == \
        " (image text p.1, slide 2)"
    assert note_text({"pages": [1, 2, 3, 4, 5], "slides": [], "unpositioned": 0}) == \
        " (image text p.1, p.2, p.3 +2)"
    assert note_text({"pages": [], "slides": [], "unpositioned": 2}) == " (image text)"
    assert has_image_markers("[Image slide 1]") and not has_image_markers("no")
    assert count_annotated([{"image_source": {}}, {"file_path": "x"}]) == 1


# ── the Sources block ───────────────────────────────────────────────────────


def test_sources_block_renders_notes_only_when_the_citation_carries_one():
    clean = {"file_path": "docs/report.pdf"}
    noted = {"file_path": "docs/memo.docx",
             "image_source": {"pages": [2], "slides": [], "unpositioned": 0}}
    company_noted = {"file_path": "docs/deck.pptx", "company": "Northfield",
                     "image_source": {"slides": [1, 4], "pages": [], "unpositioned": 0}}
    block = api.build_sources_block([clean, noted, company_noted])
    lines = [line for line in block.splitlines()
             if line and not line.startswith("---") and not line.startswith("**Sources")]
    assert lines[0] == "1. report.pdf"
    assert lines[1] == "2. memo.docx (image text p.2)"
    assert lines[2] == "3. deck.pptx — Northfield (image text slide 1, slide 4)"


def test_door_entries_carry_the_note_only_when_present():
    entries = api.citation_entries([
        {"file_path": "a.pdf", "company": "Acme",
         "image_source": {"pages": [7], "slides": [], "unpositioned": 0}},
        {"file_path": "b.pdf"},
    ])
    assert entries[0]["image_note"] == "(image text p.7)"
    assert "image_note" not in entries[1]
    annotations, reason = citation_annotations(entries, base_url="http://gw",
                                               limit=0, enabled=True)
    assert reason is None
    titles = [a["url_citation"]["title"] for a in annotations]
    assert titles == ["a.pdf — Acme (image text p.7)", "b.pdf"]
    # flag-off shape: no image_note key, title exactly as before
    plain_annotations, _ = citation_annotations(api.citation_entries(
        [{"file_path": "b.pdf"}]), base_url="http://gw", limit=0, enabled=True)
    assert plain_annotations[0]["url_citation"]["title"] == "b.pdf"


# ── the lexical leg: chunk text visible -> real positions + prompt rule ─────

IMAGE_CHUNK_TEXT = ("Throughput rose.\n[Image p.3]\nTHROUGHPUT 2026 Q3 42\n"
                    "(image description, generated: A bar chart.)")


class LexicalCitationCase(unittest.TestCase):
    """Same rig as test_lexical_bridge (real FTS5 index, mocked upstream), with one
    image-bearing dense chunk."""

    CHUNK_DENSE = "chunk-" + "2" * 32
    CHUNK_LEX = "chunk-" + "1" * 32

    def setUp(self):
        from app import lexical
        self.lexical = lexical
        self.dir = Path(tempfile.mkdtemp(prefix="image-cite-lex-"))
        self.db = str(self.dir / "lexical_index.sqlite3")
        store = {
            self.CHUNK_LEX: {"content": "Warehouse renewal notice NC-3617 filing.",
                             "file_path": "docs/renewal.txt", "full_doc_id": "doc-lex"},
            self.CHUNK_DENSE: {"content": IMAGE_CHUNK_TEXT,
                               "file_path": "docs/ecommit.pdf",
                               "full_doc_id": "doc-dense"},
        }
        (self.dir / lexical.KV_CHUNKS_FILENAME).write_text(json.dumps(store),
                                                            encoding="utf-8")
        lexical.rebuild_index(chunks_dir=str(self.dir), db_path=self.db)
        self._saved = {}
        for name, value in {
            "lexical_index_path": self.db, "lexical_top_n": 40, "lexical_rrf_k": 60,
            "bridge_sources_enabled": True, "bridge_keyword_supply": False,
            "bridge_rewrite_enabled": False, "bridge_task_shortcircuit": False,
            "company_from_question": False, "company_scope_enforcement": "citations",
            "bridge_history_turns": 0, "bridge_empty_retries": 0,
            "bridge_lexical_enabled": True, "image_citation_notes_enabled": True,
        }.items():
            self._saved[name] = getattr(api.settings, name)
            setattr(api.settings, name, value)

    def tearDown(self):
        for name, value in self._saved.items():
            setattr(api.settings, name, value)

    def _run(self):
        prompts: list[str] = []

        async def post_json(path, payload):
            if path == "/query/data":
                return {"data": {"chunks": [{"chunk_id": self.CHUNK_DENSE,
                                              "content": IMAGE_CHUNK_TEXT,
                                              "file_path": "docs/ecommit.pdf"}],
                                 "references": []}}
            if path == "/query":
                prompts.append(payload["query"])
                return {"response": "Throughput rose to 42. (Source: docs/ecommit.pdf)"}
            raise AssertionError(path)

        async def proxy(*args, **kwargs):
            raise AssertionError("the lexical answer must not also stream")

        sink: list[dict] = []
        captured: list[dict] = []
        with patch.object(api, "client") as client, patch.object(api, "emit_bridge_log") as emit:
            client.proxy = AsyncMock(side_effect=proxy)
            client.post_json = AsyncMock(side_effect=post_json)
            emit.side_effect = lambda fields, **kw: captured.append(kw)
            answer = _run_async(api.answer_ollama_bridge_direct(
                {"model": "lightrag:latest",
                 "messages": [{"role": "user",
                               "content": "What was the 2026 throughput figure?"}]},
                citation_sink=sink))
        return answer, prompts, sink, captured

    def test_citation_carries_the_page_and_the_sources_line_says_so(self):
        answer, _prompts, sink, captured = self._run()
        assert "(image text p.3)" in answer
        assert sink[0]["image_source"] == {"pages": [3], "slides": [], "unpositioned": 0}
        assert captured[-1]["image_cited"] == 1

    def test_generation_prompt_gets_the_image_rule_when_material_has_markers(self):
        _answer, prompts, _sink, _captured = self._run()
        assert prompts and "OCR/vision model" in prompts[0]

    def test_flag_off_no_field_no_note_no_rule(self):
        api.settings.image_citation_notes_enabled = False
        answer, prompts, sink, captured = self._run()
        assert "(image text" not in answer
        assert all("image_source" not in citation for citation in sink)
        assert prompts and "OCR/vision model" not in prompts[0]
        assert captured[-1]["image_cited"] == 0


# ── the streamed path: only file paths visible -> document-level notes ──────


class _Resp:
    def __init__(self, content: bytes):
        self.content = content


class StreamedCitationCase(unittest.TestCase):
    def setUp(self):
        self._saved = {}
        for name, value in {
            "bridge_lexical_enabled": False, "bridge_sources_enabled": True,
            "bridge_keyword_supply": False, "bridge_rewrite_enabled": False,
            "bridge_task_shortcircuit": False, "company_from_question": False,
            "bridge_history_turns": 0, "bridge_empty_retries": 0,
            "image_citation_notes_enabled": True,
        }.items():
            self._saved[name] = getattr(api.settings, name)
            setattr(api.settings, name, value)
        self.rows = [
            {"path": "docs/report.pdf",
             "warnings_json": json.dumps(
                 {"worker": {"image_ingest": {"read": 2, "blocks": 2}}})},
            {"path": "docs/plain.txt", "warnings_json": None},
        ]
        body = json.dumps({"references": [{"file_path": "docs/report.pdf"},
                                          {"file_path": "docs/plain.txt"}]}) + \
            "\n" + json.dumps({"response": "The chart says 42."})
        self.proxy = AsyncMock(return_value=_Resp(body.encode("utf-8")))

    def tearDown(self):
        for name, value in self._saved.items():
            setattr(api.settings, name, value)

    def _run(self):
        captured: list[dict] = []
        lookups: list[list[str]] = []

        async def fake_lookup(paths):
            lookups.append(list(paths))
            return [row for row in self.rows if row["path"] in paths]

        with patch.object(api, "client") as client, \
             patch.object(api, "emit_bridge_log") as emit, \
             patch.object(api, "get_documents_by_paths", fake_lookup):
            client.proxy = self.proxy
            client.post_json = AsyncMock()
            emit.side_effect = lambda fields, **kw: captured.append(kw)
            answer = _run_async(api.answer_ollama_bridge_direct(
                {"model": "lightrag:latest",
                 "messages": [{"role": "user", "content": "chart number?"}]}))
        return answer, captured, lookups

    def test_flag_on_adds_document_notes_without_inventing_positions(self):
        answer, captured, lookups = self._run()
        assert "report.pdf (contains text read from images)" in answer
        assert "2. plain.txt" in answer                       # unread row: no note
        assert "(image text" not in answer                     # no positions claimed
        assert lookups and set(lookups[0]) == {"docs/report.pdf", "docs/plain.txt"}
        assert captured[-1]["image_cited"] == 1

    def test_flag_off_no_state_lookup_and_byte_identical_block(self):
        api.settings.image_citation_notes_enabled = False
        answer, captured, lookups = self._run()
        assert lookups == []                                   # no state join at all
        assert "1. report.pdf\n2. plain.txt" in answer
        assert "image" not in answer
        assert captured[-1]["image_cited"] == 0

    def test_unattributed_path_gets_no_note(self):
        self.rows = []                                          # store knows nothing
        answer, _captured, _lookups = self._run()
        assert "contains text read from images" not in answer
