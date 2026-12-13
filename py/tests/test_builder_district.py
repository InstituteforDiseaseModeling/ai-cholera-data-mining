"""District builder (py/build_district_weekly.py): totals spread along the parent
province's weekly series, the seasonal-template fallback, the per-week cap at
the province, and the reporting of what the cap or the curve left out.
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


def entry(k, sch, method, deaths=None):
    mon = monday(k)
    return {"sch": sch, "deaths": deaths, "source": "AI", "confidence": 0.5, "method": method,
            "monday": mon, "sunday": mon + timedelta(days=6), "_origin": (mon, mon),
            "evidence": "direct", "template": bdw.CURVE}


def test_spread_weeks_are_capped_at_the_province_across_its_districts():
    a, b, c = PROV + "||A", PROV + "||B", "Other||C"
    out = {a: {W[0]: entry(W[0], 30.0, "fourier_province_curve", 3.0),
               W[1]: entry(W[1], 5.0, "fourier_district_k1"),
               W[2]: entry(W[2], 7.0005, "fourier_province_curve")},
           b: {W[0]: entry(W[0], 10.0, "fourier_province_curve", 1.0),
               W[1]: entry(W[1], 8.0, "observed")},
           c: {W[0]: entry(W[0], 50.0, "fourier_district_k1")}}
    parent = {PROV: {W[0]: 20.0, W[1]: 10.0, W[2]: 7.0}}   # "Other" has no province series
    n, cases, deaths = bdw.cap_to_parent(out, parent)
    # W0: two districts spread 40 against 20 -> both halved, deaths with cases
    assert (out[a][W[0]]["sch"], out[b][W[0]]["sch"]) == (pytest.approx(15), pytest.approx(5))
    assert out[a][W[0]]["_capped"] == pytest.approx((15, 1.5))
    assert out[b][W[0]]["deaths"] == pytest.approx(0.5)
    # W1: room is the province's 10 less B's observed 8; an observed week is never cut
    assert out[a][W[1]]["sch"] == pytest.approx(2) and out[b][W[1]]["sch"] == 8
    assert out[c][W[0]]["sch"] == 50 and "_capped" not in out[c][W[0]]   # nothing to compare
    # W2: 0.0005 over is the province series' 4-decimal rounding, not a conflict
    assert out[a][W[2]]["sch"] == 7.0005 and "_capped" not in out[a][W[2]]
    assert (n, cases, deaths) == (2, pytest.approx(23), pytest.approx(2))


def test_capped_cases_go_to_the_reconciliation_file(tmp_path):
    unit = PROV + "||A"
    out = {unit: {W[0]: entry(W[0], 30.0, "fourier_province_curve", 3.0)}}
    bdw.cap_to_parent(out, {PROV: {W[0]: 20.0}})
    p = tmp_path / ISO / f"cholera_adm1_weekly_{ISO}.csv"   # this run's province series
    p.parent.mkdir(parents=True)
    with open(p, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["adm1_name", "year", "iso_week", "sCh",
                                           "disaggregation_method"])
        w.writeheader()
        w.writerow({"adm1_name": PROV, "year": 2024, "iso_week": 10, "sCh": 20,
                    "disaggregation_method": "observed"})
    bdw.write_outputs(ISO, out, {ISO: {unit: {"adm2_code": "ZA-X"}}}, [], tmp_path)
    with open(tmp_path / ISO / f"cholera_adm2_reconciliation_{ISO}.csv", newline="") as fh:
        (rec,) = csv.DictReader(fh)
    assert [float(rec[c]) for c in ("province_sCh", "districts_sCh", "capped_sCh",
                                    "capped_deaths")] == pytest.approx([20, 20, 10, 1])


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
