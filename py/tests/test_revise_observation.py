"""py/revise_observation.py on a temporary data directory (never ./data/).

A revision is re-checked with the writer's rule set (py/data_rules.py), CFR
is recomputed when sCh or deaths change, the stamp records old -> new values,
--agent is required, and presence records can be retracted to a tombstone."""
import csv
import importlib.util
import sys
from pathlib import Path

import pytest

PY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PY))


def _load(name, file, tmp):
    spec = importlib.util.spec_from_file_location(name, PY / file)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.DATA = tmp
    return m


def run(m, prog, *argv):
    old = sys.argv
    sys.argv = [prog, *map(str, argv)]
    try:
        return m.main()
    except SystemExit as e:
        return e.code
    finally:
        sys.argv = old


def rows(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


@pytest.fixture
def env(tmp_path):
    ao = _load("ao_rv", "add_observation.py", tmp_path)
    rv = _load("rv_test", "revise_observation.py", tmp_path)

    def add(*a):
        return run(ao, "add_observation.py", *a)

    def rev(*a):
        return run(rv, "revise_observation.py", *a)

    for iso in ("KEN", "NPL"):
        assert add("register-source", iso, "--name", "MoH report", "--url",
                   f"https://example.org/{iso}", "--reliability", 2) == 0
    loc = {"KEN": "AFR::KEN", "NPL": "SEAR::NPL"}
    for iso in ("KEN", "NPL"):
        assert add("add", iso, "--source-index", 1, "--location", loc[iso], "--tl", "2020-01-01",
                   "--tr", "2020-01-31", "--reporting-date", "2020-02-05", "--sch", 100,
                   "--deaths", 2, "--confidence", 0.8, "--quote", "100 cases, 2 deaths") == 0
    return add, rev, tmp_path


def test_agent_is_required(env):
    add, rev, tmp = env
    assert rev("KEN", "--index", 1, "--append-note", "x", "--reason", "r") == 2


def test_cfr_recomputed_and_old_new_values_stamped(env):
    add, rev, tmp = env
    assert rev("KEN", "--index", 1, "--sch", 200, "--agent", 5, "--reason", "corrected") == 0
    r = rows(tmp / "KEN" / "cholera_data_ai.csv")[0]
    assert (r["sCh"], r["CFR"]) == ("200", "1.00")
    assert "[AGENT 5 REVISION" in r["processing_notes"]
    assert "sCh '100' -> '200'" in r["processing_notes"]
    assert "CFR '2.00' -> '1.00'" in r["processing_notes"]
    assert "(reason: corrected)" in r["processing_notes"]


@pytest.mark.parametrize("flag,value", [
    ("--sch", "120.0"),                 # float text
    ("--deaths", "-1"),                 # negative
    ("--tl", "2020-1-05"),              # not zero-padded
    ("--confidence", "0.95"),           # above the Level 2 ceiling 0.9
    ("--confidence", "abc"),
    ("--location", "AFR::KEN::Vaccination"),
    ("--location", "AFR::UGA::Kampala"),  # another country
    ("--deaths", "150"),                # deaths > sCh
])
def test_revision_rechecked_with_shared_rules(env, flag, value):
    add, rev, tmp = env
    before = (tmp / "KEN" / "cholera_data_ai.csv").read_text()
    assert rev("KEN", "--index", 1, flag, value, "--agent", 5, "--reason", "r") == 1
    assert (tmp / "KEN" / "cholera_data_ai.csv").read_text() == before


def test_confidence_normalised_and_unchanged_value_is_nothing_to_change(env):
    add, rev, tmp = env
    assert rev("KEN", "--index", 1, "--confidence", "0.80", "--agent", 5, "--reason", "r") == 2
    assert rev("KEN", "--index", 1, "--confidence", "0.60", "--agent", 5, "--reason", "r") == 0
    assert rows(tmp / "KEN" / "cholera_data_ai.csv")[0]["confidence_weight"] == "0.6"


def test_zero_revision_needs_label_and_pilot_takes_none(env):
    add, rev, tmp = env
    # no canonical Evidence type: a zero row would be unlabelled
    assert rev("KEN", "--index", 1, "--sch", 0, "--deaths", 0, "--agent", 5,
               "--reason", "r") == 1
    # pilot zero_policy none
    assert rev("NPL", "--index", 1, "--sch", 0, "--deaths", 0, "--agent", 5,
               "--reason", "r") == 1


def test_delete_tombstone_records_agent(env):
    add, rev, tmp = env
    assert rev("KEN", "--index", 1, "--delete", "--agent", 7, "--reason", "duplicate") == 0
    t = rows(tmp / "KEN" / "retracted_rows_ai.csv")
    assert t[0]["Index"] == "1" and t[0]["retracted_reason"] == "[AGENT 7] duplicate"
    assert rows(tmp / "KEN" / "cholera_data_ai.csv") == []


def test_presence_delete(env):
    add, rev, tmp = env
    assert add("register-source", "KEN", "--name", "Other", "--url", "https://example.org/b",
               "--reliability", 2) == 0
    p = ["--location", "AFR::KEN::Nairobi", "--tl", "2020-03-01", "--tr", "2020-03-31"]
    for si in (1, 2):
        assert add("add-presence", "KEN", "--source-index", si, *p, "--quote", "cholera present",
                   "--confidence", 0.7) == 0
    assert add("add-presence", "KEN", "--source-index", 1, "--location", "AFR::KEN::Kisumu",
               "--tl", "2020-03-01", "--tr", "2020-03-31", "--quote", "present",
               "--confidence", 0.7) == 0
    # two records match: refused until narrowed
    assert rev("KEN", "--presence", "--delete", *p, "--agent", 7, "--reason", "dup") == 2
    # --presence only deletes
    assert rev("KEN", "--presence", *p, "--source-index", 2, "--agent", 7, "--reason", "x") == 2
    assert rev("KEN", "--presence", "--delete", *p, "--source-index", 2, "--agent", 7,
               "--reason", "duplicate of the source 1 record") == 0
    live = rows(tmp / "KEN" / "cholera_presence_ai.csv")
    assert [(r["Location"], r["source_index"]) for r in live] == [
        ("AFR::KEN::Nairobi", "1"), ("AFR::KEN::Kisumu", "1")]
    tomb_path = tmp / "KEN" / "retracted_presence_ai.csv"
    with open(tomb_path, newline="") as fh:
        header = next(csv.reader(fh))
    import data_rules
    assert header == data_rules.RETRACT_PRESENCE_COLUMNS
    t = rows(tomb_path)
    assert t[0]["source_index"] == "2"
    assert t[0]["retracted_reason"] == "[AGENT 7] duplicate of the source 1 record"
    # --line narrows too (Kisumu is now physical line 3)
    assert rev("KEN", "--presence", "--delete", "--location", "AFR::KEN::Kisumu",
               "--tl", "2020-03-01", "--tr", "2020-03-31", "--line", 2,
               "--agent", 7, "--reason", "x") == 2
    assert rev("KEN", "--presence", "--delete", "--location", "AFR::KEN::Kisumu",
               "--tl", "2020-03-01", "--tr", "2020-03-31", "--line", 3,
               "--agent", 7, "--reason", "x") == 0
