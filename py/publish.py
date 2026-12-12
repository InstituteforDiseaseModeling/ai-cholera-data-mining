#!/usr/bin/env python3
"""Serialised git add/commit/push for the unattended run.

Two things publish to GitHub Pages during a run: the per-country dashboard
refresh in run_all_countries.sh, and the liveness heartbeat. Left to themselves
they race - one pushes, the other's push is rejected as non-fast-forward, and
its output disappears into a log nobody reads. macOS ships no flock(1), so the
lock lives here in Python instead of in the shell.

Local-only files (py/local_only.py: Kenya's line-list district series) are
never committed: any that get staged are unstaged again before the commit. Nor
pushed: if any commit not yet on a remote carries one (a commit made elsewhere
with --no-verify, say), nothing is pushed until it is removed.

Usage:
    python py/publish.py -m "message" dashboard/ reference/run_manifest.csv
"""
import argparse
import fcntl
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "reference" / ".git_publish.lock"
sys.path.insert(0, str(ROOT / "py"))
import local_only  # noqa: E402


def git(*args, check=False):
    return subprocess.run(["git", *args], cwd=ROOT, check=check,
                          capture_output=True, text=True)


def publish(paths, message, push=True):
    existing = [p for p in paths if (ROOT / p).exists()]
    if not existing:
        return "nothing to add"

    with open(LOCK, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)          # blocks until the other one is done
        git("add", "--", *existing)
        try:
            held = local_only.staged()
        except Exception as e:                  # fail closed
            return f"not committed: the local-only check failed ({e})"
        note = ""
        if held:
            git("reset", "-q", "--", *held)
            try:
                left = local_only.staged()
            except Exception as e:
                return f"not committed: the local-only check failed ({e})"
            if left:
                return f"not committed: local-only files still staged: {', '.join(left[:3])}"
            note = f" (withheld {len(held)} local-only file(s): {', '.join(held[:3])})"
            print(f"WARNING: unstaged local-only files: {', '.join(held)}", file=sys.stderr)
        if git("diff", "--staged", "--quiet").returncode == 0:
            return "no changes" + note
        if git("commit", "-q", "-m", message).returncode != 0:
            return "commit failed" + note
        if not push:
            return "committed (not pushed)" + note
        branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip() or "main"
        refusal = check_unpushed()
        if refusal:
            return refusal + note
        r = git("push", "-q", "origin", branch)
        if r.returncode == 0:
            return "pushed" + note
        # Serialisation makes this unlikely, but a push from elsewhere (a
        # human, another clone) still leaves us behind. Rebase only our own
        # commits; never touch the working tree, which agents are writing to.
        git("fetch", "-q", "origin", branch)
        r2 = git("rebase", "-q", f"origin/{branch}")
        if r2.returncode != 0:
            git("rebase", "--abort")
            return f"push rejected, rebase failed: {r.stderr.strip()[:120]}"
        refusal = check_unpushed()
        if refusal:
            return refusal + note
        r3 = git("push", "-q", "origin", branch)
        return ("pushed after rebase" if r3.returncode == 0
                else f"push failed: {r3.stderr.strip()[:120]}") + note


def check_unpushed():
    """A refusal message if a commit no remote has carries a local-only file."""
    try:
        found = local_only.unpushed()
    except Exception as e:                      # fail closed
        return f"committed, NOT pushed: the local-only check failed ({e})"
    if found:
        print(f"ERROR: unpushed commits carry local-only files: {', '.join(found)}", file=sys.stderr)
        return (f"committed, NOT pushed: unpushed commits carry local-only files "
                f"({', '.join(found[:3])}); remove them from those commits")
    return ""


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+")
    ap.add_argument("-m", "--message", required=True)
    ap.add_argument("--no-push", action="store_true")
    a = ap.parse_args()
    print(publish(a.paths, a.message, push=not a.no_push))
    return 0


if __name__ == "__main__":
    sys.exit(main())
