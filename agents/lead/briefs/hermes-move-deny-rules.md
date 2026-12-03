# Hermes: move deny.rules.json out of scratch/ (operator GO 2026-12-03)

Why: scratch/ gets pruned; the deploy lift-window restore step must not lose its source.
1. Copy ~/rag-project/scratch/approval-allowlist/deny.rules.json to ~/rag-project/docs/ops/deny.rules.json; verify sha256 identical and that
   it equals the live approvals.deny list (compare with a script file, not inline pattern text - the deny globs match mentions).
2. Update every reference: docs/ops/prod-deploy-deny-window.md (restore step 3), DRAFT.md DENY APPLIED section, denytable.py if it reads it.
   Use file tools for edits (terminal commands containing the pattern text get denied).
3. Remove the scratch copy only after 1 and 2 verify. Off-host copy to deltahome alongside the ops-logs backup.
Report: one line in your run report + STATUS line of DRAFT.md.
