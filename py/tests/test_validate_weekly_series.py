"""National weekly series validator (py/validate_weekly_series.py): one test per
ERROR check, the annual WARN, and the builder's own output for every tier.
Synthetic files in a temp dir - never data/{ISO}/."""
import csv
import importlib.util
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pytest

PY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PY))
import validate_weekly_series as v  # noqa: E402

ISO = "AGO"
AS_OF = date(2026, 12, 12)
WEEKLY_COLS = ["iso_code", "year", "iso_week", "week_start", "week_end", "sCh", "deaths",
               "source", "confidence_weight", "disaggregation_method"]
DATA_COLS = ["Index", "Location", "TL", "TR", "deaths", "sCh", "cCh", "CFR", "reporting_date",
             "source_index", "source", "confidence_weight", "processing_notes", "source_database"]
PRESENCE_COLS = ["Location", "TL", "TR", "evidence", "source_index", "source",
                 "confidence_weight", "processing_notes", "source_database", "moved_from_row"]


def week(y, w, sch=0, deaths="", source="AI", conf=0.9, method="documented_zero", iso=ISO):
    mon = date.fromisocalendar(y, w, 1)
    return {"iso_code": iso, "year": y, "iso_week": w, "week_start": mon.isoformat(),
            "week_end": date.fromordinal(mon.toordinal() + 6).isoformat(), "sCh": sch,
            "deaths": deaths, "source": source, "confidence_weight": conf,
            "disaggregation_method": method}


CLEAN = [week(2024, 1, 12, 1, "WHO", 1.0, "observed"),
         week(2024, 2),
         week(2024, 3, 0, "", "JHU", 0.6, "inferred_zero"),
         week(2024, 4, 0, "", "none", 0.5, "assumed_zero"),
         week(2024, 5, 3.25, 0.5, "JHU", 0.8, "fourier_country_k2"),
         week(2024, 6, 1.5, "", "AI", 0.7, "fourier_regional_West Africa_k4")]


def write_csv(path, cols, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow(r)


def series(root, rows, iso=ISO, name=None):
    write_csv(root / iso / (name or f"cholera_weekly_{iso}.csv"), WEEKLY_COLS, rows)


def source(root, src, rows, iso=ISO):
    write_csv(root / iso / f"cholera_data_{src}.csv", DATA_COLS,
              [{"Index": i, "Location": f"AFR::{iso}", "confidence_weight": 0.9, **r}
               for i, r in enumerate(rows, start=1)])


def run(root, isos=(ISO,)):
    rep = v.validate(list(isos), root, root, AS_OF)
    return rep.lines("ERROR"), rep.lines("WARN")


def test_clean_series_passes(tmp_path):
    series(tmp_path, CLEAN)
    assert run(tmp_path) == ([], [])


@pytest.mark.parametrize("i, change, message", [
    (1, {"year": 2024, "iso_week": 1}, "duplicate week"),
    (1, {"year": 2019, "iso_week": 53}, "invalid ISO week"),
    (1, {"week_start": "2024-01-09"}, "not the ISO week's Monday/Sunday"),
    (1, week(1969, 52), "week before 1970"),
    (1, week(2026, 52), "week starts after 2026-12-12"),
    (0, {"sCh": -3}, "unreadable, NaN or negative"),
    (0, {"deaths": "nan"}, "unreadable, NaN or negative"),
    (0, {"sCh": ""}, "blank sCh"),
    (0, {"deaths": 13}, "deaths > sCh"),
    (0, {"disaggregation_method": "imputed"}, "disaggregation_method not allowed"),
    (1, {"sCh": 3}, "documented_zero week with cases or deaths"),
    (3, {"source": "JHU"}, "source not allowed for its method"),
    (0, {"source": "none"}, "source not allowed for its method"),
    (0, {"source": "MoH"}, "source not allowed for its method"),
    (2, {"confidence_weight": 0.7}, "confidence_weight out of range"),
    (3, {"confidence_weight": 0.6}, "confidence_weight out of range"),
    (0, {"confidence_weight": 0}, "confidence_weight out of range"),
    (0, {"confidence_weight": ""}, "confidence_weight out of range"),
    (0, {"iso_code": "ZMB"}, "iso_code is not AGO"),
])
def test_each_error(tmp_path, i, change, message):
    rows = [dict(r) for r in CLEAN]
    rows[i].update(change)
    series(tmp_path, rows)
    errors, _ = run(tmp_path)
    assert len(errors) == 1 and message in errors[0], errors


def test_files_mosaic_would_read_must_be_country_series(tmp_path):
    series(tmp_path, CLEAN)
    series(tmp_path, CLEAN, name="cholera_weekly_AGO_old.csv")         # stray copy
    series(tmp_path, CLEAN, name=f"cholera_weekly_confirmed_{ISO}.csv")  # not a typed pilot
    errors, _ = run(tmp_path, (ISO, "ZMB"))                             # ZMB never built
    assert len(errors) == 2
    assert "not a country series (2)" in errors[0] and "AGO/cholera_weekly_AGO_old.csv" in errors[0]
    assert errors[1] == "ZMB: missing cholera_weekly_ZMB.csv"


def test_pilot_undistributed_weeks_may_be_blank(tmp_path):
    rows = [week(2010, 1, "", "", "JHU", 0.9, "undistributed", iso="NPL"),
            week(2010, 2, 40, "", "JHU", 0.9, "observed", iso="NPL")]
    series(tmp_path, rows, iso="NPL")
    write_csv(tmp_path / "NPL" / "cholera_weekly_confirmed_NPL.csv",
              [c.replace("sCh", "cCh") for c in WEEKLY_COLS], [])
    assert run(tmp_path, ("NPL",)) == ([], [])
    rows[1]["disaggregation_method"] = "documented_zero"   # zero_policy none: no zero weeks
    series(tmp_path, rows, iso="NPL")
    errors, _ = run(tmp_path, ("NPL",))
    assert len(errors) == 2 and "not allowed" in errors[0] and "with cases" in errors[1]


def test_inferred_or_assumed_zero_overlapping_presence_is_an_error(tmp_path):
    series(tmp_path, CLEAN)
    write_csv(tmp_path / ISO / "cholera_presence_ai.csv", PRESENCE_COLS, [
        {"Location": "AFR::AGO::Luanda", "TL": "2024-01-10", "TR": "2024-01-10"},   # 2024-W2
        {"Location": "AFR::AGO::Bengo", "TL": "2023-01-01", "TR": "2024-12-31"},    # > 366 days
        {"Location": "AFR::AGO", "TL": "2024-01-22", "TR": "2024-01-22"},           # 2024-W4
        {"Location": "AFR::ZMB", "TL": "2024-01-15", "TR": "2024-01-15"}])          # not AGO
    errors, _ = run(tmp_path)
    # W2 is a documented zero (INFO, not an error); W3 only meets the long row
    assert errors == ["AGO: cholera_weekly_AGO.csv: assumed_zero week overlaps presence "
                      "evidence, e.g. 2024-W4 vs AFR::AGO 2024-01-22..2024-01-22"]


def test_kept_zero_weeks_overlapping_presence_are_counted_as_info(tmp_path):
    rows = CLEAN + [week(2024, 7, 0, "", "WHO", 1.0, "observed"),
                    week(2024, 8, 0, "", "AI", 0.9, "documented_zero"),
                    week(2024, 9, 0, "", "AI", 0.9, "documented_zero")]
    series(tmp_path, rows)
    rep = v.validate([ISO], tmp_path, tmp_path, AS_OF)
    assert rep.lines("INFO") == [] and rep.presence_zero_weeks == {}
    write_csv(tmp_path / ISO / "cholera_presence_ai.csv", PRESENCE_COLS, [
        {"Location": "AFR::AGO::Luanda", "TL": "2024-01-10", "TR": "2024-01-10"},   # W2
        {"Location": "AFR::AGO", "TL": "2024-02-14", "TR": "2024-02-27"},           # W7-W9
        {"Location": "AFR::AGO::Bengo", "TL": "2023-01-01", "TR": "2024-12-31"}])   # > 366 days
    rep = v.validate([ISO], tmp_path, tmp_path, AS_OF)
    # W1 (12 cases) and W3 (inferred zero, only the long row) are not counted
    assert rep.lines("ERROR") == [] and rep.presence_zero_weeks == {ISO: 4}
    assert rep.lines("INFO") == [
        "AGO: 4 zero weeks overlap presence evidence (documented_zero 3, observed 1), "
        "e.g. 2024-W2 documented_zero vs AFR::AGO::Luanda 2024-01-10..2024-01-10"]


def test_full_cfr_fourier_week_needs_a_full_cfr_source_row(tmp_path):
    rows = [dict(r) for r in CLEAN]
    rows[4].update(sCh=2.5, deaths=2.5)                                   # JHU fourier 2024-W5
    series(tmp_path, rows)
    source(tmp_path, "jhu", [{"TL": "2024-01-01", "TR": "2024-12-31", "sCh": 40, "deaths": 10}])
    errors, _ = run(tmp_path)
    assert len(errors) == 1 and "100% CFR fourier week" in errors[0]
    source(tmp_path, "jhu", [{"TL": "2024-01-01", "TR": "2024-12-31", "sCh": 40, "deaths": 10},
                             {"TL": "2024-01-29", "TR": "2024-02-04", "sCh": 3, "deaths": 3}])
    assert run(tmp_path)[0] == []


def test_annual_total_far_from_the_annual_rows_warns(tmp_path):
    rows = [week(2023, w, 10, "", "WHO", 1.0, "observed") for w in range(1, 14)]   # 130
    series(tmp_path, rows)
    nonprimary = "Converted from JHU database. Primary: False, Phantom: False"
    source(tmp_path, "jhu", [{"TL": "2023-01-01", "TR": "2023-12-31", "sCh": 100},
                             {"TL": "2023-01-01", "TR": "2023-12-31", "sCh": 400,
                              "processing_notes": nonprimary}])
    source(tmp_path, "ai", [{"TL": "2023-01-01", "TR": "2023-12-31", "sCh": 300,
                             "confidence_weight": 1.0}])
    # best = JHU (priority over AI): 130 > 1.25 x 100; the non-primary 400 is ignored
    assert run(tmp_path)[1] == ["AGO: annual series total > 125% of the best annual row, "
                                "e.g. 2023 130 vs JHU 100"]
    source(tmp_path, "jhu", [{"TL": "2023-01-01", "TR": "2023-12-31", "sCh": 150}])
    source(tmp_path, "ai", [])
    assert run(tmp_path)[1] == ["AGO: annual series total < 90% of the smallest annual row, "
                                "e.g. 2023 130 vs JHU 150"]
    source(tmp_path, "jhu", [{"TL": "2023-01-01", "TR": "2023-12-31", "sCh": 140}])
    assert run(tmp_path) == ([], [])


def test_builder_output_for_every_tier_passes(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("btw_validate_test", PY / "build_weekly_timeseries.py")
    b = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b)
    data = tmp_path / "data"
    monkeypatch.setattr(b, "DATA_DIR", data)
    monkeypatch.setattr(b, "SERIES_END", AS_OF)
    doc = "Evidence type: Documented_Absence."
    inf = "Evidence type: Inferred_Absence."
    source(data, "who", [{"TL": "2024-06-02", "TR": "2024-06-08", "sCh": 10, "deaths": 1}])
    source(data, "jhu", [{"TL": "2021-01-01", "TR": "2021-12-31", "sCh": 520, "deaths": 52,
                          "processing_notes": "Converted from JHU database. Primary: True, "
                                              "Phantom: False"}])   # 2022 left empty
    source(data, "ai", [{"TL": "2024-07-01", "TR": "2024-07-01", "sCh": 3},          # sub-weekly
                        {"TL": "2024-07-02", "TR": "2024-07-03", "sCh": 4, "deaths": 1},
                        {"TL": "2023-01-02", "TR": "2023-03-26", "sCh": 0, "deaths": 0,
                         "processing_notes": doc},
                        {"TL": "2023-04-03", "TR": "2023-06-25", "sCh": 0, "deaths": 0,
                         "processing_notes": inf},
                        {"TL": "2023-07-03", "TR": "2023-09-24", "sCh": 200, "deaths": 200}])
    write_csv(data / ISO / "cholera_presence_ai.csv", PRESENCE_COLS,
              [{"Location": "AFR::AGO", "TL": "2022-05-04", "TR": "2022-05-04"},
               {"Location": "AFR::AGO::Luanda", "TL": "2023-05-03", "TR": "2023-05-03"}])
    diag = {}
    s = b.process_country(ISO, (np.full(52, 1 / 52), "country_k1"), diag,
                          presence=b.load_presence(ISO, data / ISO))
    methods = {e["method"] for e in s.values()}
    assert {"observed", "documented_zero", "inferred_zero", "assumed_zero",
            "fourier_country_k1"} <= methods and diag["presence_zero_dropped"] == 2
    b.write_weekly_csv(ISO, s, data)
    assert run(data)[0] == []
