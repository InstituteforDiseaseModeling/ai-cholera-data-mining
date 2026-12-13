#!/usr/bin/env python3
"""The coverage figures behind the dashboard's headline numbers.

One definition, used everywhere the dashboard states coverage: the abstract,
the Data Coverage cards, the top-countries list and the coverage barplot.
It is py/analyze_effective_gaps.py's: a country-month counts as covered when
more than half of its days fall inside observations that carry a value, from
1970 to the current month. It is computed twice:

    all layers  (JHU + WHO + AI)   reference/effective_surveillance_gaps_coverage.csv
    baseline    (JHU + WHO only)   reference/baselineonly_surveillance_gaps_coverage.csv

and the shares partition the total, so the parts on the page always add up:

    JHU   covered baseline months JHU data contributes to
    WHO   covered baseline months without JHU data   (WHO beyond JHU)
    AI    covered months minus covered baseline months (beyond JHU+WHO)
    JHU + WHO = baseline,   baseline + AI = total

Percentages pool country-months across the 40 countries (every country has
the same number of months, so this equals the mean of the country values).
Displayed values are rounded so that the displayed parts sum exactly to the
displayed totals.

refresh() regenerates both files (under the `gaps` lock, as the runner does)
and copies them, with the recency file, to a build directory. A dashboard build
reads that copy throughout, through DASHBOARD_STAT_INPUTS, so a runner refresh
during the build cannot leave the figures, the page and the validator reading
different versions. The same analyzer runs write the pilot countries' files to
reference/pilot/ (every pilot with a data directory, now Nepal and Bangladesh);
they are copied to DIR/pilot/ for the page's pilot section and never enter the
40-country figures, which load() checks.

Usage:
    python3 py/coverage_stats.py --refresh DIR    # regenerate, copy inputs to DIR
    python3 py/coverage_stats.py                  # print the computed values
"""
import argparse
import csv
import os
import shutil
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REF = ROOT / "reference"
sys.path.insert(0, str(ROOT / "py"))
import figure_meta  # noqa: E402
import scope  # noqa: E402

EFFECTIVE = "effective_surveillance_gaps_coverage.csv"
BASELINE = "baselineonly_surveillance_gaps_coverage.csv"
RECENCY = "effective_surveillance_recency.csv"
INPUTS = (EFFECTIVE, BASELINE, RECENCY)
PILOT_INPUTS = (EFFECTIVE, RECENCY)                # in reference/pilot/
ENV = "DASHBOARD_STAT_INPUTS"


class StatsError(RuntimeError):
    """An input is missing or inconsistent; nothing should be published."""


def input_dir():
    """Where the coverage files are read from: the build's copy when a build
    set DASHBOARD_STAT_INPUTS, otherwise reference/."""
    return Path(os.environ[ENV]) if os.environ.get(ENV) else REF


def pilots_with_data():
    """The pilot countries the analyzer writes to reference/pilot/."""
    return sorted(i for i in scope.pilot_isos() if (ROOT / "data" / i).is_dir())


def refresh(dest):
    """Regenerate the effective gap files in reference/ and reference/pilot/,
    and the 40 countries' baseline-only files in reference/ (no reader needs a
    pilot's), under the `gaps` lock, then copy the files the dashboard
    reads to `dest` and `dest`/pilot."""
    import with_lock
    dest = Path(dest)
    (dest / "pilot").mkdir(parents=True, exist_ok=True)
    script = str(ROOT / "py" / "analyze_effective_gaps.py")
    with with_lock.held("gaps"):
        for extra in ([], ["--layers", "JHU", "WHO", "--prefix", "baselineonly", "--no-pilots"]):
            r = subprocess.run([sys.executable, script, *extra], cwd=ROOT,
                               capture_output=True, text=True)
            if r.returncode != 0:
                raise StatsError(f"analyze_effective_gaps.py {' '.join(extra)} failed "
                                 f"(exit {r.returncode}):\n{r.stdout[-2000:]}{r.stderr[-2000:]}")
        # copy2 keeps the mtime: the validator's freshness check uses it.
        for name in INPUTS:
            shutil.copy2(REF / name, dest / name)
        pilots = pilots_with_data()
        for name in PILOT_INPUTS if pilots else ():
            got = sorted(r["iso_code"] for r in read_rows(REF / "pilot" / name))
            if got != pilots:
                raise StatsError(f"reference/pilot/{name} lists {got}, expected the pilots "
                                 f"with a data directory: {pilots}")
            shutil.copy2(REF / "pilot" / name, dest / "pilot" / name)


def read_rows(path):
    if not path.is_file():
        raise StatsError(f"missing input: {path}")
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def load(d=None):
    """{iso: (all-layer row, baseline row)} for the 40 countries, checked:
    both files must hold exactly the 40, over the same months."""
    d = Path(d) if d else input_dir()
    eff = {r["iso_code"]: r for r in read_rows(d / EFFECTIVE)}
    base = {r["iso_code"]: r for r in read_rows(d / BASELINE)}
    want = set(scope.mosaic_isos())
    for name, rows in ((EFFECTIVE, eff), (BASELINE, base)):
        if set(rows) != want:
            extra, missing = sorted(set(rows) - want), sorted(want - set(rows))
            raise StatsError(f"{d / name}: not the {len(want)} MOSAIC countries "
                             f"(missing {missing or 'none'}, extra {extra or 'none'})")
    out = {}
    for iso in scope.mosaic_isos():
        e, b = eff[iso], base[iso]
        if int(e["total_months"]) != int(b["total_months"]):
            raise StatsError(f"{iso}: {EFFECTIVE} and {BASELINE} cover different months "
                             f"({e['total_months']} vs {b['total_months']}); regenerate both")
        out[iso] = (e, b)
    return out


def country_partition(e, b):
    """One country's covered months: (total, jhu, who_beyond_jhu, ai_beyond_baseline, all)."""
    total = int(e["total_months"])
    covered, baseline, jhu = int(e["months_with_data"]), int(b["months_with_data"]), int(b["months_jhu"])
    if not (0 <= jhu <= baseline <= covered <= total):
        raise StatsError(f"{e['iso_code']}: inconsistent coverage "
                         f"(JHU {jhu}, baseline {baseline}, all {covered}, months {total})")
    return total, jhu, baseline - jhu, covered - baseline, covered


def tenths(num, den):
    """num/den as a percentage in whole tenths, rounded half up."""
    return (2000 * num + den) // (2 * den) if den else 0


def split_tenths(parts, total_tenths):
    """Largest-remainder split of total_tenths in proportion to parts."""
    s = sum(parts)
    if not s:
        return [0] * len(parts)
    exact = [p * total_tenths / s for p in parts]
    out = [int(x) for x in exact]
    for i in sorted(range(len(parts)), key=lambda i: -(exact[i] - out[i]))[:total_tenths - sum(out)]:
        out[i] += 1
    return out


def pct(t):
    return f"{t // 10}.{t % 10}%"


def ranked(rows, n=5):
    """The top n rows by percent_coverage, with every row tied with the n-th,
    each with its competition rank (1, 2, 2, 2, 5 ...)."""
    rows = sorted(rows, key=lambda r: (-float(r["percent_coverage"]), r["iso_code"]))
    if len(rows) > n:
        cut = float(rows[n - 1]["percent_coverage"])
        rows = [r for r in rows if float(r["percent_coverage"]) >= cut]
    out = []
    for r in rows:
        rank = 1 + sum(1 for o in rows if float(o["percent_coverage"]) > float(r["percent_coverage"]))
        out.append((rank, r))
    return out


def live_stats(d=None):
    """The dashboard's computed figures, keyed by STAT name. Raises StatsError
    when an input is missing or inconsistent."""
    data = load(d)
    tot = jhu = who = ai = cov = base_cov = 0
    for e, b in data.values():
        t, j, w, a, c = country_partition(e, b)
        tot, jhu, who, ai, cov = tot + t, jhu + j, who + w, ai + a, cov + c
        base_cov += j + w
    eff_t, base_t = tenths(cov, tot), tenths(base_cov, tot)
    jhu_t, who_t = split_tenths([jhu, who], base_t)
    eff = [e for e, _ in data.values()]
    base = [b for _, b in data.values()]
    fcov = lambda r: float(r["percent_coverage"])

    s = {
        "eff_coverage": pct(eff_t),
        "baseline_coverage": pct(base_t),
        "baseline_missing": pct(1000 - base_t),
        "jhu_share": pct(jhu_t),
        "who_share": pct(who_t),
        "ai_only_share": pct(eff_t - base_t),          # coverage beyond JHU+WHO
        "gt50": str(sum(1 for r in eff if fcov(r) > 50)),
        "gt75": str(sum(1 for r in eff if fcov(r) > 75)),
        "zero_cov": str(sum(1 for r in eff if fcov(r) == 0)),
        "baseline_zero_cov": str(sum(1 for r in base if fcov(r) == 0)),
        "top5": "".join(f'<li value="{rank}">{r["country"]} ({r["iso_code"]}): {fcov(r):.1f}%</li>'
                        for rank, r in ranked(eff)),
        "ago_coverage": f'{fcov(data["AGO"][0]):.1f}%',
    }

    # WHO baseline extent, so "2023-2025" cannot go stale again (40 countries
    # only, rows located in the country, never past today).
    lo, hi, today = "9999", "0000", date.today().isoformat()
    for iso in scope.mosaic_isos():
        f = ROOT / "data" / iso / "cholera_data_who.csv"
        own = figure_meta.belongs(iso)
        if f.exists():
            for r in read_rows(f):
                if not own.match((r.get("Location") or "").strip()):
                    continue
                for k in ("TL", "TR"):
                    v = (r.get(k) or "")[:10]
                    if len(v) == 10 and v[:4].isdigit():
                        lo, hi = min(lo, v), max(hi, min(v, today))
    if lo == "9999":
        raise StatsError("no WHO observation found in data/*/cholera_data_who.csv")
    s["who_range"] = f"{lo[:4]}–{hi[:4]}"

    src = ROOT / "reference" / "priority_sources.txt"
    if not src.is_file():
        raise StatsError(f"missing input: {src}")
    s["source_count"] = str(sum(1 for line in src.read_text().splitlines() if line[:1].isalnum()))
    s["generated"] = f"{datetime.now(timezone.utc).astimezone():%Y-%m-%d %H:%M %Z}"
    return s


def latest_observation(d=None):
    """The most recent observation end date across the 40 countries
    (YYYY-MM-DD), from the recency file."""
    d = Path(d) if d else input_dir()
    rows = [r for r in read_rows(d / RECENCY) if r["iso_code"] in set(scope.mosaic_isos())]
    dates = [r["latest_observation"] for r in rows if r.get("latest_observation")]
    if not dates:
        raise StatsError(f"{d / RECENCY}: no observation dates")
    return max(dates)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--refresh", metavar="DIR",
                    help="regenerate the gap files (under the gaps lock) and copy the inputs to DIR")
    a = ap.parse_args()
    try:
        if a.refresh:
            refresh(a.refresh)
            print(f"coverage inputs refreshed and copied to {a.refresh}")
        for k, v in live_stats(a.refresh).items():
            print(f"  {k:18} {v}")
    except StatsError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
