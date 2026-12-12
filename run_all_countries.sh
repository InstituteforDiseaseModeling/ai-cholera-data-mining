#!/usr/bin/env bash
#
# Sequential, resumable, unattended re-run of the 7-agent cholera workflow
# across the 40 MOSAIC framework countries. Pilot countries listed in
# reference/pipeline_countries.json (currently NPL, BGD) run only when named with
# --only; they are never in the default queue.
#
# ONE OS PROCESS PER COUNTRY. This is the whole point of the design: running all
# 40 inside a single session exhausted memory and crashed. A separate `claude -p`
# per country means the OS reclaims everything on exit, so memory cannot
# accumulate across the run.
#
# Usage:
#   bash run_all_countries.sh --dry-run              # show the plan, run nothing
#   bash run_all_countries.sh --limit 1              # pilot: stalest country only
#   bash run_all_countries.sh --unattended           # full run, permissions lifted
#   bash run_all_countries.sh --unattended --publish-progress
#   bash run_all_countries.sh --from KEN             # resume at a country
#   bash run_all_countries.sh --only ETH,KEN         # specific countries
#   bash run_all_countries.sh --first RWA,AGO        # these first, then the rest
#   bash run_all_countries.sh --retry-failed         # re-attempt failures only
#   bash run_all_countries.sh --mode recency --tag 20261116 --only KEN,ZMB --force
#                                                    # re-run listed countries even if marked done
#   bash run_all_countries.sh --mode recency --tag 20261116 --unattended
#                                                    # recency-only pass (see below)
#
# --mode recency: bring every country up to the present without the full 7-agent
# workflow. Each country gets a fixed window, from the day after its latest
# observation to the pass date (frozen in reference/recency_windows_<tag>.csv),
# and two stages: cholera-baseline-collector scoped to that window, then
# cholera-quality-auditor scoped to the rows it wrote (tagged [RECENCY-<tag>]).
# Prompts come from py/recency_prompt.py. State goes to its own manifest,
# reference/run_manifest_recency_<tag>.csv, so the full-run manifest is untouched.
#
# State lives in reference/run_manifest.csv and survives interruption: a country
# marked `done` is skipped on the next invocation, so Ctrl-C and restart is safe.
# To stop gracefully mid-run, `touch STOP` - the current country finishes and the
# run ends cleanly rather than being killed part-way through a country.
#
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

RUNLOCK="reference/.runner.pid"

MANIFEST="reference/run_manifest.csv"
MODE="${MODE:-full}"                       # full | recency
TAG="${TAG:-$(date +%Y%m%d)}"              # recency pass tag
STAMP="$(date +%Y%m%d-%H%M%S)"
LOGDIR="logs/run_${STAMP}"
TIMEOUT_SECS=${TIMEOUT_SECS:-172800}       # 48h: hang detector only, not a budget
MAX_ATTEMPTS=${MAX_ATTEMPTS:-3}            # retries before moving on
PERMISSION_MODE="acceptEdits"
MAX_TURNS=${MAX_TURNS:-600}
DASH_EVERY=${DASH_EVERY:-1}                # retained for CLI compat; every refresh is now a full rebuild
PARALLEL=${PARALLEL:-1}                    # countries running concurrently
DRY=0; LIMIT=0; FROM=""; ONLY=""; FIRST="${FIRST:-}"; RETRY_FAILED=0; PUBLISH=0; FORCE=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)         DRY=1 ;;
    --limit)           LIMIT="$2"; shift ;;
    --from)            FROM="$2"; shift ;;
    --only)            ONLY="$2"; shift ;;
    --first)           FIRST="$2"; shift ;;
    --retry-failed)    RETRY_FAILED=1 ;;
    --force)           FORCE=1 ;;
    --timeout)         TIMEOUT_SECS="$2"; shift ;;
    --parallel)        PARALLEL="$2"; shift ;;
    --permission-mode) PERMISSION_MODE="$2"; shift ;;
    --unattended)      PERMISSION_MODE="bypassPermissions" ;;
    --publish-progress) PUBLISH=1 ;;
    --dash-every)      DASH_EVERY="$2"; shift ;;
    --mode)            MODE="$2"; shift ;;
    --tag)             TAG="$2"; shift ;;
    -h|--help)         sed -n '2,32p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

command -v claude >/dev/null || { echo "claude CLI not found" >&2; exit 1; }
case "$MODE" in
  full)    NEED_LOGS=7 ;;
  recency) NEED_LOGS=2; MANIFEST="reference/run_manifest_recency_${TAG}.csv"; STAGES="collect audit"
           STAGE_DIR="cache/recency_state/${TAG}"; mkdir -p "$STAGE_DIR" ;;
  # ReliefWeb-only top-up of an existing recency pass: same TAG, same frozen
  # windows, its own stages, logs, row tag ([RECENCY-<tag>-RW]) and manifest.
  recency-rw) NEED_LOGS=2; MANIFEST="reference/run_manifest_recency_${TAG}_rw.csv"; STAGES="rwcollect rwaudit"
           STAGE_DIR="cache/recency_state/${TAG}"; mkdir -p "$STAGE_DIR" ;;
  *) echo "unknown --mode: $MODE (full|recency|recency-rw)" >&2; exit 2 ;;
esac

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
mkdir -p reference

# -------------------------------------------------------------------- scope --
# --only may name the 40 MOSAIC countries and pilot countries listed in
# reference/pipeline_countries.json (currently NPL, BGD). Pilots never enter the
# default queue: they run only when named here. Anything else is refused.
PILOTS_IN_RUN=""
if [[ -n "$ONLY" ]]; then
  PILOTS_IN_RUN=$(python3 - "$ONLY" <<'PY'
import sys
sys.path.insert(0, "py")
import scope
try:
    isos = scope.resolve_isos(sys.argv[1].split(","))
except ValueError as e:
    sys.exit(f"--only: {e}")
print(" ".join(i for i in isos if scope.is_pilot(i)))
PY
) || exit 2
  if [[ -n "$PILOTS_IN_RUN" && "$MODE" != "full" ]]; then
    echo "pilot countries ($PILOTS_IN_RUN) run in --mode full only" >&2; exit 2
  fi
fi

# ---------------------------------------------------------------- preflight --
echo "=== preflight ==="
fail=0
python3 py/build_country_profiles.py --check >/dev/null 2>&1 \
  || { echo "  FAIL country_profiles invalid"; fail=1; }
python3 py/validate_quality.py --quiet >/dev/null 2>&1 \
  || { echo "  FAIL validate_quality does not pass; the per-agent completion gate will block"; fail=1; }
[[ -f templates/template_search_protocol.txt ]] \
  || { echo "  FAIL search protocol missing"; fail=1; }
python3 py/analyze_effective_gaps.py >/dev/null 2>&1 \
  || { echo "  FAIL gap analysis failed"; fail=1; }
# Pilot countries named in --only: validated only once they have an AI layer
# (Agent 1 creates it on a first run). Gap files go to reference/pilot/.
for p in $PILOTS_IN_RUN; do
  if [[ -f "data/$p/cholera_data_ai.csv" ]]; then
    python3 py/validate_quality.py "$p" --quiet >/dev/null 2>&1 \
      || { echo "  FAIL validate_quality $p does not pass"; fail=1; }
  fi
  [[ -f "reference/count_basis/$p.csv" ]] \
    || { echo "  FAIL pilot $p has no reference/count_basis/$p.csv"; fail=1; }
  python3 -c "import json,sys; sys.exit(0 if sys.argv[1] in json.load(open('reference/country_profiles.json'))['countries'] else 1)" "$p" \
    || { echo "  FAIL pilot $p has no entry in reference/country_profiles.json"; fail=1; }
done

# Under bypassPermissions the deny rules protecting the read-only JHU/WHO
# baselines are not enforced, so protect them at the filesystem layer instead.
python3 py/protect_baselines.py lock >/dev/null 2>&1 \
  || { echo "  FAIL could not lock baselines"; fail=1; }

if [[ "$MODE" == recency* ]]; then
  # Freeze each country's window now, before any country's new rows move its
  # latest observation forward. Read-only if the windows file already exists.
  python3 py/recency_prompt.py --windows --tag "$TAG" >/dev/null 2>&1 \
    || { echo "  FAIL could not compute recency windows"; fail=1; }
fi

[[ $fail -eq 0 ]] && echo "  ok: profiles, validation gate, protocol, gap analysis, baselines locked" \
                  || { echo "preflight failed; not starting"; exit 1; }

if [[ "$PERMISSION_MODE" == "bypassPermissions" ]]; then
  echo ""
  echo "  !! UNATTENDED MODE: all permission prompts are bypassed."
  echo "     JHU/WHO baselines are chmod a-w and checksummed; drift is reported at the end."
fi

# Order by staleness, worst first, so the highest-value work lands earliest and
# an aborted run still leaves the most valuable countries done.
ORDER=$(python3 - <<'PY'
import csv
rows = [r for r in csv.DictReader(open('reference/effective_surveillance_recency.csv'))
        if r.get('days_stale')]
rows.sort(key=lambda r: -int(r['days_stale']))
print(' '.join(r['iso_code'] for r in rows))
PY
)
[[ -n "$ONLY" ]] && ORDER=$(echo "$ONLY" | tr ',' ' ' | tr '[:lower:]' '[:upper:]')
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

# ----------------------------------------------------------------- manifest --
if [[ ! -f "$MANIFEST" ]]; then
  echo "iso,status,started,finished,rows_before,rows_after,sources_before,sources_after,exit_code,log" > "$MANIFEST"
fi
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

# Everything below touches state shared by every country - the dashboard build,
# the gap reference files, the git index - so it runs under a lock. Per-country
# data lives in data/{ISO}/ and needs no lock; this does.
refresh_dashboard () {   # $1 = "light" | "full" (both now rebuild everything), $2 = label
  # Always the full build: update_dashboard.sh rebuilds EVERY figure (weekly
  # series, heatmaps, barplot, timelines) and cache-busts their URLs. The old
  # "light" path ran only update_dashboard_data.py and published dashboard/
  # without figures/dashboard/, so the live page showed fresh data beside stale
  # figures. Built without update_dashboard.sh --publish: that path runs its own
  # git add/commit/push outside py/publish.py's lock, and with several countries
  # in flight it races the per-country data commits and the heartbeat checkpoints.
  # The rebuild and its publish run in ONE hold of the dashboard lock
  # (py/rebuild_dashboard.py), so no other rebuild rewrites the files between
  # this build's validation and its commit. A failed rebuild (or validator
  # failure) publishes the data but not the dashboard, so the live page keeps
  # its last good version.
  if [[ $PUBLISH -eq 1 ]]; then
    python3 py/rebuild_dashboard.py --publish \
      -m "Auto-update dashboard data - {time} (after ${2:-run end})" \
      --failed-message "Auto-update data - {time} (after ${2:-run end}; dashboard rebuild failed)" \
      >> "$LOGDIR/_dashboard.log" 2>&1
  else
    python3 py/rebuild_dashboard.py >> "$LOGDIR/_dashboard.log" 2>&1
  fi
}

# ------------------------------------------------------------------- select --
QUEUE=(); started=0
for iso in $ORDER; do
  st="$(status_of "$iso")"
  if [[ "$FORCE" -eq 1 && -n "$ONLY" ]]; then
    :   # --force with --only: run the listed countries whatever the manifest says
  elif [[ "$RETRY_FAILED" -eq 1 ]]; then
    [[ "$st" == "failed" || "$st" == "timeout" ]] || continue
  else
    [[ "$st" == "done" ]] && continue
    # A recency window can be genuinely quiet; a country that ran both stages
    # and found nothing new is finished, not owed a retry.
    [[ "$MODE" == recency* && "$st" == "done_noyield" ]] && continue
  fi
  if [[ -n "$FROM" && $started -eq 0 ]]; then
    [[ "$iso" == "$FROM" ]] && started=1 || continue
  fi
  QUEUE+=("$iso")
  [[ "$LIMIT" -gt 0 && ${#QUEUE[@]} -ge "$LIMIT" ]] && break
done

echo ""
echo "=== plan ==="
echo "  countries queued : ${#QUEUE[@]}  ->  ${QUEUE[*]:-none}"
echo "  per-country cap  : $((TIMEOUT_SECS/60)) min, $MAX_TURNS turns"
echo "  mode             : $MODE$([[ "$MODE" == recency* ]] && echo "  (tag $TAG, windows reference/recency_windows_${TAG}.csv)")"
echo "  concurrency      : $PARALLEL country(ies) at a time"
echo "  permission mode  : $PERMISSION_MODE"
echo "  dashboard        : full rebuild (all figures) after every country"
echo "                     publish to GitHub Pages: $([[ $PUBLISH -eq 1 ]] && echo yes || echo no)"
echo "  logs             : $LOGDIR/"
echo "  manifest         : $MANIFEST   (touch STOP to halt gracefully)"

[[ ${#QUEUE[@]} -eq 0 ]] && { echo "nothing to do"; exit 0; }
[[ $DRY -eq 1 ]] && { echo ""; echo "(dry run - nothing executed, nothing changed)"; exit 0; }

# ------------------------------------------------- past here we change things --
# Nothing above this line may touch disk state. A --dry-run once cleared the
# STOP file at startup and so disarmed a graceful halt that a live runner was
# waiting on: that runner rolled straight into the next country instead of
# stopping for its scheduled replacement.
mkdir -p "$LOGDIR"

# One runner at a time. Nothing in this script is safe to run concurrently with
# itself: two instances share the manifest, the country directories and the git
# index, and agents from different sessions overwrite each other's rows.
if [[ -f "$RUNLOCK" ]]; then
  other="$(cat "$RUNLOCK" 2>/dev/null || true)"
  if [[ -n "$other" ]] && kill -0 "$other" 2>/dev/null \
     && ps -p "$other" -o command= 2>/dev/null | grep -q run_all_countries.sh; then
    echo "ERROR: another runner is already live (pid $other)." >&2
    echo "       Stop it first (touch STOP) or remove $RUNLOCK if it is stale." >&2
    exit 3
  fi
fi
echo $$ > "$RUNLOCK"
trap 'rm -f "$RUNLOCK"' EXIT

# A STOP left over from a previous run would halt this one after one country,
# so it is cleared here - but loudly, and only in a real run.
if [[ -f STOP ]]; then
  echo "  note: clearing a leftover STOP file before starting"
  rm -f STOP
fi

# ------------------------------------------------------------------ heartbeat --
# A country takes about four hours, and the dashboard is only rebuilt when one
# finishes, so between completions the published site is frozen and the run is
# indistinguishable from a dead one to anyone watching remotely. The heartbeat
# publishes dashboard/run_status.html every few minutes instead.
HEARTBEAT_PID=""
# The heartbeat's status page models the 7-agent cycle and the full-run manifest,
# and finds live countries by a `claude -p ISO` command line; a recency prompt
# matches none of that, so it is not started in recency mode.
if [[ $PUBLISH -eq 1 && "$MODE" == "full" ]]; then
  HEARTBEAT_PUBLISH=1 nohup bash py/run_heartbeat.sh 600 >/dev/null 2>&1 &
  HEARTBEAT_PID=$!
  echo "  heartbeat       : pid $HEARTBEAT_PID -> dashboard/run_status.html (every 10 min)"
fi
trap '[[ -n "$HEARTBEAT_PID" ]] && kill "$HEARTBEAT_PID" 2>/dev/null; rm -f "$RUNLOCK"' EXIT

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
  local rb sb log t0 started_at marker attempt st code agents_ran k f t1 ra sa cnt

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

  # Retry loop. An orchestrator that dies part-way leaves its work on disk and
  # records it in workflow_state.json, so a retry resumes rather than restarting
  # from zero. The aim is that every country completes, however many passes it
  # takes.
  attempt=0; st="unrun"
  while (( attempt < MAX_ATTEMPTS )); do
    attempt=$((attempt+1))
    [[ $attempt -gt 1 ]] && echo "  .. $iso retry $attempt/$MAX_ATTEMPTS ($st) $(date '+%H:%M:%S')"

    if [[ "$MODE" == "full" ]]; then
      timeout "$TIMEOUT_SECS" claude -p "$iso" \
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
        timeout "$TIMEOUT_SECS" claude -p "$(python3 py/recency_prompt.py "$iso" "$stage" --tag "$TAG")" \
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

    # An exhausted account spend limit is not a country failure, and retrying
    # cannot fix it. Left undetected it is worse than useless: on 2026-09-20 the
    # limit was reached at 02:33 and the runner burned through the remaining 36
    # countries in under two minutes, recording every one of them as `failed`
    # when none had run at all. Stop the whole run and say so.
    #
    # Match only the CLI's own refusal line, and only on a non-zero exit. The
    # looser "spend limit anywhere in the last 8 KB" test fired on RWA on
    # 2026-09-28: its finished report (exit 0) said the *previous* run "hit the
    # spend limit", so a completed country was recorded as blocked and the run
    # halted itself.
    if [[ $code -ne 0 ]] && grep -v '^[[:space:]]*$' "$log" 2>/dev/null | tail -n 5 \
         | grep -qiE "^You've hit your .*limit|limit resets [A-Za-z0-9]|upgrade to increase your usage"; then
      st="blocked_spend_limit"
      echo "  !! $iso BLOCKED: account spend limit reached - halting the run."
      echo "     Countries already marked done are skipped when you restart;"
      echo "     everything else is picked up where it left off."
      touch STOP
      break
    fi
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
    [[ -f STOP ]] && break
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
  if [[ " $PILOTS_IN_RUN " == *" $iso "* ]]; then
    python py/build_weekly_timeseries.py --iso "$iso" >> "$LOGDIR/_dashboard.log" 2>&1 \
      || echo "  !! $iso pilot weekly build failed (see $LOGDIR/_dashboard.log)"
  fi

  # The country's own data. --publish-progress used to push only dashboard/ and
  # the manifest, leaving data/{ISO}/ - the actual product, and the
  # workflow_state.json a retry resumes from - uncommitted on whichever machine
  # ran it. Commit it the moment the country ends, whatever its status - under
  # the dashboard lock, because a rebuild rewrites data/{ISO}/'s weekly series
  # and reference/subnational/'s build summaries in place, and a commit taken
  # mid-rebuild would catch them half written.
  if [[ $PUBLISH -eq 1 ]]; then
    echo "  .. $iso data: $(python3 py/with_lock.py dashboard -- python3 py/publish.py "data/$iso/" reference/ \
      -m "Country data: $iso $([[ "$MODE" == recency* ]] && echo "$MODE $TAG ")$st (+$((ra-rb)) rows, +$((sa-sb)) sources) - $(date '+%Y-%m-%d %H:%M:%S')")"
  fi

  echo "$iso" >> "$LOGDIR/.completed"
  cnt=$(wc -l < "$LOGDIR/.completed" | tr -d ' ')
  if (( cnt % DASH_EVERY == 0 )); then refresh_dashboard full "$iso"; else refresh_dashboard light "$iso"; fi
}

# Wait until fewer than $PARALLEL countries are in flight. Written with a plain
# string rather than an array because macOS ships bash 3.2, where expanding an
# empty array under `set -u` is an error.
RUNNING_PIDS=""
wait_for_slot () {
  local alive p cnt
  while true; do
    alive=""; cnt=0
    for p in $RUNNING_PIDS; do
      if kill -0 "$p" 2>/dev/null; then alive="$alive $p"; cnt=$((cnt+1)); fi
    done
    RUNNING_PIDS="$alive"
    (( cnt < PARALLEL )) && return 0
    sleep 15
  done
}

run_start=$(date +%s); n=0
: > "$LOGDIR/.completed"
for iso in "${QUEUE[@]}"; do
  if [[ -f STOP ]]; then
    echo ""; echo "STOP file present - dispatching no more countries."; rm -f STOP; break
  fi
  wait_for_slot
  n=$((n+1))
  run_country "$iso" "$n" &
  RUNNING_PIDS="$RUNNING_PIDS $!"
  sleep 5   # stagger starts so four orchestrators do not hit the API in lockstep
done

# Wait on the country jobs specifically. A bare `wait` would also wait on the
# heartbeat, which does not exit until this script does - a deadlock.
for p in $RUNNING_PIDS; do wait "$p" 2>/dev/null; done

# --------------------------------------------------------------------- wrap --
echo ""
echo "=== run complete in $(( ($(date +%s)-run_start)/60 )) min ==="
refresh_dashboard full
python3 py/analyze_effective_gaps.py 2>&1 | tail -5
echo ""
echo "--- baseline integrity ---"
python3 py/protect_baselines.py verify
echo ""
awk -F, 'NR>1 {c[$2]++} END {for (k in c) printf "  %-18s %d\n", k, c[k]}' "$MANIFEST"
echo ""
MANIFEST="$MANIFEST" ONLY="$ONLY" python3 - <<'PYEOF'
import csv, os, sys
sys.path.insert(0, 'py')
import scope
mosaic = set(scope.mosaic_isos())
# A --only run is complete when ITS countries are, not all 40 (the 2026-11-17
# ReliefWeb top-up of 16 reported "NOT YET COMPLETE (24/40)" for the rest).
# Pilot countries count only when named; intersecting --only NPL with the 40
# alone gave an empty set and reported the run trivially complete.
if os.environ.get('ONLY'):
    named = {c.strip().upper() for c in os.environ['ONLY'].split(',') if c.strip()}
    mosaic = (mosaic | set(scope.pilot_isos())) & named
last = {}
for r in csv.DictReader(open(os.environ['MANIFEST'])):
    last[r['iso']] = r['status']
incomplete = sorted(i for i in mosaic if last.get(i) not in ('done', 'done_noyield'))
blocked = sorted(i for i in mosaic if last.get(i) == 'blocked_spend_limit')
if blocked:
    print(f"BLOCKED BY SPEND LIMIT ({len(blocked)}): {' '.join(blocked)}")
    print("These did not run and did not fail. They resume on the next launch.")
if incomplete:
    print(f"NOT YET COMPLETE ({len(incomplete)}/{len(mosaic)}): {' '.join(incomplete)}")
    print("Re-run the same command to continue;")
    print("countries already marked done are skipped.")
else:
    print(f"ALL {len(mosaic)} COUNTRIES IN THIS RUN COMPLETE.")
PYEOF
echo ""
python3 py/validate_quality.py --quiet 2>&1 | sed -n '2,4p'
[[ $PUBLISH -eq 1 ]] && echo "" && echo "Dashboard published to GitHub Pages." \
                     || { echo ""; echo "Dashboard updated locally only. To publish: bash update_dashboard.sh --publish"; }
