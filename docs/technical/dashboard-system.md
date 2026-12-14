# Dashboard Management System

## Overview

The dashboard system provides automated progress tracking and visualization for cholera surveillance data enhancement. It operates entirely through file system analysis, requiring no manual intervention from agents.

## Automated Update System

### Single Command Update
```bash
bash update_dashboard.sh
```

This command automatically:
- Updates completion checklist based on file analysis
- Generates timeline visualizations
- Embeds current data into dashboard HTML
- Exports the monthly data behind the Time Series: Subnational tab (`dashboard/subnational/`)
- Synchronizes all dashboard components

## How the System Works

### Status Detection Logic

**COMPLETED**:
- All 6 agent search logs present
- cholera_data_ai.csv and metadata_ai.csv exist
- Either search_report.txt exists OR substantial data collected

**PENDING**:
- At least one agent search log exists
- Some data files present
- Work in progress

**NOT_STARTED**:
- No agent activity detected
- No significant files present

### Automatic Metrics Calculation

| Metric | Source |
|--------|--------|
| Sources | Count from metadata_ai.csv rows |
| Observations | Count from cholera_data_ai.csv rows |
| Date Range | Min(TL) to Max(TR) from data |
| Execution Time | Estimated from query counts in logs |
| Progress | Real-time file system state |

## Agent Responsibilities

### What Agents SHOULD Do:
- Create/update cholera_data_ai.csv and metadata_ai.csv
- Complete search_log_agent_X.txt files
- Generate search_report.txt (Agent 7 only)

### What Agents should NOT Do:
- Edit dashboard CSV files manually
- Run `bash update_dashboard.sh`: the runner rebuilds the dashboard
- Update status fields
- Calculate progress metrics
- Modify completion timestamps

## Tabs

`dashboard/dashboard.html` is version 5.0 since 2026-12-12 (shown in the page
header): the tabs regrouped, the Time Series: Subnational tab with its
cases/deaths switch, and the pilot section's one row per country. The header's
important note (experimental data, to be verified before use) is a caution
banner (`.caution-banner`) styled like the pilot warning. It has seven tabs (the
ids of the tabs that remain did not change):

| Tab | id | Holds |
|---|---|---|
| Methods | `about-methods` | Methods sections 1-8 under a summary table and a contents list. Section 2 holds the agent diagram and a table of each agent's role (the Agents tab until 2026-12-12), section 6 the national weekly series, section 7 the province and district series, section 8 the limitations (`methods-limitations`). |
| Country Status | `country-status` | The default tab: the 40-country table and the pilot section (`py/generate_country_status_page.py`; the same section is on `dashboard/country_status.html`). |
| Data Coverage | `data-coverage` | Coverage by source (bar plot and summary statistics), the national and subnational coverage heatmaps, and the per-country coverage timelines (the Data Coverage, Data Heatmaps and Data Timelines tabs until 2026-12-12). |
| Source Metadata | `source-metadata` | The AI layer's sources (`metadata_ai.csv`) by country. |
| Cholera Data Observations | `cholera-data` | The AI layer's observations (`cholera_data_ai.csv`) by country, loaded on demand. |
| Time Series: National | `weekly-timeseries` | The composite weekly national series, one figure per country. |
| Time Series: Subnational | `subnational-series` | The province and district series (section 4 below). |

**Pilot section.** One tall row per pilot country, in the order the pilots were
added (`scope.pilot_order()`: Nepal, then Bangladesh). Each row shows:
- its status, in the same columns as before;
- then a note with its files. A country in `PILOT_WARNINGS` gets a warning
  first; Bangladesh's says not to use its data, which are shown for
  demonstration only and are almost certainly incomplete;
- then its weekly-series figure. A series with no week gets no figure (it would
  be an empty chart), and the note says why.

When the section is narrower than its table, each row becomes a card with
labelled fields. `py/validate_dashboard.py` checks the order, that each note and
figure sit in their own country's row, and the warning.

A link to another tab calls `showTab('id')`; `showSection('id')` opens the tab
holding an element and scrolls to it (the time series tabs link this way to
Methods sections 6 and 7). `dashboard.html#{id}` opens the page the same way,
for a tab id or the id of any element in a tab, e.g.
`dashboard.html#methods-subnational-series`. `py/validate_dashboard.py` fails if
a tab has no button or a button no tab, or if a `showTab` or `showSection` link
names an id that does not exist.

## Dashboard Components

### 1. Completion Checklist
- `dashboard/completion_checklist.csv`
- Auto-generated from file system analysis
- Tracks all 40 MOSAIC countries

### 2. Timeline Visualizations
- Coverage plots showing JHU, WHO, and AI data
- Automatically generated for each country
- Synchronized date ranges across all plots

### 3. Embedded Data
`py/update_dashboard_data.py` embeds two blobs in `dashboard/dashboard.html` on
every build: `completionChecklistCSV` (country, iso, status) and
`embeddedMetadata` (every MOSAIC country's `metadata_ai.csv`, in the eight
columns the page reads). The observations are not embedded: the page fetches
`data/{ISO}/cholera_data_ai.csv` when a country is opened.

### 4. Time Series: Subnational Tab
The **Time Series: Subnational** tab shows the province (ADM1) and district (ADM2) weekly
series of the 40 MOSAIC countries, binned by month (a week counts in the month
holding its Thursday). It has two cards.

- **Coverage overview**: one row per country and one cell per year. A cell shows
  the units' cases as a share of the national total, in five bands: under 25%,
  25-50%, 50-80%, 80-125% and over 125%. Two more colours mark years where units
  report cases but the national series reports zero, and years where both are
  zero. An outlined cell marks a year with unit data but no national data at all.
  The card downloads the table as CSV. Click a row to open the country.
- **Country view**: the national monthly series on top, split into reported
  weekly and spread from totals. A line shows the sum of the units, and a strip
  shows the units-to-national ratio by year. Below, one row per unit, shown as a
  heatmap, an evidence heatmap or small time series. The rows scroll inside
  the card. Inferred zeros show as missing. (The national model input in
  MOSAIC-pkg keeps them as zeros with a low weight and blanks only
  `assumed_zero` weeks.)
- **Cases or deaths**: a switch in the country view shows either measure in the
  national panel, the ratio strip, the heatmaps and the time series. The coverage
  overview stays on cases. In the deaths view:
  - a month with cases but no deaths figure is hatched as "not reported", not
    drawn as zero;
  - a month in which only some of the weeks with cases report deaths shows the
    deaths reported, and its tooltip gives the cases without a figure;
  - tooltips give cases, deaths and the case fatality ratio (CFR): deaths
    divided by the cases in weeks that report deaths;
  - the ratio strip compares the units' deaths with the national deaths. A year
    whose cases have no deaths figure is a year without deaths data, and a bar
    is hatched where deaths figures cover under half of that year's cases, on
    either side.
- **Deep links**: `dashboard.html#subnational/{ISO}/{adm1|adm2}/{heatmap|evidence|series}/{span|all|2000|2010|2018}/{cases|deaths}`.
  The last segment is optional, and the older `cases` name of the heatmap view
  still opens it.

**Data.** `py/export_subnational_dashboard.py` reads
`data/{ISO}/cholera_weekly_{ISO}.csv`, `cholera_adm1_weekly_{ISO}.csv` and
`cholera_adm2_weekly_{ISO}.csv`. It writes `dashboard/subnational/index.json`
and one `{ISO}_adm1.json` / `{ISO}_adm2.json` per country-level; its docstring
documents the format (`EXPORT_VERSION` 4 since deaths were added, 2026-12-12).
Deaths follow the weekly series' `deaths` column: a blank value is not
reported, and a week with no cases counts as no deaths. The index carries a
second year table, `yd`, for deaths, with the share of each side's cases that
have a deaths figure.
- `update_dashboard.sh` runs the export after the province and district builds.
  The export fails, and with it the rebuild, on a malformed weekly row, a week
  after the current one, or a unit missing from
  `reference/subnational/adm{1,2}_units.csv`. It reads its inputs strictly: a
  row with more fields than the header, a weekly file cut off part-way through a
  row, a missing column or text that is not UTF-8 also fails it. The unattended publishers
  (`run_all_countries.sh`, `py/run_heartbeat.sh`)
  both go through `py/rebuild_dashboard.py`, which rebuilds and publishes in one
  hold of the dashboard lock. After a failed rebuild it publishes the data but
  not the dashboard, so the live page keeps its last good version.
- Queued rebuilds coalesce: under the lock, `update_dashboard.sh` skips a
  rebuild when one that started after it was queued has since succeeded. The
  stamp (`reference/.dashboard_rebuild_started`) is written only after a
  rebuild passes validation, so a failed or killed rebuild never causes a skip.
- `py/stamp_figure_versions.py` stamps the tab's data URL with a digest of these
  files.
- `py/validate_dashboard.py` fails if the export is missing or stale, lists a
  file that does not exist or parse, covers countries other than the 40, or
  contains a local-only series.

The page loads these files over HTTP. Opened from disk (`file://`), the tab shows
a message instead; to view it locally, serve the repository with
`python -m http.server` and open `/dashboard/dashboard.html`.

**Local-only data.** Kenya's district series is never exported. The set of
local-only countries and the rules live in `py/local_only.py`
(`build_district_weekly.LOCAL_ONLY` is the same set). The index entry is
`{"local_only": true}`, and the tab says that the series is kept local.

A path is local-only when any folder or file name in it carries the country (KEN,
Kenya) and any carries a sub-national marker (adm2-adm9 or admin2-admin9,
district, subcounty, sublocation, line list, health facility, constituency,
village, or "ward" as a word of its own), when it contains the line list's own
names, or when it is in `reference/subnational/local/`. So renamed copies such as
`backup/old_cholera_adm2_weekly_KEN.csv`, `figures/district/countries/KEN.png` or
`data/KEN/cholera_ward_weekly.csv` are caught. A renamed file is judged by its
old name as well as its new one (renames are detected whatever `diff.renames`
says).

A staged or pushed file is also local-only, whatever its name, when its content
is a copy of a local-only file: byte for byte; the same text once a byte-order
mark, CR/CRLF line endings and trailing whitespace are set aside; a partial copy
(at least 20 of its distinct data lines are local-only lines that are not
already public, and they make up 80% of its data lines or number 200 or more);
or a gzip, bz2, xz, zip or tar file holding any of these or a member with a
local-only name. A file the check cannot read, such as an encrypted archive or
one that unpacks to more than 256 MiB, is refused. The comparison uses
fingerprints (hashes, never content) of every local-only file found anywhere in
the work tree, kept in `.git/local_only/fingerprints.json`. Every check adds to
them and nothing is ever removed, so copies of files that were moved or deleted
are still caught. Do not delete that file: it is the only record of deleted
originals. `python3 py/local_only.py --refresh` adds the files on disk and says
how many it holds.

The safeguards:
- `.gitignore` excludes them, through globs that `py/local_only.py --gitignore
  --write` generates from the same rules.
- The git hooks in `py/hooks/` refuse a commit that stages one (pre-commit) and a
  push whose commits add one (pre-push), by name or by content. Install them
  with `python3 py/local_only.py --install-hooks`. Without python3 they fall back
  to the name rules alone (a `grep -iE` pattern generated from the same rules),
  and they refuse outright if the check cannot run.
- `py/publish.py`, which every publish goes through (`update_dashboard.sh
  --publish`, the runner and the heartbeat, all via `py/rebuild_dashboard.py`),
  unstages any that get staged, and does not push while an unpushed commit
  carries one.
- `py/validate_dashboard.py` fails if git tracks one. While local-only files are
  on disk, it also fails if the hooks are missing or out of date.

`py/tests/test_local_only.py` checks that the rules, the `.gitignore` globs and
the hooks' fallback pattern match exactly the same paths, over some 9,000
generated names. In scratch repositories, with synthetic files only, it also
tests the staged, tracked, unpushed and pre-push checks, the content checks
(re-encoded, partial and compressed copies, and copies of moved or deleted
originals), the fingerprint store, both hooks with and without python3,
`py/publish.py`, the validator's check and the command line.
`py/tests/test_rebuild_dashboard.py` tests the dashboard lock, the coalescing in
`update_dashboard.sh` and what `py/rebuild_dashboard.py` publishes.

## Agent Initialization Protocol

Agent 1 should initialize country status immediately:
```bash
echo "=== AGENT 1 INITIALIZATION ===" > ./data/{ISO}/search_log_agent_1.txt
echo "Country: {COUNTRY} ({ISO})" >> ./data/{ISO}/search_log_agent_1.txt
echo "Start Time: $(date '+%Y-%m-%d %H:%M:%S')" >> ./data/{ISO}/search_log_agent_1.txt
bash update_dashboard.sh
```

## Update Points

The runner (`run_all_countries.sh`) rebuilds the dashboard after each country
finishes, and the heartbeat at its checkpoints, through `py/rebuild_dashboard.py`.
Run `bash update_dashboard.sh` by hand only outside a run.

## Benefits

- **Zero Manual Errors**: Fully automated tracking
- **Real-Time Accuracy**: Always reflects current state
- **Agent Focus**: No distraction from core mission
- **Consistent Metrics**: Standardized calculations