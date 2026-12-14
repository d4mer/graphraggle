# ops-runner: download a reranker and speed-test it on sigma's free 2060 SUPER (operator GO 2026-12-14)

Intent: production reranking is OFF because jina-reranker-v3 on macbookm1 took 395-762 s per question (160-250K tokens). Sigma has an idle
RTX 2060 SUPER (8 GB; llama.cpp lists it as CUDA2; the 4060 Ti and 5060 Ti serve the LLM and must not be touched). We want to know how fast
a cross-encoder reranker runs there. This is a LOCAL task on sigma. No Thinkpad, no production, no stack2, no macbookm1, no corpus content.
Use synthetic text only (never any document or LightRAG content).

## Steps (script files under ~/rag-rerank/scripts/ on sigma, outputs next to them; one short command each; no secrets printed)
1. Preflight: `df -h /home` (stop if < 10 GB free), `nvidia-smi` memory per GPU (record: other GPUs must be unchanged after), `/usr/bin/llama-server --list-devices`.
2. Download the model: Hugging Face repo `gpustack/bge-reranker-v2-m3-GGUF`, file `bge-reranker-v2-m3-Q8_0.gguf` (about 0.6 GB) into
   ~/rag-rerank/models/. If that repo/file is not found, search HF for a GGUF of BAAI/bge-reranker-v2-m3 (Q8_0 or F16) and tell me which you chose.
   Verify the sha256 against the LFS oid HF reports for that file (`https://huggingface.co/api/models/<repo>/tree/main`); record both. Note the model's
   license line from its card in the report.
3. Start the server on the 2060 only: `/usr/bin/llama-server --device CUDA2 --reranking --pooling rank -m <gguf> -ngl 99 -c 8192 -b 8192 -ub 8192 -np 1
   --host 0.0.0.0 --port 8083 --api-key <random>`; generate the key with a script, store it chmod 600 in ~/rag-rerank/.key, never print it. Start it with
   nohup, log to ~/rag-rerank/server.log. Verify with nvidia-smi that ONLY the 2060 gained memory and the other two GPUs are unchanged.
4. Speed test via /v1/rerank (and /rerank if the first path 404s), ONE request at a time, 3 repeats each, synthetic English+German filler passages,
   one short synthetic query. Cases (documents x tokens each ~ total): 20x1000 (20K), 32x768 (24.5K), 64x1000 (64K), 100x2500 (250K, the worst
   production case seen). Record per case: wall seconds, HTTP status, any truncation/error, GPU memory used. If a case errors (context/batch limit),
   record the exact error and the largest size that works; do not tune beyond one adjustment.
5. Record the JSON response SHAPE (keys only, with a 3-document synthetic example) so the worker can adapt the gate (jina shape is
   {results:[{index,relevance_score}]}). Also test one request with documents longer than 8192 tokens and say what happens.
6. Stop the server (kill the nohup process, confirm the 2060 memory is back to baseline). Leave the model + scripts in place.

## Deliverable
~/rag-rerank/REPORT.md, STATUS line 1 (DONE / STOPPED), then: download evidence, license, memory before/after per GPU, the timing table, the response shape,
errors and limits, and the exact server command line (key masked). Hand back with `rig queue handoff` giving the STATUS and the two or three headline numbers.
Constraints from your role file apply (no content reading, no key printing, report numbers only).
