# Hermes: abort the sushi trial; read-only probe of ft serve for a JSON-output route; then run the cutover-12 deploy

Operator decision 2026-11-27: sushi on macbookm1 is too slow. We move to flash-next on deltahome (`http://192.168.1.180:1234/v1`, `qwen3.8-flash-next`, ft serve). Context: ft serve rejected
`response_format` (json_object/json_schema) with a 400 on 2026-11-25, and LightRAG 1.5.7's keyword step needs structured JSON.

## 1. Abort the sushi trial now (stack2 only)
Stop the 100-probe regression and the chained steps (kill the run cleanly, no sushi requests left in flight). Disable cron `687ba0add0bf` so nothing fires unattended. Restore stack2 `.env` from its snapshot
(sigma), recreate stack2 `--no-deps`, verify sushi released (idle in metrics). Keep whatever partial numbers/timings exist (probes done, p50/p95, check-b timings) in the summary: they are the evidence for the decision.
Skip check-d. Write a SHORT `scratch/sushi-trial/SUSHI-LLM-TRIAL-SUMMARY.md` (partial results, why stopped) and a dated run-log section.

## 2. Read-only probe of ft serve (deltahome, nothing changes there; a handful of small requests, one at a time)
Find out how to get reliable JSON from ft serve, for LightRAG's keyword step. Check, and record status/validity for each:
- `ft serve --help` / its docs / version on deltahome (read-only): any flag or setting for structured output, grammar, JSON mode, or a newer version/branch that adds `response_format`.
- Request-level alternatives on `/v1/chat/completions`: `guided_json`, `guided_decoding_backend`, `grammar`, `json_schema` placed in `extra_body`-style top-level fields, `response_format: {"type":"text"}` (does it accept an explicit text type?),
  `chat_template_kwargs`/reasoning-effort off, `stop`/prefill tricks. Use LightRAG-style keyword prompts; 5 varied prompts for any that return 200: how many are valid JSON with exactly high_level_keywords/low_level_keywords.
- Plain prompting without any response_format: 10 varied keyword prompts with a strict "JSON only" instruction: count valid JSON, any thinking text / reasoning_content leaking.
- Latency per call, and whether deltahome is busy with other traffic.
Do NOT change production or stack2 config for this. Write results to `scratch/ft-serve-json-probe/SUMMARY.md` (path to me) with a verdict: (a) works natively, (b) works only via prompting (give the validity rate), or (c) needs a shim.

## 3. Then run the production deploy of structure-cutover-12 live
(brief `~/rag-project/docs/ops/hermes-prod-deploy-processed-folder.md`, operator GO already given.) Do it right after step 1 in this session instead of the cron, with all the brief's snapshot, dry-run-first and rollback rules. Do steps 2 and 3 in the order you prefer; report both paths.
