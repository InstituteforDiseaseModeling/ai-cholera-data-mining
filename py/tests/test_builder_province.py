"""Province builder (py/build_province_weekly.py): rollup deaths and row loading.
Synthetic rows only - never data/{ISO}/."""
import csv
import sys
from datetime import date
from pathlib import Path

import pytest

PY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PY))
import build_province_weekly as bpw  # noqa: E402


def part(loc, sch, deaths, src_index="7", tl=date(2025, 3, 3), tr=date(2025, 3, 9)):
    return {"tl": tl, "tr": tr, "sch": sch, "deaths": deaths, "has_count": True,
            "evidence": "none", "conf": 0.9, "primary": True, "phantom": False,
            "src_name": "Sitrep", "src_index": src_index, "location": loc,
            "source": "AI", "src_file": "ai", "row_index": ""}


def test_rollup_deaths_unknown_unless_every_part_with_cases_reports_them():
    # AGO Bengo 2025-03-07: 30 cases from 5 districts, deaths from 2 of them
    parts = [part("AFR::AGO::Bengo::A", 10, 1), part("AFR::AGO::Bengo::B", 5, 1),
             part("AFR::AGO::Bengo::C", 6, None), part("AFR::AGO::Bengo::D", 4, None),
             part("AFR::AGO::Bengo::E", 5, None)]
    (r,), _ = bpw.build_rollups(parts)
    assert r["sch"] == 30 and r["deaths"] is None
    parts = [part("AFR::AGO::Bengo::A", 10, 1), part("AFR::AGO::Bengo::B", 5, 0),
             part("AFR::AGO::Bengo::C", 0, None)]                 # no cases, no deaths needed
    (r,), _ = bpw.build_rollups(parts)
    assert r["sch"] == 15 and r["deaths"] == 1


def test_rollups_of_two_documents_merge_deaths_the_same_way():
    parts = [part("AFR::AGO::Bengo::A", 10, 2, src_index="7"),
             part("AFR::AGO::Bengo::B", 5, None, src_index="8")]
    (r,), _ = bpw.build_rollups(parts)
    assert r["sch"] == 15 and r["deaths"] is None


DATA_COLS = ["Index", "Location", "TL", "TR", "deaths", "sCh", "cCh", "CFR", "reporting_date",
             "source_index", "source", "confidence_weight", "processing_notes", "source_database"]


def test_jhu_phantom_zero_rows_are_not_loaded(tmp_path, monkeypatch):
    d = tmp_path / "CMR"
    d.mkdir()
    with open(d / "cholera_data_jhu.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=DATA_COLS)
        w.writeheader()
        for i, (s, ph) in enumerate([("0", "True"), ("4", "True"), ("0", "False")], start=1):
            w.writerow({"Index": i, "Location": "AFR::CMR::Littoral", "TL": "2020-01-01",
                        "TR": "2020-01-20", "sCh": s, "deaths": "", "source_index": 1,
                        "source": "JHU", "confidence_weight": 0.9, "source_database": "JHU",
                        "processing_notes": f"Converted from JHU database. Primary: True, Phantom: {ph}"})
    monkeypatch.setattr(bpw, "DATA_DIR", tmp_path)
    rows = bpw.load_country_rows("CMR")
    assert sorted((r["sch"], r["phantom"]) for r in rows) == [(0.0, False), (4.0, True)]


def test_series_path_prefers_the_runs_own_output(tmp_path, monkeypatch):
    # a staged build (--out-dir) reconciles against the series it built, else data/{ISO}/
    data, staged = tmp_path / "data", tmp_path / "stage"
    (data / "AGO").mkdir(parents=True)
    (data / "AGO" / "cholera_weekly_AGO.csv").write_text("x\n")
    monkeypatch.setattr(bpw, "DATA_DIR", data)
    name = "cholera_weekly_AGO.csv"
    assert bpw.series_path(staged, "AGO", name) == data / "AGO" / name
    (staged / "AGO").mkdir(parents=True)
    (staged / "AGO" / name).write_text("y\n")
    assert bpw.series_path(staged, "AGO", name) == staged / "AGO" / name


def test_district_build_refuses_unknown_or_unsplit_countries(tmp_path):
    import build_district_weekly as bdw
    for code in ("XXX", "GMB"):   # not MOSAIC; MOSAIC but no district units
        with pytest.raises(SystemExit, match=code):
            bdw.main(["--iso", code, "--out-dir", str(tmp_path)])
    assert not any(tmp_path.iterdir())
