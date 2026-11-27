# Hermes: stack2 A/B of the LightRAG LLM: qwen3.6-35b on macbookm1 (oMLX) vs flash-next on sigma (Basalt, current production LLM)

Operator GO 2026-11-27. STACK2 ONLY, production untouched (prod diff empty at the end). START ONLY AFTER the incident recovery (hermes-incident-recovery.md) is finished and summarised, and no production ingest is running.
Why: sushi on macbookm1 was too slow; we want to know whether the older qwen3.6-35b on macbookm1 is a viable alternative to flash-next on sigma. Arm B = macbookm1 qwen3.6-35b, Arm A = sigma qwen3.8-flash (flash-next, alias; same as production).

## Precondition checks (read-only)
- Arm B: find the exact model id and endpoint on macbookm1 (oMLX `192.168.1.190:1234` lists its models with the bearer key; if qwen3.6-35b is not served any more, or is not loaded, report that and stop: do not load models yourself). Record RAM headroom
  (production embeddings BGE-M3 + rerank live on the SAME oMLX; the earlier 16 batch failures were caused by oMLX unavailability). If loading/serving the 35b would evict or slow embedding/rerank, STOP and tell me.
- Both arms: a `response_format` json_object keyword-style probe (as in your sushi / ft-serve probes): status, JSON validity out of 5, thinking-text leakage, latency. LightRAG's keyword step needs this; an arm that fails it is reported as not viable and skipped.
- Keep concurrency 1 on each arm, sigma and oMLX are shared; one arm at a time; no other work while measuring.

## Measurement, same stack2 store, same probes, same judge, per arm
1. 10 sequential fresh mix queries: p50/p95, no 400s, no thinking text in answers.
2. The 100-probe regression (same driver/judge as before; stack2's store differs from prod's, so compare the two arms to each other, flag the subset comparable to the 86/100 baseline): ok count, refusals, hallucinations, errors, p50/p95, timeouts.
3. One small ingest of an unseen staged file per arm if a suitable one exists (extraction time, entity/relation counts); use a different file per arm only if needed and say so; otherwise skip and say why.
Stop an arm if it makes embeddings/rerank fail for production (check production /health between arms) or the other consumers on that host complain.

## Finish
Restore stack2 .env to its sigma state, recreate `--no-deps`, release both endpoints, verify prod diff empty (container ids/uptimes, .env sha unchanged).

## Report
`scratch/llm-compare/SUMMARY.md` (path to me) + dated run-log section (.bak first, no open(p,'w') read-modify-write). A side-by-side table (A vs B) and a verdict on whether B is viable as primary, as a fallback, or not at all, with the operational cost on macbookm1.
