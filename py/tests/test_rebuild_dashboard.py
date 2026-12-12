"""The dashboard lock and the rebuild driver: py/with_lock.py, the coalescing
at the top of update_dashboard.sh, and py/rebuild_dashboard.py's publishing.

They run in a sandbox: the real with_lock.py and rebuild_dashboard.py, an
update_dashboard.sh made of the real script's coalescing header and stamp block
around a mock build, and a mock publish.py that records what it is asked to
publish. Nothing here touches the repository's own lock files or git.
"""
import json
import os
import re
import shutil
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

MOCK_PUBLISH = '''"""Mock publish: records each call in publish_log.jsonl."""
import json
from pathlib import Path

LOG = Path(__file__).resolve().parent.parent / "publish_log.jsonl"


def publish(paths, message, push=True):
    with open(LOG, "a") as fh:
        fh.write(json.dumps({"paths": list(paths), "message": message}) + "\\n")
    return "mock"
'''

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
@pytest.mark.parametrize("offset, publish, skipped", [
    (3600, False, True),        # a rebuild that started after this request succeeded: skip
    (0, False, False),          # started in the same second: not strictly after, rebuild
    (-3600, False, False),      # started before the request: rebuild
    (3600, True, False),        # --publish is never skipped
])
def test_coalescing(sb, offset, publish, skipped):
    now = int(time.time())
    (sb / "reference" / ".dashboard_rebuild_started").write_text(str(now + offset))
    args = ["update_dashboard.sh"] + (["--publish"] if publish else [])
    r = run(sb, BASH, *args, WITH_LOCK_NAME="dashboard", WITH_LOCK_QUEUED_AT=now)
    assert r.returncode == 0, r.stderr
    assert ("coalesced" in r.stdout) is skipped
    assert (builds(sb) == []) is skipped
    if skipped:
        assert re.search(r"started at \d\d:\d\d:\d\d, after this request was queued at \d\d:\d\d:\d\d",
                         r.stdout)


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
    assert r.returncode == 0 and "publish: mock" in r.stdout
    [p] = published(sb)
    assert p["paths"] == ["dashboard/", "figures/dashboard/", "figures/province/", "figures/district/",
                          "data/", "reference/"]
    assert re.fullmatch(r"Update \d{4}-\d\d-\d\d \d\d:\d\d:\d\d \(after AAA\)", p["message"])


@needs_bash
def test_a_failed_rebuild_publishes_data_only(sb):
    (sb / "fail_next").write_text("")
    r = run(sb, sys.executable, "py/rebuild_dashboard.py", "--publish", "--failed-message", "Data {time}")
    assert r.returncode == 1
    assert "dashboard rebuild FAILED" in r.stdout and "publishing data/ and reference/ only" in r.stdout
    [p] = published(sb)
    assert p["paths"] == ["data/", "reference/"] and "{time}" not in p["message"]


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
    assert len(pubs) == 3 and all(p["paths"][0] == "dashboard/" for p in pubs)
