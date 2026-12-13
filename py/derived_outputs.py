#!/usr/bin/env python3
"""Keep the last good copy of the dashboard build's derived series, and put it
back if the build fails.

The builders write their outputs in place: the national weekly series
(py/build_weekly_timeseries.py) and the province and district series
(py/build_province_weekly.py, py/build_district_weekly.py) under data/{ISO}/,
and the two build summaries under reference/subnational/. A build that fails
after a builder ran - a series that fails its validator, a later step that
crashes - would otherwise leave unvalidated files in data/ and reference/,
where the next publish (the runner's per-country commit of data/{ISO}/, or
py/rebuild_dashboard.py's data-only publish after a failed rebuild) would
ship them beside a dashboard built from the previous ones.

update_dashboard.sh saves the current files before the first builder and, if
the build fails, restores them and deletes any the failed build created. A
successful build discards the copy.

Only the 40 MOSAIC countries' files (the dashboard build's scope). Local-only
files (py/local_only.py: Kenya's line-list district series) are never copied,
restored or deleted: their names are matched, their contents never read.

Usage:
    python3 py/derived_outputs.py save DIR
    python3 py/derived_outputs.py restore DIR
"""
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "py"))
import local_only  # noqa: E402
import scope  # noqa: E402

PER_COUNTRY = ("cholera_weekly_*.csv", "cholera_period_totals_*.csv", "builder_holdout.csv",
               "cholera_adm1_*.csv", "cholera_adm2_*.csv")
SHARED = ("reference/subnational/province_build_summary.csv",
          "reference/subnational/district_build_summary.csv")
MANIFEST = "files.txt"


def current():
    """The derived files on disk now, repository-relative, local-only excluded."""
    out = [p for p in SHARED if (ROOT / p).is_file()]
    for iso in scope.mosaic_isos():
        d = ROOT / "data" / iso
        for pat in PER_COUNTRY:
            out += [p.relative_to(ROOT).as_posix() for p in d.glob(pat) if p.is_file()]
    held = set(local_only.local_only(out))
    return sorted(p for p in set(out) if p not in held)


def save(dest):
    dest = Path(dest)
    files = current()
    for rel in files:
        target = dest / "files" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, target)
    (dest / MANIFEST).write_text("".join(f"{f}\n" for f in files))   # written last: the copy is complete
    return files


def restore(src):
    src = Path(src)
    manifest = src / MANIFEST
    if not manifest.is_file():
        raise RuntimeError(f"{src}: no complete saved copy ({MANIFEST} missing)")
    saved = [line for line in manifest.read_text().splitlines() if line]
    for rel in saved:
        tmp = ROOT / f"{rel}.restore.{os.getpid()}"
        shutil.copy2(src / "files" / rel, tmp)
        os.replace(tmp, ROOT / rel)
    created = sorted(set(current()) - set(saved))
    for rel in created:
        (ROOT / rel).unlink()
    return saved, created


def main(argv):
    if len(argv) != 2 or argv[0] not in ("save", "restore"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        if argv[0] == "save":
            files = save(argv[1])
            print(f"  saved {len(files)} derived series files")
        else:
            saved, created = restore(argv[1])
            print(f"  restored {len(saved)} derived series files to the last good build"
                  + (f"; removed {len(created)} the failed build created" if created else ""))
    except (OSError, RuntimeError) as e:
        print(f"ERROR: derived series {argv[0]}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
