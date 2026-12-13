#!/usr/bin/env python3
"""Build the per-country prompt for a recency-only pass.

A recency pass brings each country up to the present without re-running the full
7-agent workflow. Its window is fixed per country:

    window start = day after the country's latest observation (any layer,
                   from reference/effective_surveillance_recency.csv)
    window end   = the pass date (today unless --end is given)

Two stages run as separate `claude -p` processes, driven by
run_all_countries.sh --mode recency:

    collect  cholera-baseline-collector, scoped to the window only
    audit    cholera-quality-auditor, scoped to the rows the collect stage wrote

Every row written in the pass carries the tag [RECENCY-<tag>] in
processing_notes so it can be audited or rolled back as a set. Logs go to
search_log_recency_<tag>_agent{1,7}.txt; the full-run logs, workflow_state.json
and the baselines are left alone.

Usage:
    python3 py/recency_prompt.py ETH collect --tag 20261116
    python3 py/recency_prompt.py ETH audit   --tag 20261116
    python3 py/recency_prompt.py --windows   --tag 20261116   # table of windows
    python3 py/recency_prompt.py --windows   --tag 20261116 --no-freeze \
        --recency /tmp/x/effective_surveillance_recency.csv  # dry run: writes nothing
"""
import argparse
import csv
import json
import sys
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RECENCY = ROOT / "reference" / "effective_surveillance_recency.csv"
WINDOWS_DIR = ROOT / "reference"
EPIWEEK_CALENDAR = ROOT / "reference" / "who_epiweek_calendar.json"
sys.path.insert(0, str(ROOT / "py"))
import scope  # noqa: E402


def windows_path(tag):
    return WINDOWS_DIR / f"recency_windows_{tag}.csv"


def compute_windows(end, recency=RECENCY):
    out = {}
    for r in csv.DictReader(open(recency, newline="", encoding="utf-8")):
        last = r.get("latest_observation") or ""
        if not last:
            continue
        start = datetime.strptime(last, "%Y-%m-%d").date() + timedelta(days=1)
        out[r["iso_code"]] = {
            "iso": r["iso_code"],
            "country": r["country"],
            "latest_observation": last,
            "latest_positive_observation": r.get("latest_positive_observation", ""),
            "window_start": start.isoformat(),
            "window_end": end.isoformat(),
            "window_days": (end - start).days + 1,
        }
    return out


def load_or_freeze_windows(tag, end, recency=RECENCY, freeze=True):
    """Windows are frozen at the start of a pass.

    The recency file is regenerated after every country finishes, and a country's
    own new rows move its latest observation forward. Recomputing on a retry would
    shrink the window to nothing. So the first call writes
    reference/recency_windows_<tag>.csv and every later call reads it.
    freeze=False (a dry run) computes the windows without writing the file.
    """
    p = windows_path(tag)
    if p.exists():
        return {r["iso"]: r for r in csv.DictReader(open(p, newline="", encoding="utf-8"))}
    w = compute_windows(end, recency)
    if not freeze:
        return {k: {c: str(v) for c, v in d.items()} for k, d in w.items()}
    with open(p, "w", newline="", encoding="utf-8") as fh:
        cols = ["iso", "country", "latest_observation", "latest_positive_observation",
                "window_start", "window_end", "window_days"]
        wr = csv.DictWriter(fh, fieldnames=cols)
        wr.writeheader()
        for iso in sorted(w):
            wr.writerow(w[iso])
    return {k: {c: str(v) for c, v in d.items()} for k, d in w.items()}


@lru_cache(maxsize=None)
def who_feed_end():
    """The last week end in any MOSAIC country's WHO baseline: how far the WHO
    weekly feed reached when the baselines were last converted."""
    ends = []
    for iso in scope.mosaic_isos():
        p = ROOT / "data" / iso / "cholera_data_who.csv"
        if not p.exists():
            continue
        try:
            with open(p, newline="", encoding="utf-8") as fh:
                ends += [r["TR"][:10] for r in csv.DictReader(fh) if r.get("TR")]
        except (OSError, csv.Error):
            continue
    return max(ends) if ends else None


def who_epiweek(day):
    """'WHO epi-week W of YYYY' for a YYYY-MM-DD date, from the WHO epi-week
    calendar (reference/who_epiweek_calendar.json), or None if it is not there."""
    try:
        weeks = json.loads(EPIWEEK_CALENDAR.read_text())["weeks"]
        d = date.fromisoformat(day)
        for key, start in weeks.items():
            s = date.fromisoformat(start)
            if s <= d < s + timedelta(days=7):
                year, wk = key.split("-")
                return f"WHO epi-week {int(wk)} of {year}"
    except (OSError, ValueError, KeyError, AttributeError):
        return None
    return None


def who_feed_text():
    """Where the WHO dashboard baseline ends, derived from the files themselves
    rather than written into the prompt by hand (it went stale)."""
    end = who_feed_end()
    if not end:
        return ""
    wk = who_epiweek(end)
    return f" (the WHO weekly feed as last converted reaches {end}" + (f", {wk}" if wk else "") + ")"


def who_extent_text(iso):
    p = ROOT / "data" / iso / "cholera_data_who.csv"
    if not p.exists():
        return f"{iso} is not in the WHO weekly feed, so there is no WHO baseline to dedup against."
    trs = [r["TR"] for r in csv.DictReader(open(p, newline="", encoding="utf-8")) if r.get("TR")]
    if not trs:
        return f"{iso}'s WHO baseline file is empty."
    return f"{iso}'s WHO weekly rows end at {max(trs)}."


def collect_prompt(w, tag):
    iso, country = w["iso"], w["country"]
    s, e = w["window_start"], w["window_end"]
    lp = w["latest_positive_observation"] or "none on record"
    who_extent = who_extent_text(iso)
    return f"""RECENCY PASS {tag} - {country} ({iso}). Stage: COLLECT (you are Agent 1 of a 2-stage recency pass).

SCOPE: one gap only - from the day after {iso}'s latest observation to the present.
  Window: {s} to {e}  ({w['window_days']} days)
  Latest observation in any layer (JHU/WHO/AI): {w['latest_observation']}
  Latest POSITIVE observation: {lp}
Do NOT search, add, revise or retract anything for periods before {s}. Historical gaps are out
of scope for this pass, however tempting. The effective gap files list many older gaps; ignore
them. Your target is this single trailing window.

WHAT TO PRODUCE in ./data/{iso}/cholera_data_ai.csv (via py/add_observation.py only):
  1. Case/death counts for periods inside the window, at national level first, then ADM1
     where sources give it. Prefer period counts (weekly, monthly, epi-week ranges).
  2. Cumulative-to-date figures (e.g. "since 1 January 2026") are useful even though their TL
     falls before {s}: record them only when the cumulative END date falls inside the window,
     keep the source's own start date as TL, and say "cumulative since <date>" in --note.
     The weekly builder decumulates chains against existing rows. Do not hand-difference.
  3. A zero row (add-zero) ONLY with explicit evidence that {iso} had no cholera during a stated
     part of the window and surveillance was operating (e.g. a MoH/WHO statement of zero cases,
     an outbreak declared over with a date). A country's absence from a multi-country list is NOT
     evidence of zero. Never label a zero Surveillance_Gap.
  4. Presence without a count -> py/add_observation.py add-presence, not a data row.

TAGGING (mandatory): begin every --note you pass with "[RECENCY-{tag}]". Also put
"[RECENCY-{tag}]" at the start of --discovery when registering sources. Stage 2 audits exactly
the rows carrying this tag.

DEDUP before every add:
  - ./data/{iso}/cholera_data_who.csv is the WHO dashboard baseline{who_feed_text()}.
    {who_extent} Do not re-enter WHO dashboard weekly numbers as AI rows. A WHO AFRO
    bulletin or sitrep that restates the same week is a duplicate; one that adds ADM1 detail,
    deaths, or weeks the dashboard lacks is not.
  - Check ./data/{iso}/cholera_data_ai.csv for rows already covering the same period and
    location (grep by TL/TR; do not load very large files wholesale). Do not read
    ./data/{iso}/cholera_data_jhu.csv in full - it can be tens of thousands of rows, and JHU
    ends in early 2025 so it cannot overlap this window anyway.
  - When national and provincial rows cover the same period, say in --note which is the primary
    count ("National total" / "Provincial subset - do not sum with national row").

WHERE RECENT DATA LIVES (lag is 1-6 weeks; the last weeks of the window may not be published yet):
  WHO AFRO weekly bulletins on outbreaks and other emergencies; WHO multi-country cholera
  external situation reports (monthly); WHO Disease Outbreak News; Africa CDC weekly epidemic
  intelligence reports; ECDC Communicable Disease Threats Reports (monthly cholera roundup);
  ReliefWeb / OCHA sitreps and flash updates; UNICEF humanitarian sitreps; IFRC DREF/appeal
  updates; MSF; the national public health institute / MoH sitreps and press releases named in
  ./reference/country_profiles.json (health-ministry domains, search languages, local disease
  terms); national news in the local languages listed there. Also run
  `python3 -I -B py/xref_harvest.py queue {iso}` and use any lead whose period falls in the
  window (add it yourself with add_observation.py; do NOT run `xref_harvest.py apply`).

RELIEFWEB: the reliefweb.int website refuses automated fetches (HTTP 403), but its API works.
  Use it - it is the main home of OCHA, UNICEF, Health Cluster, IFRC DREF and WHO sitreps:
    python3 -I -B py/reliefweb.py search --country {iso} --query cholera --from {s}
    python3 -I -B py/reliefweb.py search --query "cholera" --from {s} --limit 50   (multi-country)
    python3 -I -B py/reliefweb.py get <url_alias> --download cache/reliefweb/{iso}
  `get` prints the stored report text; --download saves the PDF attachments (they download
  normally). Cite the report's url_alias in metadata. Never guess a ReliefWeb URL - search for it.
  Never write the API appname anywhere; the tool keeps it out of its output.

METHOD: follow ./templates/template_search_protocol.txt for batch structure and yield
accounting, restricted to this window. Stopping rule unchanged: at least 3 batches of 20, then
stop at 3 consecutive batches below 5% yield, or 12 batches. Every query should carry the
window's time constraint (months/year, "2026", epi-week numbers).

RESUMING: if ./data/{iso}/search_log_recency_{tag}_agent1.txt already exists, an earlier
attempt was interrupted (network loss or the machine sleeping). Read it and ./data/{iso}/
workflow_state_recency_{tag}.json if present. Keep every row it wrote (find them by the
[RECENCY-{tag}] tag), do not repeat its queries, and continue from the next batch number,
APPENDING to the log under a line "=== RESUMED <timestamp> ===". Batch and yield counts carry
over, so the stopping rule applies to the combined run.

FILES:
  - Log to ./data/{iso}/search_log_recency_{tag}_agent1.txt. Create it at once with a header
    (country, window, start time) - or append, if resuming. Do NOT write or overwrite ./data/{iso}/search_log_agent_1.txt
    or any other search_log_agent_*.txt - those are the full-run logs.
  - Do NOT write ./data/{iso}/workflow_state.json or search_report.txt. If you need state, use
    ./data/{iso}/workflow_state_recency_{tag}.json.
  - Never touch cholera_data_jhu.csv / cholera_data_who.csv (they are locked), the dashboard, or
    any other country's directory.

FINISH: run `python3 py/validate_quality.py {iso}` and fix any ERROR on your own rows (via
py/revise_observation.py --agent recency). End the log with a summary: batches run and yield per batch, rows
added (Index numbers), sources registered, which parts of the window are now covered, which
remain empty and why (not yet published / no surveillance / quiet). The LAST line of the log
must be exactly:
RECENCY-STAGE-COMPLETE {tag} collect {iso}
The runner treats the stage as unfinished without it and will run you again. Write it only when
you are really done. Then stop - stage 2 is run by the runner, not by you."""


def audit_prompt(w, tag):
    iso, country = w["iso"], w["country"]
    s, e = w["window_start"], w["window_end"]
    return f"""RECENCY PASS {tag} - {country} ({iso}). Stage: AUDIT (you are Agent 7 of a 2-stage recency pass).

SCOPE: audit ONLY the rows of ./data/{iso}/cholera_data_ai.csv whose processing_notes contain
"[RECENCY-{tag}]", written by stage 1 for the window {s} to {e}. Do not re-audit the rest of the
dataset and do not rewrite the full-run search_report.txt. Read stage 1's log first:
./data/{iso}/search_log_recency_{tag}_agent1.txt. If it does not exist, stage 1 did not run:
write your log saying so and stop.

Do not load ./data/{iso}/cholera_data_jhu.csv wholesale (it can be tens of thousands of rows and
ends in early 2025, before this window). Filter rows with python/csv or grep.

For EVERY tagged row (or all of them if there are many - no sampling below 30 rows):
  1. Fetch the cited URL and confirm the quoted text and numbers are in it. Confirm the period
     type (weekly vs cumulative vs year-to-date) and the dates were read correctly.
  2. Duplication: not a restatement of a WHO dashboard week already in
     ./data/{iso}/cholera_data_who.csv; not a duplicate of another AI row; national vs ADM1
     roles stated so nothing double-counts.
  3. Plausibility: deaths <= sCh, cCh <= sCh, CFR, epidemic-curve continuity with the WHO
     baseline weeks just before the window, and consistency with neighbouring countries.
  4. Zero rows: explicit evidence of absence with surveillance operating; Documented_Absence
     only when the source states it. A zero inferred from silence must be retracted.
  5. Confidence weight matches the source tier.
Retract or correct with `py/revise_observation.py --agent recency-audit` (never hand-edit the
CSVs); always give --reason, and prefix it with "[RECENCY-{tag} AUDIT]".

Then run `python3 py/validate_quality.py {iso}`; it must exit 0.

If ./data/{iso}/search_log_recency_{tag}_agent7.txt already exists, an earlier audit was
interrupted: append under "=== RESUMED <timestamp> ===", re-check whatever it did not finish,
and check ALL tagged rows including any the collector added after it (a resumed collector may
have added more).

FILES:
  - Log to ./data/{iso}/search_log_recency_{tag}_agent7.txt (create at start, or append). Do NOT overwrite
    search_log_agent_7.txt or workflow_state.json.
  - APPEND (do not replace) a section to ./data/{iso}/search_report.txt headed
    "=== RECENCY PASS {tag}: window {s} to {e} ===" giving: rows checked, kept, corrected,
    retracted (with Index numbers and reasons), sources added, part of the window now covered,
    what remains empty and why, and the validator result. Keep it under 40 lines. If a
    section for this pass is already there from an interrupted audit, add an
    "(addendum)" section rather than duplicating it.
  - Do not touch baselines, the dashboard, or other countries.

The LAST line of your log must be exactly:
RECENCY-STAGE-COMPLETE {tag} audit {iso}
The runner treats the audit as unfinished without it. Write it only when you are really done."""


def rw_collect_prompt(w, tag):
    """ReliefWeb top-up: one source, swept exhaustively, for a country whose main
    recency collector ran before py/reliefweb.py existed."""
    iso, country = w["iso"], w["country"]
    s, e = w["window_start"], w["window_end"]
    return f"""RECENCY PASS {tag} - RELIEFWEB TOP-UP - {country} ({iso}). Stage: RWCOLLECT.

WHY: ReliefWeb holds most OCHA, UNICEF, Health Cluster, IFRC DREF, WHO and NGO sitreps, and
reliefweb.int pages return HTTP 403 to fetch tools, so a collector that searched the web (log
./data/{iso}/search_log_recency_{tag}_agent1.txt) can miss them. This stage sweeps ReliefWeb
exhaustively through its API (py/reliefweb.py) - ReliefWeb only, same window.

WINDOW (unchanged from the main pass): {s} to {e}.
Read the main collector's log first: what it found, its dedup notes, and the ReliefWeb leads it
could not open. Do not repeat its non-ReliefWeb work, and do not search other sources except to
open a document a ReliefWeb report links to.

METHOD - exhaustive enumeration, not query batches:
  1. List every ReliefWeb report tagged {iso} in the window:
       python3 -I -B py/reliefweb.py search --country {iso} --from {s} --to {e} --limit 200
     (page with --offset if totalCount > 200). Screen EVERY title.
  2. List multi-country cholera reports in the window that may carry {iso} figures:
       python3 -I -B py/reliefweb.py search --query cholera --from {s} --to {e} --limit 200
     plus "acute watery diarrhoea", "AWD", the French/Portuguese/Arabic terms for cholera in
     ./reference/country_profiles.json, and "epidemic", "outbreak", "weekly bulletin on outbreaks".
  3. Scope is decided by the PERIOD the figures describe, not the publication date. Figures for
     periods inside {s}..{e} are in scope even if published later (widen --to to today to catch
     them); figures only for periods before {s} are out of scope, however recent the report.
  4. For each candidate: `py/reliefweb.py get <url_alias> --download cache/reliefweb/{iso}`,
     read the body and the attachments, extract {iso} cholera counts for periods in the window.
  Done when every listed report has been screened. Log each report: url_alias, title, decision
  (row / presence / no {iso} data / out of window) - this replaces the batch-yield accounting,
  because the source is enumerated completely rather than sampled.

RULES (same as the main pass):
  - Write only via py/add_observation.py. Begin every --note with "[RECENCY-{tag}-RW]" and every
    --discovery with "[RECENCY-{tag}-RW]". Cite the report's url_alias in metadata.
  - Dedup against ./data/{iso}/cholera_data_who.csv ({who_extent_text(iso)}) and against
    existing AI rows, including the main pass's [RECENCY-{tag}] rows. A sitrep restating a WHO
    dashboard week is a duplicate; one adding ADM1 detail, deaths, or missing weeks is not.
  - Cumulative-to-date figures: record only when the cumulative END date is inside the window;
    keep the source's start date as TL; say "cumulative since <date>" in --note.
  - Zero rows only with an explicit statement of no cholera and operating surveillance. Absence
    from a multi-country list is NOT zero. Presence without a count -> add-presence.
  - National vs provincial: say which is the primary count in --note.
  - Never write the ReliefWeb appname anywhere. Do not read cholera_data_jhu.csv wholesale.

FILES: log to ./data/{iso}/search_log_recency_{tag}_rw.txt (create, or append under
"=== RESUMED <timestamp> ===" if it exists from an interrupted attempt - keep its rows and
continue). Do not touch the main pass's logs, workflow_state*.json, search_report.txt,
baselines, the dashboard, or other countries.

FINISH: run `python3 py/validate_quality.py {iso}` (must exit 0). Summarise: reports screened,
rows added (Index numbers), sources registered, what the window now has from ReliefWeb.
The LAST line of the log must be exactly:
RECENCY-STAGE-COMPLETE {tag} rwcollect {iso}"""


def rw_audit_prompt(w, tag):
    iso, country = w["iso"], w["country"]
    s, e = w["window_start"], w["window_end"]
    return f"""RECENCY PASS {tag} - RELIEFWEB TOP-UP - {country} ({iso}). Stage: RWAUDIT.

Audit ONLY rows of ./data/{iso}/cholera_data_ai.csv whose processing_notes contain
"[RECENCY-{tag}-RW]" (window {s} to {e}). Read ./data/{iso}/search_log_recency_{tag}_rw.txt
first; if it does not exist the top-up did not run - log that and finish. If it lists no rows,
confirm that against the CSV, log it, and finish.

For every tagged row: re-open the cited report (`python3 -I -B py/reliefweb.py get <url_alias>`
and its attachment) and confirm the quote, numbers, period type and dates; check it duplicates
neither a WHO dashboard week in ./data/{iso}/cholera_data_who.csv nor another AI row (including
the main pass's [RECENCY-{tag}] rows); check deaths <= sCh, CFR, curve continuity, national vs
ADM1 roles, zero-row evidence, and confidence vs source tier. Correct or retract with
py/revise_observation.py --agent rw-audit, --reason prefixed "[RECENCY-{tag}-RW AUDIT]". Never hand-edit CSVs.
Then `python3 py/validate_quality.py {iso}` must exit 0.

FILES: log to ./data/{iso}/search_log_recency_{tag}_rwaudit.txt (create, or append if resuming).
APPEND to ./data/{iso}/search_report.txt a section "=== RECENCY PASS {tag}: RELIEFWEB TOP-UP ==="
(under 20 lines: rows checked/kept/corrected/retracted with Index numbers, validator result).
Never write the ReliefWeb appname. Do not touch other files or countries.
The LAST line of your log must be exactly:
RECENCY-STAGE-COMPLETE {tag} rwaudit {iso}"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("iso", nargs="?")
    ap.add_argument("stage", nargs="?", choices=["collect", "audit", "rwcollect", "rwaudit"])
    ap.add_argument("--tag", required=True, help="pass tag, e.g. 20261116")
    ap.add_argument("--end", default=date.today().isoformat(), help="window end (default today)")
    ap.add_argument("--windows", action="store_true", help="print the frozen window table")
    ap.add_argument("--recency", default=str(RECENCY),
                    help="recency table to compute new windows from "
                         "(default reference/effective_surveillance_recency.csv)")
    ap.add_argument("--no-freeze", action="store_true",
                    help="do not write reference/recency_windows_<tag>.csv if it does not "
                         "exist yet; compute the windows only (dry runs)")
    a = ap.parse_args()
    end = datetime.strptime(a.end, "%Y-%m-%d").date()
    w = load_or_freeze_windows(a.tag, end, Path(a.recency), freeze=not a.no_freeze)
    if a.windows:
        for iso in sorted(w, key=lambda i: w[i]["window_start"]):
            r = w[iso]
            print(f"{iso}  {r['window_start']} .. {r['window_end']}  ({r['window_days']} d)  "
                  f"last positive {r['latest_positive_observation'] or '-'}")
        return 0
    if not a.iso or not a.stage:
        ap.error("iso and stage are required unless --windows")
    iso = a.iso.upper()
    if iso not in w:
        print(f"no recency window for {iso}", file=sys.stderr)
        return 2
    fn = {"collect": collect_prompt, "audit": audit_prompt,
          "rwcollect": rw_collect_prompt, "rwaudit": rw_audit_prompt}[a.stage]
    print(fn(w[iso], a.tag))
    return 0


if __name__ == "__main__":
    sys.exit(main())
