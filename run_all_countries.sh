#!/usr/bin/env bash
#
# Resumable, unattended run of the 7-agent cholera workflow across the 40 MOSAIC
# framework countries. Pilot countries listed in reference/pipeline_countries.json
# (currently NPL, BGD) run only when named with --only; they are never in the
# default queue.
#
# ONE OS PROCESS PER COUNTRY. This is the whole point of the design: running all
# 40 inside a single session exhausted memory and crashed. A separate `claude -p`
# per country means the OS reclaims everything on exit, so memory cannot
# accumulate across the run.
#
# Usage:
#   bash run_all_countries.sh --dry-run              # show the plan; changes nothing on disk
#   bash run_all_countries.sh --limit 1              # pilot: stalest country only
#   bash run_all_countries.sh --unattended           # full run, permissions lifted
#   bash run_all_countries.sh --unattended --publish-progress --parallel 4
#                                                    # commit + push as it goes (branch main)
#   bash run_all_countries.sh --from KEN             # resume at a country
#   bash run_all_countries.sh --only ETH,KEN         # specific countries
#   bash run_all_countries.sh --only ETH --force     # ... even if marked done
#   bash run_all_countries.sh --first RWA,AGO        # these first, then the rest
#   bash run_all_countries.sh --retry-failed         # re-attempt failed/timeout only
#   bash run_all_countries.sh --mode recency --tag 20261116 --unattended
#                                                    # recency-only pass (see below)
#   bash run_all_countries.sh --new-cycle 2027-01 --dry-run
#                                                    # start a new full cycle (see below)
#   nohup bash py/run_supervisor.sh &                # keep a run going across spend-limit resets
#
# Other options: --parallel N (countries at once, default 1); --timeout SECS (per-country
# hang detector, default 48 h); --login-min-hours N (see LOGIN; default 72, 0 disables);
# --permission-mode MODE; --tag TAG (recency pass); --dash-every N (accepted and ignored:
# every dashboard refresh is a full rebuild).
#
# STATE. reference/run_manifest.csv gets one row per country attempt. A country whose
# latest row is `done` or `done_noyield` is skipped by later launches, so relaunching the
# same command carries on where the last one stopped.
#
# NEW FULL CYCLE. Once every country is done, a plain launch has nothing to do. To run all
# 40 again:
#   0. Optional: refresh the baselines first - python3 py/protect_baselines.py unlock;
#      python3 py/fetch_who_epiweek_calendar.py (before converting new WHO weeks); run the
#      converters; python3 py/protect_baselines.py lock; commit.
#   1. Commit everything. --new-cycle refuses on a dirty tree (logs/ aside), so the cycle it
#      closes stays in git history.
#   2. bash run_all_countries.sh --new-cycle 2027-01 --dry-run          # preview
#   3. bash run_all_countries.sh --new-cycle 2027-01 --unattended --publish-progress --parallel 4
#      Before any country starts this archives reference/run_manifest.csv as
#      reference/run_manifest_pre_2027-01.csv (the convention: <name>_pre_<TAG> is the state
#      as it stood before cycle TAG), starts an empty manifest so every MOSAIC country is
#      eligible again, records the cycle in reference/run_cycle.json, re-records the baseline
#      checksums (the baselines as they are now are the new cycle's reference), and commits
#      those files locally; --publish-progress pushes them with the first country. The run
#      then proceeds like any launch. Relaunches - by hand or by py/run_supervisor.sh - omit
#      --new-cycle and continue the same cycle.
#   Every full-mode country of the cycle is told its cycle in the prompt and in
#   MOSAIC_RUN_CYCLE. Before it starts, its data/{ISO}/workflow_state.json is rolled over
#   (py/workflow_state.py begin-cycle): the earlier cycle's file is kept as
#   workflow_state_pre_<TAG>.json and the orchestrator starts with no agent entries, so
#   nothing from an earlier cycle is resumed or taken as already saturated.
#   TAG: letters, digits, '.', '_' and '-', e.g. 2027-01 or opus6_2027-03-01.
#
# --mode recency: bring every country up to the present without the full 7-agent
# workflow. Each country gets a fixed window, from the day after its latest
# observation to the pass date (frozen in reference/recency_windows_<tag>.csv),
# and two stages: cholera-baseline-collector scoped to that window, then
# cholera-quality-auditor scoped to the rows it wrote (tagged [RECENCY-<tag>]).
# Prompts come from py/recency_prompt.py. State goes to its own manifest,
# reference/run_manifest_recency_<tag>.csv, so the full-run manifest is untouched.
#
# STOPPING.
#   touch STOP     No further country is dispatched; the countries in flight finish and
#                  are recorded, then the runner exits. STOP stays in place, so
#                  py/run_supervisor.sh exits instead of relaunching; the next manual
#                  launch clears it (and says so).
#   Ctrl-C, kill   SIGINT, SIGTERM or SIGHUP terminates the countries in flight - their
#                  claude and timeout processes included - before the lock is released.
#                  They get no manifest row, so the next launch re-runs them (resuming from
#                  their workflow_state.json). Their partial data stays on disk uncommitted;
#                  commit it before relaunching with --publish-progress. (kill -9 cannot
#                  be caught: its orphaned agents keep running, and the next launch refuses
#                  to start until they are stopped.)
#   Account        An exhausted spend limit records blocked_spend_limit and stops
#                  dispatching (the supervisor relaunches once the limit resets). An expired
#                  or refused login records blocked_auth, touches STOP and stops dispatching
#                  without burning retries; the supervisor exits.
#
# LOGIN. An unattended run lasts days. With --unattended the preflight refuses to start
# unless CLAUDE_CODE_OAUTH_TOKEN is set (claude setup-token; valid a year) or
# `claude auth status --json` shows loginExpiresAt at least --login-min-hours away.
# Renew a short login with `claude auth login`.
#
# BASELINES. The JHU/WHO baselines are checksummed and made read-only (chmod a-w) at start
# and verified at the end. A launch refuses if they changed since their checksums were
# recorded. They stay read-only afterwards; to change them on purpose:
#   python3 py/protect_baselines.py unlock     # restore write permission
#   ... refresh them ...
#   python3 py/protect_baselines.py lock       # record the new checksums, read-only again
#   git commit reference/baseline_checksums.json and the refreshed files
#
# Requires claude, python3, git and GNU timeout (macOS: brew install coreutils).
# Exit status: 0 finished or nothing to do; 1 preflight refused or start-up failed;
# 2 bad arguments; 3 another runner is live; 128+N stopped by signal N.
#
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
# A dry run must leave no trace on disk, and that includes __pycache__.
export PYTHONDONTWRITEBYTECODE=1
# A STOP that predates this launch is a leftover and is cleared at start; one
# that appears during the preflight is a request to stop, and is honoured.
STOP_AT_LAUNCH=0; [[ -f STOP ]] && STOP_AT_LAUNCH=1

RUNLOCK="reference/.runner.pid"
MANIFEST="reference/run_manifest.csv"
MANIFEST_HEADER="iso,status,started,finished,rows_before,rows_after,sources_before,sources_after,exit_code,log"
CYCLE_FILE="reference/run_cycle.json"
MODE="${MODE:-full}"                       # full | recency | recency-rw
TAG="${TAG:-$(date +%Y%m%d)}"              # recency pass tag
STAMP="$(date +%Y%m%d-%H%M%S)"
LOGDIR="logs/run_${STAMP}"
TIMEOUT_SECS=${TIMEOUT_SECS:-172800}       # 48h: hang detector only, not a budget
MAX_ATTEMPTS=${MAX_ATTEMPTS:-3}            # retries before moving on
PERMISSION_MODE="acceptEdits"
MAX_TURNS=${MAX_TURNS:-600}
PARALLEL=${PARALLEL:-1}                    # countries running concurrently
LOGIN_MIN_HOURS=${LOGIN_MIN_HOURS:-72}     # --unattended: the login must last this long
MIN_FREE_GB=${MIN_FREE_GB:-5}              # refuse to start with less free disk than this
DRY=0; LIMIT=0; FROM=""; ONLY=""; FIRST="${FIRST:-}"; RETRY_FAILED=0; PUBLISH=0; FORCE=0
UNATTENDED=0; NEW_CYCLE=""

need_value () { [[ $# -ge 2 && -n "$2" ]] || { echo "$1 needs a value (see --help)" >&2; exit 2; }; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)          DRY=1 ;;
    --limit)            need_value "$@"; LIMIT="$2"; shift ;;
    --from)             need_value "$@"; FROM="$2"; shift ;;
    --only)             need_value "$@"; ONLY="$2"; shift ;;
    --first)            need_value "$@"; FIRST="$2"; shift ;;
    --retry-failed)     RETRY_FAILED=1 ;;
    --force)            FORCE=1 ;;
    --timeout)          need_value "$@"; TIMEOUT_SECS="$2"; shift ;;
    --parallel)         need_value "$@"; PARALLEL="$2"; shift ;;
    --permission-mode)  need_value "$@"; PERMISSION_MODE="$2"; shift ;;
    --unattended)       PERMISSION_MODE="bypassPermissions" ;;
    --publish-progress) PUBLISH=1 ;;
    --login-min-hours)  need_value "$@"; LOGIN_MIN_HOURS="$2"; shift ;;
    --new-cycle)        need_value "$@"; NEW_CYCLE="$2"; shift ;;
    --dash-every)       need_value "$@"; shift ;;   # old scripts pass it; ignored
    --mode)             need_value "$@"; MODE="$2"; shift ;;
    --tag)              need_value "$@"; TAG="$2"; shift ;;
    -h|--help)          awk 'NR > 1 && !/^#/ {exit} NR > 1 {sub(/^# ?/, ""); print}' "$0"; exit 0 ;;
    *) echo "unknown argument: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done

# --unattended is what lifts the permission prompts; anything that runs without
# them runs unattended and gets the same checks.
[[ "$PERMISSION_MODE" == "bypassPermissions" ]] && UNATTENDED=1
for kv in "limit=$LIMIT" "timeout=$TIMEOUT_SECS" "parallel=$PARALLEL" "login-min-hours=$LOGIN_MIN_HOURS"; do
  [[ "${kv#*=}" =~ ^[0-9]+$ ]] || { echo "--${kv%%=*} must be a whole number, got '${kv#*=}'" >&2; exit 2; }
done
(( PARALLEL >= 1 )) || { echo "--parallel must be at least 1" >&2; exit 2; }
(( TIMEOUT_SECS >= 1 )) || { echo "--timeout must be at least 1 second" >&2; exit 2; }
TAG_RE='^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$'
if [[ $FORCE -eq 1 && -z "$ONLY" ]]; then
  echo "--force applies only with --only. To run every country again, start a new cycle:" >&2
  echo "  bash run_all_countries.sh --new-cycle TAG   (see --help)" >&2
  exit 2
fi
if [[ -n "$NEW_CYCLE" ]]; then
  [[ "$NEW_CYCLE" =~ $TAG_RE ]] \
    || { echo "--new-cycle: '$NEW_CYCLE' is not a valid tag (letters, digits, '.', '_', '-')" >&2; exit 2; }
  [[ "$MODE" == "full" ]] \
    || { echo "--new-cycle starts a cycle of the full workflow; it does not combine with --mode $MODE" >&2; exit 2; }
  [[ $RETRY_FAILED -eq 0 && -z "$FROM" ]] \
    || { echo "--new-cycle does not combine with --retry-failed or --from: a new cycle has nothing to resume" >&2; exit 2; }
fi
FROM=$(echo "$FROM" | tr '[:lower:]' '[:upper:]')

case "$MODE" in
  full)    NEED_LOGS=7; STAGES=""; STAGE_DIR="" ;;
  recency) NEED_LOGS=2; MANIFEST="reference/run_manifest_recency_${TAG}.csv"; STAGES="collect audit"
           STAGE_DIR="cache/recency_state/${TAG}" ;;
  # ReliefWeb-only top-up of an existing recency pass: same TAG, same frozen
  # windows, its own stages, logs, row tag ([RECENCY-<tag>-RW]) and manifest.
  recency-rw) NEED_LOGS=2; MANIFEST="reference/run_manifest_recency_${TAG}_rw.csv"; STAGES="rwcollect rwaudit"
           STAGE_DIR="cache/recency_state/${TAG}" ;;
  *) echo "unknown --mode: $MODE (full|recency|recency-rw)" >&2; exit 2 ;;
esac
[[ "$MODE" == "full" || "$TAG" =~ $TAG_RE ]] \
  || { echo "--tag: '$TAG' is not a valid tag (letters, digits, '.', '_', '-')" >&2; exit 2; }

# `claude -p` stops waiting for background tasks after 600s and terminates.
# The orchestrator runs its seven agents as background tasks, so with the
# default ceiling a country "completes" in ~16 minutes having run only Agent 1,
# and exits 0 - a silent partial run. 0 means wait indefinitely; the real bound
# is the per-country `timeout` below.
export CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0
# WebSearch is capped per session (default 200) and every subagent in the session
# draws on the same pool. In the 2026-09-29 cycle UGA exhausted it during Agent 3,
# so Agents 4-6 ran with no search at all. Raise it for every country process.
export CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION=${CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION:-2000}

# The CLI's own refusal lines. They are looked for only after an attempt that did
# not succeed, and only in the last lines of its log (see run_country). AUTH_RE
# covers what the CLI printed when the Nepal run's login expired on 2026-11-22
# ("Failed to authenticate. API Error: 401 OAuth access token has expired ...",
# "... this login reached its time limit and cannot be renewed ...") and its
# bad-key message, and is matched only when claude exited non-zero.
SPEND_RE="^You've hit your .*limit|limit resets [A-Za-z0-9]|upgrade to increase your usage"
AUTH_RE="^[[:space:]]*Failed to authenticate|OAuth access token has expired|login reached its time limit|cannot be renewed|^[[:space:]]*Invalid API key|Please run /login"

# ------------------------------------------------------- interruption + cleanup --
# Ctrl-C used to remove the lock and exit while the country subshells, and the
# `timeout` and `claude` under them, ran on: `timeout` puts itself in its own
# process group, so the terminal's SIGINT never reached it. The orphans then
# appended manifest rows, regenerated the gap files, committed and pushed - and a
# relaunch put a second orchestrator on the same country. Now every country in
# flight is terminated before the lock is released.
TMPD=""; LOCK_HELD=0; HEARTBEAT_PID=""; PAUSE_PID=""; RUNNING_PIDS=""; RUNNING_MAP=""

cleanup () {
  [[ -n "$PAUSE_PID" ]] && kill "$PAUSE_PID" 2>/dev/null
  [[ -n "$HEARTBEAT_PID" ]] && kill "$HEARTBEAT_PID" 2>/dev/null
  [[ -n "$TMPD" && -d "$TMPD" ]] && rm -rf "$TMPD"
  if [[ $LOCK_HELD -eq 1 && "$(cat "$RUNLOCK" 2>/dev/null)" == "$$" ]]; then rm -f "$RUNLOCK"; fi
  return 0
}

# Our own child, not a recycled pid belonging to something else.
own_child () { [[ "$(ps -o ppid= -p "$1" 2>/dev/null | tr -d ' ')" == "$$" ]]; }
descendants () {   # every descendant pid of $1
  local c
  for c in $(pgrep -P "$1" 2>/dev/null); do echo "$c"; descendants "$c"; done
}

stop_countries () {
  local p subs="" all="" alive="" i names="" pair
  for p in $RUNNING_PIDS; do own_child "$p" && subs="$subs $p"; done
  [[ -z "$subs" ]] && return 0
  for pair in $RUNNING_MAP; do
    [[ " $subs " == *" ${pair%%:*} "* ]] && names="$names ${pair#*:}"
  done
  echo "  .. terminating the countries in flight:${names:- ?}"
  # Freeze each country subshell first so it cannot start anything new - or go on
  # to record the country, commit and publish - then terminate what it started.
  # `timeout` passes SIGTERM on to claude and claude's process group.
  kill -STOP $subs 2>/dev/null
  for p in $subs; do all="$all $(descendants "$p")"; done
  all=$(echo $all)
  [[ -n "$all" ]] && kill -TERM $all 2>/dev/null
  kill -KILL $subs 2>/dev/null          # SIGKILL takes a stopped process too
  for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    alive=""
    for p in $all; do kill -0 "$p" 2>/dev/null && alive="$alive $p"; done
    [[ -z "$alive" ]] && break
    sleep 0.5
  done
  if [[ -n "$alive" ]]; then
    echo "  .. still running after 10 s, killing:$alive"
    kill -KILL $alive 2>/dev/null
  fi
  for p in $subs; do wait "$p" 2>/dev/null; done
  RUNNING_PIDS=""
  echo "  .. stopped. They have no manifest row and are re-run on the next launch."
}

on_signal () {   # $1 = signal name, $2 = exit status
  trap '' INT TERM HUP
  echo ""
  echo "!! $1 received - stopping the countries in flight before releasing the lock"
  stop_countries
  exit "$2"
}
trap cleanup EXIT
trap 'on_signal SIGINT 130' INT
trap 'on_signal SIGTERM 143' TERM
trap 'on_signal SIGHUP 129' HUP

# A sleep that a trapped signal interrupts at once (a foreground sleep would
# delay the trap until it ends).
pause () {
  sleep "$1" & PAUSE_PID=$!
  wait "$PAUSE_PID" 2>/dev/null
  PAUSE_PID=""
}

is_live_runner () {
  [[ -n "$1" ]] && kill -0 "$1" 2>/dev/null \
    && ps -p "$1" -o command= 2>/dev/null | grep -q run_all_countries.sh
}

current_cycle () {
  [[ -f "$CYCLE_FILE" ]] || return 0
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("cycle_id") or "")' \
    "$CYCLE_FILE" 2>/dev/null
}

# -------------------------------------------------------------------- scope --
# --only may name the 40 MOSAIC countries and pilot countries listed in
# reference/pipeline_countries.json (currently NPL, BGD). Pilots never enter the
# default queue: they run only when named here. Anything else is refused.
PILOTS_IN_RUN=""; ONLY_ISOS=""
if [[ -n "$ONLY" ]]; then
  resolved=$(python3 - "$ONLY" <<'PY'
import sys
sys.path.insert(0, "py")
import scope
try:
    isos = scope.resolve_isos(sys.argv[1].split(","))
except ValueError as e:
    sys.exit(f"--only: {e}")
# Each country once: a duplicate would queue it twice and, with --parallel > 1,
# run two orchestrators on it at the same time.
isos = list(dict.fromkeys(isos))
print(" ".join(isos))
print(" ".join(i for i in isos if scope.is_pilot(i)))
PY
) || exit 2
  ONLY_ISOS=$(echo "$resolved" | sed -n 1p)
  PILOTS_IN_RUN=$(echo "$resolved" | sed -n 2p)
  [[ -n "$ONLY_ISOS" ]] || { echo "--only: no country given" >&2; exit 2; }
  if [[ -n "$PILOTS_IN_RUN" && "$MODE" != "full" ]]; then
    echo "pilot countries ($PILOTS_IN_RUN) run in --mode full only" >&2; exit 2
  fi
fi

# ---------------------------------------------------------------- preflight --
# Read-only, like everything up to the dry-run exit below. A --dry-run, and a
# second launch refused by the lock, used to rewrite eight gap files and the
# baseline checksums, chmod 70 baselines, freeze a recency-window file and create
# a manifest before they stopped - and a dry run once cleared the STOP file a live
# runner was waiting on. What a real run will change is computed in a temp
# directory and reported instead; the changes themselves happen after the lock.
echo "=== preflight ==="
fail=0
bad ()  { echo "  FAIL $*"; fail=1; }
good () { echo "  ok   $*"; }
note () { echo "  note $*"; }

command -v python3 >/dev/null || { echo "  FAIL python3 not found" >&2; exit 1; }
command -v claude >/dev/null || bad "claude CLI not found on PATH"
TIMEOUT_BIN="$(command -v timeout || command -v gtimeout || true)"
[[ -n "$TIMEOUT_BIN" ]] \
  || bad "GNU timeout not found: install coreutils (macOS: brew install coreutils). Without it every country fails at once (exit 127)."

avail_kb=$(df -Pk . 2>/dev/null | awk 'NR == 2 {print $4}')
if [[ "$avail_kb" =~ ^[0-9]+$ ]]; then
  if (( avail_kb >= MIN_FREE_GB * 1024 * 1024 )); then good "disk: $((avail_kb / 1024 / 1024)) GB free"
  else bad "disk: only $((avail_kb / 1024 / 1024)) GB free; need $MIN_FREE_GB GB (MIN_FREE_GB)"; fi
else
  note "could not read the free disk space"
fi

python3 py/build_country_profiles.py --check >/dev/null 2>&1 \
  && good "country profiles" || bad "country_profiles invalid"
python3 py/validate_quality.py --quiet >/dev/null 2>&1 \
  && good "validation gate" || bad "validate_quality does not pass; the per-agent completion gate will block"
[[ -f templates/template_search_protocol.txt ]] \
  && good "search protocol" || bad "search protocol missing"

TMPD="$(mktemp -d "${TMPDIR:-/tmp}/run_all_countries.XXXXXX")" || { echo "  FAIL mktemp" >&2; exit 1; }
RECENCY_NOW="$TMPD/gaps/effective_surveillance_recency.csv"
if python3 py/analyze_effective_gaps.py --out-dir "$TMPD/gaps" > "$TMPD/gaps.log" 2>&1; then
  good "gap analysis (computed in a temp dir; the shared files are refreshed at start)"
else
  bad "gap analysis failed: $(tail -1 "$TMPD/gaps.log")"
fi

# Pilot countries named in --only: validated only once they have an AI layer
# (Agent 1 creates it on a first run). Gap files go to reference/pilot/.
for p in $PILOTS_IN_RUN; do
  if [[ -f "data/$p/cholera_data_ai.csv" ]]; then
    python3 py/validate_quality.py "$p" --quiet >/dev/null 2>&1 \
      || bad "validate_quality $p does not pass"
  fi
  [[ -f "reference/count_basis/$p.csv" ]] \
    || bad "pilot $p has no reference/count_basis/$p.csv"
  python3 -c "import json,sys; sys.exit(0 if sys.argv[1] in json.load(open('reference/country_profiles.json'))['countries'] else 1)" "$p" \
    || bad "pilot $p has no entry in reference/country_profiles.json"
done

# Under bypassPermissions the deny rules protecting the read-only JHU/WHO
# baselines are not enforced, so they are protected at the filesystem layer
# (protect_baselines.py arm, at start). Arming refuses if a baseline changed
# since its checksum was recorded; the old start re-recorded the checksums every
# time, so such a change was silently accepted and the end-of-run verify passed.
bl_out="$(python3 py/protect_baselines.py verify 2>&1)"; bl_rc=$?
bl_list () { echo "$bl_out" | grep -E '^[[:space:]]+(MODIFIED|MISSING|NEW) ' | head -8 | sed 's/^ */         /'; }
if [[ -n "$NEW_CYCLE" ]]; then
  case $bl_rc in
    0) good "baselines unchanged; the new cycle re-records their checksums" ;;
    1) note "baselines changed since their checksums were recorded; the new cycle accepts them as they are now:"; bl_list ;;
    *) good "baselines: no checksums yet; the new cycle records them" ;;
  esac
else
  case $bl_rc in
    0) good "baselines match their recorded checksums" ;;
    2) good "baselines: no checksums recorded yet (recorded at start)" ;;
    *) bad "baselines changed since their checksums were recorded:"; bl_list
       echo "         If that was deliberate, accept it: python3 py/protect_baselines.py lock,"
       echo "         commit reference/baseline_checksums.json, and launch again." ;;
  esac
fi

if [[ "$MODE" == recency* ]]; then
  if [[ -f "reference/recency_windows_${TAG}.csv" ]]; then
    good "recency windows frozen in reference/recency_windows_${TAG}.csv"
  else
    nwin=$(python3 py/recency_prompt.py --windows --tag "$TAG" --no-freeze --recency "$RECENCY_NOW" 2>/dev/null | wc -l | tr -d ' ')
    [[ "$nwin" -gt 0 ]] && good "recency windows: $nwin to be frozen at start" \
                        || bad "could not compute recency windows"
  fi
fi

# A login that expires mid-run fails every remaining country within seconds.
if [[ $UNATTENDED -eq 1 ]]; then
  login_msg="$(python3 py/runner_checks.py login --min-hours "$LOGIN_MIN_HOURS" 2>&1)" \
    && good "login: $login_msg" || bad "login: $login_msg"
fi

# --publish-progress commits and pushes as it goes: uncommitted hand edits would
# ride along in its commits, and py/publish.py pushes the current branch while
# GitHub Pages deploys from main. --new-cycle needs the cycle it closes committed.
if [[ $PUBLISH -eq 1 || -n "$NEW_CYCLE" ]]; then
  if ! command -v git >/dev/null; then
    bad "git not found"
  else
    tree_args=(); [[ $PUBLISH -eq 1 ]] && tree_args=(--branch main)
    if tree_out="$(python3 py/runner_checks.py tree ${tree_args[@]+"${tree_args[@]}"} 2>&1)"; then
      good "git: clean tree$([[ $PUBLISH -eq 1 ]] && echo " on main")"
    else
      if [[ $PUBLISH -eq 1 ]]; then
        bad "git: --publish-progress needs a clean tree (logs/ aside) on branch main:"
      else
        bad "git: --new-cycle needs a clean tree (logs/ aside), so the cycle it closes is in git history:"
      fi
      echo "$tree_out" | sed 's/^/         /'
      echo "         Commit or discard these first. A run that was interrupted leaves its"
      echo "         in-flight country's partial data uncommitted: review it and commit it."
    fi
  fi
fi

CYCLE=""
if [[ "$MODE" == "full" ]]; then
  cur_cycle="$(current_cycle)"
  if [[ -n "$NEW_CYCLE" ]]; then
    CYCLE="$NEW_CYCLE"
    [[ "$cur_cycle" == "$NEW_CYCLE" ]] \
      && bad "cycle $NEW_CYCLE is already the current cycle ($CYCLE_FILE); to continue it, launch without --new-cycle"
    [[ -e "reference/run_manifest_pre_${NEW_CYCLE}.csv" ]] \
      && bad "reference/run_manifest_pre_${NEW_CYCLE}.csv exists: tag $NEW_CYCLE was used before; pick another"
  else
    CYCLE="$cur_cycle"
    if [[ -f "$CYCLE_FILE" && ! "$CYCLE" =~ $TAG_RE ]]; then
      bad "$CYCLE_FILE has no valid cycle_id"; CYCLE=""
    fi
  fi
fi
# Countries see the cycle through this variable (py/workflow_state.py); set it
# explicitly so a value left in the caller's environment cannot leak in.
export MOSAIC_RUN_CYCLE="$CYCLE"

# One runner at a time: a second one would share the manifest, the country
# directories and the git index. Checked again, atomically, when the lock is taken.
LIVE_RUNNER=""
[[ -f "$RUNLOCK" ]] && is_live_runner "$(cat "$RUNLOCK" 2>/dev/null)" && LIVE_RUNNER="$(cat "$RUNLOCK")"
if [[ -n "$LIVE_RUNNER" ]]; then
  if [[ $DRY -eq 1 ]]; then
    note "another runner is live (pid $LIVE_RUNNER); a real launch would refuse"
  else
    echo "ERROR: another runner is already live (pid $LIVE_RUNNER)." >&2
    echo "       Stop it first (touch STOP), or remove $RUNLOCK if it is stale." >&2
    exit 3
  fi
elif agents_out="$(python3 py/runner_checks.py agents 2>&1)"; then
  good "no agent processes left from an earlier runner"
else
  bad "agent processes are running with no runner - left by a runner that was killed?"
  echo "$agents_out" | sed 's/^/         /'
  echo "         A new run would put a second orchestrator on the same country. Stop them first."
fi

[[ $fail -eq 0 ]] || { echo "preflight failed; not starting"; exit 1; }

if [[ "$PERMISSION_MODE" == "bypassPermissions" ]]; then
  echo ""
  echo "  !! UNATTENDED MODE: all permission prompts are bypassed."
  echo "     JHU/WHO baselines are chmod a-w and checksummed; drift is reported at the end."
fi

# ------------------------------------------------------------------- select --
# Order by staleness, worst first, so the highest-value work lands earliest and
# an aborted run still leaves the most valuable countries done. A country with
# no observation at all is the stalest of all.
ORDER=$(python3 - "$RECENCY_NOW" <<'PY'
import csv, sys
rows = list(csv.DictReader(open(sys.argv[1])))
rows.sort(key=lambda r: -int(r['days_stale']) if r.get('days_stale') else -10**9)
print(' '.join(r['iso_code'] for r in rows))
PY
)
[[ -n "$ONLY" ]] && ORDER="$ONLY_ISOS"
# --first ISO,... (or FIRST env) moves those countries to the head of the queue,
# keeping staleness order for the rest - e.g. finish interrupted countries first.
# Only codes already in ORDER are honoured (so --only still restricts the run and
# unknown or non-MOSAIC codes are ignored), each at most once - a duplicate
# would queue a country twice and, with --parallel > 1, run it concurrently.
if [[ -n "$FIRST" ]]; then
  first_list=""
  for i in $(echo "$FIRST" | tr ',' ' ' | tr '[:lower:]' '[:upper:]'); do
    [[ " $ORDER " == *" $i "* ]] || { echo "  note: --first ignores $i (not in this run's countries)" >&2; continue; }
    [[ " $first_list " == *" $i "* ]] || first_list="$first_list $i"
  done
  rest=""
  for i in $ORDER; do [[ " $first_list " == *" $i "* ]] || rest="$rest $i"; done
  ORDER="${first_list# }$rest"
fi
if [[ -n "$FROM" && " $ORDER " != *" $FROM "* ]]; then
  echo "--from $FROM: not among this run's countries" >&2; exit 2
fi

status_of () {
  [[ -n "$NEW_CYCLE" ]] && return 0      # a new cycle starts from an empty manifest
  [[ -f "$MANIFEST" ]] || return 0
  awk -F, -v i="$1" '$1==i {s=$2} END {print s}' "$MANIFEST"
}

QUEUE=(); started=0
for iso in $ORDER; do
  # --from: skip everything before that country, whatever its status.
  if [[ -n "$FROM" && $started -eq 0 ]]; then
    [[ "$iso" == "$FROM" ]] && started=1 || continue
  fi
  st="$(status_of "$iso")"
  if [[ "$FORCE" -eq 1 ]]; then
    :   # --force (with --only): run the listed countries whatever the manifest says
  elif [[ "$RETRY_FAILED" -eq 1 ]]; then
    [[ "$st" == "failed" || "$st" == "timeout" ]] || continue
  else
    # done_noyield is finished too: every stage ran and found nothing new. Only
    # recency mode used to skip it, so a full run kept re-running such countries.
    [[ "$st" == "done" || "$st" == "done_noyield" ]] && continue
  fi
  QUEUE+=("$iso")
  [[ "$LIMIT" -gt 0 && ${#QUEUE[@]} -ge "$LIMIT" ]] && break
done

echo ""
echo "=== plan ==="
echo "  countries queued : ${#QUEUE[@]}  ->  ${QUEUE[*]:-none}"
echo "  per-country cap  : $((TIMEOUT_SECS/60)) min, $MAX_TURNS turns"
if [[ "$MODE" == "full" ]]; then
  echo "  mode             : full  (run cycle: ${CYCLE:-none recorded - start one with --new-cycle TAG})"
else
  echo "  mode             : $MODE  (tag $TAG, windows reference/recency_windows_${TAG}.csv)"
fi
echo "  concurrency      : $PARALLEL country(ies) at a time"
echo "  permission mode  : $PERMISSION_MODE"
echo "  dashboard        : full rebuild (all figures) after every country"
echo "                     publish to GitHub Pages: $([[ $PUBLISH -eq 1 ]] && echo yes || echo no)"
echo "  logs             : $LOGDIR/"
echo "  manifest         : $MANIFEST   (touch STOP to halt gracefully)"
if [[ -n "$NEW_CYCLE" ]]; then
  nrows=0; [[ -f "$MANIFEST" ]] && nrows=$(( $(wc -l < "$MANIFEST") - 1 ))
  echo "  new cycle        : $NEW_CYCLE (closing: ${cur_cycle:-the unnamed cycle before cycles were recorded})"
  echo "                     archive $MANIFEST ($nrows rows) as reference/run_manifest_pre_${NEW_CYCLE}.csv"
  echo "                     start an empty manifest; record the cycle in $CYCLE_FILE"
  echo "                     re-record the baseline checksums; commit these files locally"
  echo "                     roll each country's workflow_state.json over as it starts"
fi
echo "  at start         : refresh the shared gap files (reference/effective_*, reference/pilot/)"
echo "                     checksum + chmod a-w the baselines$([[ "$MODE" == recency* && ! -f "reference/recency_windows_${TAG}.csv" ]] && echo "; freeze the recency windows")$([[ -f STOP && $STOP_AT_LAUNCH -eq 1 ]] && echo "; clear the leftover STOP file")"

if [[ ${#QUEUE[@]} -eq 0 ]]; then
  echo "nothing to do"
  if [[ "$MODE" == "full" && -z "$ONLY" && $RETRY_FAILED -eq 0 ]]; then
    echo "  Every country is done in $MANIFEST. To run them all again, start a new cycle:"
    echo "  bash run_all_countries.sh --new-cycle TAG --dry-run   (see --help)"
  fi
  exit 0
fi
[[ $DRY -eq 1 ]] && { echo ""; echo "(dry run - nothing executed, nothing changed on disk)"; exit 0; }

# ------------------------------------------------- past here we change things --
# Nothing above this line touches disk state (see preflight).
acquire_runlock () {
  if ( set -o noclobber; echo "$$" > "$RUNLOCK" ) 2>/dev/null; then LOCK_HELD=1; return 0; fi
  is_live_runner "$(cat "$RUNLOCK" 2>/dev/null)" && return 1
  rm -f "$RUNLOCK"                     # stale: its runner is gone
  if ( set -o noclobber; echo "$$" > "$RUNLOCK" ) 2>/dev/null; then LOCK_HELD=1; return 0; fi
  return 1
}
if ! acquire_runlock; then
  echo "ERROR: another runner is already live (pid $(cat "$RUNLOCK" 2>/dev/null))." >&2
  echo "       Stop it first (touch STOP), or remove $RUNLOCK if it is stale." >&2
  exit 3
fi
mkdir -p "$LOGDIR"

# A STOP left over from a previous run would halt this one after one country,
# so it is cleared here - but loudly, and only in a real run that holds the lock.
# (py/run_supervisor.sh never launches while STOP exists, so a STOP seen here
# after a supervisor launch was created since, and is honoured.)
if [[ -f STOP ]]; then
  if [[ $STOP_AT_LAUNCH -eq 1 ]]; then
    echo "  note: clearing a leftover STOP file before starting"
    rm -f STOP
  else
    echo "STOP appeared while the runner was starting - not starting (STOP is left in place)."
    exit 0
  fi
fi

start_new_cycle () {
  local archive="reference/run_manifest_pre_${NEW_CYCLE}.csv" head nrows=0 out
  head="$(git rev-parse HEAD 2>/dev/null || echo unknown)"
  echo ""
  echo "=== new cycle $NEW_CYCLE ==="
  if [[ -f "$MANIFEST" ]]; then
    nrows=$(( $(wc -l < "$MANIFEST") - 1 ))
    mv "$MANIFEST" "$archive" || return 1
    echo "  archived $MANIFEST ($nrows rows) as $archive"
  fi
  echo "$MANIFEST_HEADER" > "$MANIFEST" || return 1
  python3 - "$CYCLE_FILE" "$NEW_CYCLE" "${cur_cycle:-}" "$head" "$archive" <<'PY' || return 1
import json, sys
from datetime import datetime, timezone
path, tag, prev, head, archive = sys.argv[1:6]
with open(path, "w") as fh:
    json.dump({
        "cycle_id": tag,
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "previous_cycle_id": prev or None,
        "previous_manifest": archive,
        "started_from_commit": head,
        "note": ("Written by `bash run_all_countries.sh --new-cycle`. Every full-mode country "
                 "launched in this cycle gets the cycle id in its prompt and in "
                 "MOSAIC_RUN_CYCLE, and its data/{ISO}/workflow_state.json is rolled over "
                 "to the cycle before it starts (the earlier file is kept as "
                 "workflow_state_pre_<cycle>.json). The cycle's countries are recorded in "
                 "reference/run_manifest.csv; the previous cycle's in previous_manifest."),
    }, fh, indent=2)
    fh.write("\n")
PY
  echo "  recorded the cycle in $CYCLE_FILE"
  # The baselines as they are now become the new cycle's reference.
  python3 py/protect_baselines.py lock | sed 's/^/  /' || return 1
  out="$(python3 py/with_lock.py dashboard -- python3 py/publish.py --no-push \
          -m "Start run cycle $NEW_CYCLE: archive the manifest as $archive and reset it" \
          "$MANIFEST" "$archive" "$CYCLE_FILE" reference/baseline_checksums.json 2>&1)"
  echo "  commit: $out"
  case "$out" in
    committed*) return 0 ;;
    *) echo "  !! the cycle start was not committed. Commit $MANIFEST, $archive, $CYCLE_FILE"
       echo "     and reference/baseline_checksums.json yourself, then launch again WITHOUT"
       echo "     --new-cycle (the cycle has started)."
       return 1 ;;
  esac
}
if [[ -n "$NEW_CYCLE" ]]; then
  start_new_cycle || { echo "could not start cycle $NEW_CYCLE; not starting"; exit 1; }
fi

# The shared gap files every agent targets: refresh them now, under the same
# lock as the post-country refreshes, so no reader ever sees a partial set.
if ! python3 py/with_lock.py gaps -- python3 py/analyze_effective_gaps.py >> "$LOGDIR/_dashboard.log" 2>&1; then
  echo "gap analysis failed (see $LOGDIR/_dashboard.log); not starting"; exit 1
fi
if ! python3 py/protect_baselines.py arm > "$LOGDIR/_baselines.log" 2>&1; then
  sed 's/^/  /' "$LOGDIR/_baselines.log"
  echo "could not protect the baselines; not starting"; exit 1
fi
if [[ "$MODE" == recency* ]]; then
  # Freeze each country's window now, before any country's new rows move its
  # latest observation forward. Read-only if the windows file already exists.
  python3 py/recency_prompt.py --windows --tag "$TAG" >/dev/null 2>&1 \
    || { echo "could not freeze the recency windows; not starting"; exit 1; }
  mkdir -p "$STAGE_DIR"
fi
[[ -f "$MANIFEST" ]] || echo "$MANIFEST_HEADER" > "$MANIFEST"

status_of () { awk -F, -v i="$1" '$1==i {s=$2} END {print s}' "$MANIFEST"; }
# Count CSV *records*, not newlines. processing_notes routinely contains
# embedded newlines inside a quoted field, so `wc -l` overcounts badly - ERI
# reported 91 rows for a file holding 19 observations, and every "+N rows"
# delta in the manifest and on the published dashboard was wrong by that much.
csvcount () {
  local f="$1"
  [[ -f "$f" ]] || { echo 0; return; }
  python3 -c "import csv,sys
try:
    with open(sys.argv[1], newline='', encoding='utf-8') as fh:
        print(sum(1 for _ in csv.DictReader(fh)))
except Exception:
    print(0)" "$f"
}
rowcount () { csvcount "data/$1/cholera_data_ai.csv"; }
srccount () { csvcount "data/$1/metadata_ai.csv"; }

# Two ways to stop dispatching: STOP (an operator, or an expired login, which
# needs a human) and the run's own halt file (an exhausted spend limit, which
# py/run_supervisor.sh waits out and relaunches). Neither is deleted mid-run.
HALT_FILE="$LOGDIR/_halt.log"
halt_run () { echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$HALT_FILE"; }
halt_requested () { [[ -f STOP || -f "$HALT_FILE" ]]; }
announce_halt () {
  echo ""
  if [[ -f STOP ]]; then
    echo "STOP file present - dispatching no more countries (STOP is left in place)."
  else
    echo "Run halted ($(tail -n 1 "$HALT_FILE" | cut -d' ' -f3-)) - dispatching no more countries."
  fi
}

# The full-mode prompt: the ISO code first (py/run_status.py and the status page
# find live countries by `claude -p ISO`), then the cycle, which the orchestrator
# needs to tell this cycle's state from an earlier cycle's.
country_prompt () {
  local iso="$1"
  if [[ -z "$CYCLE" ]]; then printf '%s' "$iso"; return; fi
  printf '%s (run cycle %s). ' "$iso" "$CYCLE"
  printf 'This is run cycle %s of the full workflow for %s. ' "$CYCLE" "$iso"
  printf './data/%s/workflow_state.json describes this cycle only: its top-level cycle_id is %s ' "$iso" "$CYCLE"
  printf 'and its "agents" list holds the agents completed in this cycle (an empty list means none yet). '
  printf 'Anything from an earlier cycle - the "previous_cycles" summary, workflow_state_pre_*.json files, '
  printf 'any entry whose cycle_id is not %s - is history: never resume it, never skip or shorten an agent ' "$CYCLE"
  printf 'because an earlier cycle recorded it as complete or saturated, and do not reuse its batch counts, '
  printf 'yields or stopping reasons. Your resume rule applies only to entries of cycle %s; run every agent ' "$CYCLE"
  printf 'this cycle has not completed. py/workflow_state.py stamps cycle_id %s on what it writes ' "$CYCLE"
  printf '(it reads MOSAIC_RUN_CYCLE), so record agent state through it as usual.'
}

# Everything below touches state shared by every country - the dashboard build,
# the gap reference files, the git index - so it runs under a lock. Per-country
# data lives in data/{ISO}/ and needs no lock; this does.
refresh_dashboard () {   # $1 = label for the commit message
  # Always the full build: update_dashboard.sh rebuilds EVERY figure (weekly
  # series, heatmaps, barplot, timelines) and cache-busts their URLs. Built
  # without update_dashboard.sh --publish: that path runs its own git
  # add/commit/push outside py/publish.py's lock, and with several countries in
  # flight it races the per-country data commits and the heartbeat checkpoints.
  # The rebuild and its publish run in ONE hold of the dashboard lock
  # (py/rebuild_dashboard.py), so no other rebuild rewrites the files between
  # this build's validation and its commit. A failed rebuild (or validator
  # failure) publishes the data but not the dashboard, so the live page keeps
  # its last good version.
  if [[ $PUBLISH -eq 1 ]]; then
    python3 py/rebuild_dashboard.py --publish \
      -m "Auto-update dashboard data - {time} (after ${1:-run end})" \
      --failed-message "Auto-update data - {time} (after ${1:-run end}; dashboard rebuild failed)" \
      >> "$LOGDIR/_dashboard.log" 2>&1
  else
    python3 py/rebuild_dashboard.py >> "$LOGDIR/_dashboard.log" 2>&1
  fi
}

# ------------------------------------------------------------------ heartbeat --
# A country takes about four hours, and the dashboard is only rebuilt when one
# finishes, so between completions the published site is frozen and the run is
# indistinguishable from a dead one to anyone watching remotely. The heartbeat
# publishes dashboard/run_status.html every few minutes instead.
# The heartbeat's status page models the 7-agent cycle and the full-run manifest,
# and finds live countries by a `claude -p ISO` command line; a recency prompt
# matches none of that, so it is not started in recency mode.
if [[ $PUBLISH -eq 1 && "$MODE" == "full" ]]; then
  HEARTBEAT_PUBLISH=1 nohup bash py/run_heartbeat.sh 600 >/dev/null 2>&1 &
  HEARTBEAT_PID=$!
  echo "  heartbeat       : pid $HEARTBEAT_PID -> dashboard/run_status.html (every 10 min)"
fi

# -------------------------------------------------------------------- execute --
# One country per OS process, up to $PARALLEL at a time. Process isolation is
# what makes this safe: each country's agents write only to data/{ISO}/, and the
# OS reclaims everything when the process exits, so memory cannot accumulate
# across the run. Measured footprint is ~460 MB per country after four hours,
# and the work is network-bound (~2% CPU), so the limit is politeness to the
# upstream sources rather than this machine.
#
# What is NOT safe in parallel, and is therefore serialised or owned by this
# script alone: the dashboard build, the gap reference files, the git index.

run_country () {
  local iso="$1" idx="$2"
  local rb sb log t0 started_at marker attempt st code agents_ran k f t1 ra sa tail_txt stage ag sentinel
  local paths

  rb=$(rowcount "$iso"); sb=$(srccount "$iso")
  log="$LOGDIR/${iso}.log"
  t0=$(date +%s); started_at="$(date '+%Y-%m-%d %H:%M:%S')"
  # Reference file for the completeness check below. BSD find cannot parse
  # `-newermt @<epoch>` - it fails, the error was swallowed by 2>/dev/null, and
  # every country was therefore scored 0/7 and retried MAX_ATTEMPTS times no
  # matter how well it had gone. A marker file plus bash's own -nt needs no
  # find at all.
  marker="$LOGDIR/.mark_${iso}"; : > "$marker"
  echo "  >> [$idx/${#QUEUE[@]}] $iso starting $(date '+%H:%M:%S')  (rows=$rb sources=$sb)"

  # A country of a named cycle starts from that cycle's state. A no-op on a
  # retry or a later launch in the same cycle, which resume as before.
  if [[ "$MODE" == "full" && -n "$CYCLE" ]]; then
    python3 py/workflow_state.py begin-cycle "$iso" "$CYCLE" >> "$log" 2>&1 \
      || echo "  !! $iso: could not roll workflow_state.json over to cycle $CYCLE (see $log)"
  fi

  # Retry loop. An orchestrator that dies part-way leaves its work on disk and
  # records it in workflow_state.json, so a retry resumes rather than restarting
  # from zero. The aim is that every country completes, however many passes it
  # takes.
  attempt=0; st="unrun"; code=0; agents_ran=0
  while (( attempt < MAX_ATTEMPTS )); do
    attempt=$((attempt+1))
    [[ $attempt -gt 1 ]] && echo "  .. $iso retry $attempt/$MAX_ATTEMPTS ($st) $(date '+%H:%M:%S')"

    if [[ "$MODE" == "full" ]]; then
      "$TIMEOUT_BIN" "$TIMEOUT_SECS" claude -p "$(country_prompt "$iso")" \
          --agent workflow-orchestrator \
          --model claude-opus-5-5 \
          --effort max \
          --permission-mode "$PERMISSION_MODE" \
          --max-turns "$MAX_TURNS" \
          >> "$log" 2>&1 </dev/null
      code=$?
    else
      # Two stages, each its own process. A stage counts as complete only when
      # its process EXITED 0 - recorded as a sentinel in gitignored cache/. The
      # first version treated "its log exists" as complete, but agents create
      # the log at START: on 2026-11-16 eight collectors died mid-batch when the
      # laptop slept, and every retry skipped straight to the audit, so most of
      # the active-outbreak countries were marked done with collection cut short.
      # An interrupted collector is re-run and resumes from its own log.
      code=0
      for stage in $STAGES; do
        case $stage in
          collect)   ag=cholera-baseline-collector; f="data/$iso/search_log_recency_${TAG}_agent1.txt" ;;
          audit)     ag=cholera-quality-auditor;    f="data/$iso/search_log_recency_${TAG}_agent7.txt" ;;
          rwcollect) ag=cholera-baseline-collector; f="data/$iso/search_log_recency_${TAG}_rw.txt" ;;
          rwaudit)   ag=cholera-quality-auditor;    f="data/$iso/search_log_recency_${TAG}_rwaudit.txt" ;;
        esac
        sentinel="$STAGE_DIR/${iso}.${stage}.done"
        [[ -f "$sentinel" ]] && continue
        echo "=== $(date '+%Y-%m-%d %H:%M:%S') recency $TAG $iso stage $stage ($ag) attempt $attempt ===" >> "$log"
        "$TIMEOUT_BIN" "$TIMEOUT_SECS" claude -p "$(python3 py/recency_prompt.py "$iso" "$stage" --tag "$TAG")" \
            --agent "$ag" \
            --model claude-opus-5-5 \
            --effort max \
            --permission-mode "$PERMISSION_MODE" \
            --max-turns "$MAX_TURNS" \
            >> "$log" 2>&1 </dev/null
        code=$?
        [[ $code -ne 0 ]] && break
        # Exit 0 is not enough either: on 2026-11-16 SLE's audit died on
        # "API Error: Can't reach the API server" and claude -p still exited 0.
        # Require the agent's own completion line as well.
        if ! grep -qx "RECENCY-STAGE-COMPLETE $TAG $stage $iso" "$f" 2>/dev/null; then
          code=75; echo "  .. $iso $stage exited without its completion line - will retry" ; break
        fi
        date '+%Y-%m-%d %H:%M:%S' > "$sentinel"
      done
    fi

    case $code in
      0)   st="done" ;;
      124) st="timeout" ;;
      *)   st="failed" ;;
    esac

    # Count the seven canonical logs rewritten during this country's window.
    # Legacy renames (search_log_agent_N_legacy_*.txt) keep their old mtime and
    # are correctly ignored, and matching exact names means seven distinct
    # agents must each have run - not simply seven files of any kind.
    agents_ran=0
    if [[ "$MODE" == "full" ]]; then
      for k in 1 2 3 4 5 6 7; do
        f="data/$iso/search_log_agent_${k}.txt"
        [[ -f "$f" && "$f" -nt "$marker" ]] && agents_ran=$((agents_ran+1))
      done
    else
      for stage in $STAGES; do
        [[ -f "$STAGE_DIR/${iso}.${stage}.done" ]] && agents_ran=$((agents_ran+1))
      done
    fi
    [[ "$st" == "done" && "$agents_ran" -ge "$NEED_LOGS" ]] && break

    # The attempt did not succeed. If the account is the cause, a retry cannot
    # fix it, and every remaining country would fail the same way within seconds:
    # on 2026-09-20 an exhausted spend limit "failed" 36 countries in under two
    # minutes; on 2026-11-22 an expired login failed Nepal's run. Stop the run.
    #
    # Match only the CLI's own refusal lines, in the last lines of the log, and
    # only after an unsuccessful attempt. The looser "spend limit anywhere in the
    # last 8 KB" test fired on RWA on 2026-09-28: its finished report said the
    # *previous* run "hit the spend limit", so a completed country was recorded
    # as blocked and the run halted itself.
    tail_txt="$(grep -v '^[[:space:]]*$' "$log" 2>/dev/null | tail -n 5)"
    if [[ $code -ne 0 ]] && grep -qiE "$AUTH_RE" <<<"$tail_txt"; then
      st="blocked_auth"
      echo "  !! $iso BLOCKED: the Claude login expired or was refused - halting the run (touched STOP)."
      echo "     Renew it (claude auth login; or claude setup-token and export CLAUDE_CODE_OAUTH_TOKEN),"
      echo "     remove STOP and launch again. Countries already done are skipped."
      halt_run "$iso blocked_auth"
      touch STOP
      break
    fi
    if grep -qiE "$SPEND_RE" <<<"$tail_txt"; then
      st="blocked_spend_limit"
      echo "  !! $iso BLOCKED: account spend limit reached - halting the run."
      echo "     Countries already marked done are skipped when you restart;"
      echo "     everything else is picked up where it left off."
      halt_run "$iso blocked_spend_limit"
      break
    fi
    halt_requested && break
  done

  t1=$(date +%s); ra=$(rowcount "$iso"); sa=$(srccount "$iso")
  # A clean exit is not evidence the workflow ran. Classify on how many of the
  # seven agent logs were actually written during this country's run window.
  if [[ "$st" == "done" ]]; then
    if [[ "$agents_ran" -lt "$NEED_LOGS" ]]; then
      st="incomplete_${agents_ran}of${NEED_LOGS}"
    elif [[ "$ra" -eq "$rb" && "$sa" -eq "$sb" ]]; then
      st="done_noyield"
    fi
  fi

  # One short line via O_APPEND is atomic, so parallel children cannot interleave
  # half-rows into the manifest.
  printf '%s,%s,%s,%s,%s,%s,%s,%s,%s,%s\n' \
    "$iso" "$st" "$started_at" "$(date '+%Y-%m-%d %H:%M:%S')" \
    "$rb" "$ra" "$sb" "$sa" "$code" "$log" >> "$MANIFEST"

  echo "  << $iso  $st  attempts ${attempt}  agents ${agents_ran}/${NEED_LOGS}  rows ${rb}->${ra} (+$((ra-rb)))  sources ${sb}->${sa} (+$((sa-sb)))  $(( (t1-t0)/60 ))min"
  python3 py/validate_quality.py "$iso" --quiet >/dev/null 2>&1 \
    || echo "  !! $iso does not pass validation after its run"

  # Shared reference files: regenerate once this country is finished, serialised
  # so a parallel sibling never reads them mid-rebuild.
  python3 py/with_lock.py gaps -- python3 py/analyze_effective_gaps.py \
    >> "$LOGDIR/_dashboard.log" 2>&1
  # Pilot countries are not in the dashboard build (40 countries only), so
  # rebuild their weekly series here; figures go to figures/pilot/{ISO}/.
  paths="data/$iso/ reference/"
  if [[ " $PILOTS_IN_RUN " == *" $iso "* ]]; then
    python3 py/build_weekly_timeseries.py --iso "$iso" >> "$LOGDIR/_dashboard.log" 2>&1 \
      || echo "  !! $iso pilot weekly build failed (see $LOGDIR/_dashboard.log)"
    paths="$paths figures/pilot/$iso/"
  fi

  # The country's own data. --publish-progress used to push only dashboard/ and
  # the manifest, leaving data/{ISO}/ - the actual product, and the
  # workflow_state.json a retry resumes from - uncommitted on whichever machine
  # ran it. Commit it the moment the country ends, whatever its status - under
  # the dashboard lock, because a rebuild rewrites data/{ISO}/'s weekly series
  # and reference/subnational/'s build summaries in place, and a commit taken
  # mid-rebuild would catch them half written.
  if [[ $PUBLISH -eq 1 ]]; then
    # shellcheck disable=SC2086  # $paths is a list of paths without spaces
    echo "  .. $iso data: $(python3 py/with_lock.py dashboard -- python3 py/publish.py $paths \
      -m "Country data: $iso $([[ "$MODE" == recency* ]] && echo "$MODE $TAG ")$st (+$((ra-rb)) rows, +$((sa-sb)) sources) - $(date '+%Y-%m-%d %H:%M:%S')")"
  fi

  echo "$iso" >> "$LOGDIR/.completed"
  # When the account is blocked every country in flight ends within seconds;
  # rebuilding the dashboard after each is wasted work. The wrap rebuilds once.
  case "$st" in
    blocked_*) ;;
    *) refresh_dashboard "$iso" ;;
  esac
}

# Wait until fewer than $PARALLEL countries are in flight. Written with a plain
# string rather than an array because macOS ships bash 3.2, where expanding an
# empty array under `set -u` is an error.
wait_for_slot () {
  local alive p cnt
  while true; do
    alive=""; cnt=0
    for p in $RUNNING_PIDS; do
      if kill -0 "$p" 2>/dev/null; then alive="$alive $p"; cnt=$((cnt+1)); fi
    done
    RUNNING_PIDS="$alive"
    (( cnt < PARALLEL )) && return 0
    pause 15
  done
}

run_start=$(date +%s); n=0
: > "$LOGDIR/.completed"
for iso in "${QUEUE[@]}"; do
  if halt_requested; then announce_halt; break; fi
  wait_for_slot
  # A slot can take hours to free up; STOP may have been touched meanwhile, and
  # a country dispatched now would run for hours after the operator asked to stop.
  if halt_requested; then announce_halt; break; fi
  n=$((n+1))
  run_country "$iso" "$n" &
  RUNNING_PIDS="$RUNNING_PIDS $!"
  RUNNING_MAP="$RUNNING_MAP $!:$iso"
  pause 5   # stagger starts so four orchestrators do not hit the API in lockstep
done

# Wait on the country jobs specifically. A bare `wait` would also wait on the
# heartbeat, which does not exit until this script does - a deadlock.
for p in $RUNNING_PIDS; do wait "$p" 2>/dev/null; done
RUNNING_PIDS=""

# --------------------------------------------------------------------- wrap --
echo ""
echo "=== run complete in $(( ($(date +%s)-run_start)/60 )) min ==="
# Regenerate the gap files before the final rebuild, so its publish carries them
# and the run leaves a clean tree behind for the next --publish-progress launch.
python3 py/with_lock.py gaps -- python3 py/analyze_effective_gaps.py 2>&1 | tail -5
refresh_dashboard "run end"
echo ""
echo "--- baseline integrity ---"
python3 py/protect_baselines.py verify
echo ""
awk -F, 'NR>1 {c[$2]++} END {for (k in c) printf "  %-18s %d\n", k, c[k]}' "$MANIFEST"
echo ""
MANIFEST="$MANIFEST" ONLY="$ONLY_ISOS" python3 - <<'PYEOF'
import csv, os, sys
sys.path.insert(0, 'py')
import scope
mosaic = set(scope.mosaic_isos())
# A --only run is complete when ITS countries are, not all 40 (the 2026-11-17
# ReliefWeb top-up of 16 reported "NOT YET COMPLETE (24/40)" for the rest).
# Pilot countries count only when named; intersecting --only NPL with the 40
# alone gave an empty set and reported the run trivially complete.
if os.environ.get('ONLY'):
    named = {c.strip().upper() for c in os.environ['ONLY'].split() if c.strip()}
    mosaic = (mosaic | set(scope.pilot_isos())) & named
last = {}
for r in csv.DictReader(open(os.environ['MANIFEST'])):
    last[r['iso']] = r['status']
incomplete = sorted(i for i in mosaic if last.get(i) not in ('done', 'done_noyield'))
spend = sorted(i for i in mosaic if last.get(i) == 'blocked_spend_limit')
auth = sorted(i for i in mosaic if last.get(i) == 'blocked_auth')
if spend:
    print(f"BLOCKED BY SPEND LIMIT ({len(spend)}): {' '.join(spend)}")
    print("These did not run and did not fail. They resume on the next launch.")
if auth:
    print(f"BLOCKED BY LOGIN ({len(auth)}): {' '.join(auth)}")
    print("Renew the login (claude auth login, or claude setup-token and export")
    print("CLAUDE_CODE_OAUTH_TOKEN), remove STOP, and launch again.")
if incomplete:
    print(f"NOT YET COMPLETE ({len(incomplete)}/{len(mosaic)}): {' '.join(incomplete)}")
    print("Re-run the same command to continue;")
    print("countries already marked done are skipped.")
else:
    print(f"ALL {len(mosaic)} COUNTRIES IN THIS RUN COMPLETE.")
PYEOF
echo ""
python3 py/validate_quality.py --quiet 2>&1 | sed -n '2,4p'
[[ -f STOP ]] && { echo ""; echo "STOP is still in place: py/run_supervisor.sh will not relaunch; a manual launch clears it."; }
if [[ $PUBLISH -eq 1 ]]; then
  echo ""; echo "Dashboard published to GitHub Pages."
else
  echo ""; echo "Dashboard updated locally only. To publish: bash update_dashboard.sh --publish"
fi
exit 0
