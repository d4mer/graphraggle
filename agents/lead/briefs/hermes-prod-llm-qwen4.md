# Hermes: switch PRODUCTION LLM to qwen4-35b now (operator GO 2026-12-04)

Operator: production uses qwen4-35b from now on, regardless of the stack2 validation still running; we can change it later.
Keep the stack2 S-gw run going untouched; this is a separate stack. Latency does not matter: no time caps that fail anything.

## What changes
Only the LLM settings in production's ~/rag-project/.env: the same keys and values you changed on stack2 for Arm B, but with model id
exactly `qwen4-35b` on macbookm1 oMLX (http://192.168.1.190:1234/v1, same key as Arm B). No image change, no code change, no store
change, embeddings/rerank untouched. Prod code stays structure-cutover-12.

## Steps (each one short command running a script under scratch/prod-qwen4/; no inline payloads)
1. Baseline: record prod container ids + image ids, health, store counts (44/0), sha256 of .env; backup .env to
   scratch/prod-qwen4/env.pre-qwen4-<UTC> (+ off-host copy as usual, the file has secrets: chmod 600).
2. Write the new .env with a script (changed LLM keys only); show me nothing secret, but record the key NAMES changed and a
   `diff` with values masked except model id and host.
3. Deny window per ~/rag-project/docs/ops/prod-deploy-deny-window.md (snapshot + lift; the config steps get dialogs, I will approve
   them in your pane).
4. Recreate the services that read the LLM settings (lightrag-server, rag-gateway-api, ingest-worker) with the named-service
   `docker compose up -d ...` from ~/rag-project. Not open-webui.
5. Restore the deny ruleset immediately and re-verify (step 3-4 of that doc).
6. Verify: health 200; the running lightrag-server env shows qwen4-35b / 192.168.1.190; one real question through the OpenWebUI
   bridge path and one through the gateway /query door, both answered with citations; zero "Keyword extraction payload is not a JSON
   object" lines in lightrag-server's log since the recreate; store still 44/0.
Stop and report on any failure; do not improvise around a deny. Rollback: restore the .env backup (cmp), same recreate in a deny
window, same verification.

## Deliverable
scratch/prod-qwen4/REPORT.md (STATUS line 1: APPLIED / ROLLED BACK / STOPPED) + dated section in your run report.
Note for later: future ingests will extract entities with qwen4-35b while the existing graph was built with sigma; that is accepted.
