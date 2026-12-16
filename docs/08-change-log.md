# Change Log

## Important Fixes Discovered During Setup

1. Correct LightRAG image tag is:

```yaml
ghcr.io/hkuds/lightrag:v1.5.7   # was v1.4.15; production moved on 2026-10-09 and
                                # compose.yml was reconciled on 2026-10-11
```

2. Correct embedding model is:

```bash
EMBEDDING_MODEL=mxbai-embed-large-v1   # SUPERSEDED 2026-10-18: see the BGE-M3 entry below
```

3. Text files must ingest via LightRAG `POST /documents/text`

4. Binary/office files should continue using `POST /documents/upload`

5. Ignore `source_docs/__enqueued__` in the worker

6. Uploads should remain in `uploads/`

7. `gateway-api` and `ingest-worker` must use local build config and `pull_policy: never`
   *(partly superseded 2026-12-14: `pull_policy: never` stays, and is now more important than
   before — but `build:` is no longer in `compose.yml`. A rebuild from the host's working tree
   shipped the wrong code often enough to become a rule; see the 2026-12-14 entry "the gateway
   image is pinned, and nothing builds it by accident")*

8. LightRAG container command must pass flags only, not `lightrag-server` again

9. Gateway-to-LightRAG networking was validated internally using:

```bash
podman exec rag-gateway-api curl -i http://lightrag-server:9621/health
```

10. Final smoke test validated full retrieval and citations from `rag-smoke.txt`

## 2026-10-11 — LightRAG input directory (production fix, now carried in `compose.yml`)

Production was fixed so Office/PDF files ingest on LightRAG v1.5.7; the repo
`compose.yml` now matches it so the next deploy does not undo it.

1. **Root cause.** LightRAG uses two settings for one directory: the **`--input-dir`
   CLI argument** (where `/documents/upload` writes) and the **`INPUT_DIR` environment
   variable** (where the parser looks the file up; image default `/app/data/inputs`).
   They were different, so every binary upload parsed as:
   `Parse worker failed (native): legacy source file not found`.
2. **Second cause.** The input dir also overlapped the folder the ingest worker scans
   (`source_docs/`), so uploading a file that is already there returned:
   `HTTP 409 — Input directory already contains a file with the same canonical basename`.
3. **Fix.** LightRAG gets an input dir of its own, with `--input-dir` and `INPUT_DIR`
   equal to `/data/lightrag_inputs`, mounted from `./lightrag_inputs`.
   `./source_docs:/data/source_docs` stays mounted. Canary `.docx` and `.pdf` both
   ingested afterwards.
4. **Operator requirements.** `lightrag_inputs/` must **exist on the host and be
   world-writable (`777`)** before the first start (`mkdir -p lightrag_inputs && chmod
   777 lightrag_inputs`). It is gitignored. **Removing/recreating that host directory
   leaves the bind mount stale — restart `lightrag-server` after doing it.**
5. **Ports/images now in `compose.yml`:** LightRAG `v1.5.7` on host `9621` (was
   `v1.4.15` / `9622`), gateway host `8020` (was `8000`), Open WebUI `0.11.4` on host
   `3010` (was `main` / `3000`). *(Open WebUI has since moved: `compose.yml` pins
   `0.12.0` from **2026-10-14** — see the release entry below; the `0.11.4` above is
   what that 2026-10-11 cutover recorded.)*
6. **Secrets.** Open WebUI's HyperQwen key is parameterised:
   `OPENAI_API_KEYS: "${OPENWEBUI_OPENAI_API_KEYS:-}"`. Set **`OPENWEBUI_OPENAI_API_KEYS`**
   in the host `.env`; no key value ever goes in the repo. There is no `.env.example`.
7. **Guard test:** `tests/test_compose_config.py` fails if `--input-dir` and `INPUT_DIR`
   ever diverge, if the input dir becomes the worker-scanned `source_docs` dir, if an
   image tag drifts to `latest`/`main`, or if a literal key value appears under any
   `*KEY*` environment entry.

## Packet-24 — OpenWebUI task prompts are capped before forwarding

1. `BRIDGE_TASK_MAX_CHARS` (default `0` = off; set e.g. `24000` to enable) bounds the `### Task:` prompt the bridge forwards to LightRAG `mode=bypass`, where no retrieval truncation runs. When enabled the bridge keeps the first 25% of the budget (the task header) and the last 75% (the most recent chat turns), joined by `[...truncated...]`. The bridge log line always gains `prompt_chars`, plus `forwarded_chars` on task requests — lengths only, never prompt text, and they are on whether or not the cap is.

## Production Releases

All deploys are on the Thinkpad (`~/rag-project`, Docker). Rollback is always
`docker tag local/rag-gateway:<rollback-tag> local/rag-gateway:latest && docker compose up -d --no-deps gateway-api`.

1. **2026-10-07 — packet-20** (gateway-supplied high/low-level keywords) deployed.
2. **2026-10-07 — packet-21** (standalone-query rewrite of follow-ups before retrieval) deployed.
3. **2026-10-08 — packet-23** (one retry when `/query/stream` returns an empty answer) deployed. Rollback tag `local/rag-gateway:pre-packet-23` = `31395c52e22e`.
4. **2026-10-09 — packet-24** (`prompt_chars` / `forwarded_chars` bridge logging; task-prompt cap shipped **OFF**, `BRIDGE_TASK_MAX_CHARS=0`) deployed as image `local/rag-gateway:p24` (`4629dcab0bea`, built from `c89b293`). Rollback tag `local/rag-gateway:pre-packet-24` = `68c1631d7dd3`.
5. **2026-10-09 — reboot drill:** all 20 containers on the host came back by themselves ~1 min after boot with 0 restarts; the Hermes agent seat does not come back and must be relaunched (see `11-first-5-minutes-after-reboot.md`).
6. **2026-10-09 — backup/restore drill:** SQLite online-backup API for `state/ingest.db` + quiescent copy of `lightrag_store/` (218 MB, 3 s) + sha256 manifest; restore verified (0 manifest mismatches, 272 documents, 12 store files equal). Backups in `~/rag-project/backups/`.
7. **2026-10-09 — rc1 quality baseline** (36 probes × 3 draws, automatic scoring): single-fact 1.00, multi-fact 0.83, follow-up 0.89, cross-document 0.56, unanswerable-refusal 0.67; 0 empty answers; median latency 178 s.
8. **2026-10-14 — Open WebUI `0.11.4` → `0.12.0`** deployed on the Thinkpad: canary on a data copy, then cutover. DB migrated (6 revisions), **downgrade unsupported**; rollback = restore the backup tarball. Bridge contract unchanged (task short-circuit verified). `compose.yml` and `05-known-good-config.md` now pin `0.12.0` so the next deploy does not downgrade production.
9. **2026-10-15 — rc-2 deployed.** Tag `rc-2` = commit `11b1833`. Both `rag-gateway-api` and `rag-ingest-worker` now run `local/rag-gateway:rc2` (image `d0f31398fec5`), built from the lead's git-archive tarball (23 files, sha256-verified). The previous image `4629dcab0bea` (`p24` = rc-1) is kept as `local/rag-gateway:pre-rc2`. No `.env` change; `COMPANY_AWARE_DEDUPE` stays absent, so it remains **off**.
   What is now live in the worker and the gateway: TODO #2 (lifecycle transition table + compare-and-set write-backs + the CAS refused-write log), TODO #3 (one duplicate rule shared by upload and scan, always-on skip rules), packet-27 (`python-pptx` text extraction with a pure-stdlib fallback), and the `tests/conftest.py` test-environment defaults. Packet-18's dedupe hardening was **already** live — the worker has run rc-1 (`4629dcab0bea`) since 2026-10-10, so the docs' earlier claim that it sat on a pre-packet-18 build (`d9d9ce2307a2`) was wrong and is corrected in `05-known-good-config.md`.
   State DB backup taken before the release: `~/rag-project/backups/pre-rc2-20261015T083456Z/`. Acceptance checks all passed; a 5-minute observation window after the cutover logged 0 errors and 0 refused writes, with document status counts unchanged (10 `ingested`).
   Rollback — gateway: `docker tag local/rag-gateway:pre-rc2 local/rag-gateway:latest && docker compose up -d --no-deps gateway-api`. Worker (needs an override file, because the worker is not retagged separately): `docker compose -f compose.yml -f compose.rollback-rc2.yml up -d --no-deps ingest-worker`. Note: **`compose.rollback-rc2.yml` exists only on the Thinkpad** — this repo contains just `compose.yml`, so the worker rollback path currently depends on a file that is not under version control. Flagged, not changed: committing it (or the `pre-rc2` tag convention) is an operator/lead call.
   Recorded with this release: the live Thinkpad `compose.yml` inlines the Open WebUI OpenAI key while the repo keeps `${OPENWEBUI_OPENAI_API_KEYS:-}`. The operator has **accepted** that difference as a risk (single-user machine on a LAN); no rotation is scheduled. No key value belongs in this repo.

### Pending

1. ~~`rag-ingest-worker` is still running image `d9d9ce2307a2`, an old build from before packet-18.~~ **Corrected and resolved 2026-10-15:** that premise was stale — the worker has run rc-1 (`4629dcab0bea`) since 2026-10-10, and both gateway and worker now run rc-2 (`d0f31398fec5`).
2. ~~The repo `compose.yml` still pins `ghcr.io/hkuds/lightrag:v1.4.15` and maps LightRAG on host port `9622`.~~ **Resolved 2026-10-11 (packet-26):** `compose.yml` now pins `v1.5.7`, maps `9621:9621`, gives LightRAG its own `INPUT_DIR`/`--input-dir`, and is covered by `tests/test_compose_config.py`.
3. `BRIDGE_REWRITE_SEED_LL` (GRAG-41 seed) is off and undeployed.
4. ~~Repo changes not yet deployed (worker image still pre-packet-18): TODO #2, TODO #3, `COMPANY_AWARE_DEDUPE`, `tests/conftest.py`.~~ **Resolved 2026-10-15 by rc-2**, except that `COMPANY_AWARE_DEDUPE` is deliberately still off (see `05-known-good-config.md`, *Settings Shipped Dark*): the 2026-10-14 probe showed LightRAG already dedupes identical bytes globally, so that flag would only split duplicate accounting, not make duplicates queryable.

## 2026-10-18 — structure-aware ingest reaches PDF, DOCX and PPTX (flag-gated)

`STRUCTURE_CHUNKING_ENABLED` no longer covers only the text path. When it is on, the worker
extracts PDF (`pdftotext -layout` first, `pypdf` as fallback), DOCX (`python-docx`, with a
stdlib OOXML reader as fallback) and PPTX (already extracted) and submits them through
`POST /documents/text` with the `chunking` object, so `app/structure_chunker.py` chooses the
cuts and LightRAG is told to cut only there. Table rows arrive with the header row repeated;
PDF rows that the text layer split across 3-8 physical lines are reassembled into one row
before chunking; repeated page headers are dropped and counted.

- **This deliberately amends setup rule 4 above** ("binary/office files should continue using
  `POST /documents/upload`") for PDF/DOCX, and only while the flag is on. Flag off: the
  request body, the route and the state row are what they were before. The dedupe hash is
  still `sha256` of the original file bytes, so re-chunking can never change identity.
- Row shape change: `app/pptx_extract.py` now emits canonical pipe rows (`| a | b | c |`,
  leading and trailing bar). `app/structure_chunker.py` reads a leading bar as a table; a
  mid-line-only `a | b` reads as prose and loses the header-repetition protection.
- New dependencies in `requirements.txt`: `python-docx==1.1.2`, `pypdf==5.3.0`. Both are
  optional at run time (see fallbacks above). The pins were chosen without network access:
  confirm they resolve on the next image build.
- New settings are listed in `docs/ops/loop/README.md`. Every failure mode falls back to
  today's route with the reason on the state row.
- `scripts/chunk_embed_bench.py` gained `--embed-tokenizer` (the served embedder's own
  window test, local files only, never downloaded), `--text-copies-dir`, `--budgets`
  (`recall@T` by tokens) and the `LOST TEXT` gate (exit 4 for a structure arm that dropped
  text, `--allow-lost-text` to override). Probe fields `source_kind`, `row_key`, `row_value`
  drive the source-kind split and `row_intact%`.
- Not verified: `chunk_token_size` ≥ largest piece is asserted per document, but what
  LightRAG 1.5.7 does with a piece larger than `chunk_token_size` under
  `split_by_character_only` is still an unknown (Hermes to confirm from the image source).

## 2026-10-18 — BGE-M3 is the only embedder; chunk size has no cap, the window does

mxbai-embed-large-v1 is retired from defaults, docs, tests and the benchmark configs. BGE-M3
(`bge-m3-mlx-fp16`, dense 1024-dim, real window 8192 tokens) is the only embedder the stack
names. The older 512-token window is what made 1200-token chunks fail silently, so the
configuration is stated in terms of the window instead of a size target.

- **No chunk-size cap.** `STRUCTURE_CHUNKING_MAX_PIECE_TOKENS` (7500 = window − margin) is the
  only ceiling and the only reason to cut. A piece is a natural unit — a whole section, a whole
  table, a run of turns on one topic — split only when it cannot fit the window, and then at its
  best internal boundary (sub-heading → paragraph → table row with the header repeated → turn →
  sentence), never at a token count. `chunk_token_size` sent to LightRAG is
  `largest piece + margin`, asserted per document, upload fallback otherwise.
- **Merge floor, not a target.** `STRUCTURE_CHUNKING_MIN_PIECE_TOKENS` (150) welds a too-small
  unit to its neighbour, which is what fixes the 596-piece PDF without limiting the maximum. A
  heading never stands alone; a section heading rides on its first content, including before a
  large table. `STRUCTURE_CHUNKING_MERGE_UNTIL=floor` (default) keeps one natural unit per
  piece; `window` chains small neighbours to the window and is the benchmark's comparison knob.
- **Topic-shift segmentation** for flat text and transcripts (`STRUCTURE_CHUNKING_EMBED_URL`):
  windows of turns/sentences embedded with BGE-M3, cut at TextTiling depth minima. The call
  lives in `app/topic_embedder.py` — batched, bounded per document, cached by
  sha256(model+text), and it refuses the LightRAG (9621) and gateway (8020) ports. With no URL,
  or an unreachable server, the deterministic fallback cuts at unit boundaries near the window
  and `structure_chunking_topic_method` records which happened.
- **Transcript labels found by repeated behaviour, not line count**: `(Name)`, `(Name):`,
  `Name 12:34`, bracketed timestamps, and labels inside one long line (a monolithic minutes
  file is split into turns before anything is counted). A parenthesised label that alternates
  strictly with one other label — or heads two enormous lines — is a speaker even when the word
  is a pronoun (`(They)` / `(You)` across 40 lines), which is the shape five real transcripts
  were using. Stage directions are never rescued. A turn longer than the window is split inside
  the turn.
- **PDF backend is recorded** as `structure_extract_backend` (`pdftotext-layout` or `pypdf`),
  because row reassembly depends on the column positions only `pdftotext -layout` reproduces
  (Hermes' run: 803 rows rejoined with poppler, 0 with pypdf). `poppler-utils` is therefore a
  Containerfile/image dependency worth pinning — escalated to the lead.
- **`app/embed_tokenizer.py` reads BGE-M3's own files** (`tokenizer.json`,
  `tokenizer_config.json`, `special_tokens_map.json`): Unigram vocabulary, `added_tokens`
  specials, the XLM-R pre-tokenizer punctuation split, and byte fallback, so a character the
  vocabulary cannot represent costs its three UTF-8 byte tokens instead of one — the case most
  likely to be silently truncated. Local files only; nothing is ever downloaded.
- Benchmark configs are BGE-M3 only: `fixed-350-50` and `fixed-1200-100` as references, and
  `structure` arms at 700/1500 with headers true/false/shuffled. The mxbai arms are gone.
- Not verified offline: real BGE-M3 similarity behaviour (the threshold 0.30 was set on synthetic
  vocabularies, so the first real run should print the depth distribution before it is moved);
  the topic pass against the served oMLX embedder; `tokenizer.json` handling against the real
  249,997-entry BGE-M3 vocabulary (synthetic XLM-R-shaped files only — Hermes' load of the real
  files reported `unigram-249997-entry-local+2special`); and what LightRAG does with an oversize
  piece under `split_by_character_only`.

## 2026-10-19 — no structure-path piece is ever over the window; two-line and marker-broken transcripts are read

Hermes' ingest lost two documents to the structure path itself: a flat document arrived as one
unit, the topic pass found no topic change inside it and returned it whole, and the fit check
then sent the file back to LightRAG's default chunker — a worse cut *and* no structure. Three
fixes, all in `app/structure_chunker.py` / `app/transcript_prep.py`:

- **An over-window unit is always split, whatever produced it.** Every path that can hand back a
  body bigger than the window now goes through `_split_oversize`: the flat/topic path, the
  paragraph-block path, and an over-window turn inside a transcript. A final pass before pieces
  are built catches any unit that still exceeds it and records `unit-over-window(split)`. Pieces
  are **balanced**: a tail leftover is welded sideways into its neighbour while the neighbour
  still fits, so the splitter never emits "one full piece plus a stub". The one thing it will
  not do is invent text — a single word longer than the window stays, warned as
  `unit-over-window(one-unsplittable-word)`, and the document goes to the upload route as before.
- **A bug in the splitter's own sentence detection:** `_TERMINAL.match(word)` matches at the
  **start** of a word, so the branch that prefers sentence boundaries never fired on real text.
  Every over-budget block was being cut at whitespace *inside a sentence*. It is `search` now,
  which is what the other two call sites already used.
- **Two-line meetings are transcripts.** `uniform_label_speaker_set` accepts a file when every
  non-empty line opens with a short parenthetical label, at least two distinct labels appear, no
  label is a stage direction, and each label has a body of real length. That is shape, not
  repetition, so it catches a call written as `(They) …6,000 tokens…` and `(You) …6,000 tokens…`
  where nothing repeats. The label has to be name-shaped (≤2 words, ≤24 characters): a heading
  followed by a parenthesised paragraph, and a contents page of short paren labels, stay prose.
- **A stage direction no longer breaks a speaker rotation.** `(Ana) … (They) … (Cross-talk) …`
  used to fail the period-two test because the marker line interrupted the pattern. Markers are
  dropped from the sequence *before* the pattern is read, so the rotation is still recognised —
  and a file of only stage directions is still not a transcript.
- Tests: 21 new cases in `tests/test_structure_chunker.py` (window invariant across every kind,
  balanced splits, whole-word hard split of a sentence-less blob, unsplittable-word reporting,
  two-turn monoliths and their false positives, marker-broken rotations and the three-voice
  limit). Suite: **1107 passed, 166 subtests**.

## 2026-10-19 — a piece below the merge floor is welded, and an oversize split comes out even

Hermes' chunkrun6 rerun applied to 8 of 10 documents with no over-window pieces, but doc01 (the
two-turn monolith) ended in a 28-token piece: a trailing turn the turn packer could not absorb
because its neighbour was already full, so it stood alone with a context header costing more than
its content. Two fixes, both in `app/structure_chunker.py`:

- **The merge floor now applies to the finished document, not only inside one unit.** After every
  cut is decided, any piece below `STRUCTURE_CHUNKING_MIN_PIECE_TOKENS` (150) that is not the
  document's only piece is welded into the **previous** piece — a document reads forward — or the
  next one when there is no previous. It covers every kind, including a trailing standalone turn
  and a label-only line. If both joins would push past the window the piece is left alone and the
  row says so: warning `stub-piece-cannot-merge`, stats `stub_pieces_merged` / `stub_pieces_left`.
  Nothing is ever dropped to make a piece fit.
- **An oversize split is balanced.** `_split_oversize` used to fill to the window and dump the
  remainder, so a monolithic turn came out `13,500 / 13,500 / 3,700` characters: two pieces a
  reader can use and one orphan. `_rebalance_parts` re-places the boundaries at the sentence nearest
  each k-th of the total, so the pieces are roughly equal **and the piece count is a promise, not an
  outcome** — a document that split evenly keeps exactly the pieces it had (the chunkrun7 benchmark
  build compares counts, and an unnecessary move there would be a regression).
- **Where the two rules hand over.** A part at or above the merge floor that is far smaller than its
  neighbours is a badly drawn boundary → equalise it. A part *below* the floor is the stub question
  → the document rule answers it (weld, or leave and warn). Letting the rebalancer handle the
  below-floor case instead pushes every piece well under the window and costs retrieval capacity:
  that variant is caught by the benchmark's coverage gate, which is why the handover is explicit and
  controlled.
- Tests: 10 new cases in `tests/test_structure_chunker.py` (trailing stub turn, leading stub,
  label-only trailing line, a stub whose every join would break the window, previous-then-next
  neighbour preference, a one-piece document keeps its small piece, a no-stub-under-the-floor sweep
  across kinds, equal-thirds balancing, an already-even split left byte-identical, balance holding at
  every window that forces a split). Suite: **1117 passed, 174 subtests**.
- Verified unchanged, piece counts and sizes identical: the 19k/56k/130k-token flat documents, the
  flat document with the topic pass on, the sentence-less blob, the 7,500-window two-turn monolith,
  the 40-section headed document, the 1,200-row table, and the name+pronoun rotation. Only
  stub-bearing shapes and one runt-bearing split moved.

## 2026-10-19 — the cut marker survives LightRAG's input sanitiser (stack2 post-mortem)

Ten documents went through the structure path in the stack2 run and eight arrived as **one
segment**. The cause was ours: the piece delimiter was `\n\n\x1e\n\n`, and LightRAG sanitises
the whole document field (`sanitize_text_for_encoding` → `strip_control_characters`) **before**
it splits anything. `\x1e` is in the C0 range it deletes, so the marker vanished, the pieces
joined into one block, and under `split_by_character_only` the result was either one whole
document or `ChunkTokenLimitExceededError`. A ninth document, doc08, failed on
`chunk_token_size` 2579 against a segment LightRAG counted at 2592: the size was measured in
the wrong tokenizer family.

Fixed in `app/`:

- **`app/lightrag_text.py` (new)** — the offline stand-in for that pipeline:
  `normalise_for_lightrag` (C0 except tab/newline, DEL, lone surrogates, zero-width and format
  characters, CRLF folding), `sanitize_like_lightrag`, `stripped_characters`,
  `is_survivable_delimiter`, `is_conservative_marker`, and `pieces_survive`, which replays
  sanitise → split → compare against the plan.
- **Printable markers only.** `DELIMITER_CANDIDATES` is now
  `\n\n<<<CHUNK-BREAK>>>\n\n` and three longer siblings. When every candidate already sits in
  the text, the picker escalates to a marker built from the document's own sha256 — same input,
  same marker, every run. An explicit delimiter made of characters the pipeline strips is
  **refused instead of obeyed**.
- **The payload is a join, not a wrap.** No marker at either end: the field is stripped before
  it is split, and an edge marker loses its newlines, which leaves a payload that no longer
  contains the delimiter it named. `N` pieces carry `N-1` markers.
- **The plan is stated over the stored text.** `chunk_document` normalises on entry, so a form
  feed from a page break cannot sit in a piece and disappear on the way in. Which characters
  went, and how many, is recorded: `structure_chunking_stripped_chars` on the state row.
- **Four checks before submission**, any one of which falls back to today's route: marker count
  (`N-1`), payload sizing, the survival replay (`structure_chunking_sanitiser_check`), and the
  embedder-window check.
- **`chunk_token_size` is measured in LightRAG's tokenizer family** — tiktoken `cl100k_base`
  when installed, otherwise the chunker's documented conservative over-count — never in BGE-M3
  tokens, and then **re-measured against the payload's own segments**, which is what the image
  will count. The basis is recorded as `structure_chunking_chunk_token_basis`; the embedder count
  stays where it belongs, on the 8192-token window.

Tests: `tests/test_lightrag_text.py` (14) plus delimiter, sizing and worker replay cases in
`tests/test_structure_chunker.py`; the shape-invariant helper now replays the sanitiser for
**every** fixture at three budgets. Suite: 1148 passed, 174 subtests. Eleven sabotage controls,
all red, tree restored byte-identical.

## 2026-10-20 — the sanitiser imitation is now a parity implementation (golden fixture)

Hermes ran the real `lightrag.utils.sanitize_text_for_encoding` inside `lightrag-server2` over
62 fixed strings and compared it with `sanitize_like_lightrag`: **18 of 62 differed**. Attempt 2
of the ingest brief stopped at that gate, as designed, and nothing was ingested. The imitation
had been written from the documented behaviour, and the documentation was not the function.

What the image actually does, in order (`utils.py:5529-5566`):

1. `text.strip()` — the whole field
2. `html.unescape(text)` — **one** pass (`&amp;lt;` → `&lt;`)
3. delete lone surrogates and `U+FFFE`/`U+FFFF`
4. delete C0 except `\t` `\n` **and `\r`**, plus DEL
5. `text.strip()`

So the earlier imitation was wrong in both directions: it folded CR (the image keeps every
carriage return) and it deleted zero-width/format characters (the image keeps all of them,
including the 46 `U+200B` in `OrderBook.docx`), and it never expanded entities.

- `app/lightrag_text.py` rewritten to that order. Parity is asserted over the fixture pair
  `tests/fixtures/sancmp_tests.json` + `sancmp_real.json` in `tests/test_sanitiser_parity.py`:
  **62/62 byte-identical** (inputs and outputs travel as hex; lone surrogates are decoded with
  `surrogatepass`).
- `normalise_for_lightrag` (plan time) applies the **deletions only** — never the unescape, which
  must run exactly once in the image, and never the field strip. Format characters stay in the
  plan because they stay in the stored chunk.
- Entities can **invent a cut**: `&#10;&#10;&#60;&#60;&#60;CHUNK-BREAK&#62;&#62;&#62;&#10;&#10;`
  is not a marker in the file and is one after step 2. `pick_delimiter` now tests every candidate
  against the unescaped text as well, and `pieces_survive` refuses any payload whose delimiter
  count changes under unescaping — falling back to `/documents/upload` with
  `structure_chunking_reason` naming the entity hazard. `structure_chunking_html_entities` records
  how many expansions to expect.
- The replay compares **exactly**: `_stored_form` models the real function's strip at the
  payload's two outer edges only (first piece lstripped, last rstripped, interior untouched).

Suite: 1179 passed, 2 warnings, 236 subtests (62 of them the golden parity) in 6.8s. Controls:
`/tmp/parity_controls.py` — 15 sabotages, **13 RED**, 2 honestly green: removing the *leading*
field strip, and removing both strips, change nothing on the fixture — for this composition
`strip ∘ f` and `f ∘ strip` agree, verified over 9,261 generated strings, so the fixture cannot
pin step 1 on its own.

## 2026-10-20 — all-caps headings and key/value lists (two chunker defects)

- `app/structure_chunker.py` `_is_all_caps_heading` used `_TERMINAL.match(stripped)`. `_TERMINAL`
  is `[.!?\u2026]$`, so `.match` can only ever succeed on a one-character string: an all-caps
  **sentence** ("FREIGHT COSTS ROSE IN MARCH.") passed the terminal test and became a heading,
  opening a section and writing itself into every header of the pieces under it
  (`Section: FREIGHT COSTS ROSE IN MARCH.`). Now `.search`, as every other use of `_TERMINAL`
  already was. `"FREIGHT COSTS"` is still a heading; `"FREIGHT COSTS."` is not.
- `app/transcript_prep.py` read a capitalised key/value list as a transcript: `Vendor: depot 0.`
  ×N is one label heading every line, which is exactly what the `single_voice` gate accepts as a
  one-voice recording. Two rules, each with its own test:
  1. **Field keys are not speakers** (`_FIELD_KEY_LABELS`, rejected in `_clean_name`, the same
     family that already refused `Note:` and `Q:`/`A:`): attribute nouns — vendor, contact,
     status, price, quantity, model, serial, depot, tariff … Human **roles** are deliberately
     absent (`Chair:`, `Witness:`, `Counsel:` are speakers in minutes and depositions).
  2. **A conversation comes back to a voice; a list does not.** When every label's lines sit in
     one contiguous block and no label ever returns after another intervened, and the median
     labelled body is a value rather than speech (≤ 6 words), the document is left alone even if
     no lexicon knows the field names.
  Both report the cause: `field-key-labels(n/lines)` and `key-value-list(labels/lines)`.
  Trade-off, stated plainly: a grouped list whose field names are unknown AND whose lines
  alternate record-by-record is still read as a transcript (it is structurally a conversation),
  and a two-voice transcript where each voice speaks exactly once in one unbroken block of short
  turns is now left untouched. A field noun used as a form of address loses its turns.

Suite: 1185 passed, 2 warnings, 239 subtests in 6.8s (baseline before the two fixes: 1179 passed,
2 warnings, 236 subtests). Red before the fix:
`test_an_all_caps_line_ending_in_a_full_stop_is_not_a_heading`,
`test_an_all_caps_sentence_does_not_open_a_section`,
`test_a_key_value_list_is_left_untouched` (3 subtests),
`test_field_key_labels_are_counted_for_the_diagnosis`,
`test_a_grouped_field_list_is_named_as_a_list_even_when_repeated`. No existing expectation was
edited: the only pre-existing test touching the changed branch still passes as written.

## 2026-10-21 — docs/05 "defaults as shipped" corrected to what `app/config.py` actually defaults

`docs/05-known-good-config.md` documented `STRUCTURE_CHUNKING_ENABLED=true` and
`STRUCTURE_CHUNKING_EMBED_URL=http://192.168.1.190:1234/v1` in a block headed "defaults as
shipped". Both are wrong: `structure_chunking_enabled` defaults to **false** and
`structure_chunking_embed_url` to **empty** (empty = no topic pass, deterministic fallback). An
operator reading the doc would have believed the worker structure-chunks out of the box, and that
topic-shift cuts were running.

- The block is now labelled **code defaults as shipped**, with the source named
  (`app/config.py`, verified 2026-10-21), and the production values moved to a separate,
  explicitly labelled **"to turn it on"** block: `STRUCTURE_CHUNKING_ENABLED=true`,
  `WORKER_PDF_EXTRACT_ENABLED=true`, `WORKER_DOCX_EXTRACT_ENABLED=true`, plus the embed URL.
- Recorded in the same place: `WORKER_PPTX_EXTRACT_ENABLED` ships **true**, so with structure
  chunking on the worker already extracts `.pptx` itself, while `.pdf` and `.docx` stay on
  `/documents/upload` until their flags are set. That asymmetry is the easy one to get wrong.
- No other doc states a default for these flags wrongly (checked `docs/ops/loop/README.md`
  setting table, `docs/08-change-log.md`, the Hermes briefs, `packet-27-pptx-extract.md`,
  `README.md`, `scripts/README.md`, `compose.yml`). Only `docs/05` needed changing; **no code
  default was touched.**
- New `tests/test_docs_defaults_match_config.py` parses that block and compares it with the
  `Field(default=...)` of the matching `Settings` alias, so the block and the code cannot drift
  apart silently again. It was red before the doc fix - it named both mismatches.

Suite: 1189 passed, 2 warnings, 248 subtests (baseline 1186/245 at `39ce48b`).

## 2026-10-26 — retrieval is now graded, not just present-or-absent (`scripts/ranking_metrics.py`)

`evidence_in_context` answered one binary question, so the recall comparisons
(production 85, stack2 91, legacy+BGE-M3 83) could not say whether the evidence sat near the
top of the returned context, whether a multi-fact probe got all of its facts or one of three,
or whether the best evidence outranked merely supporting evidence.

- New `scripts/ranking_metrics.py`: pure arithmetic, no I/O, **imports nothing from this repo**
  so the Thinkpad helpers `probe/run_stack2_recall.py` / `run_prod_recall.py` can adopt it
  unchanged. `recall_fraction`, `graded_recall_fraction`, `first_hit_rank`, `reciprocal_rank`,
  `average_precision`, `ndcg_at_k` (gain `2^grade - 1` over the `log2(position + 1)` discount,
  divided by the ideal ordering), `hit_at_k`, and `score_probe` for the whole row at once.
  Each gold quote is credited **once**, in the first returned string that contains it.
- The unit is the returned **string**, not a page: this corpus has no page numbers, so the
  reference instrument's "graded relevant page" has no counterpart here.
- `normalise_quote` and the response walk **moved into that module** and are re-exported by
  `overnight_loop` (`context_strings` now delegates to `ranking_metrics.context_units`). One
  definition of "the same text" for the loop, `chunk_embed_bench.py` and any future helper -
  a pinned test asserts all three hold the same function object.
- Probe schema: optional `evidence_grades`, ints 0-2 aligned with the `evidence` list
  (2 = contains the answer, 1 = partly relevant, 0 = irrelevant). Absent, short, or out of
  range means 2, which is what an ungraded probe already asserted, so **every existing probe
  file scores exactly as before**. Turn-identifier keys (`turn_id`, `evidence_turn`,
  `evidence_ids`) never take a grade slot.
- Per arm, over the gold-evidence probes only: `evidence_recall`, `graded_recall`, `mrr`,
  `average_precision`, `hit@1`, `hit@5`, `ndcg@5`, `any_hit_pct`, `all_hit_pct` (so this
  instrument and the Hermes helpers, which require EVERY quote, can be reconciled rather than
  argued about). `evidence_in_context_pct` is **unchanged and still gates the run**; na never
  becomes a 0.0. `--compare` now also bootstraps `evidence_recall` and `mrr` per probe.
- Deliberate gap, pinned by a test: the binary check joins the returned strings, so a gold
  quote straddling a unit boundary is a hit there and a miss per unit. The gate keeps the join,
  the rank metrics need the unit, and both numbers are reported so the difference is visible.
- **Unverified, and marked as such in every output:** rank means "position in the response
  walk". Nobody has confirmed that LightRAG lists chunks in retrieval order under
  `only_need_context`, so `summary.json` carries `"rank_order": "unverified-order"` and the
  comparison section says so. Confirming it against a real response is a stack-side job.

Suite: **1232 passed, 2 warnings, 248 subtests** (baseline 1189/248 at `87abcd7`). Red before
the code: 18 tests (the graded-schema, per-arm-column, driver-measurement and paired-interval
ones), proven by `git stash push -- scripts/overnight_loop.py` and restored byte-identical.
No existing test expectation was edited: `git diff --numstat` shows `tests/test_overnight_loop.py`
+91/-0.

## 2026-10-27 — `scripts/chunk_boundary_diff.py`: counts-only A/B of the chunker across two commits

A replay through tag `structure-cutover-1` (`f7051e6`) cut the S/4 PDF into 98 pieces where the
stored build (`0047a69`, chunkrun9) stored 106, with **zero sha overlap**, while eight text
transcripts and a DOCX came back byte-exact. Comparing two builds over one document needs a tool
that can be pasted into a report, so this adds one. No app/ behaviour changed.

- `scripts/chunk_boundary_diff.py` — two commit-ishes (exported with `git archive` into a temp dir,
  so the working tree is never the thing under test) or two repo trees, one document, and **counts
  only**: pieces per side, per-piece length + sha256, the first diverging index, how many pieces are
  identical at the same index, sha OVERLAP between the sides, and per differing position the
  character offsets and lengths on both sides. `--only-function` mode reports heading-detector
  disagreements as (line number, character length, verdict_left, verdict_right) with **no line text**.
  `--env KEY=VALUE` (repeatable) pins the child environment. Standard library only.
- Each side runs in its **own interpreter** rooted at its own checkout. `app.structure_chunker`
  imports its siblings relatively, so one process can never hold both versions.
- Digest of the finding, measured on invented text (280-line PDF-like document, 20 planted all-caps
  lines ending in a full stop): the rule change flips exactly those 20 lines
  (`_is_all_caps_heading` 40 → 20, composite `_is_heading` 60 → 40) and moves `units_whole` 50 → 30,
  but at the shipped window (`max_piece_tokens` 7500) it changed **no stored piece** — 10 pieces per
  side, identical at every index. Only when the window binds does it move cuts (budget 200: 41 pieces
  per side, 0 overlap). Piece **counts** never differed between the two builds at any budget tested,
  so "stricter heading rule means fewer pieces" is not the mechanism here.
- Same commit, only the extracted text differing (page marks dropped, column runs collapsed, some
  wrapped lines joined): 10 pieces per side, **0 identical, 0 sha overlap**, p50 2,318/2,279 chars —
  the audit's signature. `extract_pdf_text_with_backend` (`app/pdf_extract.py:201`) says why:
  `pdftotext -layout` reproduces the column positions the row reassembly reads (Hermes measured 803
  rows rejoined with poppler, 0 with pypdf), and the backend is recorded on the row as
  `structure_extract_backend` (`app/worker.py:972`).
- New `tests/test_chunk_boundary_diff.py` (18 tests) compares the two real commits over invented
  text and asserts the report leaks no input text, no fixture word, and no line content.

Suite: **1250 passed, 2 warnings, 248 subtests** (baseline at `b462f24`: 1232/248; two new files,
no existing test edited). The patch also applies to a `git archive` export of `master` and there
runs **1242 passed, 8 skipped** - the eight skips are the end-to-end class, which needs both
comparison commits and skips by design without git history.

## 2026-11-13 — three ingest fixes from the GL-07/08 synthetic-company run (Plane GRAG-62/63)

Hermes ingested Northwind Chemicals and Contoso Pharma on stack2 on 2026-11-12. Three
defects showed up in every company folder. Fixes 1 and 2 are implemented; fix 3 is a
diagnosis with the decision left to the lead (see below).

### Fix 1 — `manifest.json` is never ingested

Every synthetic company folder carries a harness `manifest.json`. `.json` is in
`SUPPORTED`/`TEXT_EXTENSIONS`, so the worker submitted it and LightRAG failed it in
every folder: `Chunk token length 3431 exceeds chunk_token_size 3060`.

- New setting `INGEST_SKIP_BASENAMES` (default `manifest.json`,
  `app/config.py:ingest_skip_basenames`). Comma-separated, matched on the **whole
  basename**, case-insensitive, never on an extension: `orders.json` still ingests,
  `company_manifest.json` still ingests, `manifest.json.bak` is not matched (it gets
  the normal `unsupported_extension` row).
- A refused file gets a **terminal `skipped` row** (`error_code: skipped_by_name`)
  naming the rule, not a failure row and not silence. Scans after that write nothing.
- The rule does **not** take down a row that already has content upstream or in
  flight (`ingested`/`submitted`/`processing`): the skip list is not a deletion
  mechanism. Removing content from the store stays a separate explicit operation.
- **Limit, tested for:** `/upload` stages files as `<id>--<name>`, so a basename rule
  cannot see an API-uploaded `manifest.json`. Only the filesystem scan door is covered.
- New `tests/test_ingest_skip_rule.py` (12 tests).

### Fix 2 — a skipped duplicate reaches a terminal status

The skip happens before any submit, so there is no track to poll. The row was written
`accepted`, which every consumer reads as "waiting to be submitted", and it never
terminated: one stuck row in Northwind, two in Contoso.

- `skipped` is the **tenth lifecycle status** (see the ADR 0001 amendment). Written by
  `mark_duplicate_candidate` in place of `accepted`, and by the new skip rule.
- Both stuck shapes are terminated: the scan door's `accepted` row and the **upload
  door's `pending` row** (`app/api.py` flags `duplicate_content` and never submits).
- A row the old build left at `accepted` is promoted by the next worker scan, once.
- `skipped` is not ACTIVE: not in `worker.ACTIVE_DUPLICATE_STATUSES` nor
  `state_store.ACTIVE_SUPERSEDING_STATUSES`, so it cannot suppress a later copy or
  supersede a row. It is never polled (no `track_id`) and never retried (the retry
  block is gated on `status == "failed"`).
- `derive_readiness` now answers `duplicate_content` / `skipped`; the company join is
  unchanged (`scope_query_citations` joins by path, no status filter), which is tested.
- New `tests/test_skipped_duplicate_rows.py` (14 tests); three existing assertions in
  `test_company_aware_dedupe.py`, `test_worker_dedupe.py` and
  `test_state_store_lifecycle.py` updated to the new status, plus one new promotion test.

### Migration note — existing `accepted` duplicate rows (NOT run by anything)

Nothing in `app/` or `scripts/` runs this. The next worker scan promotes those rows by
itself, so this is only for an operator who wants the `by_status` counts to move before
that scan. Preview first; it touches no row that has a track.

```sql
-- Read-only preview (state DB, e.g. ~/rag-project/state/ingest.db).
-- Shape 1: the scan door's parked row, written by the old build.
SELECT path, status, error_code, updated_at
  FROM documents
 WHERE status='accepted'
   AND error_code='duplicate_content'
   AND track_id IS NULL
   AND json_extract(warnings_json,'$.worker.dedupe_action')='skip_duplicate_content';

-- Shape 2: the upload door's row (the door flags it and never submits it).
SELECT path, status, error_code, updated_at
  FROM documents
 WHERE status='pending'
   AND error_code='duplicate_content'
   AND track_id IS NULL;

-- Apply each shape with the same predicate, swapping SELECT for
-- `UPDATE documents SET status='skipped', updated_at=datetime('now')`.
```

`json_extract` needs SQLite's JSON1 (present in the worker image's Python: verified
against SQLite 3.54.0 here). A row whose `status` is already `skipped` matches nothing,
so it is safe to run twice.

### Fix 3 — PDF chunk-token overflow: diagnosed, **not fixed**, decision reported

`Chunk token length 505 exceeds chunk_token_size 481` on the synthetic PDFs is the same
family as the production S/4 PDF and the `manifest.json` failures.

1. **481 is our number, not LightRAG's setting.** `render_for_lightrag` sends
   `chunk_token_size` per document, and its value is the largest rendered piece counted
   **in our counter** plus `STRUCTURE_CHUNKING_FIT_MARGIN_TOKENS` (64). Two different
   documents produced two different limits (481, 3060); a configured limit would be one
   number for every document.
2. **Our counter is the fallback and it is not an upper bound.** `requirements.txt` does
   not install tiktoken, so `app/structure_chunker.py` uses `conservative-overcount`
   = `max(ceil(chars/3.6), whitespace_units)`. That over-counts prose (measured 0.62x of
   a lower bound on LightRAG's own count — the safe direction the module docstring
   promises) and **under-counts** the classes a `pdftotext -layout` PDF and a JSON
   manifest produce: 1.94x under on an invented part-code/date/money table, 3.0x under
   on dotted number runs, 1.04x under on JSON. LightRAG counts with tiktoken cl100k, so
   the segment it measures can exceed the limit we asked it to enforce. The stack2
   shortfalls (+21%, +14.5%) sit inside that range.
3. **`STRUCTURE_CHUNKING_MAX_PIECE_TOKENS` (7500) is orthogonal.** It is the BGE-M3
   8192-token window less a margin, checked against a different question. It never
   bounds a piece against LightRAG's tokenizer. Note the same weak counter also carries
   the window check when `STRUCTURE_CHUNKING_EMBED_TOKENIZER_PATH` is empty — that is
   the silent-truncation variant of the same instrument error.
4. The lower bound in (2) is provable offline without a vocabulary: cl100k pre-tokenizes
   before BPE and each pre-token chunk is at least one token, so counting the published
   pre-tokenizer's chunks bounds LightRAG's count from below.
- New `tests/test_pdf_chunk_token_overflow.py` (11 tests), including
  `TestTheGapIsStillOpen` — a characterisation test that fails loudly if anyone makes
  the path claim a bound it does not have, and that must be inverted when a fix lands.
- Options reported to the lead, not chosen: (A) count in LightRAG's tokenizer family
  (tiktoken, or a vendored local cl100k file read like `app/embed_tokenizer.py` reads the
  embed tokenizer — "never fetched"); (B) inflate `chunk_token_size` by a relative
  safety factor (changes no piece boundary, so the 8 transcripts + DOCX stay byte-exact,
  but it stops LightRAG's check being a guard against oversized chunks); (C) split pieces
  against a LightRAG-aware budget (changes boundaries only for documents that fail
  today); (D) raise `STRUCTURE_CHUNKING_FIT_MARGIN_TOKENS` — **proven insufficient**, the
  shortfall scales with the piece (the manifest case needed +371 tokens).
- Nothing in `app/` changed for fix 3.

Suite: **1337 passed, 2 skipped, 2 warnings, 263 subtests passed in 9.74s** (baseline
at `a8f04bb`: 1299 passed, 2 skipped, 2 warnings, 248 subtests). Three new files and
38 new tests; four existing assertions updated to the new status.

## 2026-11-13 — chunk-token overflow, option B: a relative safety factor on `chunk_token_size`

Operator decision on the GL-07/08 fix-3 report: **B now, A later**. Hermes confirmed
`STRUCTURE_CHUNKING_EMBED_TOKENIZER_PATH=/opt/bgem3-tok` is set and the tokenizer files exist on
production and stack2, so the embedder-window check is **not** running on the weak counter and this
change does not widen that window.

- Two new settings, both read where the limit is built (`app/structure_chunker.py`, called from
  `app/worker.py`):
  - `STRUCTURE_CHUNKING_CHUNK_TOKEN_SAFETY` (default **3.2**) — the limit is now
    `ceil(largest_piece_in_our_units x SAFETY) + STRUCTURE_CHUNKING_FIT_MARGIN_TOKENS`. The default
    is not a round number: it is the largest measured under-count in
    `tests/test_pdf_chunk_token_overflow.py` (prose 0.62x, JSON 1.04x, code 1.55x, PDF pipe tables
    1.94x, dotted number runs 3.00x) plus headroom, against the two stack2 rejections at 1.21x and
    1.145x. A test pins the default to those measurements so lowering it below a measured ratio
    fails here.
  - `STRUCTURE_CHUNKING_CHUNK_TOKEN_CEILING` (default **8192**, `0` disables) — never ask LightRAG to
    enforce a chunk bigger than the served embedder's window. The cap can never pull the number
    below the pre-factor `largest + FIT_MARGIN`, so a misconfigured ceiling cannot create a rejection
    that did not already exist. Values below 1.0 for the factor are clamped to 1.0.
- **No piece boundary moves.** The submitted text is byte-identical with the factor on or off;
  pinned per document by sha256 (8 invented transcripts + a DOCX-shaped spec body) in
  `tests/test_pdf_chunk_token_overflow.py::TestTheGapIsClosedByTheSafetyFactor`.
- `TestTheGapIsStillOpen` is **inverted**, as that report promised. It is now
  `TestTheGapUnderThePreFactorConfig` (the defect at `SAFETY=1.0`, kept so the remedy cannot be
  removed silently) plus `TestTheGapIsClosedByTheSafetyFactor` (no submitted segment's cl100k
  lower-bound count exceeds the limit we ask for, on the same adversarial fixtures).
- Diagnosability on the row: `structure_chunking_chunk_token_safety` (after clamping),
  `..._largest_piece`, `..._ceiling`, `..._uncapped`, `..._capped`. Counts only, never text.
- Consequence stated plainly: a bigger limit makes LightRAG's size check a weaker guard against
  oversized chunks. The ceiling is what keeps that from becoming "accept anything"; the window check
  in the worker is the real oversized-chunk gate, and it runs on the embedder's own tokens here.
- **A remains the proper fix.** Every ratio above is a *lower* bound, so 3.2 bounds the cases we
  measured, not every case there is. Counting in LightRAG's tokenizer family (tiktoken, or a
  vendored local cl100k read the way `app/embed_tokenizer.py` reads the embed tokenizer — never
  fetched) removes the guesswork. Not implemented here, by instruction.

Suite: **1370 passed, 2 skipped, 2 warnings, 279 subtests passed** (immediately before this change,
on the same branch: 1359 passed, 2 skipped, 2 warnings, 263 subtests). +11 tests, +16 subtests;
nothing removed.

## 2026-11-13 - M1 asked-identifier grounding: flag only, no behaviour change

- `app/grounding.py` (new): the rule the GL-08 investigation proposed - does the identifier
  the QUESTION named appear verbatim, by token match, in the references of the pass that
  produced the answer? `support_gate()` classifies; it never raises or refuses. Three traps
  are encoded in it rather than left to the caller: token match, never substring (a company
  code is a substring of every planted code in the store, so `code in evidence` is a rubber
  stamp); the question sanitised with `sanitize_like_lightrag` before extraction (LightRAG
  deletes C0 controls from stored text, so raw question text compares false against clean
  evidence); and evidence read from the pass's references, not from the caller's
  company-scoped, `CITATION_TOP_K`-truncated citation list.
- `GROUNDING_CHECK_ASKED_IDENTIFIER` (default **false**): when on, one added key,
  `query_scope.grounding`, and six flat query-log fields carrying counts and the caller's own
  identifiers - never reference text. When off, the key does not exist at all, so the shipped
  envelope is byte-identical and the payload to LightRAG is unchanged.
- `scripts/unanswerable_grounding.py` now imports `identifiers`/`verbatim_support`/
  `support_gate` from `app.grounding` instead of carrying its own copy: the harness cannot
  certify a rule the gateway no longer runs.
- `tests/test_grounding_gate.py` (new, 17 tests) pins both halves - off is byte-identical,
  on reports without changing - because an enforcement commit that quietly altered the
  response would otherwise look like a passing measurement.
- Deferred by design: acting on the verdict (a 422 or a grounded `no_evidence` answer), which
  needs a measured run on the real probe sets first. The rule's reach is stated in `docs/05`:
  on the GL-08 stack2 run it would have fired on 4 of 8 hallucinations and on 0 of the 43
  answerable probes, so it cannot cost their recall - and says nothing about them either.
- Gap named, not papered over: those two figures come from the stack2 run export, which was an
  off-repo artefact and is not versioned, and the in-repo harness scores only a *generated
  corpus* (`python scripts/unanswerable_grounding.py <corpus>`), not a run export. So the
  corpus half of the GL-08 finding is reproducible here and the run half is not. A scorer for
  run exports is the prerequisite for the go/no-go on enforcement, and it should be written
  against the real export shape rather than a guessed one.

## 2026-11-13 - run-export scorer for the M1 gate (`scripts/score_grounding_run.py`)

- New script turns a labelled probe run + the gateway query log into the go/no-go numbers for
  ENFORCING M1, counts only: `would_newly_refuse_answerable` (the guard, printed even at 0),
  `hallucinations_caught` / `_missed`, `references_without_content`, per-shape row counts, the
  labels as the export already labelled them, gate cross-tabs, and rows vs distinct-question
  denominators. No question text, answers, identifiers or reference content in the report - it is
  meant to be pasted into a ticket.
- It fails loudly instead of guessing: an export row with no log line, an unknown label value, an
  unknown manifest shape key, a repeated question with no `request_id` to disambiguate, or a run
  with no query log all exit 2 with **no headline numbers printed**, so a half-joined run can
  never produce a decision number.
- Join key is chosen and reported: `request_id` (the gateway puts the same id in the response
  `meta.request_id` and in the query log, so a runner that records it joins unambiguously even
  with repeats), falling back to question+company only when that is unambiguous.
- The runner's export field names are ASSUMED and declared in one place (`FIELD_ALIASES`), because
  the runner lives outside this repo and no real export was on disk when this was written. Unknown
  names are a `--map theirs=ours` one-liner, and a failure message lists the keys a row did carry
  (key names only) so the mapping is fixable without reading the corpus.
- Found while building it, and fixed: the generated manifests repeat question text within a
  company (scoped probes are per FACT and several facts share a topic label). That is why the 55
  row GL-08 run is 41 distinct questions. A first draft rejected the repeats, which would have
  made the real run unscorable; it now counts them and reports entries vs distinct keys. A text
  that appears in two different shapes is still a hard failure.
- `app/observability.emit_query_log` gains `grounding_supported` and `grounding_asked_unsupported`.
  The M1 projection logged `grounding_unsupported`, which is asked-OR-asserted, so the guard
  metric could not be computed from it exactly - an older log is still scorable but only
  conservatively, and the script labels that and warns.

## 2026-11-14 - identifier-bearing answerable probes for the M1 guard (`scripts/make_identifier_probes.py`)

- The GL-08 `would_newly_refuse_answerable = 0` was structural, not a result: all 43 answerable
  questions named no identifier, so the gate reported `no_identifier` and could not have refused
  anything. This generates the probes that make the guard measurable: one per planted fact code
  (39 per company), phrased over 7 deterministic templates (code at start / middle / end, quoted,
  with a company mention), plus edge variants on ~20%, a few two-code questions, and the existing
  unanswerable rows carried over unchanged as controls.
- Output goes outside the repo: `/home/maverick/work/synthetic-co-probes/<Company>/manifest.json`
  (the shape `scripts/score_grounding_run.py` and the Hermes runner consume) plus
  `edge-variants.json` and `RUN-NOTES.md`. Buckets are the existing `scoped` / `cross_company` /
  `unanswerable`, because the scorer rejects unknown probe keys.
- Every row carries `expected_gate` (`fire` / `not_fire` / `no_identifier`), DERIVED by running the
  gate's own rule (`app.grounding.identifiers` + `verbatim_support`) against the pieces
  `app.structure_chunker` cuts from the document holding the code - so the expectation is a
  prediction the run can be scored against, not a hand-written label.
- Validation stops the run: a code that is not planted, not verbatim in its document, or not a
  standalone token in a text-route chunk piece; a question containing a planted answer sentence; a
  duplicate or non-namespaced id; an "unanswerable" control whose code is actually in the corpus;
  and output the repo's own scorer refuses to load.
- What the set deliberately surfaces about the gate, all measured rather than asserted: a question
  whose code has one hyphen opened to a space fires on an answerable probe (3 per company) - that is
  what a line-wrapped transcript, an ASR transcript or a human typing from memory produces; a
  two-code question fires if ANY asked code is missing from the returned evidence union, so
  retrieval coverage becomes a refusal cause; a lowercase code is invisible to the identifier rule,
  which is unprotected rather than unsafe. Expected-fire ids are listed per company in
  `edge-variants.json`, and the acceptance rule is stated in `RUN-NOTES.md`: a row that fires
  outside that list is a genuine false refusal.
- Nothing in `app/grounding.py`, `app/api.py` or the flag changed. Gate behaviour untouched.

## 2026-11-15 - why the M1 gate is blind online (investigation, tooling only)

Task `qitem-20261115182714-dd468158e0f17600`. **No `app/` change, no flag change.** The 2026-11-14
stack2 run fired the M1 gate on 96 of 102 identifier probes, 86 of them unexpected, with
`grounding_references_without_content` = 10-11 on every row. Report:
`docs/ops/runs/2026-11-15-m1-evidence-blindness.md` (`docs/ops/runs/*.md` is gitignored,
so the same text is handed over at
`/home/maverick/work/patches/m1-evidence-blindness-report.md`).

What the measurements say:

- **The run reconciles to empty evidence, exactly.** Recomputed from the probe set alone with
  evidence = `""` and the shipped rule: 102 answerable rows, 96 identifier-asking, 96 would fire,
  10 by design, **86 unexpected** - Hermes' numbers to the unit. The 6 that did not fire are the
  lowercase rows, which the shipped regex (`app/grounding.py` `IDENTIFIER_RE`, uppercase initial)
  never extracts. No rule defect is needed to explain the run.
- **Nothing on the gateway path strips chunk text**: `app/api.py:1306` keeps `references` verbatim,
  `enrich_citation` (`app/api.py:822-833`) copies dicts, `truncate_citations` slices. What is real is
  that this repo has **three readers of different width**: the gate accepts only `content` as a
  string (`app/grounding.py:88-93`), the document generator expects `content` as a **list**
  (`app/generation.py:29-32`), and the reranker accepts `content`/`text`/`chunk_text`/`body` as
  string or list (`app/rerank.py:33-41`). If upstream sends the list form, the blindness is ours.
  No raw upstream response is recorded anywhere in the repo, and the LightRAG image is not on the dev
  host, so that half needs one dump - `scripts/m1_reference_shape_probe.py` prints the two
  discriminating counts and no corpus text.
- **Separate finding: a gate on the gateway path does not cover the production path.** Open WebUI goes
  through the bridge, which never asks for chunk content (`app/api.py:234-235`) and reduces every
  reference to `{"file_path"}` (`app/api.py:629`).
- **The co-location fear does not exist in this corpus.** All 78 planted fact sentences name their
  code inline and pass the gate's token test on their own; 78/78 codes are token-supported in their
  own document's pieces; 0 of 78 facts have code and sentence in different pieces, at the configured
  7500-token window or at 1200/400. So "the fact text was in context but the code was not" cannot be
  true of the same chunk - they are the same bytes.
- **The decision that matters is the evidence set.** With the shipped rule and corpus-side evidence the
  simulation lands on the by-design floor (10 refusals, all expected, 12/12 controls caught); with
  one-document evidence it adds 4 two-code refusals (their codes live in different documents). Of the
  normalisation variants only `reconstruct_if_known` (join adjacent tokens **only** when the joined
  form occurs in the evidence) fixes the hyphen-opened rows without breaking two-code rows: 4
  refusals, all expected. Case-folding is safe (6 more rows ask, 0 more refuse). Stricter
  "fire only if every code is unsupported" **loses** the 4 one-absent catches.
- **Two unmeasurable decisions surfaced:** no probe asks the bare company code (0 of 207 pieces carry
  it as a standalone token, so such a question can never be supported), and no probe carries a
  lowercase invented code. Both need rows before either rule is enforced.

Added: `scripts/m1_evidence_offline.py` (co-location, piece-window sensitivity, run reconciliation,
gate-rule simulation under three evidence models; counts only), `scripts/m1_reference_shape_probe.py`
(run on the stack; key paths/types/lengths/hashes and membership booleans, never chunk text),
`tests/test_m1_evidence_offline.py` (35 tests; the real-corpus class skips when the generated GL-07
corpora are absent). Suite: `1452 passed, 2 skipped, 279 subtests passed`.

## 2026-11-15 - M1 evidence reader: shape-tolerant and self-reporting (flag still OFF)

The M1 evidence investigation found four readers of the same LightRAG reference dicts, and the
grounding gate was the narrowest: `app/grounding.py` read only a **string-valued `content`**, while
`app/rerank.py:33-41`, `app/graphrag.py:46-63` and `app/generation.py:29-32` all accept
`content`/`text`/`chunk_text`/`body` and accept a **list** of chunk strings. A response that let the
reranker score a chunk and the prompt cite it could leave the gate with an empty evidence string and
a `no_evidence` verdict for a question the system demonstrably had the text to answer. The narrowest
reader in the repo was deciding whether the store supports an answer.

- New `app/citation_text.py`: `CITATION_TEXT_KEYS` plus `citation_content()` (string or list, joined
  the way the generation prompt joins it), `citation_content_shape()` and `content_shape_counts()`.
  `grounding.evidence_texts`, `rerank.citation_to_text` and
  `graphrag.citation_to_text_for_entity_extraction` now share it; each caller keeps its own length
  cap and JSON fallback. `app/generation.py` is deliberately untouched - widening the prompt is an
  answer-path change and is not in this brief.
- `query_scope["grounding"]` gains `references_with_content` and `references_content_shapes`
  (`string` / `list` / `empty` / `absent` reference counts), mirrored into the query log as
  `grounding_references_with_content` and `grounding_references_content_shapes`. Counts only: a run
  can now tell "the store held the text and the answer invented the code" apart from "the response
  carried no chunk text at all", without storing a single reference.
- Not changed: no flag default, no answer/citation/status behaviour, no upstream payload. With
  `GROUNDING_CHECK_ASKED_IDENTIFIER=false` (the shipped state) the envelope stays byte-identical and
  the existing byte-identity test still pins that. `reconstruct_if_known`, case-folding and
  company-code handling are **not** implemented here; they wait for the reference-shape facts from
  the stack and the lead's go.
- Tests: 6 new in `tests/test_grounding_gate.py` - list-valued `content`, text under each alternative
  key, `empty` and `absent` counted apart, a whitespace-only chunk is not evidence, and a contract
  test tying the gate's key list to the reranker's and the graph scanner's by function identity so
  the readers cannot re-fork. The query-log tests carry the shape census. Suite:
  `1470 passed, 2 skipped, 290 subtests passed`.

## 2026-11-15 - the M1 reference-shape probe could not see what it was sent (two command fixes)

Hermes ran `scripts/m1_reference_shape_probe.py` on stack2 on 2026-11-15 and both legs failed for
command-surface reasons, not measurement reasons:

1. The gateway request body always carried `{"company": ...}`, which **scopes** the query. The scoped
   question came back with `data.citations n=0`, so the probe printed the shape of nothing and the
   reference-shape question stayed open. `--company` is now optional and the default asks **unscoped**,
   the way the probe runner asks; the probe row is located by `--probe-id` across
   `--probe-root/*/manifest.json`, and an id that appears under two companies is an error asking for
   `--company` rather than a silent pick. Passing `--company` still scopes, for a deliberate run.
2. The raw LightRAG leg authenticated with `Authorization: Bearer` and stock `lightrag:v1.5.7`
   answered **HTTP 401**; `X-API-Key` is the header that image accepts. New
   `--lightrag-auth-header bearer|x-api-key`, **default unchanged** (`bearer`, so the first run's
   command line still runs verbatim), and a 401 now prints the flag to retry with.

**Read the 2026-11-15 second probe output with this in mind:** that run used a local copy of the
script carrying these two changes, so its output is not reproducible from `51e3c39` alone - it needs
this commit. Any earlier "n=0 references" reading is the scoping defect, not a fact about LightRAG.

Tests: +11 in `tests/test_m1_evidence_offline.py` (`ProbeCommandSurface`: unscoped by default, scoped
on request, id-resolves-manifest without a company, duplicate id across company manifests demands
`--company`, unknown id exits 2 without naming question text, `auth_headers` styles, `post()` sends the
selected header, raw-leg auth style is passed and hinted on 401, default stays `bearer`), and the
existing end-to-end CLI test now pins the scoped body plus the bearer default. Suite:
`1481 passed, 2 skipped, 290 subtests passed` (base `0d83376`: 1470).

## 2026-11-17 — GL-10 part 1+2: the company named in the question scopes the query

The operator's rule is that a bare mention is enough: name a company and the answer comes from that
company, name several and it comes from those, name none and nothing changes. Nothing in the query
path read a company out of the question text; scope came only from the `company` request field
(`app/api.py:1273`), and the caller that matters — Open WebUI through the bridge — never sends one
(`build_ollama_bridge_query_payload`, `app/api.py:216`). Part 1 is the map
(`docs/decisions/gl10-company-from-question-map.md`, every claim a file:line at this base); part 2
is the reading of the question, behind `COMPANY_FROM_QUESTION` (default **off**).

- New `app/company_scope.py`. Matching is against the store's own company names, never guessed
  organisations: a wrong scope hides every other company's answer and reads like the system lost its
  memory, while a missed scope only leaves today's behaviour. Case- and punctuation-insensitive
  whole-phrase matching, longest name first, a shorter name cannot match inside a longer one's span
  ("Acme Chemicals and Acme Corp" names two companies, "Acmeist" names none). A one-word company
  whose name is also ordinary English needs a capital in the question, so "what did the target say"
  does not scope to a company called Target. `COMPANY_ALIASES` bridges what a person types to the
  directory name and is validated against the known list, so an alias typo cannot scope a query to a
  company with no documents. A question naming an unknown organisation stays unscoped and records it
  as `company_candidates`.
- `app/state_store.py:648` `list_distinct_companies()` — the known list is real rows; `skipped`
  duplicates count, because a skipped duplicate still proves that company owns that path.
- `scope_query_citations(..., allowed_companies=[...])` takes a company **set** for the several-
  companies case; the single `requested_company` comparison and the unscoped path are unchanged.
- Wired on both doors: `/query` (explicit field still wins over detection) and the direct bridge,
  the path production uses. With the flag on the bridge filters the references the Sources block is
  built from and logs `company_scope`; with it off that block never runs.
- **Honest limit of this commit:** it restricts the citations returned and shown, not what LightRAG
  retrieved or what the model was shown. Making retrieval itself company-scoped is part 3 and depends
  on facts only the stack can give (does v1.5.7 `/query` accept a document/path filter; what
  `only_need_context` returns per chunk) — recorded as open questions in the map.
- Tests: 28 new in `tests/test_company_from_question.py` — detection rules, alias validation,
  `list_distinct_companies`, the company-set filter including the missing-row exclusion, and the
  bridge on/off/cross-company/unknown-name cases. Suite:
  `1509 passed, 2 skipped, 297 subtests passed` (base `317c077`: 1481).

## 2026-11-17 — GL-10 part 3: the company named in the question scopes the answer, not just the Sources

Part 2 filtered the citations after the answer existed, which leaves the model having answered from
another company's material. Part 3 is `app/scoped_pass.py`: retrieve with `include_chunk_content`,
drop every reference whose `documents` row does not belong to a company the question named, and
generate again from what remains using `mode: bypass` — the retrieve-then-generate pattern
`app/generation.py` already ships, so no unprobed upstream capability is assumed.

- `COMPANY_SCOPE_ENFORCEMENT=citations` (default) is part 2's behaviour; `retrieval` turns the
  scoped pass on. The master gate stays `COMPANY_FROM_QUESTION=false`, so with the shipped defaults
  no part of this runs.
- The evidence-**adding** stages are skipped while a scoped pass runs: multi-query rewrites, the
  naive weak-signal fallback, and graph expansion would each put the excluded companies' material
  back into the answer. They are recorded as `stages_skipped_for_scope`.
- Attribution is the boundary, and it is honest about itself: a reference with no joinable
  `documents` row (the upload-door basename case, `app/lightrag_client.py:25-31`) is dropped as
  `unattributable` rather than assumed to belong to the company asked about. If nothing attributable
  survives the answer says so — no second model call, and never a silent fall back to the unscoped
  draft, including when the regeneration itself comes back blank.
- The trade-off, stated in the docs rather than buried: `retrieval` costs a second model call and,
  on the Open WebUI bridge, the token stream (`/query/stream` is not called at all on that path).
  That is why it is an explicit value and why the operator, not the code, decides.
- Log fields (counts and company names, never reference text): `companies_detected`,
  `company_detected_from`, `company_candidates`, `scoped_pass`,
  `scoped_pass_references_kept`, `..._dropped_other_company`, `..._unattributable`,
  `..._dropped_by_context_cap`, `..._second_model_call`, `..._declined_reason`.
- Tests: 22 new in `tests/test_scoped_pass.py`. The load-bearing one asserts that the prompt of the
  second call contains the named company's chunk text and **not** the other company's. Also pinned:
  two-company questions keep both; unattributable references refuse rather than guess; kept
  references with no chunk text refuse while still listing the documents; a blank regeneration
  refuses; the context cap drops whole references; `/query` makes exactly one upstream call at the
  default enforcement and two at `retrieval`; the bridge does not stream when scoped.
  Suite: `1531 passed, 2 skipped, 300 subtests passed` (base `317c077`: 1481).

## 2026-11-17 — GL-10 measurement kit: the probe set and the counts-only scorer for the stack2 run

The GL-10 plan (approved by the lead) is a stack measurement, so the kit for it is built here rather
than improvised on the stack. Three pieces, no behaviour change:

- `scripts/make_gl10_probes.py` (+370) builds the ten probe shapes of the plan per company from the
  ingested GL-07 corpora (seed 20261101, Northwind Chemicals + Contoso Pharma): 49 rows per company —
  scoped 12, cross_company 9, unscoped 6, unanswerable 6, shared_file 2, alias 3, near_miss_word 3,
  unknown_org 2, punctuation_case 3, upload_door 3. Output is off-repo, mode 600, and byte-identical
  on a rerun. It **validates before writing** and refuses the whole set otherwise: every expected
  planted code exists (and an unanswerable code exists in no document), every question scopes to
  exactly its `expected_companies` under the shipped detector (`app.company_scope`), the near-miss and
  unknown-org shapes scope to nothing, no question contains four consecutive words from any fact
  sentence (topic vocabulary excepted, because a probe has to name its topic), shared-file rows point
  at a real shared document, and ids are unique, `gl10-`-prefixed and cannot be mistaken for GL-13
  ids. Current set: 98 rows, sha256 `ab46a98c3e35…` (Northwind) and `aff2a0241062…` (Contoso).
- `scripts/score_gl10_run.py` (+430) is the sibling of `scripts/score_grounding_run.py`: same
  join-by-`request_id`, same refusal to guess, counts only. It reports rows by shape, by
  `company_detected_from` and detected mode, detection right/wrong split into over-scoped,
  under-scoped and wrong (they have different fixes), the asked-company × cited-company matrix, the
  planted-code membership per asked company, `scoped_pass` sums and declined reasons, verdict-based
  refusals on unanswerable rows, latency median/p95, and an acceptance block with the four targets
  (0 other-company citations, 0 other-company codes in scoped answers, cross-company named companies
  cited ≥ 80%, 0 unscoped rows changed versus the baseline). Guard keys are always emitted at zero so
  a reader never confuses "absent" with "not measured"; when the export carries no citations the
  matrix says `available: false` and acceptance says "not computable" instead of inferring a company
  from a path. Exit 2 with no headline numbers on: no log capture, a repeated question with no
  `request_id`, a `request_id` repeated in the log, a probe id in two manifests, or a verdict naming
  an unknown probe.
- `docs/ops/gl10-stack2-runbook.md`: the R0/R1/R2 env blocks (R2 also pins
  `COMPANY_ALIASES='Northwind Chemicals=northwind;Contoso Pharma=contoso'`, which is what the alias
  rows were built against), `QUERY_LOG_PATH` per run, the `structure-cutover-5` image and its
  rollback tag, the fields the runner must record (`request_id` included, because the scorer refuses
  on repeats without it), the upload-door group's separate index, the scoring command and teardown.

Tests: 31 new — 14 in `tests/test_score_gl10_run.py` (invented fixtures: the four guards, the matrix,
detection classes, unscoped-unchanged compared by counts so the new `company_scope` keys do not read
as a change, every refusal path, `--map` aliasing, and a test that no question, answer or file path
reaches stdout) and 17 in `tests/test_make_gl10_probes.py` (shape counts, byte-identical rerun, mode
600, refuse-to-write-in-repo, the detection/sentence-copy properties across the whole built set, and
each validation rule firing on a tampered row while writing nothing). Suite:
`1569 passed, 2 skipped, 304 subtests passed` (base `17332fe`: 1538).

## 2026-11-17 — GL-10 correction: the scoped pass retrieves through `/query/data`, not `/query`

**Area:** `app/scoped_pass.py`, `app/config.py` · **Tests:** `tests/test_scoped_pass.py` (+12)
**Flag:** the fix lives inside `COMPANY_FROM_QUESTION`; one new dark setting, `COMPANY_KEYWORD_HINT=false`

Hermes read the production LightRAG 1.5.7 source: there is no per-request document, file-path or
workspace filter in `/query`, so post-filtering really is the only route — but `POST /query/data`
exists with the same auth and body model and returns `status`, `message`,
`data{entities, relationships, chunks, references}` and `metadata` with **no LLM generation**. The
scoped pass had been retrieving through `/query`, so LightRAG wrote a full answer that was thrown away
and every scoped question paid for two generations while an unscoped question paid for one. The
retrieval leg now calls `/query/data` with `include_references` and `include_chunk_content`: one
retrieval plus one generation, the same cost as an unscoped question.

The response shape has not been observed on this stack, so the code does not guess. `data.references`
and `data.chunks` are both read; chunk items are grouped by document path, because the scoping decision
is per document and not per chunk; the accepted path keys are exactly the four
`app/api.py:extract_citation_path` already tolerates (`file_source`, `path`, `source`, `file_path`) — no
fifth name is invented, because a wrong guess there is silent — and the text is read through the shared
`app/citation_text.py` accessor, which already handles string- and list-valued content. Each run logs a
census (`scoped_pass_retrieval_shape`: references found, chunks found, items carrying text,
text-carrying items with no path, chunk-only paths, which content keys appeared, which path keys
appeared). A chunk is never invented a
path: text with no path stays `unattributable` and is counted as such. If `/query/data` errors or
yields nothing usable the pass falls back to the `/query` retrieval it used before and records
`scoped_pass_retrieval_route`, `..._retrieval_fallback_reason` and `..._model_calls` (2 on that route,
marking the discarded generation it forces). `second_model_call` keeps the meaning the scorer already
reads; `model_calls` is what says whether it was genuinely second.

`COMPANY_KEYWORD_HINT` (off) is the separate optional piece: it names the scoped company in the
`hl_keywords`/`ll_keywords` of the retrieval payload — the same keys the Open WebUI bridge already
sends. It is a bias toward the right chunks in a bounded pool, never a boundary; a test asserts that
turning it on does not stand in for the ownership filter. The stack2 runbook gained `R3` for it.

The load-bearing test still asserts that the generation prompt carries the named company's chunk text
and none of the other company's — and now asserts the same on the fallback route. Flag-off behaviour is
unchanged. `scripts/score_gl10_run.py` reports the new cost keys (`model_calls`, per-route counts,
fallback reasons, hint applied) so a run shows which route actually ran. Suite:
`1581 passed, 2 skipped, 304 subtests passed` (base `ebae97b`: 1569).

## 2026-11-17 — URGENT fix: the scoped retrieval never sent the question (stack2 R2 HTTP 500)

**Area:** `app/scoped_pass.py`, `app/api.py`, `app/observability.py` · **Tests:**
`tests/test_scoped_pass.py` (+8, and the shared fake is now strict)
**Flag:** inside `COMPANY_FROM_QUESTION` only; no new settings

Hermes' stack2 R2 run stopped on its first scoped probe with HTTP 500: `POST /query/data` returned
400 Bad Request and the fallback `POST /query` returned 422, and the 422 escaped as an unhandled
`httpx.HTTPStatusError`. Root cause: **the retrieval body never carried the question.**
`retrieve_context()` and `_retrieve_via_query()` both send `{**payload_base, include_references,
include_chunk_content}`, but `payload_base` has no `query` — the gateway door builds it from
mode/top_k/chunk_top_k (+ history) and the bridge door strips `query` deliberately. The `question`
parameter was used only for the later generation call. LightRAG requires `query`, so both routes were
rejected: strict scoping could not run at all on the stack.

- `query` is now set inside the pass, on both routes, from the question the pass was given, rather
  than trusted from the caller's base.
- Both routes failing no longer raises. The pass returns `used=False` with
  `declined_reason = retrieval_routes_failed:/query=422;/query/data=400`, and the request is served
  the way `COMPANY_SCOPE_ENFORCEMENT=citations` serves it — the ordinary unscoped answer with the
  company filter still applied to the citations. The gateway logs the scoped-pass metadata even when
  the pass did not run, so the failure is visible instead of looking like a normal unscoped answer;
  the bridge records the same in its log fields and continues on the stream. `stages_skipped_for_scope`
  is no longer claimed in that case, because the unscoped pipeline really did run.
- Rejections are diagnosable from the gateway log: `scoped_pass_retrieval_errors` carries the status
  code and the server's validation message (whitespace-collapsed, capped at 300 chars — a 4xx body is
  a validation problem, not document text) for each failed route.
- The test double is the real fix for the class of bug. `FakeLightRAG` now validates every body the way
  the server does — a missing or blank `query`, or any top-level key outside the 1.5.7 request field
  list Hermes read from source (`query, mode, only_need_context, only_need_prompt, response_type,
  top_k, chunk_top_k, max_entity_tokens, max_relation_tokens, max_total_tokens, hl_keywords,
  ll_keywords, conversation_history, user_prompt, disable_user_prompt_prefix, enable_rerank,
  include_references, include_chunk_content, include_progress, stream`) — and raises a stand-in
  `HTTPStatusError`. The generation (`mode: bypass`) body is checked the same way. Deleting just the
  `"query": question` line turns 32 of the 63 scoped-pass tests red; with it, 57 pass. A permissive
  fake is how this reached a stack run.
- New door-level tests: at the query door a rejected scoping returns the unscoped answer with the
  company filter applied and the declined reason in `query_scope`; at the Open WebUI bridge it falls
  back to the stream with the Sources block still filtered.

Flag-off behaviour is unchanged. Suite: `1597 passed, 2 skipped, 306 subtests passed` (base `41a830e`:
1589). **Not fixed, deliberately out of this brief:** a 4xx on the scoped pass's *generation* call
still propagates as a 500. Its body is now covered by the strict fake, so a shape error there cannot
appear silently, but a server-side refusal of the prompt itself (e.g. too long) is still an unhandled
path and is worth its own row.

## 2026-11-17 — GL-10 join fix: a citation's bare filename reaches its row (attribution has never worked end to end)

**Area:** `app/document_identity.py` (new), `app/scoped_pass.py`, `app/api.py`, `app/state_store.py`,
`app/worker.py`, `app/config.py`, `scripts/score_gl10_run.py` · **Tests:** +24 (`tests/test_document_identity.py`,
`tests/test_worker_submitted_source.py`, `tests/test_gl10_basename_audit.py`, bare-filename cases in
`tests/test_scoped_pass.py`)
**New dark setting:** `COMPANY_QUALIFIED_FILE_SOURCE=false`

Stack2 R1/R2 proved the company join never matched: every scoped question declined with
`no_reference_joins_a_named_company` (unattributable 1046, kept 0), R1 dropped every scoped-row
citation, and in R0 company was set on 0 of 815 citations. Cause: `get_documents_by_paths` is
`WHERE path IN (...)`, but LightRAG strips directories at store time — the citation's `file_path` is a
bare basename and `documents.path` is absolute. Hermes' report read this as stack2-only; it is
production too (its `doc_status` values are bare filenames against absolute state paths), so **GL-09's
attribution has never worked on the filesystem door**, and the GL-10 code ignored Hermes' GL-09 Q7
finding that the join must key on BASENAME. The offline tests passed only because the fakes used
matching paths.

`app/document_identity.py` is now the single join used by every door, ordered and stated: recorded
`documents.submitted_source` → exact `path` (upload door) → `filename` / `original_filename` → the
citation's **basename** against those columns and the tail of `path` → content-hash widening. LIKE
metacharacters in real filenames are escaped. SQL moved into `state_store` so name-fetched rows carry
the same `query_ready` / `readiness_reason` annotation path-fetched rows do (a raw query in the first
cut dropped them, caught by `test_skipped_duplicate_rows`).

The basename rule is written down where it can be tested: rows agreeing on bytes, or belonging to one
company, attribute to the union, so a `COMPANY_AWARE_DEDUPE` shared file stays reachable under either
owner; rows with **different bytes for different companies** are ambiguous and are never attributed —
counted apart (`scoped_pass_references_ambiguous`, `ambiguous_citation_count`) with its own decline
reason (`every_reference_is_ambiguous_across_companies`). "Cannot tell" and "no owner" are different
faults; conflating them sends an operator to re-ingest for a bug, or to ignore a real collision.

`COMPANY_QUALIFIED_FILE_SOURCE` (off) makes new ingests unambiguous: the text door submits
`<company-slug>--<basename>` and records it. A test proves the ingest payload's `text` and `chunking`
object are identical with the flag on and off — the chunker is still called with the file's own name, so
no header or piece boundary moves — and an unattributed document is never given a prefix. `documents.
submitted_source` is a nullable column on the normal migration path, with a test that builds a
pre-migration database, migrates it and asserts the row survives with the new column NULL.

`scripts/score_gl10_run.py` reads the log shape the gateway actually emits (flat `scoped_pass_*` keys
beside a boolean `scoped_pass`) instead of calling `.get()` on that boolean and raising; both shapes
score, and the fixtures are now real `emit_query_log` projections rather than hand-written lookalikes —
which is how the mismatch survived review.

`scripts/gl10_basename_audit.py` answers the re-ingest question from a corpus or a state database:
measured on this stack2 corpus, 30 files / 26 basenames → 22 unique, 1 shared identical, **3 ambiguous**
(`inbox-scanning-procedure-copy-a.txt`, `inbox-scanning-procedure-copy-b.txt`, `manifest.json`), no
qualified-name prefix collisions. So R1/R2/R3 can re-run on the existing index with the join alone.

Reported, not fixed: because `.json` is a text extension, each company's generator `manifest.json` is
ingested — and it lists the planted fact codes. That is a probe-hygiene problem for synthetic runs.
Suite: `1637 passed, 2 skipped, 316 subtests passed` (base `0830fa3`: 1617).

## 2026-11-18 — GL-10 scoped pass: it stopped leaking and started inventing — the refusal discipline was left upstream

**Area:** `app/scoped_pass.py`, `app/config.py`, `app/observability.py`, `scripts/score_gl10_run.py` ·
**Tests:** +20 (+3 subtests) · **New dark setting:** `COMPANY_SCOPED_HARD_REFUSAL=false`

Stack2 R2 (`structure-cutover-7`): 0 other-company citations, 0 other-company codes in scoped answers,
18/18 cross-company named citations, median 15.7 s vs R0's 42.5 s, one model call per scoped row — and
`refused_unanswerable` **0/12** (R0 1/12, R1 3/12), `scoped_correct` 31/58 vs baseline 35/58, judge
hallucination count **42** (R1 37). The pass bought the boundary and lost the honesty.

**Cause, from the code, not the model.** The scoped pass generates with `mode: bypass`, which sends the
LLM the text we hand it and nothing else — LightRAG's own retrieval prompt, which carries its
"if you do not have enough information, say so" instruction and its reference discipline, never runs. Our
prompt said "say that you could not find it in these documents": not the wording any detector knows, no
bound on the evidence, no coverage check, and an invited answer. Three fixes, all offline-verifiable at
the request boundary:

- `REFUSAL_SENTENCE` is one constant and contains the phrase `app/api.py:WEAK_ANSWER_MARKERS` detects
  (`do not have enough information`); `no_scoped_material_message` is built from the same wording, so
  **every** refusal the pass emits is recognised by the same detector the normal path's refusals are.
  The prompt now bounds the material (MATERIAL START/END), asks for the coverage check **before** the
  answer, requires attribution to a Source line, forbids inventing a name/number/date/code, and permits a
  partial answer with the uncovered part named.
- `COMPANY_SCOPED_HARD_REFUSAL` (default off): when the question names an identifier and that identifier
  is nowhere in the material the pass chose to send, the gateway refuses with no model call
  (`asked_identifier_absent_from_scoped_context`, or `..._after_context_cap` when the cap lost it).
  Matcher is the shipped `app/grounding.py` identifier + verbatim-token rule and the M1 verdict
  vocabulary, never the code or chunk text in the log. Off because that classifier's false-refusal rate
  was measured on synthetic probes only — Hermes measures it as an extra column before anyone ships it on.
- A question with **no** identifier is never hard-refused: absence of a code proves nothing.

**`dropped_by_context_cap=100` confirmed, and the cap was ordering evidence wrongly.** The cap is
`COMPANY_SCOPED_CONTEXT_MAX_CHARS` (default 12000 characters) and it binds. Two faults: the fill was
first-fit, so a lower-ranked chunk could sit in the prompt while a higher-ranked chunk from the same
retrieval was withheld; and `data.chunks[]` items were appended **after** `data.references[]`, merging
two rankings that are not comparable and putting an answer-bearing chunk at the end of the budget. Now the
kept set is a **prefix of the retrieval order**, the chunk list is used only when the document-shaped list
carries no text at all (`chunk_only_used` / `chunk_only_skipped` in the census), and only the
highest-ranked block may be cut to budget — marked with `CONTEXT_CUT_MARKER`, because an unmarked cut is
what the whole-reference rule exists to prevent. New log counters: `context_blocks_kept`,
`context_chars`, `context_max_chars`, `context_unused_chars`, `context_truncated_blocks`,
`context_first_dropped_index`.

**`second_model_call` meant the wrong thing** (Hermes flagged it: true on 70/70 rows with `model_calls=1`).
It is now a second *generation* — false on the `/query/data` route, true only on the `/query` retrieval
fallback where an answer is generated and discarded (`model_calls=2`). The pass's own generation is
`scoped_pass_generated`; a pass that declines before generating reports `generated=false, model_calls=0`.

**Scorer gate fixed without hiding the noise.** `unscoped_rows_changed_vs_baseline` failed on 12 rows
whose only difference was `answer_chars`; generation is not deterministic. The fingerprint now covers the
control path (citation counts, `mode_used`, `rerank_applied`, `grounding_verdict`, `status`) and never
answer length, and drift is reported separately with rows, max/median absolute delta and up to 25 probe
ids. A test pins that a real `citations_final` change still fails the gate.

Not fixed, reported: the scoped generation call does not carry `conversation_history`, so a follow-up
question ("and the other one?") is retrieved with context and answered without it; and a 4xx on the
scoped generation call still surfaces as a 500 (the retrieval legs degrade, the generation leg does not).
Suite: `1657 passed, 2 skipped, 327 subtests passed` (base `9d95782`: 1637).

## 2026-11-18 — GL-10 follow-ups: the scoped pass could not see the conversation, and a failed generation was the user's 500

**Area:** `app/scoped_pass.py`, `app/api.py`, `app/observability.py`, `scripts/score_gl10_run.py` ·
**Tests:** +11 · no new setting

**Follow-ups lost their referent.** The scoped retrieval leg received `conversation_history`; the scoped
generation call did not, so "and what about their second contract?" retrieved the right material and then
asked the model a question it could not resolve. The generation payload now carries the same history the
normal `/query` path sends (added only when present — a single-turn generation payload is byte-identical,
key set included), and the prompt carries a bounded block of the **earlier user turns** so the instruction
is self-sufficient regardless of what `mode: bypass` does with the field. Assistant turns are not embedded:
an earlier assistant turn may be an answer written before any company boundary existed — quoting another
company's document and its path — and pasting it back into a scoped generation reintroduces exactly the
text the pass exists to exclude. Unverified and reported, not assumed: whether bypass honours
`conversation_history` upstream is a source question, and if it does, assistant turns can come back.

**A scoped generation failure is now a degradation, not an error.** `used=False`,
`declined_reason=generation_failed_<status>` (`generation_failed:<Exception>` with no message when there is
no server body), the failed call is not counted (`generated=false`, excluded from `model_calls`), and the
pass hands over no text and no citations. The caller serves its normal path with citation filtering — the
shipped `citations` behaviour — and the packet's warning says the scoped answer could not be regenerated
instead of claiming it was. If that fallback path raises too, the request is still served: the honest
decline (naming the companies searched, containing the weak-answer marker phrase), zero citations,
`scoped_pass_fallback_error` in the log, and **no weak-signal reason**, so the evidence-adding stages cannot
re-search unscoped and put another company's text back in the answer. That branch fires only for a request
the scoped pass attempted: an ordinary upstream failure still raises with its own status, so the flag-off
envelope and status codes are unchanged.

Reported, no change needed: with `COMPANY_SCOPE_ENFORCEMENT=retrieval` and a question naming **no**
company, the pass never runs — the request costs exactly one upstream `/query` with the ordinary payload
byte-for-byte, no `scoped_pass`, no `stages_skipped_for_scope`, no `warning` (now test-pinned).

New log keys: `scoped_pass_generation_error` (class and status only, never body text),
`scoped_pass_fallback_error`, `scoped_pass_history_messages`; the scorer reports `generation_errors`,
`fallback_errors`, `generated_rows` and summed `history_messages`.
Suite: `1669 passed, 2 skipped, 327 subtests passed` (base `5642ca9`: 1657).

## 2026-11-18 — GL-10: the scoped retrieval over-fetches, because the company filter throws most of it away

**Area:** `app/scoped_pass.py`, `app/config.py`, `app/observability.py`, `scripts/score_gl10_run.py` ·
**Tests:** +15 · **New settings:** `COMPANY_SCOPED_RETRIEVAL_MULTIPLIER` (1),
`COMPANY_SCOPED_RETRIEVAL_CEILING` (200), `COMPANY_SCOPED_RETRIEVAL_FLOOR` (3)

**The recall loss was in the filter, not the prompt.** Cutover-9 R2: 1056 references came back,
614 survived, and 246 + 90 + 100 + 116 were discarded as other-company / unattributable / ambiguous /
over-cap. Retrieval ranks over **all** companies and asks for the door's ordinary `top_k`/`chunk_top_k`,
so the named company's answer chunk is frequently not among the survivors. That is the mechanism behind
`refused_wrong` 4 → 21 while `hallucinated` fell 43 → 28: the prompt fix worked, and an honest model now
refuses questions that are answerable in the corpus but absent from the 614. The lever is recall **before**
the filter.

- **Over-fetch.** The scoped retrieval sends `top_k × multiplier` and `chunk_top_k × multiplier`, capped at
  `COMPANY_SCOPED_RETRIEVAL_CEILING` so a multiplier cannot ask upstream for an unbounded pool. At the
  default multiplier 1 the payload is not touched at all — flag-off behaviour is byte-for-byte what it was,
  including the one-retrieval-one-generation cost. Only those two keys are overridden: `enable_rerank`,
  `max_entity_tokens`, `max_relation_tokens`, `max_total_tokens` and `conversation_history` survive, so the
  bigger pool is **reranked, not merely longer** (pinned by test, on the bridge-shaped payload that actually
  carries those keys).
- **One reactive widening round.** When fewer than `COMPANY_SCOPED_RETRIEVAL_FLOOR` blocks reached the
  prompt, a second retrieval runs at double the multiplier. Bounded three ways: one extra round only; never
  when the first round already paid for a generation on the `/query` fallback (`first_round_paid_a_generation`);
  and the wider round itself never falls back to the answering endpoint (`wider_round_no_query_fallback:<reason>`)
  — trying harder may not turn a free row into one that bought a discarded generation. It is also skipped at
  the ceiling (`at_retrieval_ceiling`), when the door sent no sizes to scale (`no_sizes_in_payload_base`), and
  whenever the multiplier is 1 (`over_fetch_multiplier_1`): widening belongs to the over-fetch lever, so
  shipped behaviour is unchanged. The wider round's evidence is taken only when it is strictly better on blocks
  reaching the prompt, then on attributable references; on a tie the first round answers, so a retrieval that
  changed nothing cannot silently change which evidence did.
- **The cap still decides what the model reads.** A wider pool can add blocks to the prompt; it can never
  exceed `COMPANY_SCOPED_CONTEXT_MAX_CHARS`, and the kept set is still a prefix of that round's retrieval order.
- **Counted per round, not summed:** `retrieval_rounds_detail[]` carries round, multiplier,
  `top_k_requested`/`chunk_top_k_requested`, route, references/chunks returned, items with text, kept,
  dropped-by-reason, blocks kept, dropped by cap, context chars, fallback reason and retrieval errors. Top
  level: `retrieval_rounds`, `retrieval_calls`, `retrieval_multiplier`,
  `retrieval_top_k_requested`/`retrieval_chunk_top_k_requested`, `retrieval_floor`/`retrieval_ceiling`,
  `retrieval_widened`, `retrieval_widening_kept`, `retrieval_widen_skipped_reason`,
  `references_returned`. The scorer reports `widened_rows`, `widening_kept_rows`, the two sums,
  `references_returned`, and histograms of multipliers and requested sizes (a mean hides a run where half
  the rows were never scaled).

**Reranker interplay, as the code stands today (reported, unchanged).** Two doors, two answers. The
gateway `/query` door's scoped payload is `{mode, top_k, chunk_top_k[, conversation_history]}` and sends **no
`enable_rerank`** — so there, both the scoped pass and the ordinary pass get whatever the LightRAG server's
own rerank default is; consistency holds because neither asks. The bridge door copies the bridge payload,
so it carries `enable_rerank: BRIDGE_ENABLE_RERANK` and the token budgets, and the scoped retrieval is
reranked exactly when the normal bridge retrieval is. Gateway-only: `apply_scope_rerank_truncate` runs the
cross-encoder over the merged citations **after** the answer, so on that door the reranker re-orders the
displayed Sources (and truncates to `CITATION_TOP_K`) but never re-orders the scoped prompt, which is in
upstream retrieval rank order. The bridge door does not call the gateway reranker at all.

Two things this repo cannot verify offline, so Hermes must read them off the run rather than assume them:
whether `/query/data` truncates the reference payload it returns by `max_total_tokens` (if it does, the
multiplier raises the *pool* but not the *text*, and `scoped_pass_references_returned` staying flat while
`..._top_k_requested` rises is the signature); and, per the existing note, whether `mode: bypass` honours
`conversation_history`. The unattributable-90 on stack2 is store contamination — Solvay-era documents in the
shared index with no `documents` row — and the unattributable rule is deliberately **not** weakened to hide
it: production has no such contamination for Solvay questions.

Suite: `1684 passed, 2 skipped, 327 subtests passed` (base `3d0460c`: 1669 / 2 / 327).

## 2026-11-19 — Open WebUI citations: the Ollama door structurally cannot carry them, so the gateway has a second door

The project started because Open WebUI answered worse than the LightRAG web UI. The answers now match; what
was still missing was the sources. What the operator saw was a text block at the end of the answer body, and
Open WebUI's own `sources` column stayed null. **The cause is not that the block is badly rendered; it is that
the door it travels on has no room for structure.**

**Verified in the Open WebUI source at tag `v0.12.0` (commit `15818d8`), not inferred:**

- `backend/open_webui/utils/response.py` — `convert_response_ollama_to_openai` and
  `convert_streaming_response_ollama_to_openai` rebuild every Ollama-native response into a fresh OpenAI
  template, reading only `model`, `message.content` / `thinking` / `tool_calls`, `done`, `done_reason` and the
  usage fields. Any extra top-level key on our Ollama response (`sources`, `citations`, `metadata`) is
  **dropped**. So no payload added to `/api/chat` could ever become a citation.
- `backend/open_webui/utils/middleware.py` ~5301 — on the OpenAI-compatible chat-completions path,
  `choices[0].delta.annotations[]` entries of type `url_citation` become `type: source` events;
  `src/lib/components/chat/Chat.svelte` ~1626 appends them to `message.sources`; and
  `Messages/Citations.svelte` renders the "N Sources" chip, one row per document, opening a modal.
- Annotations are read in only two places in that tag — the chat-completions **stream** delta (~5301) and the
  Responses-API `output_item.done` branch (~5177). A **non-streaming** chat completion therefore carries no
  citations, which is why the new door streams and why it keeps the text block on a non-streaming request
  (stripping it there would leave that answer with no sources at all).
- `Citations.svelte` ~108-147 keys one chip on `metadata.source` — the url we send — and when that id starts
  with `http` it replaces the displayed name with the id itself. Distinct urls per document are therefore
  mandatory (equal or empty urls collapse every document into one chip), and an http base makes the rows read
  as URLs. The rows are buttons, not links; the modal renders a link only for a valid http url.
- Correction to a premise from the lead's brief: the non-empty-`url` guard exists on the **Responses-API**
  branch (~5182), not on the chat-completions delta branch. An empty url is not dropped; it produces the
  collapsed single chip above. The conclusion is the same, the reason is not.

**Shipped:** a second door on the gateway — `GET /v1/models` and `POST /v1/chat/completions`, both
bearer-authed with `RAG_API_KEY` — in `app/api.py`, with the pure re-packaging in a new `app/openai_bridge.py`.
It calls the existing bridge answer (`answer_ollama_bridge_prompt`) with the same messages and the same
settings, so **the answer text is byte-identical to the Ollama door's** — a test compares the two doors under
identical settings rather than asserting it in prose. The only change is what the client is handed: on a
streaming request with citations on, the text Sources block is replaced by `url_citation` annotations (one per
document, title = basename plus company when known, built from the same path and company rules as
`build_sources_block` so the two cannot drift). The Ollama door, `lightrag:latest`, the task-prompt
short-circuit, the history strip and the bypass side requests are untouched.

**Settings** (`app/config.py`): `BRIDGE_CITATIONS_ENABLED` (**default False** — the door answers, it just
carries no annotations and the text block stays), `BRIDGE_CITATION_BASE_URL` (default empty; no host is
hardcoded, and without it the door cannot mint per-document urls, so it emits nothing), `BRIDGE_CITATION_LIMIT`
(default 12 chips, 0 = uncapped). New log line `endpoint="openai_bridge"` sharing the bridge line's
`request_id`: `citations_emitted`, `citations_skipped_reason` (`citations_off` / `base_url_unset` /
`no_references`), `sources_block_included`, `stream`, `reference_count`, `answer_chars`. Counts and ids only,
no prompt text, as everywhere else.

**Reported, deliberately not fixed:** `answer_ollama_bridge_pipeline` (the non-default `gateway_pipeline`
backend) appends the Sources block without consulting `BRIDGE_SOURCES_ENABLED`, unlike the `lightrag_direct`
path production runs. Dormant on today's settings; a one-line fix if the lead wants it.

Suite: `1712 passed, 2 skipped, 327 subtests passed` (base `8b13d32`: 1684 / 2 / 327), 28 new tests in
`tests/test_openai_bridge_door.py`, including a transcription of Open WebUI 0.12.0's own stream parse and chip
labelling so the operator-visible result is checked offline. The real Open WebUI check is Hermes' on stack2.

## 2026-11-27 — the processed folder: a finished file leaves `source_docs/`, its row stays where it was

The operator's complaint was about a folder, not a database: on the Thinkpad `source_docs/` fills up
with files that are already processed, so it no longer shows what is waiting. Now a file whose row
reaches final success moves to a separate folder, keeping its relative path, and
`source_docs/` holds only pending / failed / duplicate / needs-a-look files.

**The path coupling, decided before coding.** Everything else in the stack reads a document by its
path, so `documents.path` is kept forever as the **logical key** — company attribution
(`infer_company_from_path`), the citation join (`submitted_source` / basename), SHA duplicate
detection, `supersedes_document_id`, `/ingest/reindex`, and every operator-facing listing all keep
reading it. The new nullable column `documents.processed_path` (migration-safe, `ALTER TABLE`
through `state_store.MIGRATIONS`) records where the bytes are now. The rule the tests pin: **writes
and upstream names follow `path`; reads follow `read_path`/`processed_path`.** Consequences:

- a moved document is submitted under its original name (`/documents/text` `file_source` is the
  logical path; `/documents/upload` now passes the logical basename explicitly through
  `LightRAGClient.post_file(..., filename=)`), so **LightRAG's stored `file_path`, the `rag-doc://`
  labels and existing citations are unchanged**. No LightRAG-visible name changes, so no re-ingest.
- `scan_once` does not re-ingest a moved file (there is nothing at the source path, and the row is
  already `ingested`), and nothing flags it missing — `readiness_reason` stays `ingested`.
- a second pass over the processed folder resolves each file back to its row (`processed_path`, else
  the logical path the relative path implies) and feeds it to the same `handle_candidate`, so an
  operator **reindex of a moved document** re-reads it from `processed_path` and re-submits it
  unchanged. Files with no row in that folder are never ingested — they are counted and reported.
- a destination name clash never overwrites: both files are kept, the newcomer takes
  `<stem>-<sha8><ext>`, and the run logs it.

**Trigger and safety.** The move happens on the one write that sets `ingested`
(`worker.poll_track`), *after* it, and can never fail or re-queue the ingest: a failed move leaves
the file in place, the row keeps its verdict, and `worker.processed_move` on the row says `failed`
and why. Same-filesystem moves are `os.replace`; across mounts it is copy → `fsync` → re-hash →
rename → `unlink`, and a temp copy whose digest disagrees is discarded while the source survives.
Idempotent: an already-moved file reports `already_in_place`.

**Settings**: `PROCESSED_DOCS_DIR` (**default empty = feature off**, so shipped behaviour and every
existing test are unchanged until the operator enables it). Prod value `/app/processed_docs`, host
dir `./processed_docs` — a sibling of `source_docs`, mounted on both gateway containers. A
processed folder configured *inside* a scanned folder is excluded from the scan on purpose.

**Image**: `Containerfile` now copies `scripts/` into the image. The backfill has to run where the
paths in `documents.path` resolve — the worker recorded `/app/source_docs/...`, so a host run would
store host paths the worker cannot open.

**Backfill** for the documents ingested before the setting existed:
`scripts/move_processed.py`, dry-run by default, `--apply` to act, refusing while rows are in flight
unless `--worker-stopped` is passed, verifying the digest before and after, updating the row only on
a match, idempotent, and writing `state/move_processed_manifest.json` (old path, new path, sha) for
rollback. It shares one move rule with the worker (`app/processed_docs.py`) and imports the
migration from `state_store.MIGRATIONS` rather than restating it.

Suite: `1755 passed, 2 skipped, 330 subtests passed` (base `68c885b`: 1712 / 2 / 327), 43 new tests
in `tests/test_processed_folder.py` and `tests/test_move_processed_script.py`. The live check on
stack2 (enable the setting, run the backfill, confirm answers and citations for the 21 existing
documents are byte-identical) is Hermes'.

## 2026-12-03 — the keyword fix reaches every door, and the LLM has a one-command fallback

Two pieces, one defect and the incident tooling that came out of it. The 2026-12-02
stack2 A/B of **qwen3.6-35b on macbookm1** as a fallback for the shared **sigma
qwen3.8-flash** scored 81/100 against sigma's 85/100, and most of the -4 was one
mechanical defect rather than the model: about 2% of LightRAG's own keyword-extraction
calls come back as a JSON **list**, LightRAG logs
`Keyword extraction payload is not a JSON object: list` and empties both keyword sets,
and the answer degrades to bare chunks or to the canned no-context text.

**Why issue-08's fix did not stop it.** The gateway has supplied validated keywords
since issue-08 so LightRAG skips its own extraction, but that supply was called from
exactly one function — `answer_ollama_bridge_direct` — so it covered `/api/chat`,
`/api/generate` and `/v1/chat/completions` and nothing else. The bearer **`/query` door
built its own payload with no keyword keys at all** (`app/api.py`, `execute_query_pass`),
and `RETRIEVAL_MODE_DEFAULT=mix` is a mode where LightRAG extracts. That is the door the
A/B, `scripts/eval_run.sh:144,177` and `docs/ops/gl10-stack2-runbook.md:118` use. Also
unprotected: the door's multi-query rewrite passes and company-scoped pass
(`/query/data` and its `/query` fallback in `app/scoped_pass.py`), `/generate-document`
(`app/generation.py`, `mode: hybrid`), the bridge when
`BRIDGE_BACKEND=gateway_pipeline`, and `scripts/overnight_loop.py:2358`'s recall probes,
which go straight to LightRAG by design. And one hole inside the mechanism itself:
LightRAG skips its own extraction only when a supplied list is **non-empty**
(`operate.py:4866`), so the bridge sending `[], []` — which `fallback_keywords()` can
produce — handed extraction straight back to the LLM.

**Now (extending the same mechanism, not a parallel one):**

- `app/keywords.py` gains `prepare_keywords()` / `attach_keywords()` /
  `mode_uses_keyword_extraction()`: the one rule every door uses. `naive` and `bypass`
  passes send nothing extra — LightRAG never extracts keywords there, so a keyword call
  for them would be pure cost.
- The `/query` door runs the step once per KG-mode retrieval, including **one per
  multi-query rewrite** (keywords follow the query of the pass, not the caller's text),
  and the scoped pass carries them into `/query/data`. `/generate-document` does the same
  for its `hybrid` retrieval.
- A supplied payload is never `[], []`: when the deterministic fallback finds no terms,
  the question itself is seeded into `ll_keywords` (`seed_origin_query`, 200-char cap).
  That is LightRAG's own `Forced low_level_keywords to origin query`
  (`operate.py:4652-4657`) applied by the gateway at every length, instead of the canned
  failure at ≥50 characters (`operate.py:4658-4660`).
- List coercion widened to match what oMLX actually returns: the first element carrying
  both keyword keys wins, one level of nesting is flattened (`[obj]`, `[junk, obj]`,
  `[[obj]]`); tool-call-shaped arrays and lists with no keyword object stay rejected,
  with their issue-08 reasons.
- Supplied keywords are clamped inside LightRAG's own request limits (64 items, 512
  chars — `constants.py:604-605`, `api/routers/query_routes.py:177-186`) because a long
  quoted phrase in a question would otherwise turn the retrieval into an HTTP 422.
- One switch for all of it: `KEYWORD_SUPPLY`, with the existing `BRIDGE_KEYWORD_SUPPLY`
  kept as an alias of the *same* setting (default on), so an older `.env` cannot end up
  half protected.
- Observability: `/query` answers carry `query_scope.keyword_step` (`passes`,
  `supplied_passes`, `sources`, `attempts`, `failure_reasons`, `seeded`) and the query log
  line gains `keyword_passes` / `keyword_supplied_passes` / `keyword_sources` /
  `keyword_failure_reasons` / `keyword_seeded`; the bridge line gains
  `keyword_seeded`. `supplied_passes < passes` is the number that says a request went
  unprotected. `StageTimer` gained `add()` because the keyword step runs once per pass.

**The switch** *(the polarity below is superseded by the 2026-12-04 entry: the default
profile is `qwen4` now, and `.env.llm.fallback` became the host-local `.env.llm.sigma`)*
is two env files and one variable, no new service, no automatic failover:
`compose.yml` now loads `.env` and then `.env.llm.${LLM_PROFILE:-sigma}` for
`lightrag-server`, `gateway-api` and `ingest-worker` (in Compose the last env file wins),
`.env.llm.sigma` is committed and **sets nothing** — so the default is exactly the
configuration every measured run used, and a production directory that has never heard of
profiles keeps starting. `.env.llm.fallback` is host-local and gitignored.
`LLM_PROFILE=fallback docker compose up -d` switches, `LLM_PROFILE=sigma docker compose up
-d` rolls back, and `docs/ops/llm-fallback-runbook.md` carries the setup, the
`docker inspect` check for which profile is live, the two-minute verification, and the
limit stated plainly: **macbookm1 also serves production embeddings and rerank, so this
fallback covers a sigma-side outage only, never a macbookm1 outage.**

Suite: `1787 passed, 2 skipped, 330 subtests passed` (base `b2de428`: 1755 / 2 / 330),
32 new tests: +16 in `tests/test_keywords.py` (list coercion, seeding, clamping, the
never-both-empty rule, `prepare_keywords` gates), 13 in the new
`tests/test_query_door_keywords.py` (the `/query` door's passes, the scoped pass and its
keyword hint, the generation door, and the two names of the one switch), +3 in
`tests/test_compose_config.py` (env-file order, the empty default profile, the ignore
rule). Two existing tests were updated because they pinned the old behaviour:
`tests/test_keywords.py`'s two-object-array rejection (now accepted, with a new
rejection case beside it) and `tests/test_scoped_pass.py`'s payload-bytes test (the
keyword keys are now the only difference, and it says so).
Hermes validates the switch on stack2 after merge.

## 2026-12-04 — qwen4-35b becomes the primary answer model, sigma becomes the fallback

Operator decision on 2026-12-04: production answers from **qwen4-35b** on macbookm1's
oMLX (`http://192.168.1.190:1234/v1`, model id exactly `qwen4-35b`) as the normal model,
with **sigma qwen3.8-flash** (`http://192.168.1.195:1234/v1`) kept as the one-step
fallback. Hermes applied the `.env` half of that on production the same day
(`agents/lead/briefs/hermes-prod-llm-qwen4.md`); this entry is the repo half, so the
repo's default no longer contradicts the host.

**The shape: profiles named by model, and the default one carries the primary's identity.**
`compose.yml` loads `.env` and then `.env.llm.${LLM_PROFILE:-qwen4}` for
`lightrag-server`, `gateway-api` and `ingest-worker`. `.env.llm.qwen4` is committed and
names `LLM_MODEL` and `LLM_BINDING_HOST` — model **identity** only, never a credential —
so a plain `docker compose up -d` lands on qwen4-35b **whatever the host's `.env` says**.
That is the fix for the caveat the 2026-12-03 shape left behind: with an empty default
profile the primary was a fact about one untracked file, and a recreate days after an
incident switch went back to it silently. Changing the primary is now a two-line change to
a tracked file, and `tests/test_compose_config.py::TestLlmProfileOverlay` pins the model
id, the host, the no-credential rule and the ignore rule, so a drive-by edit to
production's primary fails the suite. `.env.llm.sigma` is no longer committed (the old
committed file set nothing): it is host-local and gitignored, because the sigma profile has
to carry sigma's key now that `.env`'s key belongs to macbookm1. One command each way:
`LLM_PROFILE=sigma docker compose up -d` / `LLM_PROFILE=qwen4 docker compose up -d`, and
a switch can be made durable by recording `LLM_PROFILE=` in `.env` — all four behaviours
were checked offline against `docker compose config` on Docker Compose 29.10 (fixture in
the runbook's evidence section), including the loud failure when a named profile file does
not exist.

**What it costs, stated plainly** (`docs/ops/llm-profiles-runbook.md`, renamed from
`llm-fallback-runbook.md` because it now describes both directions): on qwen4 the
macbookm1 box serves the **LLM, the embeddings and the reranker**, so the sigma fallback
covers a qwen4 / oMLX-model problem and **not** a macbookm1 outage; ingest follows the
profile, so entity extraction from now on runs on qwen4 while the existing graph was built
on sigma (accepted by the lead); and qwen4-35b is **not yet measured through this stack**
— the stack2 S-gw run is that measurement, and the operator moved production first. No
timeout, deadline or retry budget was added anywhere: latency is explicitly not a cap on
this stack (operator). `docs/05-known-good-config.md`'s LLM block, which had carried a
stale marker since 2026-12-03, now names the primary and the fallback for real.

Suite: `1788 passed, 2 skipped, 330 subtests passed` (base `067cbd9`: 1787 / 2 / 330).
`tests/test_compose_config.py`'s profile class went from 3 tests to 4: env-file order
against the new default, the committed profile naming the operator's primary exactly, that
profile holding no credential-shaped key, and the ignore rule now asserting that
`.env.llm.sigma` is *not* un-ignored.

## 2026-12-14 — rerank cost: one bounded, cached caller for the reranker, dark by default

Reranking was switched off on production that day (`RERANK_BY_DEFAULT=False`,
`BRIDGE_ENABLE_RERANK=false`, `RERANK_ENABLED=false`) because a single question could make
macbookm1 rank tens of thousands of tokens on a box that also serves embeddings and now
the answer LLM. This entry is the change that makes switching it back on an operator
decision rather than an incident: the amount of ranking a question can buy becomes a number
in `app/config.py`, and a refusal becomes an opinion-free answer instead of three more jobs.

**Where the cost actually is** (measured against the v1.5.7 wheel, `app/` untouched):
`apply_rerank_if_enabled` (`lightrag/utils.py:6164`) hands the binding the full text of
every retrieved candidate in one POST (`lightrag/rerank.py:322-340`); there is no candidate
cap, and on the `jina` binding no per-document limit either, because `enable_chunking` and
`max_tokens_per_doc` are only ever passed for `cohere`
(`api/lightrag_server.py:2373-2423`) — so `RERANK_MAX_TOKENS_PER_DOC` has never done
anything here. The order is rerank(everything) → `MIN_RERANK_SCORE` → `CHUNK_TOP_K` → token
truncation, so retrieval parameters shrink what happens *after* the ranking. And
`generic_rerank_api` retries three times on any client error (`lightrag/rerank.py:232-238`)
while `RERANK_TIMEOUT` cancels only our side, so one oMLX 409 "model busy" became up to
three identical 400–700 s rankings of the same documents.

**The shape: `RERANK_BINDING_HOST` is only a URL to LightRAG** (`api/config.py:894`, handed
verbatim to `aiohttp.post` at `lightrag/rerank.py:349`), so it points at the gateway's new
`POST /internal/rerank` and the bound lives here. Nothing in the image is patched, and the
one choke point covers every door that reranks — `/query`, the scoped pass, generation, the
GraphRAG door, the Ollama bridge — because every door goes through that binding. Three
promises, each with tests (`tests/test_rerank_gate.py`): **never fail upward** (any upstream
409/5xx/timeout/garbage returns 200 carrying the caller's own order, which is what starves
the retry loop); **one call at a time** (`RERANK_GATE_CONCURRENCY=1`, plus a bounded wait
queue whose overflow is answered with "no opinion" rather than a longer queue); **a started
call is never abandoned** (the upstream call is its own `asyncio.shield`ed task and writes
its scores to the cache when it finishes, so a caller that gave up at `RERANK_TIMEOUT` is
followed by a cache hit, not a second 400 s job). One pause-and-retry, on 409 only.

**The bound** is `app/rerank_plan.py`: first `RERANK_GATE_CANDIDATE_CAP=32` candidates in
the caller's order, each truncated to the longest prefix within
`RERANK_GATE_MAX_TOKENS_PER_DOC=768`, stopping when `RERANK_GATE_TOTAL_TOKEN_BUDGET=20000`
is spent — the budget is the number that actually binds, and worst case per question is
`min(cap × per-doc, total)`. Tokens are counted by `structure_chunker.token_count`, the same
ruler the chunker budgets with, and every request log line names which counter ran.
`RERANK_GATE_BATCH_SIZE=0` keeps today's single-request shape: merging scores across batches
is only sound if the reranker scores each pair independently, and that is a measurement on
`jina-reranker-v3-mlx` that has not been taken. Scores are cached in
`state/rerank_cache.sqlite3` (`./state` is already mounted in both gateway containers) under
`sha256(version|query)` × `sha256(version|model|sent text)` — no question and no document
text on disk, the model id in the key so a reranker swap invalidates every row by
construction, and a truncation change changes the key, so a score earned on a truncated
chunk can never be read as a score for the whole one. `app/auth.py:require_gate_token` is
404 when disabled and 401 when unauthenticated, with a separate secret from `RAG_API_KEY`,
because `8020` is published on the host and an open rerank relay is an open spend-button on
macbookm1.

**What it costs, stated plainly** (`docs/ops/rerank-cost-runbook.md`): the gate adds a hop
and a cache file, and it does not make ranking cheap — it makes the cost configurable and
the failure cheap. The 768-token per-document figure is a **cost policy, not a model
limit** (`jina-reranker-v3-mlx` takes long documents), and it is the number most likely to
be wrong; the runbook names the measurement that would settle it. `MIN_RERANK_SCORE` must
stay `0.0` while the gate is on, because a fallback response carries scores in a
`[0.5, 1.0]` band that express order and nothing else, and a threshold above that band would
silently discard every chunk on exactly the requests where the reranker was unavailable.
LightRAG's `RERANK_TIMEOUT` must stay larger than `RERANK_GATE_UPSTREAM_TIMEOUT` (prod's
600 vs our default 900 is the wrong way round as shipped: raise theirs to 960 or lower ours
to 540 — the runbook says to set the pair together). This is **not** a timeout, deadline or
retry budget (there is none, deliberately: latency alone is not a cap on this stack, and an
abandoned ranking is how the load doubled), **not** the citation reranker
(`app/rerank.py`, already bounded at 5 × 4000 characters with a 10 s ceiling, unchanged and
not routed through the gate), and **not** a fix for the unbounded structure chunker — the
chunker is where a 7500-token rerank document is created, and capping it there is the
permanent change this one buys time for.

Suite: `1871 passed, 2 skipped, 330 subtests passed` (base `119f75e`: 1788 / 2 / 330).
79 new tests in `tests/test_rerank_plan.py` (23), `tests/test_rerank_cache.py` (21),
`tests/test_rerank_gate.py` (15), `tests/test_rerank_gate_endpoint.py` (20), plus four in
`tests/test_docs_defaults_match_config.py` pinning the documented gate numbers to
`app/config.py` in both directions — a new `RERANK_GATE_*` setting with no documented line
fails, and so does a documented line the code does not have. Two of them found real bugs
while being written: `RerankCache.__init__` let an `OSError` (a read-only `state/`) escape
into the request path, and the row cap was only enforced every 32 stores, which made it a
bound of `max_rows + 32` rather than `max_rows`.

## 2026-12-14 — the rerank gate learns a GPU upstream: bge-reranker-v2-m3 on sigma

Reranking is off in production because jina-reranker-v3 on macbookm1 costs 6.5–16 s per
bounded call, and the offline replay of the 100 answerable probes says it was not worth it:
**81/100 with jina against 87/100 with no reranking at all** (2 probes gained, 8 lost). The
same probes through bge-reranker-v2-m3 (Q8_0, GGUF) on sigma's idle RTX 2060 SUPER scored
**88/100 at 768 tokens per document (0.97–2.24 s) and 90/100 with whole documents
(1.5–10 s)**. That is the first reranking configuration measured *ahead* of the pool order,
so the gate gained what it needs to talk to a llama.cpp reranker instead of oMLX's.
Source: `agents/ops/scratch-parity/REPORT.md`, queue `qitem-20261214123325-735291dbc6997fcf`;
speed test in `~/rag-rerank/REPORT.md` on sigma. Everything below is **still dark** —
`RERANK_GATE_ENABLED=false`, and the new transform defaults to `none`, so an unconfigured
host behaves exactly as it did an hour ago.

**Three settings** (`app/config.py`, all documented and pinned to `docs/05-known-good-config.md`
in both directions):

```bash
RERANK_GATE_UPSTREAM_MAX_DOC_TOKENS=7500   # the upstream's own input limit; it clamps the cost policy
RERANK_GATE_UPSTREAM_SCORE_TRANSFORM=none  # `sigmoid` for a logit-returning upstream
RERANK_GATE_SHRINK_RETRY_ON_500=true       # one strictly-smaller resend when a batch is refused
```

**What each one is for.**

* **Score transform** (`sigmoid`/`transform_scores` in `app/rerank_plan.py`). llama.cpp's
  `--reranking` server returns the model's **raw logit** — measured about -11 … +12 — and
  LightRAG feeds `relevance_score` straight into its sort and into `MIN_RERANK_SCORE`
  comparisons. A logit of `-3` compared to a threshold of `0.0` is not the statement anyone
  means. `sigmoid` maps to `(0, 1)` strictly monotonically, so it re-expresses the ordering
  without changing it, which is also what keeps the neutral tail inside the reported range.
  **The cache keeps the upstream's number, not the transformed one**: a score is a fact about
  (query, document, model), and how we express it is ours to change — flipping `none` →
  `sigmoid` on a running host needs no cache flush, and the two expressions cannot mix.
* **Per-document limit.** `-c 8192` makes 8192 a hard input limit *per document* (above it:
  HTTP 500), while total request tokens are not limited — measured 100 × 2500 = 204 707
  tokens in about 15 s on the idle card. 7500 leaves 692 tokens because our token counter is
  not the model's tokenizer. It **clamps** `RERANK_GATE_MAX_TOKENS_PER_DOC` (smaller wins),
  so setting the cost policy to `0` — "send whole documents", the measured-best arm — cannot
  produce a refused request. Inert at the shipped `768`; it only binds when the policy is
  looser than the upstream.
* **One smaller resend on a refusal.** After an HTTP 500 the gate resends that batch **once,
  without its largest document** — strictly smaller than the payload just refused, so it
  cannot add load — reads the response positionally, and returns the dropped document with no
  opinion in the caller's own order. A second refusal stops the attempts and the batch fails
  open. Timeouts deliberately never trigger it: a timeout says nothing about the documents,
  and resending into a possibly-still-running ranking is the duplicate-work pattern the gate
  exists to remove. Switching the flag off makes a refusal fail open on the spot.

**Counting, because the config mistakes here are silent.** Four counters: `http_500`,
`retries_500_shrink`, `documents_dropped_oversized`, and `scores_out_of_band` (nonzero means
reported scores left `[0, 1]`, which in practice means somebody swapped the upstream and not
the transform). The response's `usage.total_tokens` is now logged as
`upstream_total_tokens`, next to our own `tokens_planned`, which is the calibration between
two different tokenizers on one line per request.

**Neutral scores got honest about negative numbers** (`_neutral_tail`). "Strictly below every
real score" and "never negative" cannot both hold once the upstream reports logits, so: when
the lowest real score is positive (jina-shaped, and everything a sigmoid produces) the tail is
squeezed into `(0, lowest)`; when it is not — only reachable with a logit upstream and the
transform left at `none` — the tail goes strictly below it and is allowed to go negative,
because tying it at `0.0` would let an unscored document outrank one the reranker actively
disliked. The transform is applied **before** assembly, so the ordering guarantee holds after
conversion, not just before it; there is a test for exactly that, and it fails if the two
steps are swapped.

**Docs.** New `docs/ops/rerank-gpu-runbook.md`: the measurement table, the `llama-server`
invocation with its systemd user unit and `loginctl enable-linger`, the model's
repository/path/sha and Apache-2.0 licence, what the gate does differently for this upstream,
a `.env` deploy checklist, rollback in three steps, and seven post-deploy measurements.
*(Two of its instructions were wrong and were corrected the same day by the deploy — the GPU
pin and the model-id label; see the next entry. The original advice was to pin with
`--device <GPU UUID>` rather than `--device CUDA2`, on the grounds that llama.cpp's numbering
follows enumeration order. That instinct was right and the mechanism was wrong.)*
`docs/05`'s "to turn it on" block is now that GPU profile rather than macbookm1/jina, and
`ops/rerank-cost-runbook.md` has its speculations replaced by the measurement where the
measurement exists (per-document truncation: 88 → 90 for 4× the time; total budget: off on
the GPU profile, still 20 000 on macbookm1). A new drift test asserts the documented profile
obeys its own rules: transform set, `MIN_RERANK_SCORE=0.0`, budget off, our timeout below
LightRAG's, and no documented env line that matches nothing either container reads.

**What it costs.** Three more settings to reason about, one more document to keep true, and
a retry path that did not exist — bounded at one resend per batch, only on a status that
proves the payload was rejected before ranking.

**Not done, and said plainly.** The gate has **never talked to llama.cpp**: everything above
comes from the ops seat's report and the response shape it recorded, and the deploy checklist
ends with the two checks that prove it on a real question. The model's sha256 is recorded in
the runbook **abbreviated** (`a43c7c9b…aa1d3`) because that is how it reached this repo; the
runbook says to complete it from sigma's report rather than deploy against a sha nobody can
finish. `RERANK_ENABLED` (the gateway's own citation reranker) reads **the same
`RERANK_BINDING_HOST`** that must now point at the gate, since both containers read one
`.env` — turning it on makes rag-gateway POST to itself and then on to sigma, competing with
retrieval for the gate's single upstream slot. The runbook records the decision to leave it
`false`; changing the gateway's citation path to have its own variable is outside this brief
and is reported rather than done. The structure chunker still has no size budget.

Suite: `1897 passed, 2 skipped, 330 subtests passed` (base `0f242bc`: 1871 / 2 / 330). 26 new
tests: `tests/test_rerank_gate.py` (oversize clamp, shrink retry including a second refusal
and the flag-off case, timeout handling and non-resubmission, score transform end to end,
neutral tail never outranking a scored document after conversion, usage accounting),
`tests/test_rerank_plan.py` (sigmoid monotonicity and overflow safety, transform purity,
both neutral-tail regimes), `tests/test_rerank_gate_endpoint.py` (a 500 that cannot shrink, a
500 that can, an upstream that always refuses — all still HTTP 200), and
`tests/test_docs_defaults_match_config.py` (the profile-consistency assertions above).

## 2026-12-14 (late) — two instructions in the GPU runbook were wrong; the deploy proved it

Docs only. No code changed: the suite is the same 1897 tests before and after.

The operator gave GO for the bge deploy, and while the ops seat was making sigma's reranker a
durable service it hit two things `docs/ops/rerank-gpu-runbook.md` had stated wrongly. Both are
corrected there; both are worth recording because each one is a way to be confidently wrong
about a machine you have not touched.

1. **`--device <GPU UUID>` is not accepted by this llama-server** — it answers
   `invalid device: GPU-…` and exits. Under `Restart=always` that is a restart loop, so the
   unit as written would have looked like a flaky GPU service rather than a bad flag. The
   working pin, as running on sigma, restricts enumeration first and then names the only card
   there is:

   ```ini
   Environment=CUDA_VISIBLE_DEVICES=<2060 SUPER GPU UUID>
   ExecStart=/usr/bin/llama-server --device CUDA0 …
   ```

   The instinct behind the wrong advice was sound — llama.cpp's `CUDA0/CUDA1/CUDA2` numbering
   follows enumeration order, which is why the speed test's `--device CUDA2` cannot be trusted
   to mean the same card after a driver update. Restricting `CUDA_VISIBLE_DEVICES` by UUID gets
   the same guarantee from the driver, where UUIDs are what they speak, and leaves `CUDA0`
   unable to drift onto an LLM GPU. The unit's deployed settings are now recorded too:
   `Restart=always`, `RestartSec=5`, `Nice=10`.

2. **The model id is ours, not the server's.** The runbook said to use "the model id the
   server reports". There is nothing to read: `/v1/rerank` **echoes whatever the request's
   `model` field says**, and if the field is omitted it reports the loaded **file path**. So
   copying from the server either copies our own word back or, worse, quietly adopts a path —
   and that string keys the gate's score cache, so moving the GGUF would invalidate every
   stored score for no reason. The rule is now: one label we chose — `bge-reranker-v2-m3-Q8_0` —
   in `RERANK_MODEL` and `RERANK_GATE_MODEL`, never a path, never read off a response.

Also documented from the same proving run: `/v1/rerank` answers **401 without the bearer key**
(the endpoint is not open just because it is on the LAN), and §3's verification block now
checks for that 401 before it checks for a good response — a reranker that answers everything
unauthenticated is a different incident, and "did the key take?" should be answered in the same
minute as "is it up?".

No claim is made here about what is live in production; that is the ops seat's deploy report.
What changed is that the runbook can now be followed literally without hitting a wall at step
one.

## 2026-12-14 — the gateway image is pinned, and nothing builds it by accident

Repo-side only (`compose.yml`, `compose.build.yml`, `scripts/install_rag_stack.sh` comments,
docs). No app code, no image, no host touched — the Thinkpad's own `compose.yml`/`.env` edit is a
separate ops step after this merge.

**What nearly happened.** The deploy report for `rerank-gpu-1`
(`~/rag-project/scratch/rerank-gpu/REPORT.md`, deviation 4) records that the Thinkpad's
`~/rag-project` is **not a git checkout of master** — its `app/` had no `rerank_gate.py`. Both
gateway services carried `build: {context: ., dockerfile: Containerfile}` in `compose.yml`, so an
ordinary `docker compose build` or `up --build` in that directory builds and starts a gateway
**without the feature production is running**, successfully, with a green `up` and a healthy
health endpoint. The command was not wrong. The tree was.

**The change.**

```yaml
# compose.yml, both gateway services
image: local/rag-gateway:${GATEWAY_IMAGE_TAG:-latest}
pull_policy: never          # unchanged, and now load-bearing
# no build: block — it lives in compose.build.yml, used only when named
```

```bash
docker compose -f compose.yml -f compose.build.yml build     # on purpose, from a tag checkout
echo 'GATEWAY_IMAGE_TAG=rerank-gpu-1' >> .env               # the pin, on the host
```

`compose.build.yml` overrides `build:` and nothing else — no `image:`, no `pull_policy:` — so
pointing at it cannot retag a running service or send compose to a registry. The tag in
`compose.yml` stays the single statement of what runs. The `latest` default is deliberate: it is
what an unconfigured host and every installer-built stack already get, so nothing changes for them
until someone sets the variable.

**The property this buys is a loud failure.** With no build block, a stray `--build` is ignored,
and with `pull_policy: never` a tag that is not on the host makes compose **refuse to start the
service**. A refused start is recoverable in one command; a silently older gateway answers health
checks while missing the thing you came to deploy, which is the failure this closes.

**Tests** (`tests/test_compose_config.py`, the existing compose guard file): no `build:` for
either gateway service in `compose.yml`; both images are the pinned variable, not a literal tag;
`pull_policy: never` still on both; `compose.build.yml` parses to the two build definitions and
carries no `image:`/`pull_policy:`; every `${VAR:-…}` interpolated in `compose.yml` is documented
somewhere in `docs/` (this is what forces `GATEWAY_IMAGE_TAG` to stay written down, and it also
catches a new variable nobody told anyone about); and the installer's first-install build path is
pinned so a future "make it match the repo" edit has to be deliberate.

**Left as it was, on purpose.** `scripts/install_rag_stack.sh` still generates a compose with
`build:` blocks and `image: local/rag-gateway:latest`, and still finishes with `up -d --build` —
correct for a first install, where the tree on disk *is* what you mean to run; it now says why in
comments, and the generated output is byte-identical. Three things found on the way and reported
rather than changed: **`APP_IMAGE`** at the top of that script is passed into the generator and
never used, so setting it does nothing; the deploy built with the host's `~/rag-project/Dockerfile`
while this repo ships `Containerfile`, and only one of the two is under version control; and
`docs/03`/`docs/09` speak `podman compose` while production runs `docker` (noted in the doc, not
rewritten).

**Docs that told you to do the unsafe thing are corrected**, because a rule that lives only in a
runbook nobody reads before an incident is not a rule: `03-admin-operations.md` and
`09-operator-cheat-sheet.md` both had a "Rebuild" section saying `compose up -d --build` in
`~/rag-project`; `04-troubleshooting.md` had a "fix" for the pull-denied symptom that said to put
`build:` back, and a recovery step that ran `--build`. `docs/05` records the pin and that
production runs `local/rag-gateway:rerank-gpu-1`; `ops/rerank-gpu-runbook.md` §5 holds the rule,
the command the deploy actually used, and how rollback differs now (retagging `:latest` fights the
pin).

Suite: `1903 passed, 2 skipped, 2 warnings, 330 subtests passed` (base was 1897 / 2 / 330; six
new tests here). `docker compose config` was run locally against a scratch copy to prove the
semantics rather than assert them: base `compose.yml` yields `local/rag-gateway:latest` with **no
build definition at all**, and `-f compose.yml -f compose.build.yml` with `GATEWAY_IMAGE_TAG`
exported yields `local/rag-gateway:rerank-gpu-1` plus `pull_policy: never` on both services.

## 2026-12-15 — an unavailable answer LLM is now visible to the person asking

**Found from the production log, fixed in code.** Between 04:33 and 05:42 CET on 2026-12-15 the
answer LLM answered every call with HTTP 409 (`unavailable after a previous load failure`). The
gateway's own keyword step exhausted 3/3 attempts (`keyword_hl_count=0`,
`keyword_failure_reasons=["http_error","http_error","http_error"]`), retrieval therefore had
nothing, and LightRAG returned `No relevant context found for the query.` at **HTTP 200** with
`reference_count=0`. OpenWebUI rendered that as a normal assistant message. For roughly 35
minutes every question in production got a sentence that reads like "the corpus has nothing
relevant", and the only two lines in the log that said why were ordinary `canned_failure=false`
bridge lines. Two independent bugs made one outage invisible.

**Bug 1: we matched one literal out of two.** `is_canned_failure` knew
`PROMPTS["fail_response"]` (`Sorry, I'm not able to provide an answer to that question.[no-context]`)
but the image has a second no-context string on the chat route
(`NO_CONTEXT_CHAT_RESPONSE`, `No relevant context found for the query.`, in
`app/api/routers/query_routes.py` of the v1.5.7 image) and that is the one the outage produced.
Both are now in `CANNED_FAILURE_RESPONSES` and both are matched, so `canned_failure` is countable
again. Asserted against the literal string in `tests/test_observability.py`, because a constant
that quietly drifts is how this happened the first time.

**Bug 2: nothing distinguished "an LLM failed" from "the corpus is quiet".** The bridge now
substitutes one fixed sentence, `ANSWER_SERVICE_UNAVAILABLE_MESSAGE` ("The answer service is
unavailable right now, so this question was not answered. Please try again in a few minutes."),
in three places in `answer_ollama_bridge_direct`:

1. the retrieval/answer call **raised** (any 4xx/5xx from LightRAG's own LLM, connection
   failure) — it used to `return ""`, i.e. an empty bubble;
2. it returned 200 with **no answer text** after `BRIDGE_EMPTY_RETRIES` — also `""` before, and
   still reached when the keywords were fine, so there is no "rephrase" advice to give;
3. the keywords came back as `fallback` on an **infrastructure** reason and the answer was one of
   the no-context literals — the incident itself.

The log carries what the sentence cannot say: **`llm_unavailable`** (true exactly when the user
was told) and **`failure_stage`** (`"keyword"` / `"answer"` / null), both added to the documented
field list in `emit_bridge_log`. `app/keywords.py` gains `INFRASTRUCTURE_REASONS` =
{`http_error`, `timeout`} and `is_infrastructure_failure()`. `http_error` is the whole
service-shaped set — 409/5xx, connection refused, DNS — because `extract_keywords` classifies by
exception and `raise_for_status()` raises for the status cases.

**What deliberately did not change.** A model that answers *badly* is not down: `no_json_found`,
`missing_keys`, `thought_dump`, `wrong_types` keep today's honest keyword message, and a fallback
that a retry recovered from is not an outage either (`source == "fallback"` is required).
`both_lists_empty` is not in the infrastructure set at all — on a content-free prompt like "say
hello" it is the normal outcome, and the incident log's noise. A **successful** keyword step plus
a no-context literal still returns that literal untouched, now with `canned_failure=true`: that
is the corpus honestly reporting nothing relevant, and it is the case the whole change had to
leave alone. OpenWebUI **task prompts** (titles, tags) keep returning `""` on failure — putting
"service unavailable" into a task completion would write it into a chat title.

**Files.** `app/observability.py` (second literal, `CANNED_FAILURE_RESPONSES`, the two new log
fields), `app/keywords.py` (`INFRASTRUCTURE_REASONS`, `is_infrastructure_failure`), `app/api.py`
(`ANSWER_SERVICE_UNAVAILABLE_MESSAGE`, `_keyword_infra_failure`, the three substitution sites),
`docs/04-troubleshooting.md` (a new subsection: what the user sees in each case, and the two
`podman logs` lines that count an outage versus a quiet corpus). No new settings, so
`.env`, `compose.yml` and the installer are untouched.

**Four tests that were pinning the silence had to change**, and they are named here because
"the suite was green" was exactly what hid this for 35 minutes:
`TestEmptyAnswerRetry.test_still_empty_after_retry_keeps_todays_result` (renamed to
`..._tells_the_user_the_service_is_unavailable`), `.test_retries_zero_makes_one_call`,
`.test_exception_is_not_retried`, `.test_retry_that_raises_keeps_last_empty_response`,
plus `test_observability.test_upstream_exception_logs_error_line_and_still_returns_empty`
(renamed `..._returns_a_visible_failure`) and
`test_openai_bridge_door.test_upstream_exception_still_returns_a_valid_completion`. Their
retry-count and no-exception-line assertions are unchanged; only the `assertEqual(answer, "")`
at the centre of each became the message. In the empty-answer branch `answer_chars_final` /
`answer_words_final` now count the answer **the model** produced (0), so
`answer_empty_after_strip` and `reasoning_only` still fire for a reasoning-only completion —
previously an honest-failure substitution silently zeroed that diagnostic too.

**The other two paths were checked, not assumed.** `answer_ollama_bridge_pipeline`
(`BRIDGE_BACKEND=gateway_pipeline`, kept for comparison) had the same silent-`""` problem one
level up: it read `data.answer` out of the gateway door's envelope and returned `""` when the
door — after its own naive fallback pass — had produced nothing. It now applies the same rule and
the same sentence, reading the outage from the door's own `query_scope.keyword_step`
(`sources` contains `fallback` **and** `failure_reasons` contains an infrastructure reason), and
forwards a genuine no-context literal unchanged, including on `both_lists_empty`. It writes no
bridge log line of its own, so the two new fields cannot appear on that backend; the door writes
the query line, reasons and all. A hard failure of the door (`/query` raising) still propagates as
a door 500, which OpenWebUI shows as an error — loud, and left alone.

The `/query` gateway door itself was **not** changed, and here is what it does in the same
situation, because requirement 5 asked: a keyword outage does not make it fail. It returns
`ok=true` with `data.answer` set to LightRAG's literal, `answer` non-empty so its own naive
fallback pass is not triggered (`fallback_answer_used=false`), and the failure is visible to a
machine in `data.query_scope.keyword_step` — `sources: ["fallback"]`, `attempts: 3`,
`failure_reasons: ["http_error","http_error","http_error"]`, `seeded: true`. Substituting a human
sentence into that field would be the wrong shape for its callers (the operator's scripts and the
probe harnesses read `data.answer`). What it did get for free is the log fix: `emit_query_log`
computes `canned_failure` through the same `is_canned_failure`, so the door's query line now also
says `canned_failure=true` for the chat-route literal, where it said `false` throughout the
outage.

`/query/data` (requirement 6): the gateway **does** call it, and it is already handled —
`app/scoped_pass.py:252`, inside `retrieve_context`, which is only reached by the company-scoped
pass (`COMPANY_FROM_QUESTION` with `COMPANY_SCOPE_ENFORCEMENT=retrieval`; production runs
`citations`, so the bridge does not go there today). Any failure of that call — including the
image's 500 on an empty `QueryDataResponse` — is caught: it records
`retrieval_errors["/query/data"]` with the status, sets `retrieval_route: "query"` and
`retrieval_fallback_reason: "query_data_http_500"`, and retrieves through `/query` instead (paying
for the discarded generation it documents in that module's docstring). On the widening round, which
must not pay for a generation, it returns empty and says
`wider_round_no_query_fallback:query_data_http_500`, and the first round's evidence stands. Nothing
was patched there; the behaviour was checked because requirement 6 asked what it does, and the
answer is: degrades, and says so.

Separately, and unrelated to this change: `tests/test_ollama_bridge.py::TestStandaloneRewriteBridge::
test_real_rewrite_skips_without_network` fails when that file runs alone on `master` (a settings
leak from an earlier class) and passes only in full-suite order.

Suite: `1923 passed, 2 skipped, 2 warnings, 346 subtests passed` (base was 1903 / 2 / 330). The
new coverage is `TestVisibleLlmFailure` in `tests/test_ollama_bridge.py` — the incident shape,
both literals, the answer-stage failures, the must-stay-quiet cases, and the message arriving
intact through `/api/chat` (JSON + NDJSON) and `/v1/chat/completions` (JSON + SSE) — four new
cases in `TestGatewayPipelineBridge` for the door-backed bridge, plus
`TestInfrastructureFailureClassification` in `tests/test_keywords.py`, which drives a real
`httpx.HTTPStatusError(409)` through `extract_keywords` rather than asserting the enum by hand.

## 2026-12-16 — a lexical (BM25) retrieval leg fused by RRF, shipped off (GRAG-104)

The bridge baseline says 82/100 and the failures are not spread evenly: 15 stable misses
survive every context-widening tried so far, because they die at **candidate generation** —
the evidence chunk never enters the pool for the answer step to read. Hermes measured the
lever offline (`scratch/bm25-offline/VERDICT.md`, 2026-12-16): a BM25 list over the same 278
stored chunks, fused with the bridge pool by Reciprocal Rank Fusion (K=60, pool capped at 20),
flips 9 of the 18 pass-1 misses with **zero regressions** on the 82 hits — 82 → 91/100 with
the Porter stemmer (the probes were authored from source text, so 91 is an upper bound, and a
paraphrase run precedes any rollout). This lands that leg in the gateway **behind a flag,
default OFF**; enabling it in production is a later operator GO, and rollback is the flag.

What `BRIDGE_LEXICAL_ENABLED=true` changes on the bridge: instead of one `/query/stream` call,
the gateway retrieves the dense pool through the retrieval-only `POST /query/data` (same
payload, same supplied keywords — no new LLM call), queries its own SQLite **FTS5** index
(`porter unicode61 remove_diacritics 2`, BM25 via `bm25()`) with the user/rewritten wording —
deliberately never the LLM keywords — fuses the two lists by **rank** (RRF: the score scales
are not comparable, the orders are) capped at `BRIDGE_CHUNK_TOP_K`, and answers with one
`mode: bypass` generation over the fused chunks under `BRIDGE_MAX_TOTAL_TOKENS`, whole chunks
only, kept set a prefix of the fused order. Net LLM calls: one, like today; the bridge already
aggregates the stream, so nothing the user sees changes shape. Citations list the files of the
chunks actually put in the prompt; the Sources block and the OpenAI-door sink are unchanged.
Where rerank happens: the dense pool is still reranked by the gate inside LightRAG (untouched);
BM25-only chunks enter the pool by BM25 rank and are not reranked — they arrive through a door
the reranker never guarded, and inventing a second rerank call for them would cost an upstream
the brief forbade.

The index lives in **gateway state** (`LEXICAL_INDEX_PATH`, default
`state/lexical_index.sqlite3`, same neighbourhood as the rerank cache) and is built from
LightRAG's `kv_store_text_chunks.json` read **read-only** through the new `./lightrag_store`
`:ro` mount on `gateway-api`/`ingest-worker`. Chunk ids stay LightRAG's (`chunk-<md5>`), which
is what makes fusion id-exact; where the dense side carries no id, a whitespace-normalised
content hash is the meeting point — a chunk cannot occupy two pool slots under both identities.
The ingest worker rebuilds it when a row reaches `ingested` (a re-index ends the same way, and
the full rescan also heals deletions made outside the worker); `scripts/rebuild_lexical_index.py`
and `POST /lexical/rebuild` are the operator's levers, and every report is counts — chunks,
documents, tokens — never text. Builds are atomic (temp file + `os.replace`), so the gateway can
read the index while the worker rebuilds it, across the two containers.

Fail-open is the load-bearing rule: index missing, SQL error, `/query/data` rejected or
textless, an empty BM25 list, an empty or declining generation — each falls back to exactly
today's `/query/stream` request and logs one enum in `lexical_fallback` (12 reasons, fixed
vocabulary). A declining (`not enough information`) answer does NOT become the user's answer:
the lexical pool is chunks-only, so a refusal there proves less than a refusal from the full
path, and the full path gets the question. Two reasons belong to the caller, not the leg:
`keyword_outage` (the 2026-12-15 outage handling owns that request, visible-failure and all)
and `company_scoping_active` (`COMPANY_FROM_QUESTION` has its own attribution rules; the
lexical leg stands down rather than improvise a third path).

Observability: every bridge line now carries `lexical_enabled`, `lexical_candidates`,
`fused_pool_size`, `lexical_only_chunks` (the pool entries the dense side did not have — the
leg's actual contribution) and `lexical_fallback`; a lexical answer logs `status="lexical_pass"`.
Counts and one enum only — no chunk text, no chunk ids, no query text. Docs: the flag block,
the rebuild commands and how to read the counts are in `05-known-good-config.md` ("The lexical
(BM25) retrieval leg").

Suite: `1971 passed, 2 skipped, 2 warnings, 346 subtests passed` (base 1923 / 2 / 346; 48 new).
The new coverage is `tests/test_lexical_index.py` (build/counts, stemming and diacritics,
skip-malformed, corrupt-index and missing-index reasons, refresh-after-reingest replaces old
chunk ids, FTS-syntax-in-the-query cannot break it), `tests/test_lexical_fusion.py` (RRF
arithmetic by hand including both tie shapes, cap and `dropped_by_cap`, id-vs-content-hash
identity, the chunks/references one-pool rule, the context cap's prefix rule), and
`tests/test_lexical_bridge.py` (flag-off byte-identity of the stream call, the fused pass
end-to-end incl. citation sink and payloads, every fallback reason driving today's path
unchanged, the keyword-outage and company-scoping handbacks, and the log line carrying counts
with no chunk text).

## 2026-12-16 — image collector with page-aware PDF text (GRAG-95 / IMG-04)

`app/image_collect.py` (new): `collect_images(path, config=...) -> list[ImageRef]` for
PDF/DOCX/PPTX and standalone `.png .jpg .jpeg .tif .tiff .webp`. Pure and bounded: no
network, no models, nothing stored, no worker wiring (accepting image files as documents
stays IMG-08's flagged decision). Each `ImageRef` carries sha256, mime, width/height, byte
size, a lazy `read_bytes()`, `source_type`, position (`page` 1-based / `slide` 1-based /
`section_index` block index for DOCX and PPTX layout pictures), `order_index`, `in_table`,
the furniture verdict (`decoration` + `decoration_reason`) and the limit verdict
(`skipped_reason`). Backends and why: PDF images via poppler's `pdfimages -j -png -p`
(poppler-utils is already the worker's default PDF text backend and `-j` copies embedded
JPEG streams byte-for-byte, so extractions join back to the IMG-03 manifest's
`embedded_sha256` exactly; pypdf is optional at install time and not present in the dev
environment, so it cannot be the provable primary path); DOCX via the stdlib ZIP/XML route
mirroring `_iter_blocks` order; PPTX via python-pptx walking exactly
`pptx_extract._reading_order`, recursing into group shapes. Dimensions and corruption come
from the image header plus a container-tail check read by this module itself — no Pillow
dependency added to the gateway/worker images. Furniture rules (reported, never silently
dropped): side below `IMAGE_MIN_SIDE` (100), aspect at or above `IMAGE_MAX_ASPECT_RATIO`
(10.0), the same bytes on at least `IMAGE_LOGO_MIN_PLACEMENTS` (3) distinct positions, and
PPTX layout/master pictures (`layout_or_master`). Limits, all flagged not raised:
`IMAGE_MAX_IMAGES_PER_DOC` (200), `IMAGE_MAX_PIXELS` (16,000,000 — below the oversized
fixture's 20.28 MP on purpose), `IMAGE_MAX_IMAGE_BYTES` (25,000,000); a corrupt image never
raises out of the collector. `collect_report(path)` is the counts-only view for ops/Hermes.

`app/pdf_extract.py` gained `extract_pdf_pages(path) -> list[str]` — one cleaned string per
page, page-aligned empty strings kept for scan pages, each page through the same
`clean_extracted_text` + `join_wrapped_rows` pipeline. The contract tests pin:
`"\n\n".join(extract_pdf_pages(p)) == extract_pdf_text(p)` byte-for-byte for the poppler
backend (the page break already leaves a blank line today and row reassembly never crosses
a blank line). `extract_pdf_text`/`extract_pdf_payload*` are unchanged; existing tests
untouched. This is what lets IMG-08 place `[Image p.N]` markers on the right page.

Tests: `tests/test_image_collect.py` — 19 tests on the IMG-03 fixtures: every image found on
its page/slide with correct order (incl. the grouped picture and the 11 layout logos),
manifest joins by `embedded_sha256`, docx paragraph/table-cell positions with `in_table`,
image-only DOCX returning images though its text raises `docx_empty`, corrupt and oversized
flagged not raised, config-bounded limits, lazy readers re-hashing to the recorded sha,
header parsing for webp/tiff/jpeg without Pillow, and the page-text contract above. Suite:
`2008 passed, 2 skipped, 2 warnings, 346 subtests passed` (was 1989 / 2 / 346).

## 2026-12-16 — OCR reader service, client and result cache (GRAG-97 / IMG-06)

`services/image_reader/` (new, deploys on sigma as its own venv — the gateway and
ingest-worker images gain nothing): a small FastAPI/uvicorn CPU service. `POST /ocr`
(multipart field `file` or JSON `{"image_b64": ...}`, Bearer key read per request from
`IMAGE_READER_KEY_FILE`, constant-time compared, never logged) answers
`{"engine", "lines": [{text, confidence, box}], "text", "mean_confidence", "elapsed_ms"}`;
`GET /health` is open and counts-only. Engines (`engines.py`): RapidOCR
(rapidocr-onnxruntime, CPU — onnxruntime not onnxruntime-gpu, the 2060 keeps serving
rerank/embeddings) primary, tesseract CLI fallback — when an engine returns fewer usable
lines than `OCR_MIN_STRINGS` (3) the next engine runs, and the engine that produced the
accepted lines is reported. Bounded: `OCR_MAX_IMAGE_BYTES` (25,000,000), `OCR_MAX_PIXELS`
(40,000,000 — deliberately above the collector's 16M since the service answers for more
than the collector), one OCR per process (asyncio lock; scale = more units behind the
tunnel, not threads). Undecodable bytes → 400 `bad_image`, over-limit → 413 `too_large`,
engine crash after fallbacks → 500 `engine_error`, no engines installed → 503 — the
module imports and serves with ZERO OCR libraries present, which is what lets this repo's
suite drive it in-process with fake engines (`requirements.txt` pins the sigma venv; ops
row IMG-10 installs and runs it as a systemd user unit).

`app/image_cache.py` (new): sqlite result cache in the mounted state dir, same shape and
never-raises rules as `rerank_cache.py` (WAL + busy_timeout so gateway and worker share
the file; TTL 180 days; `IMAGE_CACHE_PATH` default `state/image_cache.sqlite3`;
`max_rows=0` disables). Key = image sha256 + engine id + version: sha256 means repeated
logos and re-ingest cost nothing (the corpus shape: 385 placements, 59 unique images);
engine id keeps IMG-07's VLM rows (`vlm-...`) apart from OCR rows in one file; version is
the caller's prompt/pipeline version so a prompt bump self-invalidates. `CACHE_VERSION`
covers stored-shape changes.

`app/image_ocr.py` (new): the httpx client both gateway and worker use.
`OcrClient.ocr_image(data)` checks the cache (sha of the bytes, engine id `ocr`, version
`v1`) before touching the network and never raises for service reasons — it returns
`OcrResult(status, reason)` with a closed reason vocabulary (`not_configured`,
`unreachable`, `timeout`, `bad_image`, `too_large`, `auth_failed`, `engine_error`,
`bad_response`) so IMG-08 can write per-image markers instead of failing documents.
Timeouts wait rather than cut: `IMAGE_OCR_TIMEOUT` 600 s per request; transport failures
additionally retry `IMAGE_OCR_RETRIES` (2) times waiting `IMAGE_OCR_RETRY_WAIT` (5 s);
4xx/5xx never retry. Failures are never cached (an outage must not poison later runs of
the same image). `log_fields()` is counts-only: images, cache hits, calls, engine mix,
failure reasons — never text, bytes or the key. Env: `IMAGE_OCR_URL`,
`IMAGE_OCR_KEY_FILE` (path, value never configured where a human sees it).

Tests (22): `tests/test_image_reader_service.py` — fake engines, in-process ASGI: open
health, 401 (missing and wrong key), multipart and base64 both answered with the engine
named, sparse-first-engine fallback to tesseract, all-sparse returns the best, engine
crash → 503/500 `engine_error`, `bad_image`/`too_large`/malformed-body responses bounded,
and the import-with-nothing-installed guarantee. `tests/test_image_ocr_client.py` — cache
round-trip, engine/version namespace isolation, TTL + LRU eviction, degraded cache never
raises, two instances sharing one file; client hit/miss (a hit opens no socket), outage →
`unreachable` after exactly retries+1 attempts and nothing poisoned, `timeout`, 401 not
retried, 400/413/503 mapping, malformed 200 → `bad_response`, unconfigured client touches
no network, log fields serialisable and text-free. Suite:
`2030 passed, 2 skipped, 2 warnings, 346 subtests passed` (was 2008 / 2 / 346).

## 2026-12-16 — VLM description client with the number guard (GRAG-98 / IMG-07)

`app/image_vlm.py` (new): `VlmClient.describe(image_bytes, ocr_text, ocr_mean_confidence=…)`
-> `VlmResult(description, ocr_text_used, model_id, prompt_version, upstream,
unsupported_number_sentences, status/reason)` against any OpenAI-compatible
`/v1/chat/completions` (image as an `image_url` data URI, `temperature 0`, `max_tokens
900` — the feasibility run's request shape). Two upstreams from env: primary =
Gemma-3-4B on sigma's llama-server (`IMAGE_VLM_URL/_MODEL/_KEY_FILE`), fallback =
Basalt on deltahome (`IMAGE_VLM_FALLBACK_URL/_MODEL/_KEY_FILE`, default unset = no
fallback); key files only, read per request, never logged. A module-level asyncio lock
keeps at most ONE primary request per process — the 2060 answers production rerank
(:8083) and embeddings (:8084) with no fail-open. Timeouts wait (`IMAGE_VLM_TIMEOUT`
900 s), transport failures and 5xx retry with exponential backoff (`IMAGE_VLM_RETRIES`,
`IMAGE_VLM_RETRY_WAIT`, 60 s cap), 4xx never retry; after an upstream's retries are
spent the next upstream takes over. Failure vocabulary is the OCR client's
(`not_configured/unreachable/timeout/auth_failed/engine_error/bad_response`) so IMG-08
writes one kind of marker.

The prompt (`PROMPT_VERSION = "v1"`, part of the cache key) is the feasibility wording —
describe in 2-4 sentences, list all visible text exactly — plus the authority clause:
the OCR text travels as "text already read from this image" and the model must not
state any number absent from it. The guard is code, not politeness:
`guard_numbers()` drops every description sentence containing a digit group not in that
image's OCR text (variant-tolerant: `1,250` matches `1250`) and counts them
(`unsupported_number_sentences`) — the feasibility run measured 29 invented numbers
across 30 images EVEN WITH hints, so this is load-bearing. The OCR text is never
altered. Images are downscaled above `IMAGE_VLM_MAX_EDGE` (1600; gemma measured fine
to 2000) where Pillow exists — the gateway/worker images carry no Pillow, there the
original bytes go out and the skip is counted, never an error.

Hard tail (`IMAGE_VLM_HARD_TAIL_CONFIDENCE`, default 0 = off): an image whose OCR mean
confidence is below it routes to the fallback and ONLY the fallback (Basalt's measured
12-107 s and 100% recall on the hard cases is why it exists). Routing decisions are
per-image. Cache: `app/image_cache.py`, engine id = the answering model's id, version =
`PROMPT_VERSION|sha256(ocr hint)[:16]` — re-OCR changes hints and miss on their own; a
prompt bump is a version bump; only successes cache.

Tests (21): request shape on the wire (model, data URI, prompt + OCR text, bearer from
the key file), downscale on/off, guard unit cases (variant tolerance, no-digit
sentences, decimals aren't boundaries), guarded+cached end-to-end (hit opens no
request), key = hint+model+prompt-version isolation in both directions, primary outage
-> fallback, no fallback -> typed `unreachable`, 5xx retried then fallback, timeout
after retries, 401 not retried, three malformed-reply shapes, hard tail off by default
and per-image when on, unconfigured client inert, two clients never hit the primary
concurrently, log fields key-free. Suite:
`2051 passed, 2 skipped, 2 warnings, 346 subtests passed` (was 2030 / 2 / 346).

## 2026-12-16 — lexical leg fixes from Hermes' validation (GRAG-105)

Two changes from Hermes' real-corpus validation of the lexical leg (fusion itself won:
81 -> 93 on the 100 probes, 0 regressions; these are the two findings).

**Chunk-id regex widened.** This stack's `/query/data` chunk ids are
`doc-<hex32>-chunk-NNN`; `_CHUNK_ID_RE` only trusted `chunk-<hex16,>` and bare `<hex32,>`,
so every dense item met its BM25 twin through the content hash — correct while the bytes
agree, fragile if any normalisation ever differs (one chunk would occupy two pool slots and
dilute the cap). The pattern now also accepts `doc-<hex>-chunk-<digits>` (old shapes kept;
non-hex or non-digit lookalikes stay untrusted), and `dense_chunk_items` re-keys id-less
duplicates onto the trusted id of the same text, in either arrival order, so the same chunk
can never double-slot. Writing the test also caught a latent bug in `rrf_fuse`: merged
entries never carried `chunk_id`, so the id bridge between the two lists was dead code —
fixed, with a test where the id must merge two DIFFERENT texts (id match preferred over
hash).

**Stemmer is a setting: `LEXICAL_STEMMER` (`none` default, `porter`).** The shipped index
always built with `porter unicode61`; Hermes' offline run measured stemming as a net loss
(BM25 hit@20 on 30 source-avoiding paraphrases: 14 unstemmed vs 10 stemmed; original
wording 24 vs 23). The FTS5 table is now created with `unicode61` (none) or
`porter unicode61` and records its tokenizer in index meta; `search()` refuses a
setting/index mismatch with fallback reason `index_tokenizer_mismatch` (message names the
rebuild route) instead of returning quietly-wrong rankings; indexes predating the setting
read as `porter`. `/lexical/status` reports `stemmer`. Unknown values normalise to `none`.
docs/05 carries the live-doc rule: default, why, the mismatch semantics, and that switching
takes effect on the next rebuild. Tests (11 new): literal vs stemmed matching on a
plural/singular fixture (the switch demonstrably changes what matches), meta recording,
mismatch both directions, legacy index treated as porter, rebuild-after-switch serves,
reason in the enum, id shapes trusted/untrusted, no double-slotting in both orders,
id-merge across lists with differing text. No existing lexical test needed changing for the
default flip (none of them depended on stemming). Flag stays OFF; nothing deployed.
Suite: `2062 passed, 2 skipped, 2 warnings, 346 subtests passed` (was 2051 / 2 / 346).

## 2026-12-16 — image text inserted at document position, flag-gated (GRAG-99 / IMG-08)

`app/image_ingest.py` (new) splices the OCR text and (where it pays) the VLM description
of every content image into the extracted document AT THE IMAGE'S POSITION: PDF blocks
follow their page's text (page-wise extraction, IMG-04's join contract kept — with no
blocks produced the text is byte-identical to `extract_pdf_text`), PPTX blocks sit inside
their slide after the body and before `[Notes]`, DOCX blocks fire from an `image_hook`
threaded through `extract_docx_text`/the stdlib reader at the collector's body-block index
(heading-named `[Image under "…"]` when a heading precedes; table-cell images land AFTER
the table's rows, never inside a cell), and a standalone `.png/.jpg/.jpeg/.tif/.tiff/.webp`
file becomes a one-block document. Format: marker line, one line per OCR text line,
`(image description, generated: …)`; a failed image is exactly `[Image …: not read]`;
decoration contributes nothing; an image read fine but saying nothing is counted, not
emitted (a bare marker is retrieval noise).

`IMAGE_INGEST_ENABLED=false` (default): the runtime is never constructed, image files stay
`unsupported_extension`, stored text byte-identical — pinned by tests at the seam
(`_image_runtime` patched to raise) and by the unchanged 2062-test suite. With the flag
on, the worker wires the shipped pieces (collector IMG-04 → OCR client IMG-06 → VLM client
IMG-07, one shared result cache, sequential, one image at a time). VLM runs only when OCR
returned fewer than `IMAGE_VLM_MIN_OCR_LINES` (12): text screenshots skip the GPU, charts
and diagrams get described. `IMAGE_MAX_BLOCK_CHARS` (4000) caps one block with a
`[truncated]` tail (counted); `RunBudget(IMAGE_MAX_IMAGES_PER_RUN=1000)` is one budget
per worker scan shared across documents; over-budget images are counted and silent.

Failure semantics follow the operator rule: per-image failures NEVER fail the document
(marker + counters), but when the reader service answered NOTHING for any image of a
document the row is written `failed / image_services / image_services_unreachable`,
`failure_class=transient`, retryable — the document is not silently ingested text-only,
and the existing retry path re-picks it when the service is back. Counters (counts only,
never text) ride on every flagged row as `warnings_json.worker.image_ingest` (15 fields,
`ImageStats.as_dict`).

Two integration findings. (1) The structure chunker's running-furniture filter drops
short repeated fragment lines — three pictures under one heading are three identical
`[Image]` lines, and they vanished in an end-to-end run. Marker and description lines are
now recognised as structure (`_IMAGE_MARKER_LINE`/`_IMAGE_DESCRIPTION_LINE` in
`app/structure_chunker.py`) and are never furniture; no existing chunker test changed.
(2) `app/validation.py` reading a *lazily imported* `settings` split brains with the
worker's module-level binding after any `app.config` reload (test-order-dependent
standalone rejections): validation now binds `settings` once at import, like worker.py.
One existing test's spy signature grew `**kwargs` (`test_submit_file_never_writes_onto_an
_ingested_row`); nothing else existing needed changing. `extract_docx_text`/
`extract_pptx_text`/`extract_docx_payload` grew optional image params — `None` keeps the
old path byte-identical, including for the fake-module tests.

Tests (29 new): `tests/test_image_ingest.py` (22) on the IMG-03 fixtures — page/slide/
body-index placement, byte-identity with silent reads, failure marker, service-down raise,
partial-gap ingest, VLM threshold and failure, DOCX positions incl. table-cell-after-rows
and heading naming, image-only DOCX becomes a document, PPTX before-notes placement,
empty-read silence, truncation, shared run budget, corrupt-vs-limit skips, standalone one
block, flag-following classification, counts-only stats. `tests/test_worker_image_submit.py`
(7) end-to-end through `submit_file` with fake store/client/runtime — positioned blocks in
the submitted payload with row counters, description line, image-only docx submitted, flag
off never touches the runtime, service-down row retryable, standalone png one block,
flag-off png rejected by validation. Suite: `2091 passed, 2 skipped, 2 warnings,
346 subtests passed` (was 2062 / 2 / 346). Nothing deployed; flag stays OFF.

## 2026-12-16 — citations say when text came from an image (GRAG-100 / IMG-09)

`app/image_citations.py` (new, pure): parses the IMG-08 markers out of chunk text
(`[Image p.N]` / `[Image slide N]` / `[Image]`; `[Image …: not read]` is deliberately not
counted — it generated no text) and renders a fixed note vocabulary:
` (image text p.3)`, ` (image text p.1, slide 2)`, ` (image text p.1, p.2, p.3 +2)`,
` (image text)` for position-less markers, ` (contains text read from images)` for
document-level evidence. `IMAGE_CITATION_NOTES_ENABLED=false` (default): no citation ever
carries the field, every Sources block, door annotation and generation prompt is
byte-identical (pinned by tests, including "the state row is not even looked up").

Investigation first (full text on GRAG-100): the streamed bridge path's references carry
ONLY file paths — `extract_stream_references` -> `citations = [{"file_path": …}]`, no
chunk text, no positions — so there the honest form is the state row's IMG-08 counters
(`warnings_json.worker.image_ingest`, `read > 0`) as a document-level note via an
exact-path `get_documents_by_paths` join; an unattributed path gets no note, and document
notes never carry page numbers. Where the gateway DOES hold the chunk text — the lexical
leg (fusion items carry `content`, previously thrown away when building citations) and
the company-scoped retrieval pass — the strong annotation parses the real positions.
`include_chunk_content: true` on the production stream would change every upstream
request and depends on LightRAG's stream honouring it: named, not done.

Wiring: `build_sources_block` renders the note whenever a citation carries `image_source`
(the builder needs no flag knowledge — the field's existence IS the flag); lexical
citations merge the markers of EVERY kept chunk of the file (Sources lists a file once);
the lexical generation prompt gains a sixth rule (image text may contain invented
specifics — attribute it by marker position) only when the material actually carries
markers; door `citation_entries` gain `image_note` (key present only when evidence
exists — flag-off entries byte-identical, one existing pinned test unchanged) and the
`url_citation` title inherits the note (and with it the synthetic URL — documented);
the bridge log line gained `image_cited` (count only). `emit_bridge_log` gained the
matching parameter.

Tests (14 new, `tests/test_image_citations.py`): parser (positions, dedupe, failed-marker
exclusion, merge), note vocabulary verbatim, Sources rendering with/without the field,
door entries/annotations flag-off byte-identity, lexical leg end-to-end through the real
FTS rig (citation carries p.3, Sources line says `(image text p.3)`, prompt rule present
with markers and absent without, flag off: no field, no note, no rule, `image_cited` 0),
streamed path (document notes only, no invented positions, no state lookup when flag off,
unattributed path gets nothing). Suite: `2105 passed, 2 skipped, 2 warnings,
346 subtests passed` (was 2091 / 2 / 346). Docs/06 updated with the note vocabulary and
the honesty rules. Flag stays OFF; nothing deployed.

## 2026-12-16 — the lexical leg can actually generate now: direct LLM route, char cap, KG context, v2 decline (GRAG-106)

Hermes' phase-2 verdict on real data: retrieval gain real (81 -> 93, zero regressions),
answers equal-or-better with zero fabricated specifics — but **every** lexical generation
422'd (context built to the 64000-TOKEN budget; LightRAG's `/query` request model caps
`query` at 65536 CHARACTERS) and silently fell back, and with the cap respected 16 of 38
generations declined (10 with the evidence trimmed out, 6 with it IN context). All fixed
inside `BRIDGE_LEXICAL_ENABLED` (still default off; nothing deployed):

- **Direct generation** (`app/lexical.py`): the gateway generates the answer with ONE
  OpenAI-compatible chat call to the profile's own answer LLM (`LLM_BINDING_HOST`/
  `LLM_MODEL`/`LLM_BINDING_API_KEY`, `LEXICAL_LLM_*` overrides — the exact layering of the
  keyword/rewrite steps, so fallback and sigma profiles need no new config), bypassing
  LightRAG's request cap without touching the image. Endpoint unresolved -> the
  generation stays LightRAG-routed (below). One generation per question still: retries
  only after a transport failure of that same call (`LEXICAL_LLM_RETRIES`/`_RETRY_WAIT`),
  an empty completion is never retried (`generation_empty`); transport exhaustion maps to
  the existing `generation_failed` enum via a sentinel.
- **Char cap on the routed path**: `LEXICAL_MAX_CONTEXT_CHARS` (60000) bounds the FULL
  prompt — overhead is measured exactly (the template interpolates the context once), and
  `build_lexical_context` gained `max_chars` with STRICT tail trimming: the first block
  that does not fit stops the walk, so top-ranked evidence is never dropped for a smaller
  tail neighbour. A 20 x ~13k-char pool now builds a <=60k-char request, not a 422.
- **KG context**: `kg_context_section` reads the `entities`/`relationships` the SAME
  `/query/data` response already carried (previously discarded) into a labelled,
  line-whole, `LEXICAL_KG_MAX_CHARS`-capped prompt section
  (`LEXICAL_INCLUDE_KG_CONTEXT`, default on — the streamed mix path always had this
  context; the bypass prompt did not, which is the plausible cause of the 6 in-context
  declines).
- **Decline threshold**: `LEXICAL_PROMPT_VERSION` (default `v2`, logged): v2 answers
  whenever the material or graph says anything relevant and names precisely what is
  missing; the shared refusal sentence survives for genuinely irrelevant context and still
  hands the question to the streamed path. `v1` (the original wording) selectable for A/B.
  Rule 1/3 grounding extended over the KG section — identifiers must appear in the
  material or the graph. IMG-09's image rule untouched.
- **Log fields** (counts/enums/version only): `lexical_generation_route`,
  `lexical_context_chunks_used`, `lexical_context_trimmed`, `lexical_prompt_version` added
  to `default_fields`/`emit_bridge_log`; the five GRAG-104 fields unchanged.

14 tests in `tests/test_lexical_generation.py` (budget units, tail-trim order, the
20 x 13k fixture proving no 422-sized request, direct call shape/no-/query, retry-only-
after-transport, no-empty-retry, decline fallback under v2, KG present/absent/capped,
version logged, all-default log block). Full suite: `2119 passed, 2 skipped, 2 warnings,
346 subtests passed` (was 2105 / 2 / 346). Docs/05 updated (knobs + generation note + log
fields). Flag stays OFF. Neighbour named, not touched: `app/scoped_pass.py` generation
goes through the same `/query` with the same latent char exposure.
