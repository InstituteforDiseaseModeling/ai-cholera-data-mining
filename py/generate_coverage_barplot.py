#!/usr/bin/env python3
"""Stacked horizontal bar plot of coverage by country and data source.

Each bar is one country's share of months since 1970 that are covered, split
into the same three parts as the dashboard's coverage cards
(py/coverage_stats.py): JHU, WHO beyond JHU, and the AI layer beyond JHU+WHO.
A month is covered when more than half of its days fall inside observations
(py/analyze_effective_gaps.py). The parts of each bar add up to its total, and
the country-months behind the 40 bars pool to the cards' figures.

Reads the coverage files from DASHBOARD_STAT_INPUTS (set by update_dashboard.sh
to the build's copy) or reference/.

Output: figures/dashboard/plots/cholera_coverage_barplot.png
"""
import calendar
import sys
from datetime import date
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "py"))
import coverage_stats as cs  # noqa: E402
import figure_meta  # noqa: E402
import scope  # noqa: E402

OUT = ROOT / "figures" / "dashboard" / "plots" / "cholera_coverage_barplot.png"
COLORS = {"JHU": "#1976d2", "WHO": "#d32f2f", "AI": "#388e3c"}   # the dashboard's colours
DPI = 180


def rows():
    """[(label, jhu, who, ai, total)] in tenths of a percent, lowest total first;
    the last month the coverage counts; and the pooled coverage (the card's
    figure), in tenths."""
    out, months, covered = [], set(), 0
    for iso, (e, b) in cs.load().items():
        t, j, w, a, c = cs.country_partition(e, b)
        months.add(t)
        covered += c
        tot_t, base_t = cs.tenths(c, t), cs.tenths(j + w, t)
        jhu_t, who_t = cs.split_tenths([j, w], base_t)
        out.append((f"{scope.country_name(iso)} ({iso})", jhu_t, who_t, tot_t - base_t, tot_t))
    if len(months) != 1:
        raise cs.StatsError(f"countries cover different numbers of months: {sorted(months)}")
    n = months.pop()                                   # months from January 1970
    y, m = 1970 + (n - 1) // 12, (n - 1) % 12 + 1
    return (sorted(out, key=lambda r: (r[4], r[0])), date(y, m, calendar.monthrange(y, m)[1]),
            cs.tenths(covered, n * len(out)))


def plot(data, window_end):
    fig, ax = plt.subplots(figsize=(11, 13))
    ys = range(len(data))
    jhu = [r[1] / 10 for r in data]
    who = [r[2] / 10 for r in data]
    ai = [r[3] / 10 for r in data]
    ax.barh(ys, jhu, color=COLORS["JHU"], height=0.8, label="JHU historical database")
    ax.barh(ys, who, left=jhu, color=COLORS["WHO"], height=0.8, label="WHO dashboard (beyond JHU)")
    ax.barh(ys, ai, left=[a + b for a, b in zip(jhu, who)], color=COLORS["AI"], height=0.8,
            label="AI enhancement (beyond JHU + WHO)")
    for i, (_, j, w, a, t) in enumerate(data):
        for left, width in ((0, j), (j, w), (j + w, a)):
            if width >= 60:                           # 6 points: room for the label
                ax.text((left + width / 2) / 10, i, f"{width / 10:.1f}", ha="center", va="center",
                        color="white", fontsize=7.5, fontweight="bold")
        ax.text(t / 10 + 0.8, i, f"{t / 10:.1f}%", ha="left", va="center", fontsize=8,
                fontweight="bold")
    ax.set_yticks(list(ys))
    ax.set_yticklabels([r[0] for r in data], fontsize=9)
    ax.set_ylim(-0.6, len(data) - 0.4)
    ax.set_xlim(0, 108)
    ax.set_xticks(range(0, 101, 10))
    ax.set_xticklabels([f"{x}%" for x in range(0, 101, 10)], fontsize=9)
    ax.set_xlabel(f"Months covered, January 1970 to {window_end:%B %Y} "
                  f"(a month is covered when observations span more than half its days)",
                  fontsize=9.5, labelpad=8)
    ax.grid(axis="x", alpha=0.3, linestyle="--")
    ax.set_axisbelow(True)
    ax.axvline(100, color="gray", linestyle="--", alpha=0.5, linewidth=1)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.06), ncol=3, frameon=False, fontsize=9)
    fig.tight_layout()
    return fig


def main():
    try:
        data, window_end, pooled = rows()
    except cs.StatsError as e:
        print(f"ERROR: coverage barplot: {e}", file=sys.stderr)
        return 1
    fig = plot(data, window_end)
    figure_meta.save_png(fig, OUT, window_end, DPI)
    plt.close(fig)
    print(f"Coverage barplot: {OUT.relative_to(ROOT)} ({len(data)} countries, "
          f"{cs.pct(pooled)} of country-months covered, window to {window_end})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
