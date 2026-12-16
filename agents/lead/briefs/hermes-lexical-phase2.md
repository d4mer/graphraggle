# Hermes: lexical leg, step A (retrieval re-run, stemmer off) then phase 2 (answer quality, flag off vs on) (operator GO 2026-12-16: "Yes, run it, 90-call cap")

Basis: your scratch/lexical-validation/VERDICT.md (81 -> 93 on the originals, 0 regressions; paraphrases 13 -> 15; stemmer hurt paraphrases; id regex finding). The worker fixed both (GRAG-105): `doc-<hex>-chunk-NNN` ids are now trusted ids, and `LEXICAL_STEMMER` (default `none`) selects the tokenizer; the index records its tokenizer and the query refuses a mismatch (`index_tokenizer_mismatch`). Code: tag `lexical-1` = master 16b704a, delivered as a git bundle at ~/rag-project/scratch/lexical-1.bundle (sha256 starts 60a06a196c7c6d56; verify with `git bundle verify`, clone from it into scratch/lexical-phase2/src; same method as phase 1).
Nothing in production changes: no .env, no compose, no deploy, no restart. You use the shipped functions from the clone with a scratch index file, exactly like phase 1.

Rules: you may read corpus/logs. VERDICT.md carries NO corpus text, no query/keyword/answer text, no values: ids, counts, labels. DETAIL-operator-only.md (0600) for per-probe data. Script files only under ~/rag-project/scratch/lexical-phase2/, one short command per step, no python3 -c, no chains.

## Step A: retrieval re-run, stemmer none (NO LLM calls)
1. Rebuild the scratch index from the read-only store copy with `LEXICAL_STEMMER=none` (the shipped `rebuild_index`); report counts, and that the id-regex fix now yields trusted ids (how many dense items matched by id vs by hash on the 130 runs).
2. Re-run Arm F with the STORED keyword lists from phase 1 (lx_kw.json) on the 100 originals and the 30 paraphrases (retrieval only; `/query/data` is not an LLM call). Compare with phase 1 (porter): hits, flips both ways, regressions. Also report Arm F with the stemmer on (one more index) so the none-vs-porter comparison is on the same keyword lists and the shipped code.
3. Gate: continue to phase 2 only if Arm F (none) has no regressions against Arm D and its originals score is within 2 of the porter result. If not, STOP, write the VERDICT with the numbers and a recommendation; the lead decides.

## Phase 2: answer quality, flag off vs on (LLM-reaching calls, counted)
Load (macbookm1 LLM, operator-approved for exactly this): at most **90 answer-generation calls** (45 questions x 2 arms), strictly one at a time, never parallel, no client cut (a cut query keeps running server-side), NO further keyword calls (reuse the stored lists), stop at 3 consecutive failures/empties (409 = busy/down: do not hammer). Latency is not a criterion.
4. Sample 45 probes: 30 originals (include the 12 that flipped miss->hit in phase 1, plus controls that were hits in both arms) and 15 paraphrases (include the 2 that flipped). Record the ids.
5. Per question, the SAME stored keywords and the SAME question for both arms: Arm OFF = the payload the bridge sends LightRAG today to `/query/stream` (hl/ll keywords supplied, mix, top_k 40, chunk_top_k 20, max_total_tokens 64000, rerank on); Arm ON = the shipped `run_lexical_pass` path (`/query/data` + RRF + bypass generation with the fused chunks). Store the answers (0600). Count calls as you go.
6. Judge, with the same protocol and rubric as scratch/answer-judge2 (reuse its scripts; your own local model judges, not macbookm1): per pair, which answer is better supported by its retrieved evidence, invented specifics (numbers, names, steps not in the evidence), omissions, and for the 12 flipped probes whether ON now answers correctly where OFF could not. Report: better / equal / worse counts for ON vs OFF, invented-specifics counts per arm (the 64000 judge found two earlier: is ON higher?), and the question that matters: does dropping LightRAG's KG context (ON answers from chunks only) hurt answers on the originals that were hits in both arms?
7. Recommendation, one line: enable (and what to watch: the five log fields), enable with a tuning, or do not enable; and the exact count of generation calls used.

## Deliverables
- scratch/lexical-phase2/VERDICT.md (STATUS line 1: JUDGED / STOPPED), no corpus text, no query, keyword or answer text.
- scratch/lexical-phase2/DETAIL-operator-only.md (0600) for the operator; the lead will not read it.
- Final line of your hand-back: Arm F (none) originals/paraphrases vs D, ON-vs-OFF answers better/equal/worse, invented-specifics per arm, calls used, recommendation.
