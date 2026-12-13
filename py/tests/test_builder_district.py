"""District builder (py/build_district_weekly.py): totals spread along the parent
province's weekly series, the seasonal-template fallback, and the reporting of
what the curve left out.
Synthetic rows only - never data/{ISO}/."""
import csv
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest

PY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PY))
import build_district_weekly as bdw  # noqa: E402

bpw, btw = bdw.bpw, bdw.btw
ISO = "ZAF"
PROV = "KwaZulu_Natal"
FLAT = (np.full(52, 1 / 52), "district_k1")
W = [(2024, w) for w in range(10, 14)]        # four ISO weeks, 2024-03-04 .. 2024-03-31


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(btw, "SERIES_END", date(2026, 12, 12))
    monkeypatch.setattr(bpw, "DATA_DIR", tmp_path / "no_data")   # never read data/{ISO}/


def monday(k):
    return date.fromisocalendar(k[0], k[1], 1)


def row(tl, tr, sch, deaths=None, idx="1"):
    return {"tl": tl, "tr": tr, "sch": sch, "deaths": deaths, "has_count": True,
            "evidence": "none", "conf": 0.9, "primary": True, "phantom": False,
            "src_name": "Report", "src_index": idx, "row_index": idx,
            "location": f"AFR::{ISO}::{PROV}::Zululand", "source": "AI", "src_file": "ai",
            "tl0": tl, "tr0": tr}


MONTH = row(monday(W[0]), monday(W[-1]) + timedelta(days=6), 100.0, 10.0)   # 4-week total


def engine(rows, curve):
    return bpw.run_engine(ISO, rows, FLAT, curve=(curve, bdw.CURVE))


def test_total_spreads_along_the_province_series():
    s, diag = engine([MONTH], {W[0]: 10.0, W[1]: 30.0, W[2]: 0.0, W[3]: 60.0})
    assert {k: round(e["sch"], 6) for k, e in s.items()} == {W[0]: 10, W[1]: 30, W[2]: 0, W[3]: 60}
    assert {e["method"] for e in s.values()} == {"fourier_province_curve"}
    assert s[W[3]]["deaths"] == pytest.approx(6) and "curve_unplaced" not in diag


def test_template_spreads_a_total_where_the_province_has_no_cases():
    s, _ = engine([MONTH], {W[0]: 0.0, W[1]: 0.0, (2024, 20): 50.0})   # cases outside the span
    assert {k: round(e["sch"], 6) for k, e in s.items()} == {k: 25 for k in W}
    assert {e["method"] for e in s.values()} == {"fourier_district_k1"}
    s, _ = bpw.run_engine(ISO, [MONTH], FLAT)                          # no curve at all
    assert {e["method"] for e in s.values()} == {"fourier_district_k1"}


def test_a_residual_the_curve_cannot_place_is_listed_as_unplaced(tmp_path):
    # The district reports 40 in W0, the only week the province has cases; its
    # month total of 100 leaves 60 that the province's curve puts nowhere.
    weekly = row(monday(W[0]), monday(W[0]) + timedelta(days=6), 40.0, idx="2")
    s, diag = engine([weekly, MONTH], {W[0]: 10.0, W[1]: 0.0, W[2]: 0.0, W[3]: 0.0})
    assert set(s) == {W[0]} and s[W[0]]["sch"] == 40    # the other weeks stay empty
    bdw.write_outputs(ISO, {}, {ISO: {}}, bdw.unplaced_rows(diag, PROV), tmp_path)
    with open(tmp_path / ISO / f"cholera_adm2_unallocated_{ISO}.csv", newline="") as fh:
        (u,) = csv.DictReader(fh)
    assert (u["status"], u["adm1_name"], u["Index"], u["TL"], u["TR"]) == \
        ("unplaced", PROV, "1", "2024-03-04", "2024-03-31")
    assert (float(u["sCh"]), float(u["deaths"])) == (pytest.approx(60), pytest.approx(6))
