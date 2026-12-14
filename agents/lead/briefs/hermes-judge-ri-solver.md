# Hermes: judge two answers to the same question, "RI Solver Batch Sizes" (operator request 2026-12-14)

Two OpenWebUI chats titled "RI Solver Batch Sizes" hold the SAME question answered at two times:
- Answer M (morning, ~08:52 CET 2026-12-14): rerank was jina-reranker-v3 on macbookm1 (84 docs, 249,499 tokens, 677 s).
- Answer E (evening, 21:03 CET): rerank is bge-reranker-v2-m3 on sigma behind the gate (32 candidates scored, 88,030 tokens, ~12 s).
Everything else (corpus store, LLM qwen4-35b, mode mix) is the same. The question for the operator: does the bge answer lose or gain quality against the jina one?

You are the only seat allowed to read the corpus and the answers (standing rule). The lead will read ONLY the verdict file described below, so it must contain no corpus text.

## Steps (each a script file under ~/rag-project/scratch/answer-judge/, one command per step, no python3 -c, no chained commands)
1. Read-only: copy the OpenWebUI database (the sqlite file inside the open-webui container volume, `docker cp` to scratch/answer-judge/, chmod 600) and find the two chats by title; extract for each the user question, the final assistant answer and its cited sources. Do NOT modify OpenWebUI or its DB. Confirm the two questions are word-identical (say yes/no).
2. For each answer, verify against the source material: for every factual claim or number, check the cited document/chunk in the store (LightRAG chunks, the source documents under ~/rag-project) and classify it supported / partly supported / unsupported / contradicted. Count them.
3. Judge both on: (a) factual correctness vs the sources; (b) completeness (what an expert reading the sources would expect, and what one answer includes that the other lacks); (c) grounding (citations present, point to the claimed content); (d) hallucination or invented specifics; (e) clarity. Score each 1-5 with one line of reason (no quotes, no numbers or names from the corpus in that line).
4. Also compare the retrieved evidence if both are reconstructable: which source documents/chunks each answer cited, overlap by id/file name only.

## Deliverables
- `~/rag-project/scratch/answer-judge/VERDICT.md`, STATUS on line 1. Content for the lead: NO corpus text, no quotes, no figures from the documents. Allowed: the two questions are identical yes/no; claim counts per class for M and E; scores per criterion for M and E; which answer is better overall and by how much (clearly better / slightly better / equal); the number of citations and shared-vs-unique cited files (names only if they are file names); whether rerank (jina vs bge) plausibly explains the difference or not and why, in abstract terms; confidence and what you could not check.
- `~/rag-project/scratch/answer-judge/DETAIL-operator-only.md` (chmod 600): the full detail, with quotes, for the operator to read directly. The lead will NOT read it.
- Delete the copied DB at the end. No changes to production, OpenWebUI or the store.
