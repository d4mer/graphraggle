# Worker: make qwen4-35b (macbookm1 oMLX) the primary LLM, sigma the fallback

Base: branch `worker/llm-primary-qwen4` from current `origin/master` (includes 8f557d0, the profile switch). Prepared ahead of the
operator's decision (2026-12-04: "most likely qwen4 if the quality is good"); the lead merges only after the operator decides.

## Intent
Today compose loads `.env` then `.env.llm.${LLM_PROFILE:-sigma}`; prod `.env` carries the sigma LLM values and `.env.llm.sigma` is empty;
`.env.llm.fallback` (host-only) points at macbookm1. The operator wants the reverse: qwen4-35b at http://192.168.1.190:1234/v1 (model id
exactly `qwen4-35b`) as the normal LLM, sigma qwen3.8-flash (http://192.168.1.195:1234/v1) as the one-step fallback.

## Done means
1. A plain `docker compose up -d` with no LLM_PROFILE lands on qwen4-35b, so a routine recreate never silently flips the model (this was
   a caveat of the current design: fix it, not document it).
2. One command switches to sigma, one switches back; both in the runbook. Choose the simplest shape (rename profiles to model names,
   change the default, or move values between files); say why. Keep the gitignore rule: host-only files hold nothing secret in git.
3. Exactly what Hermes must create/edit on the prod host (file names, keys, no secret values) is listed in the runbook as a short
   deploy checklist, plus the rollback.
4. Docs: llm-fallback-runbook.md (rename if it fits), 05-known-good-config, INDEX, ops/README, 08 change-log entry. Leave eval judge
   references (scripts/overnight_loop.py JUDGE_MODEL, old briefs) alone.
5. Tests for the compose/profile config updated; full suite green: `.venv/bin/python -m pytest tests/ -q`.
6. Runbook states the limit plainly: on qwen4, macbookm1 serves LLM + embed + rerank; the sigma fallback covers a qwen4/oMLX-model
   problem only, not a macbookm1 outage. Latency is not a concern (operator) - do not add timeouts that fail queries.

## Constraints
No calls to sigma or macbookm1, no corpus/LightRAG content, no production or stack2 changes. Hand back: branch, design choice in two
lines, diff summary, test count.
