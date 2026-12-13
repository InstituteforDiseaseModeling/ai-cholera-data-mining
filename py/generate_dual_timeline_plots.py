#!/usr/bin/env python3
"""Per-country coverage timelines: national and sub-national tracks.

One figure per country, two panels sharing a time axis from 1970 to the end of
the current month: national-level rows (a national-shaped Location,
REGION::ISO) on top, every other row below, one lane per source (JHU, WHO, AI).
A week is drawn for a source when one of its rows that carries a value (sCh,
cCh or deaths, zero included) spans any day of it.

Rows whose dates cannot be read, and rows whose Location is in another
country (figure_meta.belongs), are dropped and counted. An unreadable file, or
any country that fails, fails the run (exit 1) after the others are drawn, so
an old figure is never left in place silently.

Usage:
    python py/generate_dual_timeline_plots.py                 # the 40 MOSAIC countries
    python py/generate_dual_timeline_plots.py --iso NPL        # a pilot -> figures/pilot/NPL/
Output: figures/dashboard/timelines/{ISO}_{Country_Name}_dual_timeline.png
"""
import argparse
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "py"))
import figure_meta  # noqa: E402
import scope  # noqa: E402

OUT_DIR = ROOT / "figures" / "dashboard" / "timelines"
LAYERS = ("JHU", "WHO", "AI")
COLORS = {"JHU": "#0167af", "WHO": "#E74C3C", "AI": "#2ECC71"}
START = date(1970, 1, 1)
DPI = 150
# Same rule as py/generate_coverage_heatmap.py: REGION::ISO under any WHO
# region prefix (Somalia's JHU rows are EMR::SOM; the Nepal pilot's SEAR::NPL).
NATIONAL_SHAPE = re.compile(r"^[A-Z]+::[A-Z]{3}$")
EPOCH = pd.Timestamp("1969-12-29")                   # a Monday before START
WHITESPACE = re.compile(r"\s+")


class DataError(RuntimeError):
    pass


def load_country(iso):
    """(rows, other_country, bad_dates): one frame of the country's valued
    rows with columns layer, national, w0, w1 (first and last week index), and
    the counts of rows not drawn because their Location is in another country
    or their dates cannot be read."""
    frames, other, bad = [], 0, 0
    own = figure_meta.belongs(iso)
    for layer in LAYERS:
        p = ROOT / "data" / iso / f"cholera_data_{layer.lower()}.csv"
        if not p.exists():
            continue
        try:
            df = pd.read_csv(p, dtype=str, keep_default_na=False,
                             usecols=lambda c: c in ("Location", "TL", "TR", "sCh", "cCh", "deaths"))
        except Exception as e:
            raise DataError(f"cannot read {p.relative_to(ROOT)}: {e}") from e
        for col in ("Location", "TL", "TR", "sCh", "cCh", "deaths"):
            if col not in df:
                df[col] = ""
        vals = df[["sCh", "cCh", "deaths"]].apply(pd.to_numeric, errors="coerce")
        df = df[(vals >= 0).any(axis=1)]
        loc = df["Location"].str.strip()
        mine = loc.str.match(own)
        tl = pd.to_datetime(df["TL"], errors="coerce", format="%Y-%m-%d")
        tr = pd.to_datetime(df["TR"], errors="coerce", format="%Y-%m-%d")
        ok = tl.notna() & tr.notna() & (tr >= tl)
        keep = mine & ok
        other += int((~mine).sum())
        bad += int((mine & ~ok).sum())
        frames.append(pd.DataFrame({
            "layer": layer,
            "national": loc[keep].str.match(NATIONAL_SHAPE),
            "w0": (tl[keep] - EPOCH).dt.days // 7,
            "w1": (tr[keep] - EPOCH).dt.days // 7,
        }))
    rows = pd.concat(frames, ignore_index=True) if frames else \
        pd.DataFrame(columns=["layer", "national", "w0", "w1"])
    return rows, other, bad


def file_name(iso, name):
    """The figure's file name. The dashboard builds the same name in
    JavaScript, replacing each whitespace run in the country name with '_'."""
    return iso + "_" + WHITESPACE.sub("_", name) + "_dual_timeline.png"


def week_runs(rows):
    """Merged runs of covered weeks: [(first week, number of weeks)]."""
    runs = []
    for w0, w1 in sorted(zip(rows["w0"], rows["w1"])):
        if runs and w0 <= runs[-1][1] + 1:
            runs[-1][1] = max(runs[-1][1], w1)
        else:
            runs.append([w0, w1])
    return [(EPOCH + pd.Timedelta(weeks=int(a)), int(b - a + 1)) for a, b in runs]


def plot(iso, name, rows, window_end, out):
    fig, axes = plt.subplots(2, 1, figsize=(12, 5), sharex=True)
    right = pd.Timestamp(window_end + timedelta(days=1))
    for ax, national, label in ((axes[0], True, "National level"), (axes[1], False, "Sub-national level")):
        part = rows[rows["national"] == national]
        for y, layer in enumerate(LAYERS):
            runs = week_runs(part[part["layer"] == layer])
            if runs:
                ax.broken_barh([(mdates.date2num(s), 7 * n) for s, n in runs], (y - 0.4, 0.8),
                               facecolors=COLORS[layer], alpha=0.9, edgecolor="none")
        ax.set_title(f"{name} ({iso}) - {label}", fontsize=11, fontweight="bold", pad=6)
        ax.set_yticks(range(len(LAYERS)))
        ax.set_yticklabels(LAYERS, fontsize=9)
        ax.set_ylim(-0.5, len(LAYERS) - 0.5)
        ax.set_xlim(pd.Timestamp(START), right)
        ax.xaxis.set_major_locator(mdates.YearLocator(5))
        ax.xaxis.set_minor_locator(mdates.YearLocator(1))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
        ax.tick_params(axis="x", labelsize=9)
        ax.grid(True, alpha=0.3, which="major")
        ax.grid(True, alpha=0.1, which="minor")
    fig.legend(handles=[plt.Rectangle((0, 0), 1, 1, facecolor=COLORS[s], alpha=0.9, label=f"{s} Database")
                        for s in LAYERS],
               loc="lower center", bbox_to_anchor=(0.5, -0.01), fontsize=9.5, ncol=3, frameon=False)
    fig.tight_layout()
    fig.subplots_adjust(bottom=0.15)
    figure_meta.save_png(fig, out, window_end, DPI)
    plt.close(fig)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--iso", nargs="+", metavar="ISO",
                    help="only these countries; pilot countries (e.g. NPL) are "
                         "allowed here and default to figures/pilot/{ISO}/")
    ap.add_argument("--out-dir", metavar="DIR", help="write plots here")
    a = ap.parse_args(argv)
    isos = scope.resolve_isos(a.iso) if a.iso else scope.mosaic_isos()
    window_end = figure_meta.month_end()

    failed, drawn = [], 0
    for iso in isos:
        name = scope.country_name(iso)
        out_dir = Path(a.out_dir) if a.out_dir else (
            ROOT / "figures" / "pilot" / iso if scope.is_pilot(iso) else OUT_DIR)
        try:
            rows, other, bad = load_country(iso)
            if other:
                print(f"  not drawn: {iso}: {other} row(s) located in another country")
            if bad:
                print(f"  not drawn: {iso}: {bad} row(s) with an unreadable or reversed TL/TR")
            plot(iso, name, rows, window_end, out_dir / file_name(iso, name))
            drawn += 1
        except Exception as e:                       # report every country, then fail
            failed.append(f"{iso}: {e}")
    print(f"Coverage timelines: {drawn} of {len(isos)} countries drawn, {START} to {window_end}")
    if failed:
        print("ERROR: coverage timelines failed for:\n  " + "\n  ".join(failed), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
