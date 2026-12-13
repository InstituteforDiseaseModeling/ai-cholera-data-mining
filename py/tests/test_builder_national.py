"""National weekly builder (py/build_weekly_timeseries.py, 40-country path):
one test per tier of the evidence ladder, and one per value rule fixed in the
2026-12 cleanup. Synthetic rows in a temp data dir - never data/{ISO}/."""
import csv
import importlib.util
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pytest

PY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PY))

DATA_COLS = ["Index", "Location", "TL", "TR", "deaths", "sCh", "cCh", "CFR", "reporting_date",
             "source_index", "source", "confidence_weight", "processing_notes", "source_database"]
ISO = "AGO"
FLAT = (np.full(52, 1 / 52), "country_k1")   # uniform seasonal template


def _load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_test", PY / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def row(tl, tr, sch="", deaths="", conf=0.9, notes="", loc=f"AFR::{ISO}", source="Test source"):
    return {"Location": loc, "TL": tl, "TR": tr, "sCh": sch, "deaths": deaths,
            "confidence_weight": conf, "processing_notes": notes, "source": source}


def write(data, src, rows, iso=ISO):
    d = data / iso
    d.mkdir(parents=True, exist_ok=True)
    with open(d / f"cholera_data_{src}.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=DATA_COLS)
        w.writeheader()
        for i, r in enumerate(rows, start=1):
            w.writerow({"Index": i, "source_index": i, "source_database": src.upper(), **r})


JHU_PRIMARY = "Converted from JHU database. Primary: True, Phantom: False"
JHU_NONPRIMARY = "Converted from JHU database. Primary: False, Phantom: False"


@pytest.fixture()
def b(tmp_path, monkeypatch):
    m = _load("build_weekly_timeseries")
    monkeypatch.setattr(m, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(m, "SERIES_END", date(2026, 12, 12))
    m.test_data = tmp_path / "data"
    return m


def build(b, iso=ISO, **kw):
    diag = {}
    return b.process_country(iso, FLAT, diag, **kw), diag


def wk(y, w):
    return (y, w)


def year_total(series, y):
    return sum(e["sch"] or 0 for k, e in series.items() if k[0] == y)


# ── one test per tier ────────────────────────────────────────────────────────

def test_tier1_weekly_row_is_observed_on_its_midpoint_week(b):
    # Sunday-Saturday reporting week: belongs to the ISO week holding 6 of its days
    write(b.test_data, "who", [row("2024-06-02", "2024-06-08", sch=10, deaths=1)])
    s, _ = build(b)
    e = s[date(2024, 6, 5).isocalendar()[:2]]
    assert (e["method"], e["sch"], e["deaths"], e["source"]) == ("observed", 10, 1, "WHO")


def test_tier1_subweekly_rows_are_summed(b):
    write(b.test_data, "ai", [row(f"2024-06-{d:02d}", f"2024-06-{d + 1:02d}", sch=2) for d in (3, 4, 5)])
    s, _ = build(b)
    e = s[(2024, 23)]
    assert e["method"] == "observed" and e["sch"] == 6


def test_tier2_aggregate_spread_with_template_keeps_total(b):
    write(b.test_data, "jhu", [row("2010-01-01", "2010-12-31", sch=520, deaths=52, notes=JHU_PRIMARY)])
    s, _ = build(b)
    weeks10 = [e for k, e in s.items() if e["method"].startswith("fourier")]
    assert len(weeks10) == 52
    assert sum(e["sch"] for e in weeks10) == pytest.approx(520)
    assert sum(e["deaths"] for e in weeks10) == pytest.approx(52)


def test_tier2_residual_only_fills_empty_weeks(b):
    write(b.test_data, "who", [row("2010-03-01", "2010-03-07", sch=100)])
    write(b.test_data, "jhu", [row("2010-01-01", "2010-12-31", sch=520, notes=JHU_PRIMARY)])
    s, _ = build(b)
    assert s[(2010, 9)]["method"] == "observed" and s[(2010, 9)]["sch"] == 100
    assert year_total(s, 2010) + (s.get((2011, 1), {}).get("sch") or 0) == pytest.approx(520)


def test_tier2_documented_zero_fills_its_weeks(b):
    write(b.test_data, "ai", [row("2015-01-05", "2015-03-01", sch=0, deaths=0,
                                  notes="Evidence type: Documented_Absence from MoH report.")])
    s, _ = build(b)
    assert {e["method"] for k, e in s.items() if k[0] == 2015} == {"documented_zero"}


def test_tier3_inferred_zero_fills_only_untouched_weeks(b):
    write(b.test_data, "ai", [row("2015-01-05", "2015-03-01", sch=0, deaths=0,
                                  notes="Evidence type: Inferred_Absence from gap analysis."),
                              row("2015-02-02", "2015-02-08", sch=7)])
    s, _ = build(b)
    assert s[(2015, 6)]["method"] == "observed"
    assert s[(2015, 2)]["method"] == "inferred_zero"
    assert s[(2015, 2)]["confidence"] <= b.INFERRED_ZERO_MAX


def test_assumed_zero_fills_old_gaps_only(b):
    write(b.test_data, "who", [row("2015-01-05", "2015-01-11", sch=5),
                               row("2020-01-06", "2020-01-12", sch=5)])
    s, _ = build(b)
    assert s[(2016, 10)]["method"] == "assumed_zero"
    assert (2019, 40) not in s   # within ASSUMED_ZERO_LAG_WEEKS of the last observation


# ── value rules (2026-12 cleanup) ────────────────────────────────────────────

def test_jhu_nonprimary_total_inside_longer_primary_is_dropped(b):
    # ZAF 2002: a non-primary Jan-May total (28,000) inside the primary annual
    # (10,004) is a restatement, not finer evidence.
    write(b.test_data, "jhu", [
        row("2002-01-01", "2002-12-31", sch=10004, notes=JHU_PRIMARY),
        row("2002-01-01", "2002-05-30", sch=28000, notes=JHU_NONPRIMARY),
        row("2002-07-01", "2002-07-07", sch=40, notes=JHU_NONPRIMARY),   # weekly detail: kept
    ])
    s, diag = build(b)
    assert diag["jhu_nonprimary_dropped"] == 1
    assert s[(2002, 27)]["method"] == "observed" and s[(2002, 27)]["sch"] == 40
    total = year_total(s, 2002) + (s.get((2003, 1), {}).get("sch") or 0)
    assert total == pytest.approx(10004)


def test_residual_deaths_scale_with_residual_cases(b):
    # TCD 1991: weekly rows give most cases but no deaths; the annual's residual
    # weeks must not carry the whole death count (they showed 100% CFR).
    write(b.test_data, "ai", [row(f"2010-{m:02d}-{d:02d}", f"2010-{m:02d}-{d + 6:02d}", sch=100)
                              for m in range(2, 11) for d in (1,)])
    write(b.test_data, "jhu", [row("2010-01-01", "2010-12-31", sch=1000, deaths=100, notes=JHU_PRIMARY)])
    s, _ = build(b)
    fourier = [e for e in s.values() if e["method"].startswith("fourier")]
    cases = sum(e["sch"] for e in fourier)
    deaths = sum(e["deaths"] for e in fourier)
    assert cases == pytest.approx(100, abs=1e-6)
    assert deaths == pytest.approx(10, abs=1e-6)          # residual cases x the annual's 10% CFR
    assert all(e["deaths"] < e["sch"] for e in fourier if e["sch"] > 0)


def test_week_deaths_unknown_when_a_part_with_cases_has_none(b):
    write(b.test_data, "ai", [row("2024-06-03", "2024-06-04", sch=5, deaths=1),
                              row("2024-06-05", "2024-06-06", sch=5)])          # no deaths reported
    s, _ = build(b)
    assert s[(2024, 23)]["sch"] == 10 and s[(2024, 23)]["deaths"] is None


def test_increment_deaths_reaching_its_cases_are_unknown(b):
    # cumulative chain: +4 cases, +20 deaths is a deaths catch-up, not 500% CFR
    write(b.test_data, "ai", [row("2026-01-05", "2026-03-01", sch=100, deaths=2),
                              row("2026-01-05", "2026-04-26", sch=104, deaths=22)])
    s, _ = build(b)
    late = [e for k, e in s.items() if e["method"].startswith("fourier") and k >= (2026, 10)]
    assert late and all(e["deaths"] is None for e in late)
    assert sum(e["sch"] for e in late) == pytest.approx(4)


def test_somalia_reads_jhu_emr_rows(b):
    # JHU files Somalia under WHO EMRO; its national rows are EMR::SOM.
    write(b.test_data, "jhu", [row("2009-03-02", "2009-03-08", sch=12, loc="EMR::SOM",
                                   notes=JHU_PRIMARY)], iso="SOM")
    write(b.test_data, "ai", [row("2009-03-09", "2009-03-15", sch=4, loc="AFR::SOM")], iso="SOM")
    s, _ = build(b, iso="SOM")
    assert (s[(2009, 10)]["sch"], s[(2009, 10)]["source"]) == (12, "JHU")
    assert s[(2009, 11)]["sch"] == 4


def test_weekly_inferred_absence_zero_is_tier3_not_observed(b):
    # RWA AI #311-style: a weekly Inferred_Absence zero is not an observed week.
    write(b.test_data, "ai", [row("2019-03-04", "2019-03-10", sch=0, deaths=0,
                                  notes="Evidence type: Inferred_Absence from gap analysis.")])
    s, _ = build(b)
    e = s[(2019, 10)]
    assert e["method"] == "inferred_zero" and e["confidence"] <= b.INFERRED_ZERO_MAX


def test_weekly_documented_zero_and_source_weekly_zero_stay_observed(b):
    write(b.test_data, "ai", [row("2019-03-04", "2019-03-10", sch=0, deaths=0,
                                  notes="Evidence type: Documented_Absence from MoH weekly bulletin.")])
    write(b.test_data, "who", [row("2019-03-11", "2019-03-17", sch=0, deaths=0)])
    s, _ = build(b)
    assert s[(2019, 10)]["method"] == "observed" and s[(2019, 11)]["method"] == "observed"


def test_partial_week_zeros_do_not_make_a_zero_week(b):
    write(b.test_data, "ai", [row("2019-03-04", "2019-03-05", sch=0, deaths=0,
                                  notes="Evidence type: Documented_Absence from daily bulletin."),
                              row("2019-03-11", "2019-03-12", sch=3)])
    # seven daily zeros (JHU daily feed) do make one: BDI 2016-W46
    write(b.test_data, "jhu", [row(f"2019-03-{d:02d}", f"2019-03-{d:02d}", sch=0, deaths=0,
                                   notes=JHU_PRIMARY) for d in range(18, 25)])
    s, diag = build(b)
    assert diag["partial_zero_weeks"] == 1
    assert (2019, 10) not in s
    assert s[(2019, 11)]["sch"] == 3
    assert (s[(2019, 12)]["method"], s[(2019, 12)]["sch"]) == ("observed", 0)


JHU_PHANTOM = "Converted from JHU database. Primary: True, Phantom: True"


def test_jhu_phantom_zero_is_not_a_zero_week(b):
    # ERI 2016: absent from a WHO annual report is not a reported zero
    write(b.test_data, "jhu", [row("2016-01-01", "2016-12-31", sch=0, deaths=0, notes=JHU_PHANTOM),
                               row("2016-03-07", "2016-03-13", sch=0, deaths=0, notes=JHU_PHANTOM),
                               row("2017-01-01", "2017-12-31", sch=52, notes=JHU_PHANTOM)])
    # an AI note quoting a JHU row's flags is not itself phantom
    write(b.test_data, "ai", [row("2016-07-04", "2016-09-25", sch=0, deaths=0,
                                  notes="Evidence type: Documented_Absence. JHU row says Phantom: True.")])
    s, diag = build(b)
    assert diag["phantom_zero_dropped"] == 2
    assert {e["method"] for k, e in s.items() if k[0] == 2016} <= {"documented_zero", "assumed_zero"}
    assert s[(2016, 30)]["method"] == "documented_zero"
    assert year_total(s, 2017) == pytest.approx(52)     # positive phantom rows are kept


def test_tier1_positive_count_beats_higher_priority_zero_except_who(b):
    # NGA 2023-W25: WHO 0, JHU 26 - the WHO weekly zero stands (variant B)
    write(b.test_data, "who", [row("2023-06-19", "2023-06-25", sch=0, deaths=0),
                               row("2023-06-26", "2023-07-02", sch=201, deaths=3)])
    write(b.test_data, "jhu", [row("2023-06-19", "2023-06-25", sch=26, deaths=1, notes=JHU_PRIMARY),
                               row("2023-06-26", "2023-07-02", sch=150, notes=JHU_PRIMARY),
                               row("2023-07-03", "2023-07-09", sch=0, deaths=0, notes=JHU_PRIMARY)])
    write(b.test_data, "ai", [row("2023-06-19", "2023-06-25", sch=30, notes="Weekly report."),
                              row("2023-07-03", "2023-07-09", sch=11, notes="Weekly report.")])
    s, _ = build(b)
    assert (s[(2023, 25)]["sch"], s[(2023, 25)]["source"]) == (0, "WHO")
    assert s[(2023, 25)]["method"] == "observed"
    # between two positives source priority still decides
    assert (s[(2023, 26)]["sch"], s[(2023, 26)]["source"]) == (201, "WHO")
    # a JHU zero still yields to an AI count (BEN 2020-W22: JHU 0, AI 11)
    assert (s[(2023, 27)]["sch"], s[(2023, 27)]["source"]) == (11, "AI")


def test_zero_weeks_never_skip_or_shrink_a_positive_total(b):
    # MOZ Cabo Delgado-style: a documented zero reaching outside a positive
    # annual must not shrink it, and weekly zero reports must not count as
    # coverage that skips it.
    write(b.test_data, "ai", [row("2024-10-14", "2025-07-20", sch=0, deaths=0,
                                  notes="Evidence type: Documented_Absence from MoH bulletin.")])
    write(b.test_data, "jhu", [row("2025-01-01", "2025-12-31", sch=100, notes=JHU_PRIMARY)])
    write(b.test_data, "who", [row(f"2023-{m:02d}-{d:02d}", f"2023-{m:02d}-{d + 6:02d}", sch=0)
                               for m in range(1, 13) for d in (2, 9, 16)])
    write(b.test_data, "jhu", [row("2025-01-01", "2025-12-31", sch=100, notes=JHU_PRIMARY),
                               row("2023-01-01", "2023-12-31", sch=60, notes=JHU_PRIMARY)])
    s, diag = build(b)
    fou25 = [e for e in s.values() if date(2024, 12, 31) < e["monday"] <= date(2025, 12, 31)
             and e["method"].startswith("fourier")]
    assert sum(e["sch"] for e in fou25) == pytest.approx(100)          # not shrunk
    assert all(e["monday"] > date(2025, 7, 20) for e in fou25)          # empty weeks first
    assert diag["coverage_skipped"] == 0
    assert year_total(s, 2023) + (s.get((2024, 1), {}).get("sch") or 0) == pytest.approx(60)


def test_weekly_zero_reports_are_not_overwritten_by_a_coarser_total(b):
    # UGA 2018: an aggregate's residual must not land on weekly zero reports
    mondays = [date.fromisocalendar(2023, w, 1) for w in range(1, 53)]
    write(b.test_data, "who", [row(m.isoformat(), date.fromordinal(m.toordinal() + 6).isoformat(),
                                   sch=0) for m in mondays])
    write(b.test_data, "ai", [row("2023-03-01", "2023-03-31", sch=40)])
    s, diag = build(b)
    assert all(e["sch"] == 0 and e["method"] == "observed" for k, e in s.items() if k[0] == 2023)
    assert diag["residual_skipped"] == 1


PRESENCE_COLS = ["Location", "TL", "TR", "evidence", "source_index", "source",
                 "confidence_weight", "processing_notes", "source_database", "moved_from_row"]


def write_presence(data, rows, iso=ISO):
    d = data / iso
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "cholera_presence_ai.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=PRESENCE_COLS)
        w.writeheader()
        for loc, tl, tr in rows:
            w.writerow({"Location": loc, "TL": tl, "TR": tr,
                        "evidence": "presence_confirmed_count_unknown", "source_index": 1,
                        "source": "Test", "confidence_weight": 0.8, "source_database": "AI"})


def test_presence_vetoes_inferred_and_assumed_zeros_only(b):
    write(b.test_data, "ai", [
        row("2016-01-04", "2016-12-25", sch=0, deaths=0, notes="Evidence type: Inferred_Absence."),
        row("2017-01-02", "2017-03-26", sch=0, deaths=0, notes="Evidence type: Documented_Absence."),
        row("2020-01-06", "2020-01-12", sch=5)])
    write_presence(b.test_data, [
        (f"AFR::{ISO}", "2016-03-01", "2016-03-20"),                 # national
        (f"AFR::{ISO}::Luanda", "2016-08-01", "2016-08-10"),         # sub-national, short
        (f"AFR::{ISO}::Luanda", "2010-01-01", "2016-12-31"),         # sub-national, years long
        (f"AFR::{ISO}", "2017-02-01", "2017-02-05"),                 # vs documented zeros
        (f"AFR::{ISO}", "2018-05-01", "2018-05-02")])                # vs assumed zeros
    pres = b.load_presence(ISO, b.test_data / ISO)
    assert len(pres) == 4                                             # the long sub-national row is not used
    s, diag = build(b, presence=pres)
    assert (2016, 10) not in s and (2016, 11) not in s                # national presence
    assert (2016, 31) not in s and (2016, 32) not in s                # short sub-national presence
    assert s[(2016, 20)]["method"] == "inferred_zero"                 # no presence that week
    assert (2018, 18) not in s and s[(2018, 17)]["method"] == "assumed_zero"
    assert s[(2017, 5)]["method"] == "documented_zero"                # kept (validator INFO)
    assert diag["presence_zero_dropped"] == 6 and not hasattr(b, "write_presence_review")


def test_rows_of_another_country_are_never_read(b):
    # ZAF JHU #55 carries Location AFR::ZWE (Zimbabwe's 2008 outbreak)
    write(b.test_data, "jhu", [row("2008-08-04", "2008-08-10", sch=35931, loc="AFR::ZWE",
                                   notes=JHU_NONPRIMARY),
                               row("2008-08-11", "2008-08-17", sch=7, notes=JHU_PRIMARY)])
    s, _ = build(b)
    assert (2008, 32) not in s and s[(2008, 33)]["sch"] == 7
    assert [r[2] for r in b.load_all_weekly_rows(ISO, b.test_data / ISO)] == [7]
