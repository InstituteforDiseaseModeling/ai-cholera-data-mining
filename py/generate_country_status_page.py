#!/usr/bin/env python3
"""Build the country run-status table.

Writes two things from one shared fragment:
  dashboard/country_status.html   standalone page
  dashboard/dashboard.html        injected between the COUNTRY-STATUS markers

and, below it in both, a separate "Pilot countries" section (between the
PILOT-COUNTRIES markers in the dashboard) for countries outside the 40 that
were processed because they were named (reference/pipeline_countries.json,
pilot=true; currently Nepal and Bangladesh). Both country sets come from py/scope.py:
mosaic_isos() for the table and every total, pilot_order() for the pilot
section. Nothing iterates over data/* directories, so a pilot's files can
never enter the 40-country table or its totals.

The pilot section has one tall row per country, in the order the pilots were
added: its status, then a note (with a warning for a country in
PILOT_WARNINGS), then its weekly-series figure.

The table answers one question: what has the pipeline done to each country?
Data-quality questions (how much of a series is a real measurement rather than a
model fill) belong on a separate evidence page, not here.

It replaces the `status` column of dashboard/completion_checklist.csv, which was
derived from whether a country's output files exist. Every country has files
from an earlier pipeline run, so that column read COMPLETED for all 40 while the
current re-run had finished four.

Sources:
  reference/run_manifest.csv                        the current cycle: agents run this cycle
  reference/run_manifest*.csv                       last run (full cycles and recency passes)
  data/{ISO}/search_log_agent_{1..7}.txt            agents that ran in an earlier cycle
  data/{ISO}/search_report.txt                      evidence of a full pass
  reference/effective_surveillance_recency.csv      last observation / positive
  data/{ISO}/cholera_data_ai.csv, metadata_ai.csv   current data description

Nothing is read from file modification times: a checkout, a copy or a backup
rewrites them, so they date the file, not the run.

It also patches the dashboard's computed figures (<!--STAT:...--> spans) from
py/coverage_stats.py, and fails if they cannot be computed.

Everything is scoped under .cs-wrap and prefixed cs- so the fragment cannot
disturb the production dashboard's own styles or scripts.

Usage:
    python py/generate_country_status_page.py
"""

import collections
import csv
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from html import escape as html_escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "py"))
import coverage_stats  # noqa: E402  (the computed STAT figures and the recency file)
import scope  # noqa: E402  (mosaic_isos() for the table, pilot_isos() for the pilot section)
from stamp_figure_versions import pilot_figure_version  # noqa: E402

OUT_PAGE = ROOT / "dashboard" / "country_status.html"
DASHBOARD = ROOT / "dashboard" / "dashboard.html"
MARK_START = "<!-- COUNTRY-STATUS:START -->"
MARK_END = "<!-- COUNTRY-STATUS:END -->"
PILOT_START = "<!-- PILOT-COUNTRIES:START -->"
PILOT_END = "<!-- PILOT-COUNTRIES:END -->"
CYCLE_MANIFEST = ROOT / "reference" / "run_manifest.csv"   # the current full cycle
COMPLETED = {"done", "done_noyield"}
# Pilot countries whose data must not be used: (warning, reason), shown at the
# top of the country's note in the pilot section. Remove an entry when the
# country's data are fit to use.
PILOT_WARNINGS = {
    "BGD": ("Do not use these data.",
            "Bangladesh is shown for demonstration purposes only: its data are almost "
            "certainly incomplete."),
}

AGENT_NAMES = {
    1: "Baseline collection",
    2: "Geographic expansion",
    3: "Zero-transmission validation",
    4: "Obscure sources",
    5: "Cross-reference integration",
    6: "Gap context",
    7: "Quality audit",
}

QUAL_ORDER = {"running now": 0, "refreshed this cycle": 1, "awaiting refresh": 3}

DOT_NOTE = {"now": "ran in the current refresh",
            "prev": "ran in an earlier cycle",
            "never": "has never run"}

# (header, sort type, tooltip, extra css class)
# The tooltips replace a glossary at the foot of the page: a reader who wonders
# what a column means looks at the column, not at prose several screens below.
COLUMNS = [
    ("ISO", "text", "ISO 3166-1 alpha-3 country code.", ""),
    ("Country", "text",
     "The 40 MOSAIC framework countries. Data collection is restricted to "
     "these; no others are processed.", ""),
    ("Pipeline state", "num",
     "<b>Complete</b> means all seven agents have written their search logs "
     "for this country and the quality audit has written its report. The line "
     "beneath describes the current refresh cycle: <i>running now</i>, "
     "<i>refreshed this cycle</i>, <i>refreshing, n of 7</i> (interrupted "
     "part-way; everything collected is kept and it resumes rather than "
     "restarting), <i>refresh attempt failed</i>, or <i>awaiting refresh</i> "
     "(not yet revisited, existing data stands). Sorts by refresh progress, "
     "not alphabetically.", ""),
    ("Agents run", "num",
     "The seven search agents in order. <b>Green</b> ran in the current "
     "refresh; <b>grey</b> ran in an earlier cycle, so the work exists but is "
     "not recent; <b>outline</b> has never run. Hover a square for that "
     "agent's role.", ""),
    ("Last run", "text",
     "When the pipeline last finished a run for this country (a full "
     "seven-agent pass or a recency pass, from the run manifests), and in "
     "green the number of observations that run added. A dash means no run is "
     "recorded.", ""),
    ("Last observation", "text",
     "End date of the most recent observation on file, from any source. Hover "
     "a value for the most recent observation that reported at least one "
     "<i>case</i> — the two can be years apart, because a recent record of "
     "absence makes a country look current when nothing positive has been "
     "measured for a long time.", "cs-tip-right"),
    ("Current data", "num",
     "Observations and registered sources (rows of cholera_data_ai.csv and "
     "metadata_ai.csv) now held in the AI layer, and the period they span. "
     "This is the AI enhancement only; it sits alongside the JHU and WHO "
     "baseline data rather than replacing it. Sorts by observation count.",
     "cs-tip-right"),
]

FRAGMENT_CSS = """
<style>
.cs-wrap { font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
           color:#1a1a1a; }
.cs-wrap .cs-intro { color:#6b6b6b; margin:0 0 .4rem; font-size:.95rem; }
.cs-wrap .cs-hint { color:#6b6b6b; font-size:.83rem; margin:.9rem 0 0; }
.cs-wrap table.cs-table { border-collapse:collapse; width:100%; font-size:.9rem;
                          margin-top:.7rem; background:none; }
.cs-wrap .cs-table th, .cs-wrap .cs-table td {
    padding:.42rem .5rem; border-bottom:1px solid #e6e6e6; text-align:left;
    white-space:nowrap; background:none; }
.cs-wrap .cs-table th {
    font-size:.74rem; text-transform:uppercase; letter-spacing:.03em;
    color:#6b6b6b; font-weight:600; position:relative; cursor:pointer;
    -webkit-user-select:none; user-select:none; border-bottom:1px solid #d5d5d5; }
.cs-wrap .cs-table th:hover .cs-lbl { color:#1a1a1a; }
.cs-wrap .cs-arw { margin-left:.25rem; font-size:.7rem; }
/* Hover box on the heading, in place of a glossary at the foot of the page. */
.cs-wrap .cs-tip {
    display:none; position:absolute; top:100%; left:0; z-index:60;
    width:19rem; margin-top:.3rem; padding:.6rem .7rem;
    background:#1f2430; color:#f2f2f2; border-radius:6px;
    font-size:.79rem; font-weight:400; line-height:1.45;
    text-transform:none; letter-spacing:0; white-space:normal;
    box-shadow:0 8px 22px rgba(0,0,0,.22); }
.cs-wrap .cs-tip.cs-tip-right { left:auto; right:0; }
.cs-wrap .cs-tip b { color:#fff; }
.cs-wrap .cs-table th:hover .cs-tip { display:block; }
.cs-wrap .cs-iso { font-weight:600; }
.cs-wrap .cs-dt { color:#6b6b6b; font-variant-numeric:tabular-nums; font-size:.86rem; }
.cs-wrap .cs-desc { font-size:.86rem; }
.cs-wrap .cs-table:not(.cs-pilot-table) td.cs-desc { white-space:normal; min-width:8rem; }
.cs-wrap .cs-nw { white-space:nowrap; }
.cs-scroll { overflow-x:auto; }
.cs-wrap .cs-delta { color:#12602c; font-weight:600; }
.cs-wrap .cs-table th .cs-delta { text-transform:none; letter-spacing:0; }
.cs-wrap .cs-pill { display:inline-block; padding:.05rem .45rem; border-radius:10px;
                    font-size:.78rem; }
.cs-wrap .cs-pill.ok   { background:#e7f4ec; color:#12602c; }
.cs-wrap .cs-pill.run  { background:#e7eefb; color:#15407f; }
.cs-wrap .cs-pill.warn { background:#fdf1e2; color:#8a5200; }
.cs-wrap .cs-pill.wait { background:#f2f2f2; color:#555; }
.cs-wrap .cs-qual { display:block; font-size:.74rem; margin-top:.1rem; }
.cs-wrap .cs-qual.ok { color:#12602c; } .cs-wrap .cs-qual.run { color:#15407f; }
.cs-wrap .cs-qual.warn { color:#8a5200; } .cs-wrap .cs-qual.wait { color:#6b6b6b; }
.cs-wrap .cs-dots { display:inline-flex; gap:2px; }
.cs-wrap .cs-dots i { width:16px; height:16px; border-radius:3px; font-style:normal;
                      font-size:.68rem; line-height:16px; text-align:center;
                      cursor:default; }
.cs-wrap .cs-dots i.now   { background:#1b7f3b; color:#fff; }
.cs-wrap .cs-dots i.prev  { background:#d8d8d8; color:#6b6b6b; }
.cs-wrap .cs-dots i.never { background:#fff; color:#c8c8c8;
                            box-shadow:inset 0 0 0 1px #e6e6e6; }
</style>
"""

# Bound to the 40-country .cs-table only, so it cannot interfere with the
# dashboard's other tables or with the pilot table's row groups. Values come
# from each cell's data-sort attribute, so display formatting (green deltas,
# agent squares, "n of 7") never affects ordering.
# Without JS the table still renders in its default order: running, then
# refreshed, then partially refreshed, then awaiting.
SCRIPT = """
<script>
(function () {
  document.querySelectorAll('.cs-table:not(.cs-pilot-table) thead th').forEach(function (th) {
    th.addEventListener('click', function () {
      var head = th.parentNode, tb = th.closest('table').tBodies[0];
      var idx = Array.prototype.indexOf.call(head.children, th);
      var num = th.dataset.type === 'num';
      var asc = th.dataset.dir !== 'asc';
      Array.prototype.forEach.call(head.children, function (o) {
        o.removeAttribute('data-dir');
        var a = o.querySelector('.cs-arw'); if (a) a.textContent = '';
      });
      th.dataset.dir = asc ? 'asc' : 'desc';
      var arw = th.querySelector('.cs-arw');
      if (arw) arw.textContent = asc ? '\\u25B2' : '\\u25BC';
      var rows = Array.prototype.slice.call(tb.rows);
      rows.sort(function (a, b) {
        var x = a.cells[idx].getAttribute('data-sort') || '';
        var y = b.cells[idx].getAttribute('data-sort') || '';
        if (num) { return asc ? (parseFloat(x) || 0) - (parseFloat(y) || 0)
                              : (parseFloat(y) || 0) - (parseFloat(x) || 0); }
        return asc ? x.localeCompare(y) : y.localeCompare(x);
      });
      rows.forEach(function (r) { tb.appendChild(r); });
    });
  });
})();
</script>
"""


# --------------------------------------------------------------- collection --

def read_csv(path):
    p = Path(path)
    if not p.exists():
        return []
    with open(p, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def count_rows(path):
    return len(read_csv(path))


def agents_run(iso, cycle_row):
    """State of each of the seven agents: 'now' | 'prev' | 'never'.

    'now' comes from the country's row in the current cycle's manifest
    (reference/run_manifest.csv): all seven for a completed run, the first K
    for incomplete_Kof7. A refused or failed attempt adds none, so a spend
    limit that turns a country away in three seconds does not mark it run.

    'prev' means the canonical log (search_log_agent_{k}.txt) exists from an
    earlier cycle. Only the exact canonical names count: legacy renames
    (search_log_agent_N_legacy_*.txt) and recency-pass logs are not agents of
    a full pass.
    """
    status = (cycle_row or {}).get("status", "")
    m = re.fullmatch(r"incomplete_([0-7])of7", status)
    n_now = 7 if status in COMPLETED else int(m.group(1)) if m else 0
    out = []
    for k in range(1, 8):
        if k <= n_now:
            out.append("now")
        elif (ROOT / "data" / iso / f"search_log_agent_{k}.txt").exists():
            out.append("prev")
        else:
            out.append("never")
    return out


def has_full_pass(iso):
    """All seven canonical agent logs and the quality audit's report exist."""
    d = ROOT / "data" / iso
    return (d / "search_report.txt").exists() and all(
        (d / f"search_log_agent_{k}.txt").exists() for k in range(1, 8))


def _int(v):
    try:
        return int(v or 0)
    except ValueError:
        return 0


def productive(r):
    """A run that did something: it completed, or it changed the data. An
    exhausted spend limit refuses each country in about three seconds and still
    writes a manifest row; that is not a run."""
    return (r.get("status") in COMPLETED
            or _int(r.get("rows_after")) != _int(r.get("rows_before"))
            or _int(r.get("sources_after")) != _int(r.get("sources_before")))


def last_runs():
    """{iso: latest productive row} across every reference/run_manifest*.csv:
    the full cycles and the recency passes, by finish time."""
    best = {}
    for path in sorted((ROOT / "reference").glob("run_manifest*.csv")):
        for r in read_csv(path):
            iso = r.get("iso")
            if iso and productive(r) and \
                    (r.get("finished") or "") > (best.get(iso, {}).get("finished") or ""):
                best[iso] = r
    return best


def data_span(iso):
    rows = read_csv(ROOT / "data" / iso / "cholera_data_ai.csv")
    yrs = [r["TL"][:4] for r in rows if (r.get("TL") or "")[:4].isdigit()]
    yrs += [r["TR"][:4] for r in rows if (r.get("TR") or "")[:4].isdigit()]
    return (min(yrs), max(yrs)) if yrs else ("", "")


def active_countries():
    try:
        ps = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout
    except Exception:
        return set()
    out = set()
    for line in ps.splitlines():
        parts = line.split()
        if len(parts) > 2 and line.startswith("claude -p ") \
           and len(parts[2]) == 3 and parts[2].isupper():
            out.add(parts[2])
    return out


def run_context():
    """Manifest-derived state shared by the MOSAIC table and the pilot section."""
    cycle = {}
    rows = read_csv(CYCLE_MANIFEST)
    for r in rows:
        iso = r.get("iso")
        if iso and (r.get("finished") or "") >= (cycle.get(iso, {}).get("finished") or ""):
            cycle[iso] = r                   # the latest attempt this cycle
    starts = sorted(r["started"] for r in rows if r.get("started"))
    return {"cycle": cycle, "last": last_runs(), "active": active_countries(),
            "cycle_start": starts[0][:10] if starts else ""}


def status_row(iso, name, ctx, rec):
    """One country's pipeline state, agents, last run and AI-layer description."""
    st = ctx["cycle"].get(iso, {})
    flags = agents_run(iso, st)
    n_now = sum(1 for f in flags if f == "now")

    # The state describes the DATA and the qualifier the refresh. Calling a
    # country "Queued" implied it had never been processed, which was wrong
    # for all 40 of them.
    if has_full_pass(iso):
        state, cls = "Complete", "ok"
    elif n_now:
        state, cls = "In progress", "warn"
    else:
        state, cls = "Not yet processed", "wait"

    if iso in ctx["active"]:
        qual, qcls = "running now", "run"
    elif n_now >= 7:
        qual, qcls = "refreshed this cycle", "ok"
    elif n_now:
        qual, qcls = f"refreshing, {n_now} of 7", "warn"
    elif st.get("status") in ("failed", "timeout"):
        qual, qcls = "refresh attempt failed", "warn"
    else:
        qual, qcls = "awaiting refresh", "wait"

    last = ctx["last"].get(iso, {})
    delta = _int(last.get("rows_after")) - _int(last.get("rows_before"))
    when = (last.get("finished") or "")[:16]

    lo, hi = data_span(iso)
    r = rec.get(iso, {}) or {}
    return {
        "iso": iso, "name": name,
        "state": state, "cls": cls, "qual": qual, "qcls": qcls,
        "flags": flags, "n_agents": n_now,
        "last_run": when, "delta": delta,
        "last_obs": r.get("latest_observation", ""),
        "last_positive": r.get("latest_positive_observation", ""),
        "obs": count_rows(ROOT / "data" / iso / "cholera_data_ai.csv"),
        "sources": count_rows(ROOT / "data" / iso / "metadata_ai.csv"),
        "span": f"{lo}–{hi}" if lo else "",
        "manifest_status": st.get("status", ""),
    }

def collect(ctx=None):
    """The 40 MOSAIC countries (scope.mosaic_isos()); pilots never appear here."""
    ctx = ctx or run_context()
    rec = {r["iso_code"]: r for r in
           coverage_stats.read_rows(coverage_stats.input_dir() / coverage_stats.RECENCY)}
    return [status_row(iso, scope.country_name(iso), ctx, rec) for iso in scope.mosaic_isos()]


def weekly_counts(iso):
    """Weeks in a pilot's typed series: (suspected observed, suspected
    undistributed, confirmed observed), from data/{ISO}/cholera_weekly_*.csv."""
    s = read_csv(ROOT / "data" / iso / f"cholera_weekly_{iso}.csv")
    c = read_csv(ROOT / "data" / iso / f"cholera_weekly_confirmed_{iso}.csv")
    meth = [r.get("disaggregation_method", "") for r in s]
    return (sum(1 for m in meth if m == "observed"),
            sum(1 for m in meth if m == "undistributed"),
            sum(1 for r in c if r.get("disaggregation_method", "observed") == "observed"))


def holdout_reasons(iso):
    """National values the typed builder held out of a pilot's series, by
    reason, most frequent first: [(reason, count)], from
    data/{ISO}/builder_holdout.csv (py/build_weekly_timeseries.py)."""
    rows = read_csv(ROOT / "data" / iso / "builder_holdout.csv")
    return collections.Counter(r.get("reason", "").strip() or "no reason given"
                               for r in rows).most_common()


def collect_pilots(ctx=None):
    """Pilot countries that have been processed (data/{ISO}/ exists), in the
    order they were added (scope.pilot_order()). Coverage and recency come from
    reference/pilot/ (the build's copy of it), which analyze_effective_gaps.py
    writes for pilots instead of the shared files."""
    ctx = ctx or run_context()
    ref = coverage_stats.input_dir() / "pilot"
    pilots = coverage_stats.pilots_with_data()
    # A processed pilot without its coverage files is an error, not a blank row.
    rec = {r["iso_code"]: r for r in coverage_stats.read_rows(ref / coverage_stats.RECENCY)} \
        if pilots else {}
    cov = {r["iso_code"]: r for r in coverage_stats.read_rows(ref / coverage_stats.EFFECTIVE)} \
        if pilots else {}
    out = []
    for iso in scope.pilot_order():
        d = ROOT / "data" / iso
        if not d.is_dir():
            continue
        r = status_row(iso, scope.country_name(iso), ctx, rec)
        # A finished manifest row outranks a matching process: the session that
        # finishes a pilot also publishes the page, so it is still alive then.
        if r["manifest_status"] in COMPLETED and r["qual"] == "running now":
            r["qual"], r["qcls"] = ("refreshed this cycle", "ok") if r["n_agents"] >= 7 \
                else (f"refreshing, {r['n_agents']} of 7", "warn")
        meta = scope.country_meta(iso)
        fig = ROOT / "figures" / "pilot" / iso / f"cholera_timeseries_{iso}.png"
        r.update({
            "subregion": meta.get("subregion", ""),
            "prefix": scope.location_prefix(iso),
            "tag": scope.pilot_tag(iso) or "",
            "presence": count_rows(d / "cholera_presence_ai.csv"),
            "coverage": cov.get(iso, {}),
            "weeks": weekly_counts(iso),
            "holdout": holdout_reasons(iso),
            "figure": f"../figures/pilot/{iso}/{fig.name}" if fig.exists() else "",
            "report": (d / "search_report.txt").exists(),
        })
        out.append(r)
    return out


# ------------------------------------------------------------------ render --

def sort_key(r):
    return (QUAL_ORDER.get(r["qual"], 2), -r["n_agents"], r["iso"])


def state_rank(r):
    """Numeric sort value for the pipeline-state column.

    Alphabetical order there is meaningless - every row begins "Complete" - so
    it sorts on refresh progress instead.
    """
    return QUAL_ORDER.get(r["qual"], 2) * 10 + (7 - r["n_agents"])


def agent_dots(flags):
    out = [f'<i class="{s}" title="Agent {i}: {AGENT_NAMES[i]} &mdash; {DOT_NOTE[s]}">'
           f'{i}</i>' for i, s in enumerate(flags, start=1)]
    return f'<span class="cs-dots">{"".join(out)}</span>'


def fragment(rows, cycle_start=""):
    """The self-contained table: css, intro, table, script."""
    n_full = sum(1 for r in rows if r["state"] == "Complete")
    n_ref = sum(1 for r in rows if r["qual"] == "refreshed this cycle")
    n_part = sum(1 for r in rows if r["qual"] == "running now" or r["qual"].startswith("refreshing"))
    n_wait = len(rows) - n_ref - n_part       # awaiting refresh, or a failed attempt to retry
    tot_obs = sum(r["obs"] for r in rows)
    tot_src = sum(r["sources"] for r in rows)

    head = []
    for label, typ, tip, extra in COLUMNS:
        suffix = (' <span class="cs-delta">(obs. added)</span>'
                  if label == "Last run" else "")
        head.append(f'<th data-type="{typ}"><span class="cs-lbl">{label}{suffix}'
                    f'<span class="cs-arw"></span></span>'
                    f'<span class="cs-tip {extra}">{tip}</span></th>')

    body = []
    for r in sorted(rows, key=sort_key):
        delta = (f'<small class="cs-delta" title="observations added by that run">'
                 f'+{r["delta"]:,}</small>' if r["delta"] > 0 else "")
        parts = [f'{r["obs"]:,} observations', f'{r["sources"]:,} sources', r["span"]]
        desc = " &middot; ".join(f'<span class="cs-nw">{p}</span>' for p in parts if p)
        pos = (f' title="most recent observation reporting at least one case: '
               f'{r["last_positive"]}"' if r["last_positive"] else "")
        body.append(
            f'<tr>'
            f'<td class="cs-iso" data-sort="{r["iso"]}">{r["iso"]}</td>'
            f'<td data-sort="{r["name"]}">{r["name"]}</td>'
            f'<td data-sort="{state_rank(r)}">'
            f'<span class="cs-pill {r["cls"]}">{r["state"]}</span>'
            f'<small class="cs-qual {r["qcls"]}">{r["qual"]}</small></td>'
            f'<td data-sort="{r["n_agents"]}">{agent_dots(r["flags"])}</td>'
            f'<td class="cs-dt" data-sort="{r["last_run"]}">'
            f'{r["last_run"] or "&mdash;"} {delta}</td>'
            f'<td class="cs-dt" data-sort="{r["last_obs"]}"{pos}>'
            f'{r["last_obs"] or "&mdash;"}</td>'
            f'<td class="cs-desc" data-sort="{r["obs"]}">{desc}</td>'
            f'</tr>')

    started = f" (started {cycle_start})" if cycle_start else ""
    return f"""<div class="cs-wrap">
{FRAGMENT_CSS}
<p class="cs-intro">{n_full} of {len(rows)} countries have completed a full
seven-agent pass. A refresh cycle re-runs every country, one or more at a time,
to add recent data and revisit historical sources; the qualifier beside each state
shows how far the current cycle{started} has got.
<b>{n_ref} refreshed, {n_part} in progress, {n_wait} awaiting refresh</b>
&mdash; {tot_obs:,} observations from {tot_src:,} registered sources in total.</p>
<p class="cs-hint">Hover a column heading for what it means. Click to sort.</p>
<div class="cs-scroll">
<table class="cs-table">
<thead><tr>{"".join(head)}</tr></thead>
<tbody>
{chr(10).join(body)}
</tbody></table>
</div>
{SCRIPT}
</div>"""


PILOT_CSS = """
<style>
.cs-wrap.cs-pilot { margin-top:2.4rem; padding-top:1.1rem; border-top:2px solid #e6e6e6; }
.cs-wrap .cs-pilot-h { font-size:1.15rem; margin:0 0 .4rem; }
.cs-wrap .cs-badge-pilot { display:inline-block; padding:.08rem .5rem; border-radius:10px;
    font-size:.7rem; font-weight:700; letter-spacing:.06em; vertical-align:middle;
    background:#efe5fb; color:#55288a; }
.cs-wrap .cs-pilot-note { border-left:3px solid #8a5cc2; background:#f9f5fe;
    padding:.6rem .85rem; margin:.5rem 0 .9rem; font-size:.88rem; }
.cs-wrap .cs-pilot-table th { cursor:default; }
.cs-wrap .cs-pilot-table td { white-space:normal; vertical-align:top; }
.cs-wrap .cs-pilot-sub { display:block; color:#6b6b6b; font-size:.78rem; }
/* One country per row group: its status, then its note, then its figure. */
.cs-wrap .cs-pilot-table tbody.cs-pilot-group td { border-bottom:none; }
.cs-wrap .cs-pilot-table tbody.cs-pilot-group { border-bottom:2px solid #d5d5d5; }
.cs-wrap .cs-pilot-table tr.cs-pilot-row > td { padding-top:.8rem; }
.cs-wrap .cs-pilot-table tr.cs-pilot-detail > td { padding:.3rem .5rem 1.3rem; }
.cs-wrap .cs-pilot-box { padding:.65rem .9rem; border:1px solid #e3e3e3; border-radius:6px;
    background:#fafafa; color:#333; font-size:.86rem; line-height:1.5; }
/* The dashboard justifies .academic-section paragraphs (line-height 1.8): not here. */
.cs-wrap .cs-pilot-box p { margin:0; text-align:left; line-height:1.5; }
.cs-wrap .cs-pilot-box p + p { margin-top:.45rem; }
.cs-wrap .cs-pilot-box.cs-pilot-warn { border-color:#e8c46e; border-left:4px solid #b7791f;
    background:#fff8e7; }
.cs-wrap .cs-pilot-warn-h { color:#6e4500; }
.cs-wrap .cs-pilot-fig { margin:.85rem 0 0; }
.cs-wrap .cs-pilot-fig img { display:block; max-width:100%; height:auto; border:1px solid #e6e6e6; }
/* Narrower than the table: each country's row stacks into a card with labelled
   fields, so its note and figure keep the section's width. */
.cs-wrap.cs-pilot { container-type:inline-size; }
@container (max-width: 840px) {
  .cs-wrap .cs-pilot-table, .cs-wrap .cs-pilot-table tbody,
  .cs-wrap .cs-pilot-table tr, .cs-wrap .cs-pilot-table td { display:block; }
  .cs-wrap .cs-pilot-table thead { display:none; }
  .cs-wrap .cs-pilot-table tr.cs-pilot-row { display:grid; gap:.55rem 1rem; padding-top:.9rem;
      grid-template-columns:repeat(auto-fill, minmax(9.5rem, 1fr)); }
  .cs-wrap .cs-pilot-table tr.cs-pilot-row > td { padding:0; }
  .cs-wrap .cs-pilot-table tr.cs-pilot-row > td::before { content:attr(data-label); display:block;
      font-size:.7rem; font-weight:600; text-transform:uppercase; letter-spacing:.03em;
      color:#6b6b6b; margin-bottom:.1rem; }
  .cs-wrap .cs-pilot-table tr.cs-pilot-detail > td { padding:.75rem 0 1.3rem; }
}
</style>
"""


def pilot_links(r):
    """A pilot's files: its report, observations and sources, and each weekly
    series or totals file that has a row (an empty one is not linked)."""
    iso, d = r["iso"], ROOT / "data" / r["iso"]
    links = ([f'<a href="../data/{iso}/search_report.txt">audit report</a>'] if r["report"] else []) + [
        f'<a href="../data/{iso}/cholera_data_ai.csv">AI observations</a>',
        f'<a href="../data/{iso}/metadata_ai.csv">sources</a>']
    for name, label in ((f"cholera_weekly_{iso}.csv", "suspected weekly series"),
                        (f"cholera_weekly_confirmed_{iso}.csv", "confirmed weekly series"),
                        (f"cholera_period_totals_{iso}.csv", "period totals")):
        if count_rows(d / name):
            links.append(f'<a href="../data/{iso}/{name}">{label}</a>')
    return " &middot; ".join(links)


def pilot_detail(r, pversion):
    """What goes under a pilot's status row: a note (led by its warning, if it
    has one), then its weekly-series figure. A series with no week gets no
    figure, since the builder's would be an empty chart: the note says why."""
    iso = r["iso"]
    warn = PILOT_WARNINGS.get(iso)
    has_weeks = bool(sum(r["weeks"]))
    if not has_weeks:
        held = r["holdout"]
        n_held = sum(n for _, n in held)
        why = "; ".join(f'{html_escape(reason.replace(" - ", ", "))} ({n:,})' for reason, n in held)
        note = ('<b>No weekly series yet.</b> Neither the suspected nor the laboratory-confirmed '
                'series has a week of data, so no figure is shown.')
        if n_held:
            note += (f' The builder held out {n_held:,} values recorded at the national level: '
                     f'{why}. Count types are set in reference/count_basis/{iso}.csv.')
    elif r["figure"]:
        note = ('<b>Weekly series.</b> Top panel: suspected cases per ISO week (observed weeks as '
                'bars; multi-week totals shown as undistributed bands rather than spread across '
                'weeks). Bottom panel: laboratory-confirmed cases per week. Weeks without data are '
                'left empty.')
    else:
        note = '<b>Weekly series.</b> Its figure has not been drawn yet.'
    cls = "cs-pilot-box" + (" cs-pilot-warn" if warn else "") + ("" if has_weeks else " cs-pilot-empty")
    head = (f'<p class="cs-pilot-warn-h"><span aria-hidden="true">&#9888;</span> '
            f'<b>{html_escape(warn[0])}</b> {html_escape(warn[1])}</p>') if warn else ""
    box = (f'<div class="{cls}" data-iso="{iso}">{head}<p>{note}</p>'
           f'<p>{pilot_links(r)}</p></div>')
    fig = (f'<figure class="cs-pilot-fig"><img src="{r["figure"]}?v={pversion}" loading="lazy" '
           f'alt="{r["name"]} weekly cholera series, pilot: suspected and laboratory-confirmed '
           f'panels"></figure>') if has_weeks and r["figure"] else ""
    return box + fig


def pilot_fragment(prows, pversion=None):
    """The separate "Pilot countries" section: one tall row per country (a row
    group: its status row, then its note and figure), in the order given.

    Pilot rows use class cs-pilot-iso, never cs-iso, so py/validate_dashboard.py
    counts the 40 MOSAIC rows and the pilot rows apart. The figure URL carries
    the pilot figure stamp (py/stamp_figure_versions.py), separate from the
    40 countries' stamp.
    """
    if pversion is None:
        pversion = pilot_figure_version()
    codes = ", ".join(f"{r['prefix']}::{r['iso']}" for r in prows)
    cols = ("ISO", "Country", "Pipeline state", "Agents run", "Last run",
            "Current data", "Coverage", "Weekly series")
    head = "".join(f"<th>{h}</th>" for h in cols)
    groups = []
    for r in prows:
        c = r["coverage"]
        cov = (f'{float(c.get("percent_coverage") or 0):.1f}% of months '
               f'({c.get("months_with_data", "")}/{c.get("total_months", "")})'
               f'<small class="cs-pilot-sub">{c.get("gap_periods", "")} gap period(s); '
               f'{c.get("months_ai_only", "")} months from the AI layer alone</small>'
               if c else "&mdash;")
        so, su, co = r["weeks"]
        weeks = (f'suspected: {so:,} observed + {su:,} undistributed wks'
                 f'<small class="cs-pilot-sub">confirmed: {co:,} observed wks</small>')
        delta = (f' <small class="cs-delta" title="observations added by that run">'
                 f'+{r["delta"]:,}</small>' if r["delta"] > 0 else "")
        desc = (f'{r["obs"]:,} observations &middot; {r["sources"]:,} sources'
                + (f' &middot; {r["span"]}' if r["span"] else "")
                + f'<small class="cs-pilot-sub">{r["presence"]:,} presence-only records '
                  f'(cholera reported, no count); no zero rows</small>')
        groups.append(
            f'<tbody class="cs-pilot-group" data-iso="{r["iso"]}">\n'
            f'<tr class="cs-pilot-row">'
            f'<td class="cs-pilot-iso" data-sort="{r["iso"]}" data-label="{cols[0]}">{r["iso"]} '
            f'<span class="cs-badge-pilot">PILOT</span></td>'
            f'<td data-label="{cols[1]}">{r["name"]}<small class="cs-pilot-sub">{r["subregion"]} &middot; '
            f'{r["prefix"]}::{r["iso"]}</small></td>'
            f'<td data-label="{cols[2]}"><span class="cs-pill {r["cls"]}">{r["state"]}</span>'
            f'<small class="cs-qual {r["qcls"]}">{r["qual"]}</small></td>'
            f'<td data-label="{cols[3]}">{agent_dots(r["flags"])}</td>'
            f'<td class="cs-dt" data-label="{cols[4]}">{r["last_run"] or "&mdash;"}{delta}</td>'
            f'<td class="cs-desc" data-label="{cols[5]}">{desc}</td>'
            f'<td class="cs-desc" data-label="{cols[6]}">{cov}</td>'
            f'<td class="cs-desc" data-label="{cols[7]}">{weeks}</td>'
            f'</tr>\n'
            f'<tr class="cs-pilot-detail"><td colspan="{len(cols)}">{pilot_detail(r, pversion)}</td></tr>\n'
            f'</tbody>')
    table = (f'<table class="cs-table cs-pilot-table">\n<thead><tr>{head}</tr></thead>\n'
             f'{chr(10).join(groups)}\n</table>') if groups else \
        '<p class="cs-hint">No pilot country has been processed.</p>'
    where = f" ({codes})" if codes else ""
    return f"""<div class="cs-wrap cs-pilot">
{PILOT_CSS}
<h3 class="cs-pilot-h">Pilot countries <span class="cs-badge-pilot">PILOT</span></h3>
<div class="cs-pilot-note"><b>Outside the 40 MOSAIC framework countries.</b> Pilot countries
are processed only when named explicitly, to test whether the pipeline generalises beyond
Africa. They are excluded from every 40-country table, figure, total and coverage statistic
on this dashboard, and MOSAIC-pkg does not read them. Locations use the country's WHO region
prefix{where}, not AFR::. The weekly series uses only rows whose count type is documented
(reference/count_basis/), keeps suspected and laboratory-confirmed cases in separate series,
has no zero rows, and leaves multi-week totals undistributed. Coverage counts any
observation, including years held out of the typed series. Not yet suitable for modelling.</div>
{table}
</div>"""


def standalone_page(rows, pilot_html="", cycle_start=""):
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" type="image/png" sizes="32x32" href="favicon.png">
<title>Country status &mdash; AI cholera surveillance enhancement</title>
<style>
 body {{ font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
        color:#1a1a1a; margin:0; padding:2rem 1.25rem 4rem; }}
 .page {{ max-width:1000px; margin:0 auto; }}
 h1 {{ font-size:1.45rem; margin:0 0 .3rem; }}
 .lede {{ color:#6b6b6b; margin:0 0 1rem; }}
 .caveat {{ border-left:3px solid #d9a03c; background:#fdf8ef; padding:.65rem .9rem;
           margin:1rem 0 1.4rem; font-size:.9rem; }}
 footer {{ margin-top:2.2rem; padding-top:.9rem; border-top:1px solid #e6e6e6;
          color:#6b6b6b; font-size:.85rem; }}
 a {{ color:#15407f; }}
</style></head><body><div class="page">
<h1>Country status</h1>
<p class="lede">Progress of the AI-assisted enhancement of JHU/WHO cholera
surveillance data across the 40 MOSAIC framework countries.</p>
<div class="caveat"><b>This is an experimental pilot.</b> The AI-generated data
have not been fully validated by human experts and may change as methods are
refined. Verify independently before use.</div>
{fragment(rows, cycle_start)}
{pilot_html}
<footer>
Generated {datetime.now(timezone.utc).astimezone():%Y-%m-%d %H:%M %Z} &middot;
<a href="dashboard.html">Full dashboard</a> &middot;
<a href="run_status.html">Run status snapshot</a> &middot;
<a href="https://github.com/InstituteforDiseaseModeling/ai-cholera-data-mining">Source and data</a>
</footer>
</div></body></html>
"""


def patch_stats(html, stats):
    """Replace <!--STAT:key-->...<!--/STAT--> spans with computed values."""
    out, n = html, 0
    for key, val in stats.items():
        a, b = f"<!--STAT:{key}-->", "<!--/STAT-->"
        i = 0
        while True:
            i = out.find(a, i)
            if i < 0:
                break
            j = out.find(b, i)
            if j < 0:
                break
            out = out[:i + len(a)] + val + out[j:]
            i = i + len(a) + len(val) + len(b)
            n += 1
    return out, n


def write_atomic(path, text):
    """Write through a temp file and rename, so a reader (or a commit) never
    sees a half-written page."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def inject(frag, pilot_html=None, stats=None):
    """Replace the marked regions of the production dashboard: the country
    table (COUNTRY-STATUS) and the pilot section (PILOT-COUNTRIES, created
    directly below the table on first use), and patch the computed figures.
    Raises SystemExit if the page or its markers are missing."""
    if not DASHBOARD.exists():
        raise SystemExit(f"{DASHBOARD.relative_to(ROOT)} not found")
    html = DASHBOARD.read_text(encoding="utf-8")
    if MARK_START not in html or MARK_END not in html:
        raise SystemExit(f"markers not found in {DASHBOARD.relative_to(ROOT)}; "
                         f"add {MARK_START} / {MARK_END} around the table")
    # Plain string splice, not re.sub: the fragment's script contains "▲",
    # which re.sub parses as a replacement-template escape and rejects with
    # "bad escape \u".
    i = html.index(MARK_START)
    j = html.index(MARK_END, i) + len(MARK_END)
    new = html[:i] + MARK_START + "\n" + frag + "\n" + MARK_END + html[j:]
    if pilot_html is not None:
        block = PILOT_START + "\n" + pilot_html + "\n" + PILOT_END
        if PILOT_START in new and PILOT_END in new:
            i = new.index(PILOT_START)
            j = new.index(PILOT_END, i) + len(PILOT_END)
            new = new[:i] + block + new[j:]
        else:
            k = new.index(MARK_END) + len(MARK_END)
            new = new[:k] + "\n" + block + new[k:]

    stats = coverage_stats.live_stats() if stats is None else stats
    new, n_stats = patch_stats(new, stats)
    unpatched = sorted(k for k in set(re.findall(r"<!--STAT:(\w+)-->", new)) if k not in stats)
    if unpatched:
        raise SystemExit(f"no computed value for STAT span(s): {', '.join(unpatched)}")

    if new == html:
        print("  dashboard unchanged")
        return False
    write_atomic(DASHBOARD, new)
    print(f"  injected into {DASHBOARD.relative_to(ROOT)}  "
          f"({n_stats} computed figures patched)")
    return True


def main():
    try:
        stats = coverage_stats.live_stats()
        ctx = run_context()
        rows = collect(ctx)
        prows = collect_pilots(ctx)
    except coverage_stats.StatsError as e:
        print(f"ERROR: the dashboard's computed figures cannot be produced: {e}", file=sys.stderr)
        return 1
    frag = fragment(rows, ctx["cycle_start"])
    pilot_html = pilot_fragment(prows, pilot_figure_version())
    OUT_PAGE.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(OUT_PAGE, standalone_page(rows, pilot_html, ctx["cycle_start"]))
    print(f"Wrote {OUT_PAGE.relative_to(ROOT)}  ({len(rows)} countries, "
          f"{len(prows)} pilot: {' '.join(r['iso'] for r in prows) or 'none'})")
    inject(frag, pilot_html, stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
