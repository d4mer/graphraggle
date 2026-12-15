# Hermes: judge answer quality at max_total_tokens 32000 vs 64000 (8 production questions, same model) — operator-approved comparison

Files (all 0600, in ~/rag-project/scratch/token-budget-ab/, each has `answer_text`, the cited sources, record metadata):
- `before_newweights/<probe>.json`  — 32000-token context, current model (the control)
- `after/<probe>.json`              — 64000-token context, current model (the change under test)
- `before/<probe>.json`             — 32000, the model before the operator's conversion (record only; the conversion added a knowledge n-gram table, Q6 weights unchanged)
Probes: dev19 dev21 dev22 ho03 ho17 ho36 dev08 dev12. Each probe's question text is in the probe files (find it by script, same source as scratch/prod-rerank-replay). Probe set = known-evidence questions: use the evidence quotes in the probe definitions to see what a correct, complete answer must contain.
Context: the 64000 setting was chosen because retrieval-only evidence recovered 6 more probes. Measured: 64000 gives ~7 citations vs ~2 and takes ~55 s longer per question. The question for the operator: do the 64000 answers read BETTER (more complete, still grounded), or just longer and noisier?

## Steps (script files under ~/rag-project/scratch/answer-judge2/, one command per step, no python3 -c, no chained commands)
1. For each probe, compare `after` vs `before_newweights` (primary) and note whether `before` (old model) differs notably from `before_newweights` (secondary, only to flag model-effect).
2. For each answer: does it contain the probe's evidence (yes/partly/no); claim check against the cited sources (supported / partly / unsupported / contradicted counts); invented specifics (names, numbers, options not in the corpus); citation validity (do the cited items support the sentences that carry them; count wrong or irrelevant citations); dilution (irrelevant material, repetition, contradictions introduced by more context).
3. Score each answer 1-5 on correctness, completeness, grounding, noise (5 = least noise). Overall per probe: 64000 better / equal / worse, one line why (no quotes, no corpus figures).
4. Aggregate: how many probes improved / equal / worsened; total unsupported + invented claims per arm; mean citation validity per arm; whether extra citations are real support or padding.
5. Recommendation in one line: keep 64000, revert to 32000, or pick another value, with the confidence and what you could not check.

## Deliverables
- `~/rag-project/scratch/answer-judge2/VERDICT.md`, STATUS on line 1. NO corpus text, no quotes, no figures from the documents; counts, scores, probe ids, one-line abstract reasons only (the lead reads this file).
- `~/rag-project/scratch/answer-judge2/DETAIL-operator-only.md` (0600): full detail with quotes, for the operator. The lead will not read it.
- Read-only on everything else; no production change.
