# OPS Docs

This directory contains the repo-local OPS control-plane docs for the GraphRAG hardening program.

## Contents

1. [Packet execution workflow](./packet-execution-workflow.md)
2. [Live stack verification checklist](./live-stack-verification-checklist.md)
3. [Rollback and containment](./rollback-and-containment.md)
4. [LLM profile runbook](./llm-profiles-runbook.md) — production's answer model is
   qwen4-35b on macbookm1; switch to the sigma fallback in one command and back, plus the
   deploy checklist and what that shared host costs the stack in availability
5. [Operator evidence guide](./operator-evidence-guide.md)
6. [Release readiness checklist](./release-readiness-checklist.md)
7. [Templates](./templates/)

## Usage

1. Use packet files in `../packets/` as the unit of work.
2. Use ADRs in `../decisions/` for locked architecture and policy decisions.
3. Use the templates in `./templates/` to keep execution and review evidence consistent.
