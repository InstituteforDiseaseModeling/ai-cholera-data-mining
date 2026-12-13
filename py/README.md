# Python tools

Run every script from the repository root, e.g. `python3 py/validate_quality.py --help`.
Each script's docstring is its full documentation; this page is the map.

## Writing and checking data (agents use these)

| Script | Purpose |
|---|---|
| `add_observation.py` | Writes new rows to `metadata_ai.csv`, `cholera_data_ai.csv` and `cholera_presence_ai.csv` (`register-source`, `add`, `add-zero`, `add-presence`) |
| `revise_observation.py` | Correct, re-weight, annotate or retract an existing row or presence record |
| `data_rules.py` | The rules the writers, the repair tool and the validator share |
| `validate_quality.py` | The data gate: every CLAUDE.md rule as a check; exits non-zero on any ERROR |
| `repair_data_integrity.py` | Mechanical repair of known defect classes (`--dry-run` / `--apply`) |
| `xref_harvest.py` | Cross-country harvest: figures for one country found in documents collected for another |
| `reliefweb.py` | ReliefWeb search and reading through its API |
| `check_urls.py` | URL check of every `metadata_ai.csv` |

## Gaps and reference data

| Script | Purpose |
|---|---|
| `analyze_effective_gaps.py` | Gaps left after JHU + WHO + AI (`reference/effective_*`); `--layers JHU WHO --prefix baselineonly` for the baseline alone |
| `build_country_profiles.py` | Builds `reference/country_profiles.json` from `country_profiles_data_{a,b,pilot}.py` (`--check` compares only) |
| `verify_country_profiles.py` | URL check of the ministry domains in the profiles |
| `scope.py` | The 40 MOSAIC countries, the pilots, and the location prefixes each accepts |

## Baselines (owner only; locked during runs)

| Script | Purpose |
|---|---|
| `convert_jhu_to_workflow.py` | JHU database to `cholera_data_jhu.csv` / `metadata_jhu.csv` |
| `convert_who_to_workflow.py` | WHO dashboard extract to `cholera_data_who.csv` / `metadata_who.csv` (`--refresh` to rebuild) |
| `fetch_who_epiweek_calendar.py` | WHO epi-week to calendar-date cache, needed before converting new WHO weeks |
| `import_jhu_archive.py` | Sub-national weekly rows from the JHU public archive (needs R) |
| `protect_baselines.py` | `lock`, `arm`, `verify`, `unlock` the baseline files and their checksums |

## Weekly series

| Script | Purpose |
|---|---|
| `build_weekly_timeseries.py` | National weekly series, `data/{ISO}/cholera_weekly_{ISO}.csv` (read by MOSAIC-pkg) |
| `build_province_weekly.py`, `build_district_weekly.py` | Province (ADM1) and district (ADM2) weekly series |
| `validate_weekly_series.py`, `validate_province_series.py`, `validate_district_series.py` | Checks for the three series |
| `plot_province_series.py`, `plot_district_series.py` | Their summary figures |
| `export_subnational_dashboard.py` | Monthly JSON for the dashboard's Subnational tab |
| `regression_snapshot.py` | Deterministic regression snapshot of the 40 countries |

## Dashboard build (run by `update_dashboard.sh`)

| Script | Purpose |
|---|---|
| `coverage_stats.py` | The coverage figures behind the dashboard's headline numbers |
| `generate_coverage_barplot.py`, `generate_coverage_heatmap.py`, `generate_dual_timeline_plots.py` | Coverage figures |
| `figure_meta.py` | Shared figure helpers (which rows a country's figures draw; time windows) |
| `update_dashboard_data.py` | Completion checklist and the data embedded in `dashboard/dashboard.html` |
| `generate_country_status_page.py` | Country status table and computed figures |
| `stamp_figure_versions.py` | Cache-busting `?v=` stamps on figure URLs |
| `validate_dashboard.py` | Structural checks before publishing |
| `derived_outputs.py` | Saves the derived series before a build and restores them if it fails |
| `rebuild_dashboard.py` | Rebuild and (with `--publish`) publish under one hold of the dashboard lock |
| `publish.py` | Serialised git add, commit and push (branch `main` only) |
| `stage_pages.py` | The exact file set GitHub Pages deploys |
| `serve_dashboard.py` | Local web server for viewing the dashboard |

## Runs (used by `run_all_countries.sh`)

| Script | Purpose |
|---|---|
| `runner_checks.py` | Read-only preflight checks |
| `workflow_state.py` | Per-country agent state and run cycles (`begin-cycle`, `show`) |
| `recency_prompt.py` | Prompts for a recency-only pass |
| `run_status.py`, `run_heartbeat.sh` | Run status page and heartbeat |
| `run_supervisor.sh` | Relaunches the runner across spend-limit resets |
| `limit_reset.py` | Seconds until a spend limit resets |
| `reconcile_manifest.py` | Marks countries done that completed but were mis-scored (manual) |
| `with_lock.py` | Runs a command under a named lock (`gaps`, `dashboard`) |
| `start_dugong_run.sh` | Starts an unattended run on the dugong host in tmux |

## Local-only data guard

| Path | Purpose |
|---|---|
| `local_only.py` | Rules that keep Kenya's line-list district data out of git and the published site (`--install-hooks`, `--refresh`) |
| `hooks/` | The pre-commit and pre-push hooks it installs |

## Tests

`python3 -m pytest -q py/tests` runs the suite (a few minutes). Tests work on temporary
copies and never write to `data/` or `reference/`.
