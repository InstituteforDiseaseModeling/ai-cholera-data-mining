#!/usr/bin/env python3
"""Run a command while holding a named exclusive lock.

Countries run in parallel, each in its own OS process, and each country's own
data lives in its own directory - but a few things are shared: the dashboard
build, the gap-analysis reference files and the git index. Two processes
rebuilding the dashboard at once corrupt each other's output and collide on
.git/index.lock. macOS ships no flock(1), so the lock lives here.

The command, and everything it starts, gets two environment variables:
WITH_LOCK_NAME (the lock's name) and WITH_LOCK_QUEUED_AT (when the lock was
requested, in whole epoch seconds). update_dashboard.sh uses them to skip a
rebuild that a later successful one has already covered.

The lock lasts as long as the command, not as long as this wrapper: the command
inherits the locked file descriptor, so killing the wrapper (even with SIGKILL)
does not let a second holder in while the first command is still running.
SIGINT, SIGTERM and SIGHUP sent to the wrapper are passed on to the command,
and the wrapper waits for it to exit.

Usage:
    python py/with_lock.py dashboard -- bash update_dashboard.sh
    python py/with_lock.py gaps -- python py/analyze_effective_gaps.py
"""
import contextlib
import fcntl
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORWARDED = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class LockEnv(dict):
    """The environment for a child of the lock holder, plus the locked file
    descriptor (`fd`), which run() hands to the child."""
    fd = -1


@contextlib.contextmanager
def held(name):
    """Hold lock `name` for the duration; yields the environment for a child."""
    queued_at = int(time.time())
    lock = ROOT / "reference" / f".{name}.lock"
    with open(lock, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        env = LockEnv(os.environ, WITH_LOCK_NAME=name, WITH_LOCK_QUEUED_AT=str(queued_at))
        env.fd = fh.fileno()
        yield env


def run(cmd, env, cwd=None):
    """Run `cmd` inside a held() block and return its exit status.

    The child inherits the locked descriptor, so the lock is released only when
    the child (and whatever it passed the descriptor on to) has exited, even if
    this process dies first. Forwarded signals reach the child; this process
    keeps waiting for it. A child killed by signal N returns 128 + N, as a
    shell reports it."""
    proc = subprocess.Popen(cmd, cwd=cwd or ROOT, env=dict(env), pass_fds=(env.fd,))

    def forward(signum, _frame):
        with contextlib.suppress(ProcessLookupError):
            proc.send_signal(signum)

    previous = {}
    if threading.current_thread() is threading.main_thread():
        previous = {s: signal.signal(s, forward) for s in FORWARDED}
    try:
        rc = proc.wait()
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)
    return rc if rc >= 0 else 128 - rc


def main(argv):
    if "--" not in argv or len(argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    i = argv.index("--")
    name, cmd = argv[0], argv[i + 1:]
    if not cmd:
        print("no command given", file=sys.stderr)
        return 2

    with held(name) as env:
        return run(cmd, env)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
