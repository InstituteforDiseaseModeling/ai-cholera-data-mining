#!/usr/bin/env python3
"""Coverage heatmaps: the 40 MOSAIC countries by year, coloured by data source.

Two figures, from data/{ISO}/cholera_data_{jhu,who,ai}.csv:
  national      rows with a national-shaped Location (REGION::ISO). Where
                several sources cover a year the cell shows the highest
                priority one: WHO > JHU > AI, so green marks years covered by
                AI-collected data alone.
  sub-national  every other row; purple marks years with more than one source.

A row covers each calendar year from its TL to its TR, when it carries a value
(sCh, cCh or deaths, zero included). The year axis runs from 1970 to the
current year. Rows whose dates cannot be read, and rows whose Location is in
another country (figure_meta.belongs), are dropped and counted; an unreadable
file or no data at all fails the run (exit 1), so an old figure is never left
in place silently.

Output: figures/dashboard/heatmaps/cholera_coverage_heatmap_{national,subnational}.png
"""
import re
import sys
from datetime import date
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.colors import ListedColormap  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "py"))
import figure_meta  # noqa: E402
import scope  # noqa: E402

OUT_DIR = ROOT / "figures" / "dashboard" / "heatmaps"
LAYERS = ("JHU", "WHO", "AI")
START_YEAR = 1970
DPI = 200
# National: REGION::ISO under any WHO region prefix. Somalia's JHU rows are
# filed under EMR:: (WHO's Eastern Mediterranean region), so AFR:: alone drew
# its national series as sub-national. Rows are already the country's own.
NATIONAL_SHAPE = re.compile(r"^[A-Z]+::[A-Z]{3}$")
PRIORITY = ("WHO", "JHU", "AI")
CODES = {"JHU": 1, "WHO": 2, "AI": 3, "Mixed": 4}
COLORS = ["white", "#0167af", "#E74C3C", "#2ECC71", "#9B59B6"]   # none, JHU, WHO, AI, mixed


class DataError(RuntimeError):
    pass


def load_layer(path, iso, layer):
    """One layer file's rows that carry a value, as (national?, first year,
    last year), and the counts of rows not drawn: (frame, other_country,
    bad_dates)."""
    try:
        df = pd.read_csv(path, dtype=str, keep_default_na=False,
                         usecols=lambda c: c in ("Location", "TL", "TR", "sCh", "cCh", "deaths"))
    except Exception as e:                                # unreadable: fail, never skip
        raise DataError(f"cannot read {path.relative_to(ROOT)}: {e}") from e
    for col in ("Location", "TL", "TR", "sCh", "cCh", "deaths"):
        if col not in df:
            df[col] = ""
    vals = df[["sCh", "cCh", "deaths"]].apply(pd.to_numeric, errors="coerce")
    df = df[(vals >= 0).any(axis=1)]
    loc = df["Location"].str.strip()
    mine = loc.str.match(figure_meta.belongs(iso))
    tl = pd.to_datetime(df["TL"], errors="coerce", format="%Y-%m-%d")
    tr = pd.to_datetime(df["TR"], errors="coerce", format="%Y-%m-%d")
    ok = tl.notna() & tr.notna() & (tr >= tl)
    keep = mine & ok
    out = pd.DataFrame({
        "iso": iso, "layer": layer,
        "national": loc[keep].str.match(NATIONAL_SHAPE),
        "y0": tl[keep].dt.year, "y1": tr[keep].dt.year,
    })
    return out, int((~mine).sum()), int((mine & ~ok).sum())


def load_all():
    frames, notes = [], []
    for iso in scope.mosaic_isos():
        for layer in LAYERS:
            p = ROOT / "data" / iso / f"cholera_data_{layer.lower()}.csv"
            if p.exists():
                df, other, bad = load_layer(p, iso, layer)
                frames.append(df)
                if other:
                    notes.append(f"{iso} {layer}: {other} row(s) located in another country")
                if bad:
                    notes.append(f"{iso} {layer}: {bad} row(s) with an unreadable or reversed TL/TR")
    data = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if data.empty:
        raise DataError("no observations with a value in any data/{ISO}/cholera_data_*.csv")
    for n in notes:
        print(f"  not drawn: {n}")
    return data


def matrix(data, isos, years, priority):
    """Country x year codes: the highest-priority source, or Mixed when
    priority is off and more than one source covers the year."""
    col = {y: j for j, y in enumerate(years)}
    row = {iso: i for i, iso in enumerate(isos)}
    seen = {}
    for iso, layer, y0, y1 in data[["iso", "layer", "y0", "y1"]].itertuples(index=False):
        for y in range(max(y0, years[0]), min(y1, years[-1]) + 1):
            seen.setdefault((row[iso], col[y]), set()).add(layer)
    m = np.zeros((len(isos), len(years)), dtype=int)
    for (i, j), layers in seen.items():
        if priority:
            m[i, j] = CODES[next(s for s in PRIORITY if s in layers)]
        else:
            m[i, j] = CODES["Mixed"] if len(layers) > 1 else CODES[next(iter(layers))]
    return m


def plot(m, isos, years, title, priority, out):
    fig, ax = plt.subplots(figsize=(13, 9.5))
    ax.imshow(m, cmap=ListedColormap(COLORS), aspect="auto", vmin=0, vmax=4, interpolation="nearest")
    ax.set_yticks(range(len(isos)))
    ax.set_yticklabels([f"{iso} - {scope.country_name(iso)}" for iso in isos], fontsize=9)
    ticks = [j for j, y in enumerate(years) if y % 5 == 0]
    ax.set_xticks(ticks)
    ax.set_xticklabels([str(years[j]) for j in ticks], rotation=45, fontsize=9.5)
    ax.set_xticks(range(len(years)), minor=True)
    ax.grid(True, which="major", alpha=0.3, linewidth=0.5)
    ax.grid(True, which="minor", alpha=0.1, linewidth=0.3)
    ax.set_title(title, fontsize=14, fontweight="bold", pad=12)
    legend = [plt.Rectangle((0, 0), 1, 1, facecolor="white", edgecolor="black", label="No data"),
              plt.Rectangle((0, 0), 1, 1, facecolor=COLORS[2], label="WHO Dashboard"),
              plt.Rectangle((0, 0), 1, 1, facecolor=COLORS[1], label="JHU Database"),
              plt.Rectangle((0, 0), 1, 1, facecolor=COLORS[3], label="AI Enhanced")]
    if not priority:
        legend.append(plt.Rectangle((0, 0), 1, 1, facecolor=COLORS[4], label="Mixed sources"))
    ax.legend(handles=legend, loc="upper center", bbox_to_anchor=(0.5, -0.09), fontsize=10,
              ncol=len(legend), frameon=False, columnspacing=1.2)
    if priority:
        ax.text(0.5, -0.15, "Where sources overlap, cells show the highest-priority source: WHO > JHU > AI",
                transform=ax.transAxes, ha="center", va="top", fontsize=9, style="italic", color="#444444")
    fig.tight_layout()
    figure_meta.save_png(fig, out, date(years[-1], 12, 31), DPI)
    plt.close(fig)


def main():
    try:
        data = load_all()
    except DataError as e:
        print(f"ERROR: coverage heatmaps: {e}", file=sys.stderr)
        return 1
    isos = sorted(scope.mosaic_isos(), key=scope.country_name)
    years = list(range(START_YEAR, date.today().year + 1))
    for kind, part, title, priority in (
            ("national", data[data["national"]], "Cholera Surveillance Data Coverage - National Level", True),
            ("subnational", data[~data["national"]], "Cholera Surveillance Data Coverage - Sub-national Level",
             False)):
        if part.empty:
            print(f"ERROR: coverage heatmaps: no {kind} observations", file=sys.stderr)
            return 1
        out = OUT_DIR / f"cholera_coverage_heatmap_{kind}.png"
        plot(matrix(part, isos, years, priority), isos, years, title, priority, out)
        print(f"Coverage heatmap ({kind}): {out.relative_to(ROOT)} - {len(part):,} rows, "
              f"{part['iso'].nunique()} countries, {years[0]}-{years[-1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
