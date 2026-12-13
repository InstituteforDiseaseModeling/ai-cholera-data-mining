"""py/repair_data_integrity.py on a temporary data directory (never ./data/).

Dry-run reports exactly what --apply writes; a resolved attribution_review.csv
stays in place; removed rows are tombstoned; the run holds add_observation's
lock so a row added meanwhile survives (the reviewer's race scenario); and the
new repair classes do what they say and are idempotent."""
import csv
import importlib.util
import sys
import threading
import time
from pathlib import Path

import pytest

PY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PY))
import data_rules  # noqa: E402

LINE = f"/Users/{'someone'}/MOSAIC"


def _load(name, file, tmp):
    spec = importlib.util.spec_from_file_location(name, PY / file)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.DATA = tmp
    return m


def write(path, fields, rows, crlf=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, lineterminator="\r\n" if crlf else "\n")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def rows(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def data_row(i, **kw):
    base = {"Index": i, "Location": "AFR::KEN", "TL": "2020-01-01", "TR": "2020-01-31",
            "deaths": 1, "sCh": 10, "cCh": "", "CFR": "10.00", "reporting_date": "2020-02-05",
            "source_index": 1, "source": "MoH report", "confidence_weight": 0.8,
            "processing_notes": "Source states: 'x'", "source_database": "AI"}
    base.update(kw)
    return base


def fixture(tmp):
    d = tmp / "KEN"
    write(d / "metadata_ai.csv", data_rules.META_COLUMNS, [
        {"Index": 1, "Source": "MoH report", "URL": "https://example.org/1",
         "Reliability_Level": "Level 2", "source_database": "AI",
         "Description": f"read from {LINE}/MOSAIC-data/raw/EMDAT/file.xlsx"},
        {"Index": 2, "Source": "News item", "URL": "https://example.org/2",
         "Reliability_Level": "Level 3", "source_database": "AI"},
    ])
    write(d / "cholera_data_ai.csv", data_rules.DATA_COLUMNS, [
        data_row(1, sCh="120.0", deaths="2.0", CFR="1.67"),                     # float counts
        data_row(2, sCh="", cCh=3, deaths=0, CFR="0.0"),                        # CFR, sCh blank
        data_row(3, sCh=50, deaths="", CFR="2.5"),                              # CFR, deaths blank
        data_row(4, source_index=2, source="News item", confidence_weight=0.7),  # > 0.6
        data_row(5, source_index=2, source="News item", sCh=0, deaths=0, CFR="0.0",
                 confidence_weight=0.75, TL="2019-01-01", TR="2019-12-31",
                 processing_notes="Source confirms zero. Evidence type: Inferred_Absence."),
        data_row(6, source_index=2, source="News item", sCh=0, deaths=0, CFR="0.0",
                 confidence_weight=0.7, TL="2018-01-01", TR="2018-12-31",
                 processing_notes="Source confirms zero. Evidence type: Inferred_Absence."),
        data_row(7, sCh="", deaths="", CFR=""),                                 # count-less
        data_row(8, TL="2021-01-01", TR="2021-01-31"),
        data_row(9, TL="2021-01-01", TR="2021-01-31", source_index=2, source="News item",
                 confidence_weight=0.5),                                        # duplicate of 8
        data_row(10, sCh=200, deaths=3, CFR="2.5",
                 processing_notes=f"raw: {LINE}/jhu_cholera_data/data/Kenya/x.csv and "
                                  f"{LINE}/ai-cholera-data-mining/data/KEN/cholera_data_jhu.csv"),
    ])
    write(d / "attribution_review.csv", ["data_Index", "source_index", "resolution"],
          [{"data_Index": 99, "source_index": 1, "resolution": "resolved: retracted"}])
    write(d / "retracted_presence_ai.csv",
          data_rules.PRESENCE_COLUMNS + ["retracted_on", "retracted_by_agent", "retracted_reason"],
          [{"Location": "AFR::KEN", "TL": "2019-01-01", "TR": "2019-01-31", "source_index": 1,
            "retracted_on": "2026-01-01", "retracted_by_agent": 5, "retracted_reason": "dup"}],
          crlf=True)
    write(d / "cholera_presence_ai.csv", data_rules.PRESENCE_COLUMNS, [
        {"Location": "AFR::KEN::Nairobi", "TL": "2020-05-01", "TR": "2020-05-31",
         "evidence": data_rules.PRESENCE_EVIDENCE, "source_index": 2, "source": "News item",
         "confidence_weight": 0.9, "processing_notes": "Source states: 'cholera'",
         "source_database": "AI", "moved_from_row": ""}])


@pytest.fixture
def rp(tmp_path):
    fixture(tmp_path)
    return _load("rp_test", "repair_data_integrity.py", tmp_path)


def snapshot(d):
    return {p.name: p.read_bytes() for p in sorted(d.iterdir()) if p.is_file()}


def test_dry_run_writes_nothing_and_matches_apply(rp, tmp_path):
    d = tmp_path / "KEN"
    before = snapshot(d)
    plan = rp.repair_country("KEN", apply=False)
    assert snapshot(d) == before                       # not even a lock file
    applied = rp.repair_country("KEN", apply=True)
    strip = lambda p: [(c["kind"], c["file"], c["row"], c["detail"]) for c in p.changes]  # noqa: E731
    assert strip(plan) == strip(applied)
    for name, (prows, fields) in plan.writes.items():
        got = rows(d / name)
        assert [{k: r.get(k, "") for k in fields} for r in got] == \
               [{k: str(r.get(k, "")) for k in fields} for r in prows], name
    again = rp.repair_country("KEN", apply=True)        # idempotent
    assert again.changes == [] and again.writes == {}


def test_repair_classes(rp, tmp_path):
    rp.repair_country("KEN", apply=True)
    d = tmp_path / "KEN"
    by = {r["Index"]: r for r in rows(d / "cholera_data_ai.csv")}
    assert (by["1"]["sCh"], by["1"]["deaths"]) == ("120", "2")
    assert by["2"]["CFR"] == "" and "CFR '0.0' cleared" in by["2"]["processing_notes"]
    assert by["3"]["CFR"] == "" and "CFR '2.5' cleared" in by["3"]["processing_notes"]
    assert by["4"]["confidence_weight"] == "0.6"
    assert "[REPAIR confidence_ceiling_cap" in by["4"]["processing_notes"]
    assert by["5"]["confidence_weight"] == "0.7"            # zero row: absence scale
    assert by["6"]["confidence_weight"] == "0.7"            # already at the zero ceiling
    assert "[REPAIR" not in by["6"]["processing_notes"]
    assert by["10"]["CFR"] == "1.50" and "[REPAIR cfr_recompute" in by["10"]["processing_notes"]
    assert "/Users/" not in by["10"]["processing_notes"]
    assert "raw: jhu_cholera_data/data/Kenya/x.csv" in by["10"]["processing_notes"]
    assert "./data/KEN/cholera_data_jhu.csv" in by["10"]["processing_notes"]
    assert "7" not in by and "9" not in by
    assert "Cross-validated by independent source 'News item'" in by["8"]["processing_notes"]
    meta = rows(d / "metadata_ai.csv")
    assert meta[0]["Description"] == "read from MOSAIC-data/raw/EMDAT/file.xlsx"
    # removed rows are tombstoned with their values
    tomb = {r["Index"]: r for r in rows(d / "retracted_rows_ai.csv")}
    assert set(tomb) == {"7", "9"}
    assert tomb["7"]["retracted_reason"].startswith("[REPAIR presence_row_quarantine]")
    assert tomb["9"]["retracted_reason"].startswith("[REPAIR duplicate_merge]")
    pres = rows(d / "cholera_presence_ai.csv")
    assert pres[0]["confidence_weight"] == "0.6"            # Level 3 ceiling
    assert [p["moved_from_row"] for p in pres] == ["", "8"]   # quarantined Index 7, line 8
    # retracted presence: standard schema, LF, agent folded into the reason
    raw = (d / "retracted_presence_ai.csv").read_bytes()
    assert b"\r\n" not in raw
    rpres = rows(d / "retracted_presence_ai.csv")
    assert list(rpres[0]) == data_rules.RETRACT_PRESENCE_COLUMNS
    assert rpres[0]["retracted_reason"] == "[AGENT 5] dup"


def test_resolved_review_file_left_in_place(rp, tmp_path):
    d = tmp_path / "KEN"
    before = (d / "attribution_review.csv").read_bytes()
    rp.repair_country("KEN", apply=True)
    assert (d / "attribution_review.csv").read_bytes() == before
    assert not (d / "attribution_review.csv.resolved").exists()


def test_presence_label_sync_and_pilot_tag(tmp_path):
    d = tmp_path / "NPL"
    write(d / "metadata_ai.csv", data_rules.META_COLUMNS, [
        {"Index": 1, "Source": "EDCD report", "URL": "https://example.org/n",
         "Reliability_Level": "Level 1", "source_database": "AI"}])
    write(d / "cholera_presence_ai.csv", data_rules.PRESENCE_COLUMNS, [
        {"Location": "SEAR::NPL", "TL": "2020-01-01", "TR": "2020-01-31",
         "evidence": data_rules.PRESENCE_EVIDENCE, "source_index": 1, "source": "EDCD rpt",
         "confidence_weight": 0.5, "processing_notes": "Source states: 'x'",
         "source_database": "AI"}])
    rp = _load("rp_test2", "repair_data_integrity.py", tmp_path)
    plan = rp.repair_country("NPL", apply=False)
    kinds = {c["kind"] for c in plan.changes}
    assert kinds == {"presence_pilot_tag", "presence_attribution_flagged"}
    rp.PRESENCE_LABEL_FIXES.append({"iso": "NPL", "source_index": "1", "label": "EDCD rpt",
                                    "why": "test"})
    rp.repair_country("NPL", apply=True)
    r = rows(d / "cholera_presence_ai.csv")[0]
    assert r["source"] == "EDCD report"
    assert r["processing_notes"].startswith("[NPL-PILOT] ")
    assert "Original row label: 'EDCD rpt'." in r["processing_notes"]


def test_pilots_only_when_named(rp, capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["repair_data_integrity.py", "--dry-run"])
    seen = []
    monkeypatch.setattr(rp, "repair_country",
                        lambda iso, apply, today=None: seen.append(iso) or rp.Plan(iso))
    assert rp.main() == 0
    assert "NPL" not in seen and "BGD" not in seen and len(seen) == 40
    monkeypatch.setattr(sys, "argv", ["repair_data_integrity.py", "--dry-run", "npl"])
    seen.clear()
    assert rp.main() == 0 and seen == ["NPL"]


def test_row_added_during_repair_survives(rp, tmp_path):
    """Reviewer D's race: a repair that has read the data file is slow; an add
    arrives meanwhile. Without the lock the repair's write discarded the new
    row. With it, the add waits and lands in the repaired file."""
    ao = _load("ao_race", "add_observation.py", tmp_path)
    read_done = threading.Event()
    orig = rp.read

    def slow_read(path):
        out = orig(path)
        if path.name == "cholera_data_ai.csv":
            read_done.set()
            time.sleep(0.6)
        return out

    rp.read = slow_read
    t = threading.Thread(target=rp.repair_country, args=("KEN",), kwargs={"apply": True})
    t.start()
    assert read_done.wait(5)
    result = {}

    def add():
        old = sys.argv
        sys.argv = ["add_observation.py", "add", "KEN", "--source-index", "1",
                    "--location", "AFR::KEN", "--tl", "2024-05-06", "--tr", "2024-05-12",
                    "--sch", "11", "--confidence", "0.8", "--quote", "race row"]
        try:
            result["rc"] = ao.main()
        except SystemExit as e:
            result["rc"] = e.code
        finally:
            sys.argv = old

    a = threading.Thread(target=add)
    a.start()
    t.join(10)
    a.join(10)
    assert result["rc"] == 0
    got = rows(tmp_path / "KEN" / "cholera_data_ai.csv")
    assert any(r["TL"] == "2024-05-06" and r["sCh"] == "11" for r in got)
    assert any(r["Index"] == "1" and r["sCh"] == "120" for r in got)   # repair landed too
