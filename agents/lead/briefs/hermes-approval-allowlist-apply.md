# Hermes: apply the scoped approval allowlist (lead recommendation, operator GO 2026-12-02)

Builds on scratch/approval-allowlist/DRAFT.md. Do NOT disturb the running Arm B unit (llmc-armb) or its watcher.
Style rule: every step is one short command; anything multi-line goes into a script file under scratch/approval-allowlist/ first.

## Apply
1. Backup: copy ~/.hermes/config.yaml to scratch/approval-allowlist/config.yaml.pre-allowlist-<UTC stamp>, record its sha256.
2. Edit command_allowlist (keep the existing `script execution via -e/-c flag`) to add ONLY:
   - `script execution via heredoc`
   - the stack2 compose recreate commands as EXACT command text, no glob/no trailing `*`: the literal command(s) you actually use to recreate
     lightrag-server2 and gateway-api2 with --no-deps (same compose file/cwd form your briefs use). Quote them in the report.
   Do NOT add systemd-run globs, ssh entries, or any `hermes approvals suggest` pick. Do NOT add a deny layer in this step.
3. Report the config diff (allowlist section only, no secrets).

## Test, then decide on the python3 glob
4. Tell me whether the allowlist is read only at startup. If a restart/reload of Hermes is needed for it to take effect, do NOT do it while
   Arm B runs; do it after Arm B finishes and its result is in REPORT.md.
5. After it is live: one harmless test per entry (a heredoc that prints "ok"; the compose entry is proven by the next real stack2 recreate,
   do not recreate just to test). Confirm a command that differs from the exact compose text (e.g. with an extra service name appended,
   via `echo` only, never executed against docker) would still prompt; use the matcher's dry-run/check facility if Hermes has one,
   else state you could not test it without executing.
6. python3 scratch glob (`python3 /home/maverick/rag-project/scratch/*`): find out, from docs or a matcher dry-run, whether a chained command
   (`python3 scratch/x.py; echo second`) matches the glob as a whole. Add the glob ONLY if chained/piped commands do not ride along on it.
   Report what you found either way.

## Rollback
Restore the backup file; restart only if 4 says it is needed. Deliverable: a section in scratch/approval-allowlist/DRAFT.md ("APPLIED")
and STATUS line 1 updated; one-line pointer in your run report.
