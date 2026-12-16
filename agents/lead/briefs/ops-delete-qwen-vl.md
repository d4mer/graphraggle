# ops-runner: keep Gemma, delete the Qwen2.5-VL test model (Plane GRAG-92 follow-up; operator GO 2026-12-16 "use gemma")

Plane: GRAG-92 (id db3690c2-b53a-4037-b0ec-bd04fbb78a2d) stays In Review (the lead closes it). Add one comment when done (paths and sizes only). Your Plane tools may have just been loaded by a seat rebuild: say in the hand-back whether they work (a real read of GRAG-92).

Decision: the operator picked Gemma-3-4B-it Q4_K_M + mmproj-f16 (Gemma Terms accepted). Qwen2.5-VL-3B is not used.

## Steps (script file, one command per step)
1. Show what is in ~/rag-vision/models/ with sizes and the SHA256SUMS lines (look before deleting).
2. Delete ONLY the Qwen2.5-VL-3B files (Qwen2.5-VL-3B-Instruct-Q4_K_M.gguf and its mmproj Q8_0) and their lines in SHA256SUMS (keep a backup copy of SHA256SUMS as SHA256SUMS.bak). Do not touch the gemma files, ~/rag-vision/data, logs or scripts, or anything outside ~/rag-vision/models/.
3. Report `df -h /home` before/after and the remaining files with sha256 verified against SHA256SUMS (`sha256sum -c`).
4. Confirm production untouched: rag-rerank-bge and rag-embed-bge active, NRestarts 0, 2060 memory at baseline, no port 8085/8086 listener.

Deliverable: short report (counts, sizes, paths) in ~/rag-vision/DELETE-QWEN.md and in the hand-back. Never print key values.
