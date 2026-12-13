#!/usr/bin/env python3
"""
Lightweight inter-agent workflow state management.

Agents write a workflow_state.json to data/{ISO_CODE}/ after completing
their work. The next agent reads it to understand what was already covered,
which gaps are filled, and how many batches were used.

Usage (writing):
    from py.workflow_state import write_agent_state, read_workflow_state

    write_agent_state("ETH", agent_num=1, batches_completed=7,
                      batch_yields=[0.25, 0.15, 0.08, 0.04, 0.03, 0.02, 0.01],
                      rows_added=34, sources_discovered=22,
                      stopping_reason="3 consecutive batches below 5% yield")

Usage (reading):
    state = read_workflow_state("ETH")
    if state:
        print(f"Agent 1 added {state['agents'][0]['rows_added']} rows")

Run cycles
----------
A full re-run of every country is a run cycle, started with
`bash run_all_countries.sh --new-cycle TAG` (the cycle in force is recorded in
reference/run_cycle.json). The runner passes the cycle to each country in the
prompt and in the environment variable MOSAIC_RUN_CYCLE, which this module reads.

With a cycle in force:
  * every entry written gets "cycle_id": TAG;
  * a file whose top-level "cycle_id" is not TAG belongs to an earlier cycle. It
    is rolled over before the first write of the new cycle (the runner does it
    when it dispatches the country: `python3 py/workflow_state.py begin-cycle ISO TAG`):
    the old file is kept verbatim as workflow_state_pre_<TAG>.json beside it, and
    the live file restarts with an empty "agents" list and a one-line summary of
    the earlier cycle under "previous_cycles". An earlier cycle's agents are
    therefore never resumed, and never read as already saturated;
  * read_workflow_state() returns that rolled-over view even before the file is
    rewritten.

Without a cycle (MOSAIC_RUN_CYCLE unset and no cycle argument) everything
behaves exactly as before: entries carry no cycle_id and files are never rolled
over, so existing files and callers keep working unchanged.

CLI:
    python3 py/workflow_state.py ISO                   # validate the AI CSVs (as before)
    python3 py/workflow_state.py begin-cycle ISO TAG   # roll ISO's file over to cycle TAG
    python3 py/workflow_state.py show ISO [TAG]        # print the state as agents see it
"""

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CYCLE_ENV = "MOSAIC_RUN_CYCLE"
# A cycle tag ends up in file names (workflow_state_pre_<TAG>.json,
# run_manifest_pre_<TAG>.csv), so it is restricted to a safe alphabet.
CYCLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _state_path(iso_code: str) -> Path:
    return ROOT / "data" / iso_code / "workflow_state.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def current_cycle(cycle=None):
    """The run cycle in force: the argument, else $MOSAIC_RUN_CYCLE, else None."""
    c = cycle if cycle is not None else os.environ.get(CYCLE_ENV, "")
    c = (c or "").strip()
    if not c:
        return None
    if not CYCLE_RE.match(c):
        raise ValueError(f"invalid run cycle tag: {c!r} (letters, digits, '.', '_', '-')")
    return c


def _skeleton(iso_code: str) -> dict:
    return {"iso_code": iso_code, "agents": [], "gaps_addressed": []}


def _load(iso_code: str) -> dict:
    path = _state_path(iso_code)
    if path.exists():
        with open(path) as f:
            return json.load(f)
    return _skeleton(iso_code)


def _save(iso_code: str, state: dict) -> Path:
    """Write via a temp file and rename, so a reader never sees half a file."""
    path = _state_path(iso_code)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".workflow_state.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f, indent=2)
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(tmp, 0o666 & ~umask)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return path


def _archive_path(iso_code: str, cycle: str) -> Path:
    """data/{ISO}/workflow_state_pre_<cycle>.json, never an existing file."""
    base = _state_path(iso_code).parent
    p = base / f"workflow_state_pre_{cycle}.json"
    n = 2
    while p.exists():
        p = base / f"workflow_state_pre_{cycle}_{n}.json"
        n += 1
    return p


def _summary(state: dict, cycle: str, archived_as, now: str) -> dict:
    """One line about the state a rollover retires."""
    label = state.get("cycle")
    if isinstance(label, dict):
        label = label.get("cycle_id") or label.get("label")
    agents = state.get("agents") if isinstance(state.get("agents"), list) else []
    return {
        "cycle_id": state.get("cycle_id"),
        "label": label if isinstance(label, str) else None,
        "agents_recorded": sorted({a.get("agent_num") for a in agents
                                   if isinstance(a, dict) and a.get("agent_num") is not None}),
        "superseded_by": cycle,
        "superseded_at": now,
        "archived_as": archived_as,
    }


def _is_empty(state: dict) -> bool:
    """True for a file that holds nothing worth archiving (a bare skeleton)."""
    return not any(v for k, v in state.items() if k not in ("iso_code", "previous_cycles"))


def _rolled_over(iso_code: str, state: dict, cycle: str, archived_as):
    now = _now()
    history = list(state.get("previous_cycles") or [])
    if not _is_empty(state):
        history.append(_summary(state, cycle, archived_as, now))
    new = _skeleton(state.get("iso_code") or iso_code)
    new["cycle_id"] = cycle
    new["cycle_started_at"] = now
    if history:
        new["previous_cycles"] = history
    return new


def _needs_rollover(state, cycle) -> bool:
    return bool(cycle) and (not isinstance(state, dict) or state.get("cycle_id") != cycle)


def read_workflow_state(iso_code: str, cycle=None) -> dict:
    """Return the current workflow state dict, or empty structure if not found.

    With a run cycle in force (argument or $MOSAIC_RUN_CYCLE) the result
    describes that cycle only: a file left by an earlier cycle reads as a fresh
    state for this one, with the earlier cycle summarised under previous_cycles.
    """
    c = current_cycle(cycle)
    state = _load(iso_code)
    if _needs_rollover(state, c):
        rel = str(_archive_path(iso_code, c).relative_to(ROOT))
        if not isinstance(state, dict):
            state = {"iso_code": iso_code}
        state = _rolled_over(iso_code, state, c, f"{rel} (on the first write of cycle {c})")
    return state


def begin_cycle(iso_code: str, cycle: str) -> str:
    """Roll data/{ISO}/workflow_state.json over to `cycle`; idempotent.

    Returns a one-line description of what was done.
    """
    c = current_cycle(cycle)
    if not c:
        raise ValueError("begin_cycle needs a cycle tag")
    path = _state_path(iso_code)
    if not path.exists():
        _save(iso_code, _rolled_over(iso_code, _skeleton(iso_code), c, None))
        return f"{iso_code}: new workflow_state.json for cycle {c}"
    try:
        state = _load(iso_code)
    except ValueError:
        state = None                      # unreadable: archive it as it is
    if not isinstance(state, dict):
        state = None
    if state is not None and not _needs_rollover(state, c):
        n = len(state.get("agents") or [])
        return f"{iso_code}: already in cycle {c} ({n} agent entr{'y' if n == 1 else 'ies'} of this cycle kept)"
    archive = _archive_path(iso_code, c)
    rel = str(archive.relative_to(ROOT))
    os.replace(path, archive)            # the earlier cycle's file, byte for byte
    if state is None:
        state = {"iso_code": iso_code, "note": f"unreadable JSON; kept as {rel}"}
    _save(iso_code, _rolled_over(iso_code, state, c, rel))
    n = len(state.get("agents") or []) if isinstance(state.get("agents"), list) else 0
    return f"{iso_code}: rolled over to cycle {c}; earlier state ({n} agent entries) kept as {rel}"


def write_agent_state(
    iso_code: str,
    agent_num: int,
    batches_completed: int,
    batch_yields: list,
    rows_added: int,
    sources_discovered: int,
    stopping_reason: str = "",
    gaps_filled: list = None,
    gaps_validated_absent: list = None,
    gaps_remaining: list = None,
    cycle: str = None,
):
    """Append this agent's completion summary to workflow_state.json.

    `cycle` defaults to $MOSAIC_RUN_CYCLE; when one is in force the entry is
    stamped with it, and a file from an earlier cycle is rolled over first.
    """
    c = current_cycle(cycle)
    if c:
        begin_cycle(iso_code, c)      # idempotent: rolls an earlier cycle's file over
    state = _load(iso_code)

    entry = {
        "agent_num": agent_num,
        "completed_at": _now(),
        "batches_completed": batches_completed,
        "batch_yields": batch_yields,
        "rows_added": rows_added,
        "sources_discovered": sources_discovered,
        "stopping_reason": stopping_reason,
        "gaps_filled": gaps_filled or [],
        "gaps_validated_absent": gaps_validated_absent or [],
        "gaps_remaining": gaps_remaining or [],
    }
    if c:
        entry["cycle_id"] = c

    # Replace existing entry for this agent if re-running
    state["agents"] = [a for a in state.get("agents", []) if a.get("agent_num") != agent_num]
    state["agents"].append(entry)
    state["agents"].sort(key=lambda a: (a.get("agent_num") is None, a.get("agent_num") or 0))
    state.setdefault("gaps_addressed", [])

    return _save(iso_code, state)


def validate_csv(iso_code: str) -> tuple[bool, str]:
    """
    Parse cholera_data_ai.csv and metadata_ai.csv for the given country.
    Returns (ok, error_message). Called by orchestrator before launching
    each subsequent agent to catch corruption early.
    """
    import pandas as pd

    data_dir = Path(__file__).parent.parent / "data" / iso_code
    errors = []

    for filename, required_cols in [
        (
            "cholera_data_ai.csv",
            ["Index", "Location", "TL", "TR", "source_index", "source", "source_database"],
        ),
        (
            "metadata_ai.csv",
            ["Index", "Source", "URL", "source_database"],
        ),
    ]:
        path = data_dir / filename
        if not path.exists():
            continue  # File may not exist yet for early agents
        try:
            df = pd.read_csv(path)
        except Exception as e:
            errors.append(f"{filename}: parse error — {e}")
            continue

        missing = [c for c in required_cols if c not in df.columns]
        if missing:
            errors.append(f"{filename}: missing columns {missing}")

        # Dual-reference integrity check
        if filename == "cholera_data_ai.csv" and "source_index" in df.columns:
            nulls = df["source_index"].isna().sum()
            if nulls:
                errors.append(f"{filename}: {nulls} rows with null source_index")

    if errors:
        return False, "; ".join(errors)
    return True, ""


if __name__ == "__main__":
    import sys
    args = sys.argv[1:]
    if len(args) == 1 and args[0] not in ("begin-cycle", "show", "-h", "--help"):
        ok, msg = validate_csv(args[0])
        print("OK" if ok else f"FAIL: {msg}")
        sys.exit(0 if ok else 1)
    if len(args) == 3 and args[0] == "begin-cycle":
        try:
            print(begin_cycle(args[1].upper(), args[2]))
        except ValueError as e:
            print(f"begin-cycle: {e}", file=sys.stderr)
            sys.exit(2)
        sys.exit(0)
    if len(args) in (2, 3) and args[0] == "show":
        print(json.dumps(read_workflow_state(args[1].upper(), args[2] if len(args) == 3 else None),
                         indent=2))
        sys.exit(0)
    print(__doc__)
    sys.exit(2)
