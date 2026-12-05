# Hermes: validate the LLM fallback build on stack2 (operator GO 2026-12-03)

Stack2 only. Production untouched (record prod baseline ids/shas before, prove the diff is empty after, as in the A/B).

## Why
The 2026-12-02 A/B (scratch/llm-compare/SUMMARY.md) found qwen3.6-35b on macbookm1 at 81/100 vs sigma 85/100, mostly because ~2% of
LightRAG's own keyword calls came back as a JSON list. Commit 8f557d0 (tag `llm-fallback-1`) makes the gateway supply checked keywords at
every door, including the `/query` door the regression uses, and adds an LLM profile switch. Two questions to answer:
1. Does the new code keep sigma where it was (no regression vs A's 85)? It changes production's query path too, so this matters most.
2. Does the fallback now get close to sigma?

## Code
Bundle: ~/rag-project/llm-fallback-1.bundle, sha256 d123dadc5d343418d5652c0478fcd1da3e63f9ac1f6269f6ca24b8d94cd7a34b, single ref
`refs/tags/llm-fallback-1` -> 8f557d0. Verify, clone to scratch/, check out the tag, build the gateway image as
`local/rag-gateway:llm-fallback-1` from the tag only. Do not retag `:latest` or any tag production uses. Point only stack2's gateway-api2 at it;
remember the image stack2 used before so you can restore it exactly.

## Arms (one at a time, concurrency 1, same stack2 store 34/3, same probes/driver/judge as the A/B)
- **S: new code + sigma.** Mix10 + the 100-probe regression. Check each response's `query_scope.keyword_step`: `supplied_passes == passes`.
- **F: new code + qwen3.6-35b (macbookm1 oMLX, as Arm B).** Switch stack2's LLM the same way you did for Arm B (stack2 has its own compose and
  .env; you do not need to adopt the profile mechanism there unless it is simpler). Mix10 + regression. Same keyword_step check, plus count
  "Keyword extraction payload is not a JSON object" lines in lightrag-server2's log for F's window (expect ~0 for supplied passes).
- Report alongside the old numbers: A (old code, sigma) 85, B (old code, qwen) 81, then S and F; latency p50/p95; keyword-step attempts and
  failure reasons (counts only); extra LLM calls per query if visible.

## Approvals and style
- Every step is one short command running a script file under scratch/ (no inline payloads). Recreate stack2 only with the exact allowlisted
  command. Whole-stack and production `compose up` forms are denied by design: do not rephrase around a deny. If something you need is
  denied, stop and report.
- I watch your pane for dialogs; still, design steps so a timed-out dialog cannot leave stack2 half-switched.

## Amendment 2026-12-04 (lead, after your scorer diagnosis; operator change)
- **Fallback model is now `qwen4-35b`** on macbookm1 oMLX (served now, listed in /v1/models; not `qwen4-35b-ab`). It replaces
  qwen3.6-35b in Arm F. qwen3.6-35b is no longer tested.
- Before F: 5-call probe of qwen4-35b like Arm B's (response_format json_object accepted? valid object? reasoning_content
  present? latency). If json_object is rejected, stop and report.
- Scorer: fix regress_gw's extractor to walk nested evidence (combined_evidence is a list of dicts with nested content). Check it on
  your 3 diag probes (dev02 must score OK) before any arm.
- Door and budgets: keep the gateway door as-is (no top_k/chunk_top_k override; that is what the code ships with). S vs F on the
  gateway door is the comparison that counts. Do not compare S to A's 85 directly.
- Runs, in order, each 100 probes, concurrency 1: **S-gw** (sigma, gateway door), **F-gw** (qwen4-35b, gateway door), then **F-raw**
  (qwen4-35b, raw :9622 with armA_regress unchanged) so qwen4 is comparable to A 85 / B 81 on the same raw basis. Mix10 for F as well.
  In F-raw, count "Keyword extraction payload is not a JSON object" lines (qwen4's own list-payload rate).
- Script-file steps only; the stop/deny rules above still apply.
- Purpose change (operator, 2026-12-04, later): qwen4-35b is meant to become the PRIMARY LLM, sigma the fallback. Runs are unchanged;
  S-gw vs F-gw is now the go/no-go for primary, on answer quality and errors only. Latency is NOT a criterion (operator: slow is fine,
  we wait). No per-probe time caps that halt or skip: wait for every answer; only a real error (HTTP 5xx, connection refused, health
  failure) counts as a failure. Report any oMLX errors in F's window.

## Re-plan 2026-12-05 (operator choice; replaces F-gw / F-raw / F mix10)
macbookm1 is a small shared box (prod LLM + embed + rerank). One small qwen4 sample only:
- **F-gw20:** 20 probes = every 5th probe of the S-gw list (S-gw rows 5, 10, ... 100; record the ids), qwen4-35b on stack2, gateway
  door, same fixed scorer, client timeout 3600 s, strictly one at a time, 60 s pause between probes. No F-raw, no mix10.
- Start at 22:00Z tonight (2026-12-05) from one chain script that waits until then; the stack2 switch to qwen4 happens in that chain
  right before the first probe, not earlier. Stop on 2 consecutive real errors (5xx / 409 busy / refused) and restore stack2.
- Report: OK/MISS for those 20 under S-gw (already have it) vs F-gw20, keyword_step supplied/passes, errors, answers lengths. Latency
  only as plain numbers.
- Then restore stack2 byte-exact as below (image + .env, cmp, health, 34/3). Prod untouched.

## Finish
Restore stack2 to its pre-run image and .env (byte-exact, cmp), recreate, health 200, store 34/3; prod diff empty. Release both endpoints.
Deliverable: scratch/fallback-validate/SUMMARY.md (STATUS line 1) + dated section in your run report.
