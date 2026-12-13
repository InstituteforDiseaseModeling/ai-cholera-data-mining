#!/usr/bin/env python3
"""Stage exactly the files the published site needs, for GitHub Pages.

The Pages workflow used to upload the whole checkout (path '.'), about 600 MB
of data, logs and history-era files of which the site reads a fraction. This
builds an allowlist instead, from the pages themselves:

  pages      index.html, dashboard/dashboard.html, dashboard/country_status.html,
             dashboard/run_status.html
  static     every relative href/src in those pages, and every quoted
             ../figures/, ../data/ or ./subnational/ path in their scripts
  templates  the paths the dashboard's scripts build, expanded for the 40 MOSAIC
             countries (py/scope.py) and for the entries of
             dashboard/subnational/index.json: observations, coverage
             timelines, weekly-series figures, the Subnational tab's JSON and
             its figure and CSV links

A script path built from a template not listed in TEMPLATES fails the run, so
a new kind of link cannot silently 404 on the live site; so does a referenced
file that does not exist. The embedded data blobs are skipped: their text
mentions file names that are not links.

Local-only files (py/local_only.py: Kenya's line-list district series) are
never staged: a referenced path matching the name rules, or a file whose
content matches a local-only file on disk, fails the run.

Usage:
    python3 py/stage_pages.py --out _site      # stage (the directory must not exist or be empty)
    python3 py/stage_pages.py --list           # print the files, stage nothing
Stdlib only, so the Pages workflow runs it without installing anything.
"""
import argparse
import json
import posixpath
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "py"))
import local_only  # noqa: E402
import scope  # noqa: E402

PAGES = ["index.html", "dashboard/dashboard.html", "dashboard/country_status.html",
         "dashboard/run_status.html"]
# Paths the dashboard's scripts build (query strings removed), and what each
# expands to. Add an entry here when the page gains a new kind of link.
TEMPLATES = {
    "../data/${selectedISO}/cholera_data_ai.csv": "observations",
    "../figures/dashboard/timeseries/cholera_timeseries_${c.iso}.png": "timeseries",
    "../figures/dashboard/timelines/${filename}": "timelines",
    "./subnational/${file}": "subnational",
    "../figures/": "subnational",                # '../figures/' + dir + '/countries/' + ...
    "../data/": "subnational",                   # '../data/' + iso + '/cholera_' + level ...
}
ATTR = re.compile(r"""\b(?:href|src)\s*=\s*(["'])(.*?)\1""", re.S)
QUOTED = re.compile(r"""([`'"])((?:\.\./|\./)(?:figures|data|subnational)\b[^`'"\n]*)\1""")
QUERY = re.compile(r"[?#].*$", re.S)


class StageError(RuntimeError):
    pass


def strip_blobs(html):
    """The page without its embedded data (completionChecklistCSV and
    embeddedMetadata), whose text mentions file names that are not links."""
    html = re.sub(r"const completionChecklistCSV = `[^`]*`;", "", html)
    m = re.search(r"const embeddedMetadata\s*=\s*\{", html)
    if m:
        i, depth, in_tpl = m.end(), 1, False
        while i < len(html) and depth:
            c = html[i]
            if in_tpl:
                if c == "\\":
                    i += 2
                    continue
                in_tpl = c != "`"
            elif c == "`":
                in_tpl = True
            elif c in "{}":
                depth += 1 if c == "{" else -1
            i += 1
        html = html[:m.start()] + html[i:]
    return html


def resolve(page, ref):
    """A page-relative URL as a repository path, or None when it is not a local file."""
    ref = QUERY.sub("", ref.strip())
    if not ref or re.match(r"^[a-z][a-z0-9+.-]*:|^//", ref, re.I) or "${" in ref:
        return None
    path = posixpath.normpath(posixpath.join(posixpath.dirname(page), ref))
    if path.startswith("../") or path == "..":
        raise StageError(f"{page}: {ref} points outside the site")
    return path


def page_refs(page, html):
    """(paths, templates): the static local paths a page refers to, and the
    script templates it builds paths from."""
    html = strip_blobs(html)
    paths, templates = set(), set()
    for _, ref in ATTR.findall(html):
        p = resolve(page, ref)
        if p and not ref.endswith("/"):
            paths.add(p)
    for _, ref in QUOTED.findall(html):
        ref = QUERY.sub("", ref)
        if "${" in ref or ref.endswith("/"):
            templates.add(ref)
        else:
            paths.add(resolve(page, ref))
    return paths, templates


def subnational_paths():
    """The Subnational tab's data and the figure and CSV links it builds, from
    dashboard/subnational/index.json (local-only entries carry no file)."""
    index = ROOT / "dashboard" / "subnational" / "index.json"
    if not index.is_file():
        raise StageError("dashboard/subnational/index.json is missing")
    doc = json.loads(index.read_text(encoding="utf-8"))
    out = {"dashboard/subnational/index.json"}
    for iso, c in sorted(doc.get("countries", {}).items()):
        out.add(f"data/{iso}/cholera_weekly_{iso}.csv")
        for level, kind in (("adm1", "province"), ("adm2", "district")):
            e = c.get(level)
            if not isinstance(e, dict) or not e.get("file"):
                continue
            out.add(f"dashboard/subnational/{e['file']}")
            if e.get("png"):
                out.add(f"figures/{kind}/countries/{kind}_series_{iso}.png")
            if e.get("csv"):
                out.add(f"data/{iso}/cholera_{level}_weekly_{iso}.csv")
    return out


def expand(kind):
    isos = scope.mosaic_isos()
    if kind == "observations":
        return {f"data/{iso}/cholera_data_ai.csv" for iso in isos}
    if kind == "timeseries":
        return {f"figures/dashboard/timeseries/cholera_timeseries_{iso}.png" for iso in isos}
    if kind == "timelines":
        # The page builds the name from the checklist's country name, spaces to
        # underscores; py/generate_dual_timeline_plots.py writes the same.
        names = {iso: re.sub(r"\s+", "_", scope.country_name(iso)) for iso in isos}
        return {f"figures/dashboard/timelines/{iso}_{names[iso]}_dual_timeline.png" for iso in isos}
    if kind == "subnational":
        return subnational_paths()
    raise StageError(f"unknown template kind {kind}")


def required_files():
    """(files, problems): every repository path the site needs, and what is
    wrong (unknown templates, missing files, local-only files)."""
    files, problems, kinds = set(PAGES), [], set()
    for page in PAGES:
        p = ROOT / page
        if not p.is_file():
            problems.append(f"page missing: {page}")
            continue
        paths, templates = page_refs(page, p.read_text(encoding="utf-8"))
        files |= paths
        for t in sorted(templates):
            if t in TEMPLATES:
                kinds.add(TEMPLATES[t])
            else:
                problems.append(f"{page}: script builds paths from an unknown template {t!r} "
                                f"(add it to TEMPLATES in py/stage_pages.py)")
    for kind in sorted(kinds):
        try:
            files |= expand(kind)
        except (StageError, OSError, ValueError) as e:
            problems.append(str(e))
    files = sorted(files)
    missing = [f for f in files if not (ROOT / f).is_file()]
    problems += [f"referenced file missing: {f}" for f in missing]
    problems += [f"refusing to stage a local-only file: {f}" for f in local_only.local_only(files)]
    return files, problems


def content_matches_local_only(files):
    """Files whose content is a copy of a local-only file on disk (git blob id)."""
    prints = local_only.fingerprints()          # raises when git cannot run: fail closed
    if not prints:
        return []
    big = [f for f in files if (ROOT / f).stat().st_size >= local_only.MIN_FINGERPRINT_BYTES]
    if not big:
        return []
    r = subprocess.run(["git", "hash-object", "--stdin-paths"], cwd=ROOT, input="\n".join(big) + "\n",
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise StageError(f"git hash-object failed: {r.stderr.strip()}")
    return [f for f, blob in zip(big, r.stdout.split()) if blob in prints]


def stage(out):
    files, problems = required_files()
    if problems:
        raise StageError("\n  ".join(["cannot stage the site:"] + problems))
    copies = content_matches_local_only(files)
    if copies:
        raise StageError(f"refusing to stage copies of local-only files: {', '.join(copies)}")
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise StageError(f"{out} exists and is not empty")
    total = 0
    for f in files:
        dest = out / f
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / f, dest)
        total += dest.stat().st_size
    return files, total


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--out", metavar="DIR", help="stage the site here")
    g.add_argument("--list", action="store_true", help="print the files the site needs")
    a = ap.parse_args(argv)
    try:
        if a.list:
            files, problems = required_files()
            print("\n".join(files))
            if problems:
                raise StageError("\n  ".join(["problems:"] + problems))
            return 0
        files, total = stage(a.out)
    except (StageError, RuntimeError, OSError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"staged {len(files)} files, {total / 1e6:.1f} MB, in {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
