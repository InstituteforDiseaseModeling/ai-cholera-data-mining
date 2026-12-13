"""The dashboard lock and the rebuild driver: py/with_lock.py, the coalescing
at the top of update_dashboard.sh, and py/rebuild_dashboard.py's publishing.

They run in a sandbox: the real with_lock.py and rebuild_dashboard.py, an
update_dashboard.sh made of the real script's coalescing header and stamp block
around a mock build, and a mock publish.py that records what it is asked to
publish. Nothing here touches the repository's own lock files or git.
"""
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

PY = Path(__file__).resolve().parent.parent
ROOT = PY.parent
sys.path.insert(0, str(PY))

import with_lock  # noqa: E402

BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="bash not installed")

MOCK_PUBLISH = '''"""Mock publish: records each call in publish_log.jsonl, and fails
while a publish_fails file is there."""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
LOG = HERE / "publish_log.jsonl"


def publish(paths, message, push=True):
    with open(LOG, "a") as fh:
        fh.write(json.dumps({"paths": list(paths), "message": message}) + "\\n")
    return "commit failed: mock" if (HERE / "publish_fails").exists() else "pushed (mock)"


def succeeded(result):
    return result.startswith("pushed")
'''
DASHBOARD_PATHS = ["dashboard/", "figures/dashboard/", "figures/province/", "figures/district/",
                   "figures/pilot/", "data/", "reference/"]

# Stands in for the build: logs its start, takes MOCK_SLEEP seconds, and fails
# once if a fail_next file is there.
MOCK_BUILD = '''
echo "BUILD start $(date +%s)" >> builds.log
sleep "${MOCK_SLEEP:-0}"
if [[ -f fail_next ]]; then rm -f fail_next; echo "BUILD failed"; exit 1; fi
'''


def sandbox_script():
    """update_dashboard.sh's coalescing header and success stamp, from the real
    script, around MOCK_BUILD."""
    text = (ROOT / "update_dashboard.sh").read_text()
    head_end = text.index("unset WITH_LOCK_NAME WITH_LOCK_QUEUED_AT\n")
    head = text[:head_end] + "unset WITH_LOCK_NAME WITH_LOCK_QUEUED_AT\n"
    m = re.search(r'^if \[\[ -n "\$REBUILD_START" \]\]; then\n.*?^fi\n', text, re.M | re.S)
    assert m and "DASH_STAMP" in m.group(0), "stamp block not found in update_dashboard.sh"
    return head + MOCK_BUILD + m.group(0) + 'echo "BUILD ok"\n'


@pytest.fixture
def sb(tmp_path):
    root = tmp_path / "sb"
    (root / "py").mkdir(parents=True)
    (root / "reference").mkdir()
    for f in ("with_lock.py", "rebuild_dashboard.py"):
        shutil.copy2(PY / f, root / "py" / f)
    (root / "py" / "publish.py").write_text(MOCK_PUBLISH)
    (root / "update_dashboard.sh").write_text(sandbox_script())
    return root


def env(**kw):
    e = {k: v for k, v in os.environ.items() if not k.startswith("WITH_LOCK_")}
    e.update({k: str(v) for k, v in kw.items()})
    return e


def run(sb, *cmd, **kw):
    return subprocess.run(list(cmd), cwd=sb, env=env(**kw), capture_output=True, text=True)


def builds(sb):
    p = sb / "builds.log"
    return p.read_text().splitlines() if p.exists() else []


def published(sb):
    p = sb / "publish_log.jsonl"
    return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []


def stamp(sb):
    p = sb / "reference" / ".dashboard_rebuild_started"
    return int(p.read_text()) if p.exists() else None


# ---------------------------------------------------------------- with_lock --
def test_held_gives_the_child_its_name_and_queue_time(tmp_path, monkeypatch):
    monkeypatch.setattr(with_lock, "ROOT", tmp_path)
    (tmp_path / "reference").mkdir()
    t0 = int(time.time())
    with with_lock.held("x") as e:
        assert e["WITH_LOCK_NAME"] == "x"
        assert t0 <= int(e["WITH_LOCK_QUEUED_AT"]) <= time.time()
        assert (tmp_path / "reference" / ".x.lock").exists()


def test_main_usage_and_exit_status(tmp_path, monkeypatch):
    monkeypatch.setattr(with_lock, "ROOT", tmp_path)
    (tmp_path / "reference").mkdir()
    assert with_lock.main([]) == 2
    assert with_lock.main(["x"]) == 2
    assert with_lock.main(["x", "--"]) == 2
    assert with_lock.main(["x", "--", sys.executable, "-c", "import sys; sys.exit(7)"]) == 7


def lock_is_free(path):
    with open(path, "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        fcntl.flock(fh, fcntl.LOCK_UN)
        return True


def wait_for(path, timeout=10):
    end = time.time() + timeout
    while not path.exists():
        assert time.time() < end, f"{path.name} never appeared"
        time.sleep(0.05)


def test_the_lock_outlives_a_killed_wrapper(sb):
    """The command keeps the lock after the wrapper dies, even by SIGKILL: a
    second holder must not get in while the first command still runs."""
    child = ("import pathlib, time; pathlib.Path('ready').touch(); time.sleep(3); "
             "pathlib.Path('done').touch()")
    wrapper = subprocess.Popen([sys.executable, "py/with_lock.py", "x", "--", sys.executable, "-c", child],
                               cwd=sb, env=env())
    wait_for(sb / "ready")
    wrapper.kill()
    wrapper.wait(5)
    lock = sb / "reference" / ".x.lock"
    assert not lock_is_free(lock)                     # the orphaned command still holds it
    wait_for(sb / "done")
    end = time.time() + 5
    while not lock_is_free(lock):                     # released when the command exits
        assert time.time() < end
        time.sleep(0.05)


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_signals_reach_the_command_and_its_status_comes_back(sb, sig):
    child = ("import pathlib, signal, sys, time\n"
             "for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):\n"
             "    signal.signal(s, lambda n, f: sys.exit(40 + n))\n"
             "pathlib.Path('ready').touch()\n"
             "time.sleep(30)\n")
    wrapper = subprocess.Popen([sys.executable, "py/with_lock.py", "x", "--", sys.executable, "-c", child],
                               cwd=sb, env=env())
    wait_for(sb / "ready")
    wrapper.send_signal(sig)
    assert wrapper.wait(10) == 40 + sig


def test_the_lock_serialises_and_the_queue_time_is_when_it_asked(sb):
    """A second holder waits for the first; its WITH_LOCK_QUEUED_AT is when it
    started waiting, not when it got the lock."""
    probe = ("import os, time; print(os.environ['WITH_LOCK_QUEUED_AT'], int(time.time()))")
    first = subprocess.Popen([sys.executable, "py/with_lock.py", "dashboard", "--", sys.executable, "-c",
                              "import time; time.sleep(2.5)"], cwd=sb, env=env())
    time.sleep(0.5)
    asked = int(time.time())
    second = subprocess.run([sys.executable, "py/with_lock.py", "dashboard", "--", sys.executable, "-c", probe],
                            cwd=sb, env=env(), capture_output=True, text=True)
    first.wait(10)
    queued, got = map(int, second.stdout.split())
    assert queued <= asked + 1 and got >= queued + 1          # it waited for the first one


# ------------------------------------------------------ update_dashboard.sh --
@needs_bash
def test_a_rebuild_without_the_lock_is_never_skipped_and_leaves_no_stamp(sb):
    later = int(time.time()) + 3600
    (sb / "reference" / ".dashboard_rebuild_started").write_text(str(later))
    r = run(sb, BASH, "update_dashboard.sh")
    assert r.returncode == 0 and "BUILD ok" in r.stdout
    assert stamp(sb) == later                                   # untouched


@needs_bash
def test_a_successful_locked_rebuild_records_its_start(sb):
    t0 = int(time.time())
    r = run(sb, sys.executable, "py/with_lock.py", "dashboard", "--", BASH, "update_dashboard.sh")
    assert r.returncode == 0 and "BUILD ok" in r.stdout
    assert t0 <= stamp(sb) <= time.time()


@needs_bash
@pytest.mark.parametrize("offset, skipped", [
    (3600, True),               # a rebuild that started after this request succeeded: skip
    (0, False),                 # started in the same second: not strictly after, rebuild
    (-3600, False),             # started before the request: rebuild
])
def test_coalescing(sb, offset, skipped):
    now = int(time.time())
    (sb / "reference" / ".dashboard_rebuild_started").write_text(str(now + offset))
    r = run(sb, BASH, "update_dashboard.sh", WITH_LOCK_NAME="dashboard", WITH_LOCK_QUEUED_AT=now)
    assert r.returncode == 0, r.stderr
    assert ("coalesced" in r.stdout) is skipped
    assert (builds(sb) == []) is skipped
    if skipped:
        assert re.search(r"started at \d\d:\d\d:\d\d, after this request was queued at \d\d:\d\d:\d\d",
                         r.stdout)


@needs_bash
def test_publish_goes_through_rebuild_dashboard(sb):
    """`update_dashboard.sh --publish` is py/rebuild_dashboard.py --publish:
    one build under the dashboard lock, then the dashboard paths published."""
    r = run(sb, BASH, "update_dashboard.sh", "--publish")
    assert r.returncode == 0, r.stderr
    assert len(builds(sb)) == 1 and "publish: pushed (mock)" in r.stdout
    assert [p["paths"] for p in published(sb)] == [DASHBOARD_PATHS]


@needs_bash
def test_publish_inside_the_dashboard_lock_is_refused(sb):
    r = run(sb, BASH, "update_dashboard.sh", "--publish", WITH_LOCK_NAME="dashboard",
            WITH_LOCK_QUEUED_AT=int(time.time()))
    assert r.returncode == 2 and "python3 py/rebuild_dashboard.py --publish" in r.stderr
    assert builds(sb) == [] and published(sb) == []


@needs_bash
def test_unknown_arguments_are_refused(sb):
    r = run(sb, BASH, "update_dashboard.sh", "--pubish")
    assert r.returncode == 2 and "usage" in r.stderr and builds(sb) == []


@needs_bash
@pytest.mark.parametrize("value", ["", "garbage", "12 34"])
def test_a_damaged_stamp_never_skips(sb, value):
    (sb / "reference" / ".dashboard_rebuild_started").write_text(value)
    r = run(sb, BASH, "update_dashboard.sh", WITH_LOCK_NAME="dashboard", WITH_LOCK_QUEUED_AT=1)
    assert r.returncode == 0 and "BUILD ok" in r.stdout


@needs_bash
def test_a_failed_rebuild_keeps_the_old_stamp(sb):
    (sb / "reference" / ".dashboard_rebuild_started").write_text("5")
    (sb / "fail_next").write_text("")
    r = run(sb, sys.executable, "py/with_lock.py", "dashboard", "--", BASH, "update_dashboard.sh")
    assert r.returncode == 1 and "BUILD failed" in r.stdout
    assert stamp(sb) == 5


# ------------------------------------------------------- rebuild_dashboard.py --
@needs_bash
def test_rebuild_publishes_the_dashboard_and_fills_in_the_time(sb):
    r = run(sb, sys.executable, "py/rebuild_dashboard.py", "--publish", "-m", "Update {time} (after AAA)")
    assert r.returncode == 0 and "publish: pushed (mock)" in r.stdout
    [p] = published(sb)
    assert p["paths"] == DASHBOARD_PATHS
    assert re.fullmatch(r"Update \d{4}-\d\d-\d\d \d\d:\d\d:\d\d \(after AAA\)", p["message"])


@needs_bash
def test_a_failed_rebuild_publishes_data_without_the_derived_series(sb):
    (sb / "fail_next").write_text("")
    r = run(sb, sys.executable, "py/rebuild_dashboard.py", "--publish", "--failed-message", "Data {time}")
    assert r.returncode == 1
    assert "dashboard rebuild FAILED" in r.stdout and "without the derived series" in r.stdout
    [p] = published(sb)
    assert p["paths"][:2] == ["data/", "reference/"] and "{time}" not in p["message"]
    excluded = p["paths"][2:]
    assert excluded and all(x.startswith(":(exclude,glob)") for x in excluded)
    for name in ("cholera_weekly_", "cholera_period_totals_", "builder_holdout.csv",
                 "cholera_adm[12]_", "_build_summary.csv"):
        assert any(name in x for x in excluded), name


@needs_bash
def test_a_failed_publish_fails_the_run(sb):
    (sb / "publish_fails").write_text("")
    r = run(sb, sys.executable, "py/rebuild_dashboard.py", "--publish")
    assert r.returncode == 1 and "publish: commit failed: mock" in r.stdout


@needs_bash
def test_without_publish_nothing_is_published(sb):
    r = run(sb, sys.executable, "py/rebuild_dashboard.py")
    assert r.returncode == 0 and published(sb) == [] and len(builds(sb)) == 1


@needs_bash
def test_queued_rebuilds_coalesce_and_each_publishes_a_complete_build(sb):
    """Three requests close together: the first builds, the second (queued
    while the first ran) builds again, the third is covered by the second and
    skips. All three publish, each inside the lock, after a successful build."""
    procs = []
    for _ in range(3):
        procs.append(subprocess.Popen([sys.executable, "py/rebuild_dashboard.py", "--publish"], cwd=sb,
                                      env=env(MOCK_SLEEP=2.2), stdout=subprocess.PIPE, text=True))
        time.sleep(0.3)
    outs = [p.communicate(timeout=60)[0] for p in procs]
    assert [p.returncode for p in procs] == [0, 0, 0]
    assert len(builds(sb)) == 2
    assert sum("coalesced" in o for o in outs) == 1
    pubs = published(sb)
    assert len(pubs) == 3 and all(p["paths"] == DASHBOARD_PATHS for p in pubs)
