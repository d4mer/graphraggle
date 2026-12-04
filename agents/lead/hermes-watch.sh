#!/usr/bin/env bash
# Lead's Hermes watcher: prints one line per meaningful change, nothing otherwise.
# Events: approval dialog open/closed, STATUS line 1 change in any watched report, background job set change,
# Hermes idle with no job running (possible stall), ssh unreachable. Run under the Monitor tool; re-arm on expiry.
HOST=100.64.0.6
PANE=ops-hermes@thinkpad-ops
REPORTS="scratch/prod-qwen4/REPORT.md scratch/prod-profiles/REPORT.md scratch/fallback-validate/SUMMARY.md docs/ops/runs/structure-cutover.md"
declare -A last
dialog=0; jobs_prev=__init__; idle_n=0; down=0
while true; do
  out=$(ssh -o ConnectTimeout=8 -o BatchMode=yes "$HOST" "
    cd ~/rag-project
    for f in $REPORTS; do printf 'R\t%s\t%s\n' \"\$f\" \"\$(head -1 \$f 2>/dev/null | cut -c1-160)\"; done
    printf 'J\t%s\n' \"\$(pgrep -af 'scratch/.*\\.(sh|py)|regress|chain_' | grep -v pgrep | awk '{print \$NF}' | grep -v '^\\\$' | sort | tr '\n' ' ')\"
    tmux capture-pane -p -t $PANE | sed 's/^/P\t/'
  " 2>/dev/null) || { down=$((down+1)); [ $down -eq 3 ] && echo "WATCH: Thinkpad unreachable over ssh (3 tries)"; sleep 60; continue; }
  down=0
  while IFS=$'\t' read -r tag f s; do
    [ "$tag" = R ] || continue
    if [ "${last[$f]+x}" ] && [ "${last[$f]}" != "$s" ]; then echo "STATUS $f: $s"; fi
    last[$f]=$s
  done <<<"$out"
  jobs_now=$(grep '^J' <<<"$out" | cut -f2)
  [ "$jobs_prev" != __init__ ] && [ "$jobs_now" != "$jobs_prev" ] && echo "JOBS changed: [${jobs_now:-none}]"
  jobs_prev=$jobs_now
  pane=$(grep '^P' <<<"$out" | cut -f2-)
  if grep -q 'Dangerous Command' <<<"$pane"; then
    [ $dialog -eq 0 ] && { echo "DIALOG open in Hermes pane:"; grep -A6 'Dangerous Command' <<<"$pane" | head -8; }; dialog=1
  else dialog=0; fi
  if [ -z "${jobs_now// }" ] && ! grep -qE 'Working…|⠋|⠙|⠹|⠸|⠼|⠴|⠦|⠧|⠇|⠏|Processes · [1-9]' <<<"$pane"; then
    idle_n=$((idle_n+1)); [ $idle_n -eq 5 ] && echo "IDLE: Hermes idle ~5 min with no job running"
  else idle_n=0; fi
  sleep 60
done
