"""Run cycles in py/workflow_state.py: an earlier cycle's agents are never resumed."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import workflow_state as ws  # noqa: E402


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(ws, "ROOT", tmp_path)
    monkeypatch.delenv(ws.CYCLE_ENV, raising=False)
    (tmp_path / "data" / "ETH").mkdir(parents=True)
    return tmp_path


def old_state():
    """Shaped like the files the 2026 cycles left: free-text `cycle`, no cycle_id."""
    return {
        "iso_code": "ETH",
        "cycle": "Opus 5.5 re-run 2026-09-29",
        "agents": [
            {"agent_num": 1, "batches_completed": 6, "stopping_reason": "3 consecutive batches below 5%"},
            {"agent_num": 2, "batches_completed": 3, "stopping_reason": "saturated"},
        ],
        "gaps_addressed": ["2019-01-01..2019-12-31"],
    }


def write(root, state, iso="ETH"):
    p = root / "data" / iso / "workflow_state.json"
    p.write_text(json.dumps(state, indent=2))
    return p


def add(iso="ETH", n=1, **kw):
    return ws.write_agent_state(iso, agent_num=n, batches_completed=3, batch_yields=[0.1, 0.0, 0.0],
                                rows_added=2, sources_discovered=1, stopping_reason="test", **kw)


# ----------------------------------------------------------- no cycle: as before --
def test_without_a_cycle_nothing_changes(root):
    p = write(root, old_state())
    assert ws.read_workflow_state("ETH") == old_state()
    add(n=3)
    s = json.loads(p.read_text())
    assert [a["agent_num"] for a in s["agents"]] == [1, 2, 3]
    assert "cycle_id" not in s and "cycle_id" not in s["agents"][2]
    assert sorted(x.name for x in p.parent.iterdir()) == ["workflow_state.json"]


def test_reading_a_missing_file_creates_nothing(root):
    assert ws.read_workflow_state("KEN") == {"iso_code": "KEN", "agents": [], "gaps_addressed": []}
    assert ws.read_workflow_state("KEN", "2027-01")["cycle_id"] == "2027-01"
    assert not (root / "data" / "KEN").exists()


# ---------------------------------------------------------------- rollover --
def test_begin_cycle_archives_and_restarts(root):
    p = write(root, old_state())
    before = p.read_bytes()
    msg = ws.begin_cycle("ETH", "2027-01")
    assert "rolled over to cycle 2027-01" in msg and "2 agent entries" in msg
    archive = root / "data" / "ETH" / "workflow_state_pre_2027-01.json"
    assert archive.read_bytes() == before                       # kept byte for byte
    s = json.loads(p.read_text())
    assert s["cycle_id"] == "2027-01" and s["agents"] == [] and s["gaps_addressed"] == []
    (prev,) = s["previous_cycles"]
    assert prev["label"] == "Opus 5.5 re-run 2026-09-29" and prev["agents_recorded"] == [1, 2]
    assert prev["superseded_by"] == "2027-01"
    assert prev["archived_as"] == "data/ETH/workflow_state_pre_2027-01.json"


def test_begin_cycle_is_idempotent(root):
    write(root, old_state())
    ws.begin_cycle("ETH", "2027-01")
    add(n=1, cycle="2027-01")
    p = root / "data" / "ETH" / "workflow_state.json"
    before = p.read_bytes()
    assert "already in cycle 2027-01 (1 agent entry" in ws.begin_cycle("ETH", "2027-01")
    assert p.read_bytes() == before
    assert len(list(p.parent.glob("workflow_state_pre_*.json"))) == 1


def test_env_cycle_stamps_entries_and_rolls_over_on_first_write(root, monkeypatch):
    write(root, old_state())
    monkeypatch.setenv(ws.CYCLE_ENV, "2027-01")
    view = ws.read_workflow_state("ETH")
    assert view["agents"] == [] and view["cycle_id"] == "2027-01"   # earlier agents not visible
    assert "on the first write of cycle 2027-01" in view["previous_cycles"][0]["archived_as"]
    add(n=1)
    s = json.loads((root / "data" / "ETH" / "workflow_state.json").read_text())
    assert [(a["agent_num"], a["cycle_id"]) for a in s["agents"]] == [(1, "2027-01")]
    assert (root / "data" / "ETH" / "workflow_state_pre_2027-01.json").exists()
    add(n=2)                                                         # no second rollover
    s = json.loads((root / "data" / "ETH" / "workflow_state.json").read_text())
    assert [a["agent_num"] for a in s["agents"]] == [1, 2]
    assert len(list((root / "data" / "ETH").glob("workflow_state_pre_*.json"))) == 1


def test_a_later_cycle_keeps_the_whole_history(root):
    write(root, old_state())
    ws.begin_cycle("ETH", "2027-01")
    add(n=1, cycle="2027-01")
    ws.begin_cycle("ETH", "2027-06")
    s = json.loads((root / "data" / "ETH" / "workflow_state.json").read_text())
    assert s["cycle_id"] == "2027-06" and s["agents"] == []
    assert [c["superseded_by"] for c in s["previous_cycles"]] == ["2027-01", "2027-06"]
    assert s["previous_cycles"][1]["cycle_id"] == "2027-01"
    assert s["previous_cycles"][1]["agents_recorded"] == [1]


def test_archive_names_never_collide(root):
    d = root / "data" / "ETH"
    (d / "workflow_state_pre_2027-01.json").write_text("{}")
    write(root, old_state())
    ws.begin_cycle("ETH", "2027-01")
    assert (d / "workflow_state_pre_2027-01_2.json").exists()
    assert (d / "workflow_state_pre_2027-01.json").read_text() == "{}"


def test_missing_and_unreadable_files(root):
    assert "new workflow_state.json" in ws.begin_cycle("KEN", "2027-01")
    s = json.loads((root / "data" / "KEN" / "workflow_state.json").read_text())
    assert s["cycle_id"] == "2027-01" and "previous_cycles" not in s
    p = write(root, old_state())
    p.write_text("{ truncated")
    ws.begin_cycle("ETH", "2027-01")
    assert (root / "data" / "ETH" / "workflow_state_pre_2027-01.json").read_text() == "{ truncated"
    assert json.loads(p.read_text())["agents"] == []


def test_bad_tags_are_refused(root, monkeypatch):
    for bad in ("../x", "a b", "-x", "x" * 65):
        with pytest.raises(ValueError):
            ws.begin_cycle("ETH", bad)
    monkeypatch.setenv(ws.CYCLE_ENV, "../escape")
    with pytest.raises(ValueError):
        add(n=1)
    monkeypatch.setenv(ws.CYCLE_ENV, "")          # empty means no cycle
    add(n=1)
