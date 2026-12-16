# Worker: lexical leg fixes from Hermes' validation (Plane GRAG-105, id 8e98b2f1-1855-4729-8180-32b5354432a2; operator GO 2026-12-16)

Follow agents/plane-workflow.md (In Progress, comments, In Review, never Done). Rules as for GRAG-104: worktree, full suite green with the exact line, no push, synthetic data only, flag stays OFF, no production change. Small row: do it before moving on to the next image row if you are between rows; if IMG-07 is in progress, finish IMG-07 first.

Basis (Hermes, real production chunks, shipped code e73815e): fusion worked (81 -> 93 on the 100 probes, 0 regressions), with two findings.

## 1. Chunk-id regex (robustness)
The real `/query/data` chunk ids on this stack look like `doc-<hex32>-chunk-NNN`. `app/lexical.py` `_CHUNK_ID_RE` accepts only `chunk-<hex16,>` or bare hex32+, so every dense item fell back to the content-hash key. It matched 20/20 anyway, but a whitespace/normalisation difference would double-slot a chunk and dilute the pool. Widen the pattern to accept `doc-<hex>-chunk-<digits>` (and keep the old shapes), so trusted ids are used when present and the content hash remains the fallback. Add tests with ids of the real shape (synthetic hex), including: id match preferred over hash, mixed lists (some ids, some hashes), and no double-slotting when the same chunk arrives once with an id and once without.

## 2. Stemmer as a setting
Hermes measured (BM25 hit@20 on 30 source-avoiding paraphrases, offline): no stemming 14, Porter 10; on original wording 24 vs 23. The stemmer shipped always on. Add `LEXICAL_STEMMER` (values `none`, `porter`; DEFAULT `none`) so the FTS5 table is built with `tokenize='unicode61'` (none) or `'porter unicode61'`. The index must record which tokenizer it was built with (in its meta) and the query path must refuse (fall back with a new fallback reason `index_tokenizer_mismatch`, counter logged) when the configured setting differs from the built index, with a clear message that a rebuild is needed (POST /lexical/rebuild or the script). Document the setting, the default and why in docs/05-known-good-config.md (live-doc rule applies), and in the change log. An optional dual-index is NOT wanted now.

## Tests
Flag-off equivalence stays; rebuild with each tokenizer; mismatch fallback; stemmed vs unstemmed behaviour on a small synthetic vocabulary-variant fixture (plural/singular) proving the switch changes matching; existing lexical tests updated only where the default changed (state which).

Hand back as usual with the exact suite line and a note for Hermes: after merge Hermes re-runs the retrieval comparison with `LEXICAL_STEMMER=none` on the stored keyword lists (no new LLM calls).
