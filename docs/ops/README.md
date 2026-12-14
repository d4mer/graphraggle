# OPS Docs

This directory contains the repo-local OPS control-plane docs for the GraphRAG hardening program.

## Contents

1. [Packet execution workflow](./packet-execution-workflow.md)
2. [Live stack verification checklist](./live-stack-verification-checklist.md)
3. [Rollback and containment](./rollback-and-containment.md)
4. [LLM profile runbook](./llm-profiles-runbook.md) — production's answer model is
   qwen4-35b on macbookm1; switch to the sigma fallback in one command and back, plus the
   deploy checklist and what that shared host costs the stack in availability
5. [Rerank cost runbook](./rerank-cost-runbook.md) — why one question could make macbookm1
   rank tens of thousands of tokens, the gate that bounds it (`POST /internal/rerank`), the
   three numbers that decide the cost and how they were chosen, how to turn it on across two
   containers, and the five measurements that say whether the budget is right
6. [Rerank GPU runbook](./rerank-gpu-runbook.md) — the profile that went live on 2026-12-14:
   bge-reranker-v2-m3 on sigma's RTX 2060 SUPER (90/100 measured, against 81 for
   jina-on-macbookm1 and 87 unreranked), the GPU-pinned llama.cpp server
   (`CUDA_VISIBLE_DEVICES=<GPU UUID>` + `--device CUDA0` — a UUID in `--device` is rejected)
   and its systemd unit, the score transform and document limits the gate applies for it, the
   `.env` checklist, measurements and rollback — including the **image tag rule**: build from a
   tagged clone/bundle, pin `GATEWAY_IMAGE_TAG`, never `--build` in `~/rag-project` (§5)
7. [Operator evidence guide](./operator-evidence-guide.md)
8. [Release readiness checklist](./release-readiness-checklist.md)
9. [Templates](./templates/)

## Usage

1. Use packet files in `../packets/` as the unit of work.
2. Use ADRs in `../decisions/` for locked architecture and policy decisions.
3. Use the templates in `./templates/` to keep execution and review evidence consistent.
