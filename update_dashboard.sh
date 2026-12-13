#!/bin/bash
# Rebuild the dashboard from the data on disk, then validate it. Nothing is
# committed or pushed.
#
#   bash update_dashboard.sh             rebuild locally (about 6 minutes)
#   bash update_dashboard.sh --publish   rebuild and publish: runs
#                                        python3 py/rebuild_dashboard.py --publish
#
# What it rebuilds, in order:
#   1. the coverage files behind the headline figures (py/coverage_stats.py:
#      reference/effective_* and baselineonly_*, and reference/pilot/, under the
#      gaps lock), copied to a private directory the rest of the build reads
#   2. the coverage barplot, heatmaps and per-country timelines
#   3. the national, province and district weekly series, each validated, and
#      their figures
#   4. the Subnational tab data (dashboard/subnational/)
#   5. the data embedded in dashboard/dashboard.html, the country status table
#      and dashboard/country_status.html
#   6. the figure URLs' cache-busting stamps, then py/validate_dashboard.py
#
# Any failure stops the build with a non-zero exit status, and the derived
# series (py/derived_outputs.py) are put back as they were before the build, so
# series that failed validation are never left where a publish would take them.
#
# The runner and the heartbeat rebuild through py/rebuild_dashboard.py, which
# holds the dashboard lock around this script and publishes only after it
# succeeds (after a failure it publishes data/ and reference/ without the
# derived series, so the live page keeps its last good version).

set -euo pipefail
cd "$(dirname "$0")"

PUBLISH=0
for arg in "$@"; do
    case "$arg" in
        --publish) PUBLISH=1 ;;
        *) echo "usage: bash update_dashboard.sh [--publish]" >&2; exit 2 ;;
    esac
done

# Publishing has one path: py/rebuild_dashboard.py builds (by running this
# script) and publishes in one hold of the dashboard lock, through
# py/publish.py and its local-only checks.
if (( PUBLISH )); then
    if [[ "${WITH_LOCK_NAME:-}" == "dashboard" ]]; then
        echo "ERROR: --publish inside the dashboard lock would wait for itself." >&2
        echo "       Publish with: python3 py/rebuild_dashboard.py --publish" >&2
        exit 2
    fi
    exec python3 py/rebuild_dashboard.py --publish
fi

# ---------------------------------------------------------------- coalescing --
# The runner calls this after EVERY country, serialised by the dashboard lock
# (py/rebuild_dashboard.py, through py/with_lock.py). A rebuild took 12-15 min
# (about 6 since the figures are drawn at screen size), and on 2026-11-16 short
# recency countries finished every 2-3 min, so finished countries queued for
# the lock and held their parallel slots.
#
# Every queued rebuild after the first is redundant: a rebuild that STARTED
# after this request was queued reads the disk after that country's data was
# written, so it already contains it. So, under the dashboard lock: skip if a
# rebuild that started after this request was queued (WITH_LOCK_QUEUED_AT, from
# py/with_lock.py) has since SUCCEEDED. The stamp holds the start time of the
# last successful rebuild and is written only after this run passes validation,
# so a rebuild that fails or is killed - even by SIGKILL - never lets a waiter
# skip. Seconds are whole, so "started after" is strict: a rebuild that started
# in the same second the request was queued does not count. Runs without the
# lock are never skipped.
DASH_STAMP="reference/.dashboard_rebuild_started"
REBUILD_START=""
clock() { date -r "$1" '+%H:%M:%S' 2>/dev/null || date -d "@$1" '+%H:%M:%S' 2>/dev/null || echo "$1"; }  # BSD, GNU
if [[ "${WITH_LOCK_NAME:-}" == "dashboard" && "${WITH_LOCK_QUEUED_AT:-}" =~ ^[0-9]+$ ]]; then
    queued_at="$WITH_LOCK_QUEUED_AT"
    last_start=$(cat "$DASH_STAMP" 2>/dev/null || echo 0)
    if [[ "$last_start" =~ ^[0-9]+$ ]] && (( last_start > queued_at )); then
        echo "coalesced: a rebuild that started at $(clock "$last_start"), after this request was queued at $(clock "$queued_at"), has succeeded and already includes this data - skipping"
        exit 0
    fi
    REBUILD_START=$(date +%s)
fi
unset WITH_LOCK_NAME WITH_LOCK_QUEUED_AT

echo "Updating the MOSAIC AI cholera data dashboard"

for pkg in pandas numpy matplotlib; do
    python3 -c "import $pkg" 2>/dev/null || {
        echo "ERROR: Python package '$pkg' not found for python3 (pip install -r requirements.txt)" >&2
        exit 1
    }
done
command -v node >/dev/null 2>&1 || {
    echo "ERROR: node not found; py/validate_dashboard.py needs it to check the page's scripts" >&2
    echo "       (install: brew install node, or https://nodejs.org)" >&2
    exit 1
}

# The validator ignores data written after this moment: it belongs to the next build.
DASHBOARD_BUILD_T0=$(date +%s)
export DASHBOARD_BUILD_T0
BUILD_TMP=$(mktemp -d "${TMPDIR:-/tmp}/dashboard_build.XXXXXX")
SNAPSHOT=0
finish() {
    local rc=$?
    trap - EXIT
    if (( rc != 0 && SNAPSHOT )); then
        echo "Build failed (exit $rc): putting back the derived series from before it" >&2
        python3 py/derived_outputs.py restore "$BUILD_TMP/derived" >&2 \
            || echo "ERROR: the derived series could not be put back; rebuild before publishing" >&2
    fi
    rm -rf "$BUILD_TMP"
    exit "$rc"
}
trap finish EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

step() {   # step DESCRIPTION COMMAND...: run it; stop the build if it fails
    local what=$1
    shift
    echo ""
    echo "== $what"
    if ! "$@"; then
        echo "ERROR: $what failed - the dashboard is not updated" >&2
        exit 1
    fi
}

quiet() {  # quiet COMMAND...: run it with its output in the build log, shown on failure
    local log
    log="$BUILD_TMP/$(basename "$2").log"
    if ! "$@" > "$log" 2>&1; then
        { grep -E "ERROR|Error|Traceback" "$log" | head -n 20; } >&2 || tail -n 20 "$log" >&2
        return 1
    fi
}

step "Coverage files (under the gaps lock)" \
    python3 py/coverage_stats.py --refresh "$BUILD_TMP/stats"
export DASHBOARD_STAT_INPUTS="$BUILD_TMP/stats"

step "Saving the current derived series" python3 py/derived_outputs.py save "$BUILD_TMP/derived"
SNAPSHOT=1

step "Coverage barplot" python3 py/generate_coverage_barplot.py
step "Coverage heatmaps" python3 py/generate_coverage_heatmap.py
step "Coverage timelines" python3 py/generate_dual_timeline_plots.py

step "National weekly series" python3 py/build_weekly_timeseries.py
step "National series validation" quiet python3 py/validate_weekly_series.py

# Province (ADM1) series, from province-or-below counts only. After the
# national build: its reconciliation compares against cholera_weekly_{ISO}.csv.
step "Province weekly series" python3 py/build_province_weekly.py
step "Province series validation" quiet python3 py/validate_province_series.py
step "Province figures" quiet python3 py/plot_province_series.py

# District (ADM2) series, after the provinces (district templates fall back to
# province templates). DR Congo's districts are its health zones.
step "District weekly series" python3 py/build_district_weekly.py
step "District series validation" quiet python3 py/validate_district_series.py
step "District figures" quiet python3 py/plot_district_series.py

# After both builds and their figures: the export records content hashes of the
# weekly CSVs and PNGs it links to. Local-only district series are never exported.
step "Subnational tab data" python3 py/export_subnational_dashboard.py

# Rewrites the data blobs in dashboard.html; the status table is injected after.
step "Embedded data and completion checklist" python3 py/update_dashboard_data.py
step "Country status table and computed figures" python3 py/generate_country_status_page.py

# Pages serves the PNGs with max-age=14400 at fixed paths (the HTML gets 600),
# so without a content stamp browsers show new pages beside figures up to 4 h
# old. After every figure step.
step "Figure version stamps" python3 py/stamp_figure_versions.py
step "Dashboard validation" python3 py/validate_dashboard.py

# This rebuild succeeded: record when it started, for coalescing (see the top).
if [[ -n "$REBUILD_START" ]]; then
    echo "$REBUILD_START" > "$DASH_STAMP.tmp" && mv -f "$DASH_STAMP.tmp" "$DASH_STAMP"
fi
SNAPSHOT=0

echo ""
echo "Dashboard rebuilt and validated locally; nothing committed."
echo "To publish: python3 py/rebuild_dashboard.py --publish"
