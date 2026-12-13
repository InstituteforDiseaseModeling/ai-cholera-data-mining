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

GitHub Pages deploys from main, so pushing is refused from any other branch.
Paths may include git pathspec magic, e.g. ':(exclude,glob)data/*/x_*.csv'.

Usage:
    python py/publish.py -m "message" dashboard/ reference/run_manifest.csv
Exit status 0 when the paths were pushed or there was nothing to publish,
1 otherwise (the reason is printed).
"""
import argparse
import fcntl
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "reference" / ".git_publish.lock"
BRANCH = "main"                                 # the branch GitHub Pages deploys
sys.path.insert(0, str(ROOT / "py"))
import local_only  # noqa: E402


def git(*args, check=False):
    return subprocess.run(["git", *args], cwd=ROOT, check=check,
                          capture_output=True, text=True)


def publish(paths, message, push=True):
    existing = [p for p in paths if p.startswith(":") or (ROOT / p).exists()]
    if not any(not p.startswith(":") for p in existing):
        return "nothing to add"

    with open(LOCK, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)          # blocks until the other one is done
        branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if push and branch != BRANCH:
            return (f"not committed: on branch {branch or '?'!r}, and GitHub Pages "
                    f"deploys from {BRANCH}; switch to {BRANCH} to publish")
        r = git("add", "--", *existing)
        if r.returncode != 0:
            return f"not committed: git add failed: {r.stderr.strip()[:200]}"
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
        r = git("commit", "-q", "-m", message)
        if r.returncode != 0:
            return f"commit failed: {(r.stderr or r.stdout).strip()[:200]}" + note
        if not push:
            return "committed (not pushed)" + note
        refusal = check_unpushed()
        if refusal:
            return refusal + note
        r = git("push", "-q", "origin", branch)
        if r.returncode == 0:
            return "pushed" + note
        return rebase_and_push(branch, r.stderr.strip()[:120]) + note


def rebase_and_push(branch, why):
    """The push was rejected: someone else pushed first (a human, another
    clone). Rebase our commits onto theirs and push again - but only when no
    tracked file has uncommitted changes. Agents write data files throughout a
    run, git refuses to rebase over modified files, and stashing them around
    the rebase could restore an older copy over a newer one. Otherwise the
    commit stays local and the next publish retries."""
    if git("fetch", "-q", "origin", branch).returncode != 0:
        return f"committed, NOT pushed: push rejected ({why}) and fetch failed"
    if git("status", "--porcelain", "--untracked-files=no").stdout.strip():
        return (f"committed, NOT pushed: push rejected ({why}); not rebasing over "
                f"uncommitted changes - the next publish retries")
    before = git("rev-parse", "HEAD").stdout.strip()
    if git("rebase", "-q", f"origin/{branch}").returncode != 0:
        git("rebase", "--abort")
        if git("rev-parse", "HEAD").stdout.strip() != before or rebase_in_progress():
            return (f"committed, NOT pushed: push rejected ({why}), rebase failed and was not "
                    f"cleanly aborted - check `git status` by hand")
        return f"committed, NOT pushed: push rejected ({why}), rebase conflicted (aborted)"
    refusal = check_unpushed()
    if refusal:
        return refusal
    r = git("push", "-q", "origin", branch)
    return ("pushed after rebase" if r.returncode == 0
            else f"committed, NOT pushed: push failed after rebase: {r.stderr.strip()[:120]}")


def rebase_in_progress():
    return any((ROOT / git("rev-parse", "--git-path", d).stdout.strip()).exists()
               for d in ("rebase-merge", "rebase-apply"))


def succeeded(result):
    """Whether a publish() result means the paths are on the remote (or there
    was nothing to publish, or a commit without push was asked for)."""
    return result.startswith(("pushed", "no changes", "nothing to add", "committed (not pushed)"))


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
    result = publish(a.paths, a.message, push=not a.no_push)
    print(result)
    return 0 if succeeded(result) else 1


if __name__ == "__main__":
    sys.exit(main())
