#!/usr/bin/env python3
"""Read-only preflight checks for run_all_countries.sh.

Each subcommand prints one line per finding and exits 0 when the runner may
start, 1 when it must not. Nothing here writes to disk.

  login   An unattended run lasts days, and a Claude login that expires part-way
          through fails every remaining country in seconds (the Nepal run on
          2026-11-22 died on "401 OAuth access token has expired ... cannot be
          renewed"). Passes when CLAUDE_CODE_OAUTH_TOKEN is set (a long-lived
          token from `claude setup-token`) or `claude auth status --json` reports
          loginExpiresAt at least --min-hours away. --min-hours 0 disables it.

  agents  Lists live `claude -p ... --agent <runner agent>` processes. One left
          over from a runner that was killed keeps writing its country, and a
          new runner would start a second orchestrator on the same country.

  tree    The working tree must be clean (logs/ aside), and with --branch the
          checkout must be on that branch. --publish-progress commits and pushes
          as it goes, so uncommitted hand edits would ride along in its commits,
          and a push from another branch never reaches GitHub Pages (main).

Usage:
    python3 py/runner_checks.py login [--min-hours 72] [--status-json FILE]
    python3 py/runner_checks.py agents
    python3 py/runner_checks.py tree [--branch main]
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The agents the runner launches with `claude -p`: the orchestrator in full mode,
# the collector and auditor in recency mode.
RUNNER_AGENTS = ("workflow-orchestrator", "cholera-baseline-collector", "cholera-quality-auditor")

# The program must BE claude - the native binary, optionally by path, or the npm
# package's cli.js, optionally run by an interpreter - not merely mention it: a
# shell running `grep "claude -p ..."` must not match.
AGENT_RE = re.compile(
    r"^(?:(?:\S*/)?(?:bash|sh|zsh|dash|node)\s+)?"
    r"(?:(?:\S*/)?claude(?:\.js|\.mjs|\.exe)?|\S*/claude-code/cli\.m?js)\s+-p\s"
    r".*\s--agent[ =](" + "|".join(map(re.escape, RUNNER_AGENTS)) + r")(?:\s|$)",
    re.S)


# ------------------------------------------------------------------- login --
def parse_expiry(value):
    """loginExpiresAt ("2026-12-21T11:43:52.747Z") as an aware datetime, or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def check_login(min_hours, status_text=None, env=None, now=None):
    """(ok, message). status_text: the JSON `claude auth status --json` printed."""
    env = os.environ if env is None else env
    remedy = ("run `claude auth login` for a fresh login, or `claude setup-token` and "
              "export CLAUDE_CODE_OAUTH_TOKEN (valid for a year)")
    if (env.get("CLAUDE_CODE_OAUTH_TOKEN") or "").strip():
        return True, "CLAUDE_CODE_OAUTH_TOKEN is set (long-lived token)"
    if min_hours <= 0:
        return True, "login check disabled (--login-min-hours 0)"
    if status_text is None:
        try:
            r = subprocess.run(["claude", "auth", "status", "--json"], capture_output=True,
                               text=True, timeout=60, stdin=subprocess.DEVNULL)
            status_text = r.stdout
        except (OSError, subprocess.SubprocessError) as e:
            return False, f"could not run `claude auth status --json` ({type(e).__name__}); {remedy}"
    try:
        status = json.loads(status_text)
    except (TypeError, ValueError):
        return False, f"`claude auth status --json` did not print JSON; {remedy}"
    if not isinstance(status, dict) or not status.get("loggedIn"):
        return False, f"Claude is not logged in; {remedy}"
    expires = parse_expiry(status.get("loginExpiresAt"))
    if expires is None:
        method = status.get("authMethod") or "unknown"
        return False, (f"login expiry unknown (auth method: {method}; no loginExpiresAt); {remedy}. "
                       "With an API key, pass --login-min-hours 0")
    now = now or datetime.now(timezone.utc)
    hours = (expires - now).total_seconds() / 3600
    when = expires.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    if hours < min_hours:
        return False, (f"Claude login expires {when} ({hours:.0f} h from now); an unattended run "
                       f"needs at least {min_hours:g} h. {remedy[0].upper()}{remedy[1:]}")
    return True, f"Claude login valid until {when} ({hours:.0f} h)"


# ------------------------------------------------------------------ agents --
def find_agents(ps_text):
    """[(pid, agent, args)] for runner-launched claude processes in `ps -o pid=,args=` text.

    macOS ps prints a newline inside an argument (the recency prompts have
    several) as the four characters \\012; a ps that prints it raw continues
    the arguments on lines without a pid, which are joined back on here.
    """
    procs = []
    for line in ps_text.splitlines():
        m = re.match(r"\s*(\d+)\s+(.*)$", line)
        if m:
            procs.append([int(m.group(1)), m.group(2)])
        elif procs:
            procs[-1][1] += "\n" + line
    found = []
    for pid, args in procs:
        a = AGENT_RE.match(args)
        if a:
            found.append((pid, a.group(1), args))
    return found


def live_agents():
    r = subprocess.run(["ps", "-A", "-ww", "-o", "pid=,args="], capture_output=True, text=True)
    me = os.getpid()
    return [f for f in find_agents(r.stdout) if f[0] != me]


# -------------------------------------------------------------------- tree --
def porcelain_problems(text):
    """Entries of `git status --porcelain` that make the tree dirty (logs/ is exempt)."""
    def in_logs(path):
        path = path.strip().strip('"')
        return path == "logs" or path.startswith("logs/")
    out = []
    for line in text.splitlines():
        if len(line) < 4:
            continue
        # A rename or copy ("old -> new") is exempt only if both sides are.
        if all(in_logs(p) for p in line[3:].split(" -> ")):
            continue
        out.append(line)
    return out


def check_tree(branch=None):
    problems = []
    def git(*a):
        return subprocess.run(["git", "--no-optional-locks", *a], cwd=ROOT,
                              capture_output=True, text=True)
    r = git("rev-parse", "--abbrev-ref", "HEAD")
    if r.returncode != 0:
        return [f"not a git checkout ({r.stderr.strip()[:80]})"]
    head = r.stdout.strip()
    if branch and head != branch:
        problems.append(f"on branch '{head}', not '{branch}'")
    r = git("status", "--porcelain=v1", "--untracked-files=normal")
    if r.returncode != 0:
        return problems + [f"git status failed ({r.stderr.strip()[:80]})"]
    dirty = porcelain_problems(r.stdout)
    if dirty:
        problems.append(f"{len(dirty)} uncommitted change(s):")
        problems += ["    " + d for d in dirty[:15]]
        if len(dirty) > 15:
            problems.append(f"    ... and {len(dirty) - 15} more")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    lg = sub.add_parser("login")
    lg.add_argument("--min-hours", type=float, default=72)
    lg.add_argument("--status-json", metavar="FILE",
                    help="read this file instead of running `claude auth status --json`")
    sub.add_parser("agents")
    tr = sub.add_parser("tree")
    tr.add_argument("--branch")
    a = ap.parse_args(argv)

    if a.cmd == "login":
        text = Path(a.status_json).read_text() if a.status_json else None
        ok, msg = check_login(a.min_hours, text)
        print(msg)
        return 0 if ok else 1
    if a.cmd == "agents":
        found = live_agents()
        for pid, agent, args in found:
            short = re.sub(r"\s+", " ", args)
            print(f"pid {pid} ({agent}): {short[:110]}{'...' if len(short) > 110 else ''}")
        return 1 if found else 0
    problems = check_tree(a.branch)
    for p in problems:
        print(p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
