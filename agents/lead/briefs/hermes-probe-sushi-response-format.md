# Hermes: read-only probe of the sushi endpoint for response_format support

Operator GO 2026-11-25. READ-ONLY: no production changes, no .env edits, no container recreation. Context: the delta/ft-serve swap rolled back because ft serve
rejects `response_format` (json_object / json_schema) with a 400, which LightRAG v1.5.7 uses for keyword extraction (and ingest entity extraction).

Target: sushi on macbookm1, `flash-next-sushi` (Qwen3.8-Flash-Next-Sushi-STQ-2.75bpw), LAN `http://192.168.1.190:12345/v1` (confirm the host/port and whether a bearer key is
needed from the prism runbook `/hosts/macbookm1/sushi-flash-next.md`; never print a key). It serves agent traffic, so keep it to a handful of small requests, one at a time.

Probe from the Thinkpad (the host production runs on):
1. `GET /v1/models` lists `flash-next-sushi`.
2. Chat completion with `response_format: {"type":"json_object"}` and a prompt asking for a small JSON object (e.g. high_level_keywords / low_level_keywords lists, like LightRAG's keyword step).
   Record: HTTP status, whether the output is valid JSON, whether thinking text / reasoning_content appears.
3. Same with `response_format: {"type":"json_schema", ...}` using a keywords schema.
4. Repeat 2 five times with varied short questions: count valid-JSON results out of 5.
5. Note per-request latency and whether the server is busy with other traffic.
6. Do NOT point LightRAG at it. Optionally, if the above pass, a scratch/stack2-only check is for a later brief.

Report (summary file, path to me; add a short dated section to structure-cutover.md safely, never open(p,'w') read-modify-write): status codes, JSON validity counts, reasoning leakage, latency, and your verdict
on whether sushi could serve as the LightRAG LLM from an API-compatibility standpoint.
