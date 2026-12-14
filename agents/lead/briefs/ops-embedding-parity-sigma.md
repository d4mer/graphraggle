# ops-runner: can bge-m3 on sigma's GPU replace the oMLX embedder on macbookm1 without losing retrieval quality? (parity check, NO production change)

Operator: oMLX serializes requests, so while it embeds every other inference (the qwen4 answer LLM) waits. That makes embedding a real bottleneck, especially
during ingest. Goal of this brief: find out whether a bge-m3 served from sigma gives vectors close enough to the stored ones (macbookm1,
`bge-m3-mlx-fp16`, dim 1024, window 8192) to be used. Run AFTER the bge-rerank deploy (ops-deploy-bge-rerank.md) has reported. Nothing in prod changes:
no `.env`, no compose, no containers, no stores written. Stack2 is read-only here. Reuse the rules of the earlier parity run (counts only, no corpus
content printed, files chmod 600, delete scratch data at the end).

## Facts
- Current embedder: `EMBEDDING_MODEL=bge-m3-mlx-fp16` on macbookm1 (192.168.1.190:1234), dim 1024, real window 8192 tokens. bge-m3 dense uses CLS pooling,
  normalised vectors, no query/document prefix.
- Sigma GPUs: pin to the idle RTX 2060 SUPER exactly as the rerank unit does (`CUDA_VISIBLE_DEVICES=<2060 UUID>` + `--device CUDA0`; read
  docs/ops/rerank-gpu-runbook.md section 2). Never touch the 5060 Ti / 4060 Ti (Basalt LLM). The rerank server (port 8083, ~0.9 GiB) keeps running.
  The 2060 has 8 GiB, so both fit; confirm with nvidia-smi before and after that nothing else moved.
- Model: a bge-m3 GGUF (e.g. `gpustack/bge-m3-GGUF` or `ggml-org/bge-m3-Q8_0-GGUF`). Record repo, file, bytes, sha256 and license (must be permissive; bge-m3
  is MIT). Prefer Q8_0; if time allows also test F16 to see whether quantisation is the cause of any drift.
- Server: `/usr/bin/llama-server --embeddings --pooling cls -ngl 99 -c 8192 -b 8192 -ub 8192 -np 1 --host 0.0.0.0 --port 8084 --api-key-file <file>`,
  OpenAI-compatible `/v1/embeddings`. Put the key in a new file with mode 600; never print it. Check the vectors it returns are L2-normalised and record the
  norms of both sides (the oMLX side may differ). Start and stop it with scripts like the rerank speed test did (~/rag-rerank/scripts); do NOT create a
  systemd unit in this brief.
- The server echoes whatever `model` the request names; use the label `bge-m3-Q8_0` for anything recorded.

## Tests (all scripts are files, one step each, counts and numbers only in output)
1. **Chunk-level cosine.** From stack2's vector store (read the stored vectors and their chunk ids; do not print text) take a random sample of 500 chunks plus
   the 20 longest and the 20 shortest. Re-embed the same chunk text on sigma (this is the stored text, read by the script and sent to localhost/sigma only).
   Report per chunk the cosine between the stored vector and the sigma vector: min, p1, p5, median, mean. Also report truncation: any chunk over 8192
   tokens (should be none, chunker ceiling is 7500).
2. **Retrieval parity (the one that matters).** For the 100 answerable probes: embed each probe query on macbookm1 (the real embedder, 100 single calls,
   sequential, 5 s apart, no client cut) and on sigma. Then rank ALL stack2 chunks by cosine two ways:
   (a) stored macbook vectors vs the macbook query vector (this is today's behaviour);
   (b) sigma-re-embedded chunk vectors vs the sigma query vector (the all-sigma future);
   (c) stored macbook chunk vectors vs the sigma query vector (the mixed case: sigma only at query time, old store).
   For each, keep the top 20 and score evidence_in_context with the same quote matcher as regress_gw.py / the parity scorer (reuse, do not rewrite). Report
   hits out of 100 for a, b, c; the paired tables a-vs-b and a-vs-c (both / a-only / other-only / neither); mean top-20 overlap with a and mean top-1 agreement.
   This needs every stack2 chunk embedded on sigma once; report the count and the wall time (that is also the throughput number).
3. **Throughput and isolation.** On sigma time batches of 8, 32 and 128 chunks of typical length and one 7500-token chunk; report chunks/s and tokens/s.
   The macbook comparison number needs no new load: take the oMLX log's embedding lines (count, tokens, seconds only) from the last ingest.
   Record 2060 VRAM with both servers up, and that the rerank service still answers a health check and a 3-document rerank during the embedding run.
4. **Optional, only if (1) shows a mean cosine under 0.99:** repeat (1) with the F16 file to see whether Q8 quantisation is the cause.

## macbookm1 budget (operator already granted bulk work today, the lead confirms in the queue row)
Only the 100 query embeddings (test 2), sequential. Stop on two consecutive real errors (5xx / 409 busy / refused). No LLM calls, no reranks.

## Decision rule the lead will apply (tell me if the data suggests another)
bge-m3 on sigma is usable if: mean chunk cosine >= 0.99 and p1 >= 0.97; evidence hits in (b) >= (a) minus 1 and in (c) >= (a) minus 1; top-20 overlap with
(a) >= 0.9. If (c) holds, a sigma query-time embedder with the old store is possible without re-embedding; if only (b) holds, the move needs a full
re-embed of each store (prod needs the operator's GO). If neither holds, we stop and keep the macbook embedder.

## Constraints
Role-file rules apply: you never read or print corpus content; scripts process it and print counts only. No production changes, no Thinkpad config/Hermes
files. Delete pools, re-embedded vectors and any sample files at the end unless the lead says keep; stop the port-8084 server. Report:
scratch/embed-parity/REPORT.md on the Thinkpad, STATUS on line 1.
