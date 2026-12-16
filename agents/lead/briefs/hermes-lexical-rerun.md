# Hermes: re-run the failed/declined lexical cells on the fixed generation (operator GO 2026-12-16: "Yes, 19 calls", cap 22)

Basis: your scratch/lexical-phase2/VERDICT.md (16 declined + 3 generation_failed ON cells; 422 from the 65536-char cap; chunks-only prompt too cautious). The worker fixed it (GRAG-106, merged): generation now goes DIRECT to the answer LLM from the gateway (no LightRAG `/query`, so no char cap) with the fused chunks built to the token budget, a bounded KG section (the entities/relationships `/query/data` already returns, `LEXICAL_INCLUDE_KG_CONTEXT`), and prompt v2 (`LEXICAL_PROMPT_VERSION`, answer when anything relevant is present, name what is missing). Code: tag `lexical-2` = master 0935585, bundle ~/rag-project/scratch/lexical-2.bundle (sha256 starts 2c51fc0bd1ce4727; clone from it into scratch/lexical-rerun/src and check out the tag, as before). Hand-back notes: docs/05-known-good-config.md "Generation (GRAG-106)".
Nothing in production changes: no .env/compose, no deploy, scratch index and clone only, as in phase 2.

Rules: you may read corpus/logs. VERDICT.md carries NO corpus text, no query/keyword/answer text: ids, counts, labels. DETAIL-operator-only.md (0600). Script files under ~/rag-project/scratch/lexical-rerun/, one short command per step, no python3 -c, no chains.
LLM load (macbookm1, operator-approved for exactly this): the same 19 cells (16 declined + 3 generation_failed), **hard cap 22 generation calls**, strictly one at a time, never parallel, no client cut, NO keyword calls (stored lists), stop at 3 consecutive failures/empties (409 = busy/down: do not hammer).

## Steps
1. Build the scratch index with `LEXICAL_STEMMER=none` (shipped rebuild_index) and the settings the production run would use for the leg: direct route (the gateway's LLM host/model/key from the same env your phase-2 container used, never printed), `BRIDGE_MAX_TOTAL_TOKENS=64000` (the production bridge value; say what the code did with the token budget on the direct route), `LEXICAL_PROMPT_VERSION=v2`, `LEXICAL_INCLUDE_KG_CONTEXT=true`. Report the log fields the shipped code emits per cell: `lexical_generation_route`, `lexical_prompt_version`, `lexical_context_chunks_used`, `lexical_context_trimmed`, `lexical_fallback`.
2. Re-run each of the 19 cells with `run_lexical_pass` as shipped (no measurement patches this time: if you still need one, STOP and say why). One generation per cell. Count calls.
3. Judge the answers as in phase 2 (you against the corpus, no LLM judge), per cell: answered / declined / failed; for answered cells correct vs the evidence, any invented specifics (numbers, names, steps not in the evidence); and for the 6 in-context-declined cells whether v2 + KG now answers them. Compare with the OFF arm answer you already stored for the same probe where there is one.
4. Report: how many of the 19 now answer, how many still decline (and whether trimmed-out or in-context), invented-specifics count, route confirmed direct for all (no 422), calls used. If at least 14 of the 19 answer with 0 invented specifics, say the leg is ready for an enable decision and name what to watch in the log; otherwise say what is still failing.

## Deliverables
- scratch/lexical-rerun/VERDICT.md (STATUS line 1: JUDGED / STOPPED), no corpus text, no query/keyword/answer text.
- scratch/lexical-rerun/DETAIL-operator-only.md (0600).
- Final line of your hand-back: answered N/19, declined, failed, invented specifics, route, calls used, one-line recommendation.
