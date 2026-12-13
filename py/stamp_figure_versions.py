#!/usr/bin/env python3
"""Cache-bust the figure URLs in dashboard/dashboard.html.

The dashboard loads its figures from fixed paths under ../figures/dashboard/.
GitHub Pages serves the HTML with max-age=600 but the PNGs with max-age=14400,
so after a deploy a browser shows the new embedded data next to figures up to
four hours old - the figures look as if they were never updated even though the
published files are current.

This appends `?v=<hash>` to every figure reference, where <hash> is a digest of
the contents of the figures the dashboard shows (SHOWN: the coverage barplot
and heatmaps, the per-country timelines and weekly series). Any changed figure
changes every URL, so browsers refetch; an unchanged figure set leaves the HTML
byte-identical, so a no-op rebuild produces no diff. Idempotent. Other PNGs in
figures/dashboard/ (the diagnostics py/evaluate_fourier_seasonality.py writes)
are not on the page and do not change its URLs.

Pilot-country figures (figures/pilot/{ISO}/, shown in the dashboard's separate
"Pilot countries" section) carry their own stamp, a digest of figures/pilot/
only, so rebuilding a pilot never changes the 40 countries' figure URLs.
Both dashboard/dashboard.html and dashboard/country_status.html are stamped.

The Subnational tab loads its data from ./subnational/ (dashboard/subnational/,
written by py/export_subnational_dashboard.py). Its URL carries a third stamp,
a digest of index.json and of every file index.json lists - so the published
digest never depends on a file that exists only on one machine.

Run after all figures are built and before py/validate_dashboard.py, which
checks that the stamp is present and current.

Usage:
    python py/stamp_figure_versions.py [--check]
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "dashboard" / "dashboard.html"
STATUS_PAGE = ROOT / "dashboard" / "country_status.html"
FIG_DIR = ROOT / "figures" / "dashboard"
PILOT_FIG_DIR = ROOT / "figures" / "pilot"
SUBNAT_DIR = ROOT / "dashboard" / "subnational"

# ../figures/dashboard/<anything up to a quote/space/backtick>[?v=hex]
# Also matches the JS template literals (`...cholera_timeseries_${c.iso}.png`,
# `.../timelines/${filename}`), where the appended query string is equally valid.
FIG_REF = re.compile(r"(\.\./figures/dashboard/[^\"'\s`?]+)(\?v=[0-9a-f]*)?")
PILOT_FIG_REF = re.compile(r"(\.\./figures/pilot/[^\"'\s`?]+)(\?v=[0-9a-f]*)?")
# ./subnational/<file> (the Subnational tab's data URL, a JS template literal).
# The path stops at anything that cannot be in a file name or a ${...} template
# (so a closing bracket or quote is never swallowed), and any existing ?v= value,
# hex or not, is replaced (up to the next quote, space, bracket, & or #).
SUBNAT_REF = re.compile(r"(?<![\w./])(\./subnational/[\w.$/{}-]+)(\?v=[^\"'\s`)<>&#]*)?")


# The dashboard's own figures, relative to figures/dashboard/.
SHOWN = ("plots/*.png", "heatmaps/*.png", "timelines/*_dual_timeline.png",
         "timeseries/cholera_timeseries_*.png")


def figure_version(fig_dir=FIG_DIR, patterns=SHOWN):
    h = hashlib.sha256()
    for p in sorted({p for pat in patterns for p in fig_dir.glob(pat)}):
        h.update(p.relative_to(fig_dir).as_posix().encode())
        h.update(b"\0")
        h.update(p.read_bytes())
    return h.hexdigest()[:12]


def pilot_figure_version():
    return figure_version(PILOT_FIG_DIR, ("**/*.png",))


def subnational_version(data_dir=SUBNAT_DIR):
    """Digest of dashboard/subnational/index.json and the files it lists, or
    None when there is no index.json (nothing to stamp)."""
    index = data_dir / "index.json"
    if not index.is_file():
        return None
    raw = index.read_bytes()
    h = hashlib.sha256(b"index.json\0" + raw)
    try:
        doc = json.loads(raw.decode("utf-8"))
    except ValueError:                        # the validator reports a broken index
        return h.hexdigest()[:12]
    countries = doc.get("countries") if isinstance(doc, dict) else None
    if not isinstance(countries, dict):
        return h.hexdigest()[:12]
    files = sorted({e["file"] for c in countries.values() if isinstance(c, dict)
                    for e in c.values()
                    if isinstance(e, dict) and isinstance(e.get("file"), str)})
    for name in files:
        p = data_dir / name
        h.update(f"\0{name}\0".encode())
        h.update(p.read_bytes() if p.is_file() else b"<missing>")
    return h.hexdigest()[:12]


def stamp(html, version, pilot_version=None, subnat_version=None):
    html = FIG_REF.sub(lambda m: f"{m.group(1)}?v={version}", html)
    if pilot_version is not None:
        html = PILOT_FIG_REF.sub(lambda m: f"{m.group(1)}?v={pilot_version}", html)
    if subnat_version is not None:
        html = SUBNAT_REF.sub(lambda m: f"{m.group(1)}?v={subnat_version}", html)
    return html


def stale_refs(html, version, pilot_version=None, subnat_version=None):
    """Figure references whose stamp is missing or not the current version.
    Pilot-figure and subnational-data references are checked only when their
    version is given."""
    out = [m.group(0) for m in FIG_REF.finditer(html) if m.group(2) != f"?v={version}"]
    if pilot_version is not None:
        out += [m.group(0) for m in PILOT_FIG_REF.finditer(html)
                if m.group(2) != f"?v={pilot_version}"]
    if subnat_version is not None:
        out += [m.group(0) for m in SUBNAT_REF.finditer(html)
                if m.group(2) != f"?v={subnat_version}"]
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true",
                    help="report stale stamps (exit 1 if any) without writing")
    check_only = ap.parse_args(argv).check
    html = DASHBOARD.read_text(encoding="utf-8")
    version, pversion, sversion = figure_version(), pilot_figure_version(), subnational_version()
    refs = FIG_REF.findall(html)
    if not refs:
        print(f"❌ no figure references found in {DASHBOARD}")
        return 1
    rc = 0
    for page in (DASHBOARD, STATUS_PAGE):
        if not page.exists():
            continue
        text = page.read_text(encoding="utf-8")
        n_refs = (len(FIG_REF.findall(text)) + len(PILOT_FIG_REF.findall(text))
                  + len(SUBNAT_REF.findall(text)))
        stale = stale_refs(text, version, pversion, sversion)
        if check_only:
            print(f"{page.name}: figure version {version} / pilot {pversion} / "
                  f"subnational {sversion}: {n_refs} refs, {len(stale)} stale")
            rc = rc or (1 if stale else 0)
            continue
        new = stamp(text, version, pversion, sversion)
        if new != text:
            tmp = page.with_suffix(".html.tmp")
            tmp.write_text(new, encoding="utf-8")
            tmp.replace(page)
        print(f"✅ {page.name}: figure version {version} / pilot {pversion} / subnational "
              f"{sversion}: stamped {n_refs} references ({len(stale)} updated)")
    return rc


if __name__ == "__main__":
    sys.exit(main())
