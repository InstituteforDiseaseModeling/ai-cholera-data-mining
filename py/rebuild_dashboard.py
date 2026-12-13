#!/usr/bin/env python3
"""Rebuild the dashboard and, with --publish, publish it - in ONE hold of the
dashboard lock.

Every automatic refresh comes through here: the runner after each country
(run_all_countries.sh), the heartbeat's checkpoints (py/run_heartbeat.sh) and
the completion watcher (py/rebuild_on_completion.sh); so does
`bash update_dashboard.sh --publish`. Publishing under the same lock as the
build means no other rebuild can rewrite dashboard/, the figures or the weekly
CSVs between this build's validation and its commit.

If the rebuild fails (including the structural validator), data/ and
reference/ are published without the derived series (DERIVED) and the
dashboard is not, so the live page keeps its last good version and no series
that failed validation is published. update_dashboard.sh has already put the
previous series back on disk by then.

update_dashboard.sh skips a rebuild that a successful later one already covers
(coalescing; see the top of that script). It then exits 0, and what is published
is that later build, which is what is on disk.

Usage:
    python3 py/rebuild_dashboard.py [--publish] [-m MESSAGE] [--failed-message MESSAGE]
"{time}" in a message becomes the time of the commit. Exit status: the
rebuild's; 1 if the rebuild succeeded but publishing failed.
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "py"))
import publish  # noqa: E402
import with_lock  # noqa: E402

# The series the build derives in place (py/derived_outputs.py), as git
# pathspecs excluding them from a publish of data/ and reference/.
DERIVED = [":(exclude,glob)data/*/cholera_weekly_*.csv",
           ":(exclude,glob)data/*/cholera_period_totals_*.csv",
           ":(exclude,glob)data/*/builder_holdout.csv",
           ":(exclude,glob)data/*/cholera_adm[12]_*.csv",
           ":(exclude,glob)reference/subnational/*_build_summary.csv"]
DASHBOARD_PATHS = ["dashboard/", "figures/dashboard/", "figures/province/", "figures/district/",
                   "figures/pilot/", "data/", "reference/"]
DATA_PATHS = ["data/", "reference/", *DERIVED]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--publish", action="store_true", help="commit and push after the rebuild")
    ap.add_argument("-m", "--message", default="Auto-update dashboard data - {time}")
    ap.add_argument("--failed-message", default="Auto-update data - {time} (dashboard rebuild failed)")
    a = ap.parse_args(argv)

    with with_lock.held("dashboard") as env:
        rc = with_lock.run(["bash", "update_dashboard.sh"], env)
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        if rc != 0:
            print(f"dashboard rebuild FAILED {now} (exit {rc})"
                  + (": publishing data/ and reference/ without the derived series; "
                     "the live dashboard is unchanged" if a.publish else ""), flush=True)
        if a.publish:
            if rc == 0:
                result = publish.publish(DASHBOARD_PATHS, a.message.replace("{time}", now))
            else:
                result = publish.publish(DATA_PATHS, a.failed_message.replace("{time}", now))
            print(f"publish: {result}", flush=True)
            if rc == 0 and not publish.succeeded(result):
                rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
