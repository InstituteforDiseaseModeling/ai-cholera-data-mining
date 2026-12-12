#!/bin/bash

# MOSAIC AI Cholera Data Collection - Dashboard Update Script
# 
# This script provides a simple command for agents to update all dashboard data:
# - Completion checklist (based on file analysis)
# - 3-source timeline coverage plots (with synchronized date ranges)
# - Coverage barplot (percentage of months with observations by source)
# - Coverage heatmaps (national and sub-national data visualization)
# - Province and district weekly series, their figures, and the monthly JSON
#   behind the dashboard's Subnational tab (dashboard/subnational/)
# - Timeline week counts data (embedded in dashboard)
# - All data source embedding (AI-mined, WHO, and JHU data)
# - Dashboard HTML with all embedded data
# - Figure URLs cache-busted with a content-hash ?v= stamp (all figures are
#   rebuilt on every run; this is the only dashboard refresh path)
#
# Usage: bash update_dashboard.sh
# or: chmod +x update_dashboard.sh && ./update_dashboard.sh

# Enable strict error handling
set -euo pipefail

# Publishing is OPT-IN (see the note above the publish step at the end).
PUBLISH=0
for arg in "$@"; do
    case "$arg" in
        --publish) PUBLISH=1 ;;
    esac
done

# ---------------------------------------------------------------- coalescing --
# The runner calls this after EVERY country, serialised by the dashboard lock
# (py/rebuild_dashboard.py, through py/with_lock.py). A rebuild takes ~7 min; on
# 2026-11-16 short recency countries finished every 2-3 min, so finished
# countries queued for the lock (38 min deep) and held their parallel slots,
# leaving 3 of 10 slots collecting.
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
# lock, and --publish runs, are never skipped.
DASH_STAMP="reference/.dashboard_rebuild_started"
REBUILD_START=""
clock() { date -r "$1" '+%H:%M:%S' 2>/dev/null || date -d "@$1" '+%H:%M:%S' 2>/dev/null || echo "$1"; }  # BSD, GNU
if [[ "${WITH_LOCK_NAME:-}" == "dashboard" && "${WITH_LOCK_QUEUED_AT:-}" =~ ^[0-9]+$ ]]; then
    queued_at="$WITH_LOCK_QUEUED_AT"
    last_start=$(cat "$DASH_STAMP" 2>/dev/null || echo 0)
    if [[ "$PUBLISH" -ne 1 && "$last_start" =~ ^[0-9]+$ ]] && (( last_start > queued_at )); then
        echo "coalesced: a rebuild that started at $(clock "$last_start"), after this request was queued at $(clock "$queued_at"), has succeeded and already includes this data - skipping"
        exit 0
    fi
    REBUILD_START=$(date +%s)
fi
unset WITH_LOCK_NAME WITH_LOCK_QUEUED_AT

# Function to check if Python package is available
check_python_package() {
    local package=$1
    if ! python -c "import $package" 2>/dev/null; then
        echo "❌ ERROR: Required Python package '$package' not found"
        echo "   Please install with: pip install $package"
        return 1
    fi
}

# Function to ensure directory exists
ensure_directory() {
    local dir=$1
    if [[ ! -d "$dir" ]]; then
        echo "📁 Creating directory: $dir"
        mkdir -p "$dir"
    fi
}

# Function to check if file exists before git add
safe_git_add() {
    local file=$1
    if [[ -e "$file" ]]; then
        git add "$file"
        echo "✅ Added $file to staging"
    else
        echo "⚠️  Warning: $file does not exist, skipping"
    fi
}

echo "🔄 Updating MOSAIC AI Cholera Data Dashboard..."
echo "================================================"

# Validate Python dependencies
echo "🔍 Checking Python dependencies..."
check_python_package "pandas" || exit 1
check_python_package "matplotlib" || exit 1
# Check for Pillow (PIL) with proper import test
python -c "from PIL import Image" 2>/dev/null || {
    echo "❌ ERROR: Pillow package not found"
    echo "   Please install with: pip install Pillow"
    exit 1
}
check_python_package "numpy" || exit 1
echo "✅ All Python dependencies available"

# Ensure required directories exist
echo "📁 Validating directory structure..."
ensure_directory "dashboard"
ensure_directory "figures/dashboard/plots"
ensure_directory "figures/dashboard/heatmaps"
ensure_directory "figures/dashboard/timelines"
ensure_directory "figures/dashboard/timeseries"
ensure_directory "py"

# Figures first. EVERY figure is rebuilt on EVERY run - this script is the only
# dashboard refresh path (the runner and heartbeat call it too), so a data update
# can never publish new embedded data next to stale figures.

# Generate coverage barplot with error handling
echo "📊 Generating coverage barplot..."
if ! python py/generate_coverage_barplot.py; then
    echo "❌ ERROR: Coverage barplot generation failed"
    exit 1
fi
echo "✅ Coverage barplot generated"

# Generate coverage heatmaps with error handling
echo ""
echo "🗺️ Generating coverage heatmaps..."
if ! python py/generate_coverage_heatmap.py; then
    echo "❌ ERROR: Coverage heatmap generation failed"
    exit 1
fi
echo "✅ Coverage heatmaps generated"

# Generate national weekly time series (Fourier disaggregation + composite plots)
echo ""
echo "📈 Building national weekly time series..."
if ! python py/build_weekly_timeseries.py; then
    echo "❌ ERROR: Weekly time series build failed"
    exit 1
fi
echo "✅ Weekly time series built"

# Province (ADM1) weekly series - built from province-or-below reported counts
# only (docs/technical/subnational-weekly-series-plan.md). After the national
# build: its reconciliation file compares against cholera_weekly_{ISO}.csv.
echo ""
echo "🗺️ Building province weekly series..."
if ! python py/build_province_weekly.py; then
    echo "❌ ERROR: Province weekly series build failed"
    exit 1
fi
if ! python py/validate_province_series.py > /dev/null; then
    python py/validate_province_series.py | grep ERROR | head -20 || true
    echo "❌ ERROR: Province series failed validation"
    exit 1
fi
if ! python py/plot_province_series.py > /dev/null; then
    echo "❌ ERROR: Province figures failed"
    exit 1
fi
echo "✅ Province weekly series built, validated and plotted (figures/province/)"

# District (ADM2) weekly series - after the province build (district templates
# fall back to province templates; reconciliation compares against provinces).
# DRC's districts are its health zones. See docs/technical/district-weekly-series-scope.md.
echo ""
echo "🗺️ Building district weekly series..."
if ! python py/build_district_weekly.py; then
    echo "❌ ERROR: District weekly series build failed"
    exit 1
fi
if ! python py/validate_district_series.py > /dev/null; then
    python py/validate_district_series.py | grep ERROR | head -20 || true
    echo "❌ ERROR: District series failed validation"
    exit 1
fi
if ! python py/plot_district_series.py > /dev/null; then
    echo "❌ ERROR: District figures failed"
    exit 1
fi
echo "✅ District weekly series built, validated and plotted (figures/district/)"

# Subnational tab data: monthly JSON of the national, province and district
# series (dashboard/subnational/). After both builds and both sets of figures:
# the export records content hashes of the weekly CSVs and PNGs it links to.
# Local-only district series (Kenya) are never exported.
echo ""
echo "🧭 Exporting subnational tab data..."
if ! python py/export_subnational_dashboard.py; then
    echo "❌ ERROR: Subnational dashboard export failed"
    exit 1
fi

# Completion checklist, dual timeline plots (generate_dual_timeline_plots.py)
# and the embedded data blobs in dashboard.html.
echo ""
echo "📊 Updating completion status, timeline plots and embedded data..."
if ! python py/update_dashboard_data.py; then
    echo "❌ ERROR: Dashboard data update failed"
    exit 1
fi
echo "✅ Dashboard data update completed"

# Country run-status table. Must run AFTER update_dashboard_data.py, which
# rewrites the embedded CSV/JSON blobs in dashboard.html; this then re-injects
# the table between the COUNTRY-STATUS markers.
echo ""
echo "📋 Rebuilding country status table..."
if ! python py/generate_country_status_page.py; then
    echo "❌ ERROR: Country status table generation failed"
    exit 1
fi
echo "✅ Country status table updated"

# Cache-bust figure URLs. Pages serves the PNGs with max-age=14400 at fixed
# paths (the HTML gets 600), so without this browsers show the new dashboard
# with figures up to 4 h old. Must run after every figure step above.
echo ""
echo "🔖 Stamping figure URLs with current figure version..."
if ! python py/stamp_figure_versions.py; then
    echo "❌ ERROR: Figure version stamping failed"
    exit 1
fi

# Structural gate. The dashboard has been published broken twice: once
# truncated from 10 MB to 164 KB by a runaway regex, once with an unterminated
# CSS rule that swallowed the rest of the stylesheet. Both times every string in
# the page was correct and only the structure was wrong, so nothing noticed.
# Also fails if any figure URL lacks the current version stamp.
echo ""
echo "🔎 Validating dashboard structure..."
if ! python py/validate_dashboard.py; then
    echo "❌ ERROR: dashboard failed structural validation - NOT publishing"
    exit 1
fi

# This rebuild succeeded: record when it started, for coalescing (see the top).
if [[ -n "$REBUILD_START" ]]; then
    echo "$REBUILD_START" > "$DASH_STAMP.tmp" && mv -f "$DASH_STAMP.tmp" "$DASH_STAMP"
fi

# Embed all data sources (AI-mined, WHO, JHU) with error handling
# TEMPORARILY DISABLED: embed_all_data.py is corrupting the dashboard structure
# echo ""
# echo "💾 Embedding all data sources into dashboard..."
# if ! python py/embed_all_data.py; then
#     echo "❌ ERROR: Data embedding failed"
#     exit 1
# fi
# echo "✅ Data embedding completed"

echo ""

# Publishing is OPT-IN.
#
# This script is the one CLAUDE.md tells every agent to run, and it used to
# commit and `git push` unconditionally - publishing to the public GitHub Pages
# dashboard as a side effect of a routine data refresh. During an unattended
# 40-country run that means dozens of automatic publications, and because the
# staged set is only dashboard/, figures/dashboard/ and cholera_weekly_*.csv, it
# would push derived outputs while the source CSVs they were built from stayed
# uncommitted - an externally visible, internally inconsistent state.
#
# Local regeneration is always safe and always runs. To publish:
#     bash update_dashboard.sh --publish
# (PUBLISH is read from the arguments at the top.)
if [[ "$PUBLISH" -ne 1 ]]; then
    echo "✅ Dashboard regenerated locally."
    echo "   Not committed or pushed. Re-run with --publish to publish to GitHub Pages."
    exit 0
fi

echo "🔄 Committing dashboard updates to GitHub..."

# Safely add dashboard files to git (only if they exist)
safe_git_add "dashboard/completion_checklist.csv"
safe_git_add "dashboard/dashboard.html"
# Regenerated above by generate_country_status_page.py. It was missing from this
# list, so the standalone page was rebuilt on every run and published only when
# someone happened to `git add -A` by hand - the live copy had drifted hours
# behind the dashboard it links to. (run_status.html is published separately, by
# the heartbeat in py/run_status.py.)
safe_git_add "dashboard/country_status.html"
# Figures are now in ./figures/dashboard/ and tracked separately
safe_git_add "figures/dashboard/"
# Stage weekly CSVs (generated per-country by build_weekly_timeseries.py)
find data -name "cholera_weekly_*.csv" -exec git add {} \; 2>/dev/null || true
# Subnational tab: its monthly JSON, and the province and district weekly CSVs,
# unit lists and figures it is built from or links to (all rebuilt above; the
# export's input digest covers them, so they are published together).
# Local-only district outputs (py/local_only.py: Kenya's line-list series) are
# skipped here, are gitignored, and are refused by the check below.
safe_git_add "dashboard/subnational/"
safe_git_add "reference/subnational/adm1_units.csv"
safe_git_add "reference/subnational/adm2_units.csv"
subnat_csvs=$(find data -mindepth 2 -maxdepth 2 -name "cholera_adm[12]_weekly_*.csv" | sort)
set +e
local_csvs=$(printf '%s\n' "$subnat_csvs" | python3 py/local_only.py --stdin)
rc=$?
set -e
if (( rc == 2 )); then
    echo "❌ ERROR: py/local_only.py could not check the subnational files - NOT publishing."
    exit 1
fi
while IFS= read -r f; do
    [[ -z "$f" ]] && continue
    if [[ -n "$local_csvs" ]] && grep -qxF -- "$f" <<< "$local_csvs"; then
        echo "🔒 Not staging local-only $f"
        continue
    fi
    git add -- "$f" 2>/dev/null || echo "⚠️  Warning: could not stage $f, skipping"
done <<< "$subnat_csvs"
safe_git_add "figures/province/"
safe_git_add "figures/district/"
set +e
staged_local=$(python3 py/local_only.py --staged)
rc=$?
set -e
if (( rc != 0 )); then
    [[ -n "$staged_local" ]] && printf '%s\n' "$staged_local"
    echo "❌ ERROR: local-only district data is staged (listed above), or the check could not run - NOT publishing."
    echo "   Unstage it with: git restore --staged <file>"
    exit 1
fi

# Check if there are changes to commit
if git diff --staged --quiet; then
    echo "📝 No dashboard changes to commit"
else
    # Create commit with safe single-line message
    TIMESTAMP=$(date '+%Y-%m-%d %H:%M:%S')
    
    # Use safe commit message (single line with escaped content)
    COMMIT_MSG="Auto-update dashboard data - ${TIMESTAMP} - Generated with Claude Code"
    
    echo "📝 Committing changes with message: $COMMIT_MSG"
    if ! git commit -m "$COMMIT_MSG"; then
        echo "❌ ERROR: Git commit failed"
        exit 1
    fi
    echo "✅ Changes committed successfully"

    # Never push a commit that carries a local-only file: a commit made with
    # --no-verify (or by a tool that skips hooks) would otherwise go out with
    # this one. The pre-push hook checks the same, if it is installed.
    set +e
    unpushed_local=$(python3 py/local_only.py --unpushed)
    rc=$?
    set -e
    if (( rc != 0 )); then
        [[ -n "$unpushed_local" ]] && printf '%s\n' "$unpushed_local"
        echo "❌ ERROR: unpushed commits carry local-only files (listed above), or the check could not run - NOT pushing."
        echo "   The dashboard commit is made locally; remove those files from the commits, then push."
        exit 1
    fi

    # Push to GitHub with error handling
    echo "🚀 Pushing dashboard updates to GitHub..."
    if git push; then
        echo "✅ Dashboard successfully updated on GitHub!"
        echo "🌐 Live dashboard available at: https://docs.idmod.org/ai-cholera-data-mining/"
    else
        echo "❌ ERROR: Failed to push to GitHub"
        echo "   Dashboard updated locally, but remote push failed"
        echo "   Check your git configuration and network connection"
        exit 1
    fi
fi

echo ""
echo "✅ Dashboard update complete!"
echo "📱 Open dashboard/dashboard.html to view the updated dashboard"
echo "================================================"