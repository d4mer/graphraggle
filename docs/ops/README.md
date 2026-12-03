# OPS Docs

This directory contains the repo-local OPS control-plane docs for the GraphRAG hardening program.

## Contents

1. [Packet execution workflow](./packet-execution-workflow.md)
2. [Live stack verification checklist](./live-stack-verification-checklist.md)
3. [Rollback and containment](./rollback-and-containment.md)
4. [LLM fallback runbook](./llm-fallback-runbook.md) — switch production between sigma and
   qwen3.6-35b on macbookm1 in one command, and back
5. [Operator evidence guide](./operator-evidence-guide.md)
6. [Release readiness checklist](./release-readiness-checklist.md)
7. [Templates](./templates/)

## Usage

1. Use packet files in `../packets/` as the unit of work.
2. Use ADRs in `../decisions/` for locked architecture and policy decisions.
3. Use the templates in `./templates/` to keep execution and review evidence consistent.
