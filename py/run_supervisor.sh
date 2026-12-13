#!/usr/bin/env bash
#
# Keep the 40-country run going across account spend-limit resets.
#
# Sequential by default, and deliberately so. Parallelism cannot raise
# throughput when the binding constraint is spend per window rather than wall
# clock: four countries at once consumed a whole session budget in 70 minutes
# and then sat idle for nearly four hours, leaving four countries a quarter
# done instead of one finished. A session window is worth roughly 280
# country-minutes and a country needs about 300, so one window is about one
# country. Running one at a time paces the work to the rate the budget refills,
# and if the limit is raised enough that a window never runs out, sequential
# simply runs continuously and loses nothing.
#
# Whenever no runner is live and countries remain, it launches
#   bash run_all_countries.sh --unattended --publish-progress --parallel $PARALLEL
# (continuing the cycle recorded in reference/run_cycle.json), first waiting out
# a spend limit if one is in force. It exits - it never relaunches - when:
#   - every MOSAIC country's latest manifest row is done or done_noyield;
#   - STOP exists: an operator's graceful halt, or an expired login (the runner
#     touches STOP when a country is blocked_auth). It refuses to start while
#     STOP exists;
#   - a country was blocked by the login (blocked_auth) since it started;
#   - the runner refused to start (exit 1: the preflight failed; exit 2: bad
#     arguments) or was stopped by a signal - each needs a human;
#   - two launches in a row ended without completing a country and without a
#     spend-limit block, so a third would only repeat the same failures.
#
# Usage: nohup bash py/run_supervisor.sh [interval_seconds] &
#        PARALLEL=4 nohup bash py/run_supervisor.sh &
# It logs to logs/supervisor_<stamp>.log; each launch writes logs/full_run_<stamp>.log.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

INTERVAL="${1:-900}"          # how often to check on a live run
PARALLEL="${PARALLEL:-1}"
[[ "$INTERVAL" =~ ^[0-9]+$ ]] && (( INTERVAL >= 1 )) \
  || { echo "interval must be a whole number of seconds, got '$INTERVAL'" >&2; exit 2; }
[[ "$PARALLEL" =~ ^[0-9]+$ ]] && (( PARALLEL >= 1 )) \
  || { echo "PARALLEL must be a whole number of at least 1, got '$PARALLEL'" >&2; exit 2; }
MANIFEST="reference/run_manifest.csv"
RUNLOCK="reference/.runner.pid"

if [[ -f STOP ]]; then
  echo "STOP exists. The supervisor exits whenever STOP is present; remove it to supervise a run." >&2
  exit 1
fi
LOG="logs/supervisor_$(date +%Y%m%d-%H%M%S).log"
mkdir -p logs

say () { echo "$(date '+%Y-%m-%d %H:%M:%S')  $*"; }

remaining () {
  python3 - "$MANIFEST" <<'PY'
import csv, sys
sys.path.insert(0, 'py')
import scope
mosaic = set(scope.mosaic_isos())
last = {}
try:
    for r in csv.DictReader(open(sys.argv[1])):
        last[r['iso']] = r['status']
except FileNotFoundError:
    pass
# done_noyield is finished too: every agent ran and found nothing new. The
# runner skips it; counting it as remaining kept the supervisor relaunching.
print(sum(1 for i in mosaic if last.get(i) not in ('done', 'done_noyield')))
PY
}
manifest_lines () { if [[ -f "$MANIFEST" ]]; then wc -l < "$MANIFEST" | tr -d ' '; else echo 0; fi; }
rows_since () {   # $1 = manifest line count at the reference point, $2 = status
  [[ -f "$MANIFEST" ]] || { echo 0; return; }
  awk -F, -v n="$1" -v s="$2" 'NR > n && $2 == s {c++} END {print c+0}' "$MANIFEST"
}
runner_alive () {
  local pid
  [[ -n "$LAUNCHED" ]] && kill -0 "$LAUNCHED" 2>/dev/null && return 0
  pid="$(cat "$RUNLOCK" 2>/dev/null)"
  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null \
     && ps -p "$pid" -o command= 2>/dev/null | grep -q run_all_countries.sh; then
    return 0
  fi
  # A runner launched by hand holds no lock until its preflight is done.
  pgrep -f "bash ([^ ]*/)?run_all_countries\.sh" >/dev/null 2>&1
}

START_LINES="$(manifest_lines)"
LAUNCHED=""; OUT=""; LAUNCH_LINES=0; LEFT_AT_LAUNCH=0; strikes=0
{
  say "supervisor started (pid $$), parallel=$PARALLEL, checking every ${INTERVAL}s"
  while true; do
    if [[ -f STOP ]]; then
      if (( $(rows_since "$START_LINES" blocked_auth) > 0 )); then
        say "STOP present: the Claude login expired or was refused (blocked_auth). Renew it"
        say "(claude auth login; or claude setup-token and export CLAUDE_CODE_OAUTH_TOKEN),"
        say "remove STOP and start the supervisor again - exiting"
      else
        say "STOP present - exiting (remove STOP and start the supervisor again to resume)"
      fi
      exit 0
    fi
    if (( $(rows_since "$START_LINES" blocked_auth) > 0 )); then
      say "a country was blocked by the login (blocked_auth); renew it and start the supervisor again - exiting"
      exit 1
    fi

    left="$(remaining)"
    [[ "$left" =~ ^[0-9]+$ ]] || { say "could not read $MANIFEST - exiting"; exit 1; }
    if (( left == 0 )); then
      say "all 40 countries done - supervisor exiting"
      exit 0
    fi

    if runner_alive; then
      say "runner alive, $left country(ies) left"
      sleep "$INTERVAL"
      continue
    fi

    # The runner this supervisor launched has ended: decide from its exit
    # status whether relaunching can help.
    if [[ -n "$LAUNCHED" ]]; then
      wait "$LAUNCHED" 2>/dev/null; rc=$?
      LAUNCHED=""
      case $rc in
        0) ;;
        3) say "the runner found another runner live (exit 3); watching that one" ;;
        1|2)
          say "the runner refused to start (exit $rc) - exiting; this needs a human. From $OUT:"
          grep -E '^[[:space:]]+FAIL|^ERROR|refused|not starting' "$OUT" 2>/dev/null | head -8 | sed 's/^/      /'
          exit 1 ;;
        *)
          if (( rc > 128 )); then say "the runner was stopped by signal $((rc - 128)) - exiting"
          else say "the runner exited $rc - exiting; see $OUT"; fi
          exit 1 ;;
      esac
      if (( rc == 0 )); then
        if (( left < LEFT_AT_LAUNCH || $(rows_since "$LAUNCH_LINES" blocked_spend_limit) > 0 )); then
          strikes=0
        else
          strikes=$((strikes + 1))
          say "that launch completed no country ($strikes of 2 allowed in a row)"
          if (( strikes >= 2 )); then
            say "two launches in a row completed no country - exiting; see $MANIFEST and $OUT"
            exit 1
          fi
        fi
      fi
    fi

    # Do not probe a limit that has not reset. Each probe starts a country, is
    # refused in about three seconds, and appends a blocked_spend_limit row to
    # the manifest; ten of those per window is noise, not information. The CLI
    # states when the limit resets, so wait for that moment and retry once.
    wait_s="$(python3 py/limit_reset.py 2>/dev/null | head -1)"
    # Cap the wait. The reset-aware sleep was meant to avoid wasted probes, but
    # it made the run go silent for six days: limit_reset.py trusted a 7-day-old
    # "resets 10am" message, computed a long wait from it, and this loop slept
    # through it while machine sleep suspended the timer on top. A wrong estimate
    # must cost one wasted probe, never a day. limit_reset.py now also ignores
    # stale messages; this is the belt to that braces.
    if [[ "${wait_s:-0}" =~ ^[0-9]+$ ]] && (( wait_s > 0 )); then
      (( wait_s > 3600 )) && wait_s=3600
      say "spend limit in force; sleeping $((wait_s/60)) min then retrying"
      sleep "$wait_s"
      say "woke from spend-limit wait"
      continue
    fi

    # Not .out: logs/*.log is gitignored, so launch output never dirties the tree
    # that the next --publish-progress launch requires clean.
    OUT="logs/full_run_$(date +%Y%m%d-%H%M%S).log"
    say "no runner, $left left - launching (parallel=$PARALLEL) -> $OUT"
    LAUNCH_LINES="$(manifest_lines)"; LEFT_AT_LAUNCH="$left"
    # STOP and the runner lock are left alone. Removing STOP here once undid an
    # operator's halt; removing the lock could let a second runner start beside
    # a live one. The runner clears a leftover STOP itself, and replaces a stale
    # lock itself.
    #
    # -dims, not just -i. `caffeinate -i` blocks only *user idle* sleep, and on
    # 2026-09-21 the machine took a 'Maintenance Sleep' anyway at 10:29 while on
    # battery and stayed down until the lid was opened at 11:16. Four countries
    # lost their network mid-run, reported "Agent 2 was interrupted before it
    # started", and exited after one agent each.
    #
    # Note -s is honoured only on AC power. On battery this machine is set to
    # `sleep 10`, so nothing here can keep it awake: the laptop has to be
    # plugged in for an unattended run. run_status.py reports the power source
    # so that is visible remotely.
    if command -v caffeinate >/dev/null; then
      nohup caffeinate -dims bash run_all_countries.sh --unattended --publish-progress \
        --parallel "$PARALLEL" > "$OUT" 2>&1 &
    else
      nohup bash run_all_countries.sh --unattended --publish-progress \
        --parallel "$PARALLEL" > "$OUT" 2>&1 &
    fi
    LAUNCHED=$!
    say "    launched as pid $LAUNCHED"
    sleep "$INTERVAL"
  done
} >> "$LOG" 2>&1
