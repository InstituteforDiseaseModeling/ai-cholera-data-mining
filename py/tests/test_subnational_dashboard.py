"""Subnational tab data (py/export_subnational_dashboard.py): monthly binning,
evidence codes, rounding, per-year coverage, deaths (figures, "not reported",
partial months, the deaths year table), the local-only (Kenya) rule, file
hygiene, determinism, the URL stamp and the validator's checks."""
import json
import random
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

PY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PY))

import export_subnational_dashboard as esd  # noqa: E402
import plot_province_series as pps  # noqa: E402
import stamp_figure_versions as sfv  # noqa: E402
import validate_dashboard as vd  # noqa: E402

KIND_CODE = {"observed": 1, "spread": 2, "spread_long": 3, "zero": 4, "inferred_zero": 5}
TODAY = date(2026, 12, 11)                      # a Friday
LAST_MONDAY = np.datetime64("2026-12-07")


def month_index(y, m):
    return (y - 1970) * 12 + (m - 1)


# ---------------------------------------------------------------------------
# unit helpers
# ---------------------------------------------------------------------------

def test_classify_matches_plot_province_series_kind():
    cases = [("observed", 5.0, 0), ("observed", 0.0, 0), ("documented_zero", 0.0, 0),
             ("inferred_zero", 0.0, 0), ("inferred_zero", 3.0, 0),
             ("fourier_province_k1", 2.5, 31), ("fourier_province_k1", 0.0, 31),
             ("fourier_country_k2", 4.0, esd.LONG_DAYS), ("fourier_country_k2", 4.0, esd.LONG_DAYS + 1)]
    method = np.array([c[0] for c in cases], dtype=object)
    sch = np.array([c[1] for c in cases])
    span = np.array([c[2] for c in cases], dtype=float)
    got = esd.classify(method, sch, span, esd.UNIT_INFERRED)
    want = [KIND_CODE[pps.kind(m, s, sp)] for m, s, sp in cases]
    assert got.tolist() == want


def test_national_inferred_set_reads_gap_fills_as_missing():
    method = np.array(["assumed_zero", "undistributed", "inferred_zero", "documented_zero"], dtype=object)
    got = esd.classify(method, np.zeros(4), np.zeros(4), esd.NATIONAL_INFERRED)
    assert got.tolist() == [esd.INF, esd.INF, esd.INF, esd.ZERO]


def test_rnd_precision_tiers_and_floor():
    assert esd.rnd(0) == 0 and esd.rnd(-3) == 0 and esd.rnd(float("nan")) == 0
    assert esd.rnd(0.0004) == 0.01                  # never rounded down to zero
    assert esd.rnd(0.456) == 0.46
    assert esd.rnd(3.04) == 3 and isinstance(esd.rnd(3.04), int)
    assert esd.rnd(0.9951) == 1 and isinstance(esd.rnd(0.9951), int)     # whole after rounding
    assert esd.rnd(9.96) == 10 and isinstance(esd.rnd(9.96), int)
    assert esd.rnd(3.27) == 3.3
    assert esd.rnd(12.6) == 12.6 and esd.rnd(84.5) == 84.5
    assert esd.rnd(1000.04) == 1000 and isinstance(esd.rnd(1000.04), int)
    assert esd.rnd(10.07) == 10.1                   # not 10 (and never 9)


def test_pct_and_band_agree_on_the_rounded_value():
    assert esd.pct_value(10.7) == 11 and esd.pct_value(9.94) == 9.9 and esd.pct_value(9.96) == 10
    assert esd.pct_value(0.04) == 0 and esd.pct_value(0.06) == 0.1
    # each band edge is decided on the percentage as shown
    for exact, shown, band in [(24.6, 25, 4), (24.4, 24, 3), (49.5, 50, 5), (79.6, 80, 6),
                               (125.4, 125, 6), (125.6, 126, 7), (0.01, 0, 3)]:
        assert esd.pct_value(exact) == shown and esd.band(esd.pct_value(exact)) == band


def test_sparse_values_are_each_rounded_and_track_the_exact_sum():
    rng = random.Random(7)
    values = np.zeros(600)
    for i in range(600):
        r = rng.random()
        values[i] = 0 if r < 0.3 else rng.uniform(0, 1) if r < 0.5 else \
            rng.uniform(1, 10) if r < 0.7 else rng.uniform(10, 900)
    out = esd.sparse(values)
    months, vals = out[0::2], out[1::2]
    assert months == np.flatnonzero(values > 0).tolist()
    assert vals == [esd.rnd(values[m]) for m in months]
    assert all(v > 0 for v in vals)
    assert max(abs(v - values[m]) for m, v in zip(months, vals)) <= 0.05 + 1e-9
    assert abs(sum(vals) - values.sum()) < 2


def test_runs_round_trip():
    codes = np.array([0, 0, 1, 1, 1, 4, 4, 0, 5, 5, 2, 3, 3, 0], dtype=np.int64)
    r = esd.runs(codes)
    back = np.zeros_like(codes)
    for s, n, c in zip(r[0::3], r[1::3], r[2::3]):
        back[s:s + n] = c
    assert back.tolist() == codes.tolist()
    assert esd.runs(np.zeros(5, dtype=np.int64)) == []


def _frame(rows):
    return pd.DataFrame(rows, columns=["week_start", "sCh", "disaggregation_method"], dtype=str)


def test_week_is_binned_by_its_thursday():
    d = _frame([["2000-01-31", "4", "observed"],      # Thu 2000-02-03 -> February
                ["2024-12-30", "2", "observed"],      # Thu 2025-01-02 -> January 2025
                ["1969-12-29", "5", "observed"],      # Thu 1970-01-01 -> month 0, kept
                ["1969-12-22", "7", "observed"]])     # Thu 1969-12-25 -> dropped
    month, kind, sch, ws, keep = esd.weekly_frame(d, esd.UNIT_INFERRED, "t", LAST_MONDAY)
    assert month.tolist() == [month_index(2000, 2), month_index(2025, 1), 0]
    assert keep.tolist() == [True, True, True, False]
    assert sch.tolist() == [4.0, 2.0, 5.0]


@pytest.mark.parametrize("rows, msg", [
    ([["2000-01-04", "1", "observed"]], "not a Monday"),
    ([["2000-01-03", "", "observed"]], "missing sCh"),
    ([["2000-01-03", "abc", "observed"]], "non-numeric sCh"),
    ([["2000-01-03", "abc", "inferred_zero"]], "non-numeric sCh"),       # even where read as missing
    ([["2000-01-03", "inf", "observed"]], "non-finite"),
    ([["2000-01-03", "-2", "observed"]], "negative"),
    ([["2000-13-03", "1", "observed"]], "unparseable"),
    ([["", "1", "observed"]], "blank week_start"),
    ([["2026-12-14", "1", "observed"]], "after the current week"),
    ([["2000-01-03", "1", "imputed"]], "unknown disaggregation_method"),
    ([["2000-01-03", "1", ""]], "unknown disaggregation_method"),         # a row cut short
    ([["2000-01-03", "", "undistributed"]], "unknown disaggregation_method"),   # national only
    ([["2000-01-03", "3", "inferred_zero"]], "inferred_zero rows with cases"),
])
def test_weekly_frame_rejects_malformed_rows(rows, msg):
    with pytest.raises(esd.ExportError, match=msg):
        esd.weekly_frame(_frame(rows), esd.UNIT_INFERRED, "t", LAST_MONDAY)


@pytest.mark.parametrize("method", esd.NATIONAL_INFERRED)
def test_national_gap_fills_with_cases_are_refused(method):
    # the tab reads these weeks as missing: cases on one would vanish from it
    with pytest.raises(esd.ExportError, match=f"{method} rows with cases"):
        esd.weekly_frame(_frame([["2000-01-03", "2", method]]), esd.NATIONAL_INFERRED, "t", LAST_MONDAY)


def test_methods_are_read_without_surrounding_space():
    d = _frame([["2000-01-03", "2", " observed "], ["2000-01-10", "0", "documented_zero\t"],
                ["2000-01-17", "1.5", "fourier_province_k1"]])
    month, kind, sch, ws, keep = esd.weekly_frame(d, esd.UNIT_INFERRED, "t", LAST_MONDAY)
    assert kind.tolist() == [esd.OBS, esd.ZERO, esd.SPR]


def test_weekly_frame_rejects_a_non_numeric_span():
    d = _frame([["2000-01-03", "2", "fourier_province_k1"]])
    d["source_span_days"] = ["ninety"]
    with pytest.raises(esd.ExportError, match="non-numeric source_span_days"):
        esd.weekly_frame(d, esd.UNIT_INFERRED, "t", LAST_MONDAY)
    d["source_span_days"] = [""]                        # blank = not spread from a total
    month, kind, sch, ws, keep = esd.weekly_frame(d, esd.UNIT_INFERRED, "t", LAST_MONDAY)
    assert kind.tolist() == [esd.SPR]


def test_blank_cases_are_allowed_where_the_week_is_read_as_missing():
    d = _frame([["2000-01-03", "", "undistributed"], ["2000-01-10", "", "inferred_zero"]])
    month, kind, sch, ws, keep = esd.weekly_frame(d, esd.NATIONAL_INFERRED, "t", LAST_MONDAY)
    assert kind.tolist() == [esd.INF, esd.INF] and sch.tolist() == [0.0, 0.0]
    month, kind, sch, ws, keep = esd.weekly_frame(d.iloc[1:], esd.UNIT_INFERRED, "t", LAST_MONDAY)
    assert kind.tolist() == [esd.INF]


@pytest.mark.parametrize("today, week, ok", [
    (date(2026, 11, 30), "2026-11-30", True),     # Monday: this week counts in December
    (date(2026, 11, 30), "2026-12-07", False),
    (date(2026, 11, 29), "2026-11-23", True),     # Sunday: the week that started Monday
    (date(2026, 11, 29), "2026-11-30", False),
    (date(2026, 12, 31), "2026-12-28", True),     # Thursday 2026-12-31: last month of the year
])
def test_the_current_week_is_the_last_week_allowed(today, week, ok):
    last_monday, max_month = esd.current_week(today)
    d = _frame([[week, "3", "observed"]])
    if not ok:
        with pytest.raises(esd.ExportError, match="after the current week"):
            esd.weekly_frame(d, esd.UNIT_INFERRED, "t", last_monday)
        return
    month, kind, sch, ws, keep = esd.weekly_frame(d, esd.UNIT_INFERRED, "t", last_monday)
    assert month[0] < max_month
    sums, tot, code = esd.aggregate(np.zeros(1, dtype=np.int64), month, kind, sch, 1, max_month)
    assert tot[0].sum() == 3


def test_current_week_bounds():
    assert esd.current_week(date(2026, 11, 30)) == (np.datetime64("2026-11-30"), month_index(2026, 12) + 1)
    assert esd.current_week(date(2026, 11, 29)) == (np.datetime64("2026-11-23"), month_index(2026, 11) + 1)
    assert esd.current_week(TODAY) == (LAST_MONDAY, month_index(2026, 12) + 1)


def test_month_code_prefers_the_kind_with_most_cases_then_most_weeks():
    # unit 0, month 0: 3 spread weeks (1 case each) + 1 observed week (5 cases) -> observed
    # unit 0, month 1: 2 zero weeks + 1 spread week of 0 cases -> zero (most weeks)
    # unit 0, month 2: inferred only -> 5; month 3: nothing -> 0
    uidx = np.zeros(8, dtype=np.int64)
    month = np.array([0, 0, 0, 0, 1, 1, 1, 2])
    kind = np.array([2, 2, 2, 1, 4, 4, 2, 5])
    sch = np.array([1, 1, 1, 5, 0, 0, 0, 0], dtype=float)
    sums, tot, code = esd.aggregate(uidx, month, kind, sch, 1, 4)
    assert code[0].tolist() == [1, 4, 5, 0]
    assert tot[0].tolist() == [8, 0, 0, 0]


def _dframe(rows):
    return pd.DataFrame(rows, columns=["week_start", "sCh", "disaggregation_method", "deaths"], dtype=str)


def test_deaths_figures_codes_and_partial_months():
    d = _dframe([
        # Jan 2001: 2 deaths in one week; the other week's cases have no deaths figure
        ["2001-01-01", "10", "observed", "2"], ["2001-01-08", "5", "observed", ""],
        # Feb 2001: cases with no deaths figure beside a week of no cases: not reported
        ["2001-02-05", "8", "observed", ""], ["2001-02-12", "0", "documented_zero", ""],
        # Mar 2001: weeks of no cases with a blank deaths value: no cases, no deaths
        ["2001-03-05", "0", "observed", ""], ["2001-03-12", "0", "documented_zero", ""],
        # Apr 2001: deaths spread with the cases of a total
        ["2001-04-02", "3", "fourier_province_k1", "0.5"], ["2001-04-09", "3", "fourier_province_k1", "0.5"],
        # May 2001: zero deaths reported among cases; Jun 2001: read as missing
        ["2001-05-07", "4", "observed", "0"], ["2001-06-04", "0", "inferred_zero", ""],
    ])
    month, kind, sch, ws, keep = esd.weekly_frame(d, esd.UNIT_INFERRED, "t", LAST_MONDAY)
    dval, dhas = esd.weekly_deaths(d, keep, kind, sch, ws, "t")
    assert dhas.tolist() == [True, False, False, True, True, True, True, True, True, False]
    dkind = esd.deaths_kind(kind, dval, dhas)
    assert dkind.tolist() == [1, 6, 6, 4, 4, 4, 2, 2, 4, 5]
    uidx = np.zeros(len(month), dtype=np.int64)
    dd = esd.aggregate_deaths(uidx, month - month_index(2001, 1), dkind, dval, sch, 1, 6)
    assert dd["code"][0].tolist() == [1, 6, 4, 2, 4, 5]
    assert dd["tot"][0].tolist() == [2, 0, 0, 1, 0, 0]
    assert dd["cw"][0].tolist() == [10, 0, 0, 6, 4, 0]      # cases in weeks with a deaths figure
    assert dd["nr"][0].tolist() == [5, 8, 0, 0, 0, 0]       # and in weeks without one


@pytest.mark.parametrize("deaths, method, msg", [
    ("abc", "observed", "non-numeric deaths"),
    ("-1", "observed", "negative deaths"),
    ("inf", "observed", "non-finite deaths"),
    ("2", "inferred_zero", "read as missing carry deaths"),
])
def test_weekly_deaths_rejects_malformed_values(deaths, method, msg):
    d = _dframe([["2001-01-01", "0" if method == "inferred_zero" else "5", method, deaths]])
    month, kind, sch, ws, keep = esd.weekly_frame(d, esd.UNIT_INFERRED, "t", LAST_MONDAY)
    with pytest.raises(esd.ExportError, match=msg):
        esd.weekly_deaths(d, keep, kind, sch, ws, "t")


def test_cover_pct_is_exact_only_at_the_ends():
    assert esd.cover_pct(0, 0) is None and esd.cover_pct(0, 10) == 0 and esd.cover_pct(10, 10) == 100
    assert esd.cover_pct(0.001, 10) == 1 and esd.cover_pct(9.999, 10) == 99 and esd.cover_pct(5, 10) == 50


# ---------------------------------------------------------------------------
# a synthetic export
# ---------------------------------------------------------------------------

def mondays(start, n):
    d = date.fromisoformat(start)
    assert d.weekday() == 0
    return [(d + timedelta(weeks=i)).isoformat() for i in range(n)]


def write_csv(path, rows, cols):
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows, columns=cols).to_csv(path, index=False)


NAT_COLS = ["iso_code", "week_start", "sCh", "disaggregation_method", "deaths"]
ADM1_COLS = ["iso_code", "adm1_name", "week_start", "sCh", "disaggregation_method", "source_span_days",
             "deaths"]
ADM2_COLS = ["iso_code", "adm1_name", "adm2_name", "week_start", "sCh", "disaggregation_method",
             "source_span_days", "deaths"]


def national_rows(iso, special=None):
    """Six years of weeks; special: {week: (sCh, method, deaths)}. Other weeks are
    documented zeros with a blank deaths value (no cases, so no deaths)."""
    special = special or {}
    rows = []
    for w in mondays("2000-01-03", 52 * 6):
        v, m, d = special.get(w, (0, "documented_zero", ""))
        rows.append([iso, w, v, m, d])
    return rows


@pytest.fixture
def world(tmp_path):
    data, ref, fig, out = (tmp_path / x for x in ("data", "ref", "fig", "out"))
    # AAA: provinces P1, P2, P3 (P3 has no code). The national series is a gap
    # fill (assumed_zero) through ISO 2004, so 2004 has no national data. Deaths:
    # national 5 in January 2000 and none reported for January 2003's 1,000 cases;
    # P1 reports deaths with all its cases, P2 only with its 2002 spread total
    # (0.1 a week), P3 never.
    special = {w: (0, "assumed_zero", 0) for w in mondays("2003-12-29", 53)}
    special.update({"2000-01-03": (100, "observed", 5), "2003-01-06": (1000, "observed", "")})
    write_csv(data / "AAA" / "cholera_weekly_AAA.csv", national_rows("AAA", special), NAT_COLS)
    adm1 = [["AAA", "P1", "2000-01-03", 60, "observed", 0, 3],
            ["AAA", "P2", "2000-01-03", 40, "observed", 0, ""]]
    adm1 += [["AAA", "P1", w, 0, "documented_zero", 0, ""] for w in mondays("2001-01-01", 52)]
    adm1 += [["AAA", "P2", w, 2.5, "fourier_province_k1", 91, 0.1] for w in mondays("2002-01-07", 13)]
    adm1 += [["AAA", "P1", "2003-01-06", 100, "observed", 0, 4],
             ["AAA", "P3", "2003-01-06", 7, "observed", 0, ""]]
    adm1 += [["AAA", "P2", w, 1.5, "fourier_country_k2", 1500, ""] for w in mondays("2004-01-05", 8)]
    adm1 += [["AAA", "P1", w, 0, "inferred_zero", 0, 0] for w in mondays("2005-01-03", 8)]
    write_csv(data / "AAA" / "cholera_adm1_weekly_AAA.csv", adm1, ADM1_COLS)
    adm2 = [["AAA", "P1", "D1", "2000-01-03", 60, "observed", 0, 3],
            ["AAA", "P2", "D3", "2000-01-03", 40, "observed", 0, 2],
            ["AAA", "P1", "D2", "2000-01-31", 4, "observed", 0, ""]]      # Thu 2000-02-03
    write_csv(data / "AAA" / "cholera_adm2_weekly_AAA.csv", adm2, ADM2_COLS)
    # BBB: district series is local-only. Its file is not even CSV: reading it would fail.
    write_csv(data / "BBB" / "cholera_weekly_BBB.csv", national_rows("BBB"), NAT_COLS)
    write_csv(data / "BBB" / "cholera_adm1_weekly_BBB.csv",
              [["BBB", "Q1", "2000-01-03", 3, "observed", 0, ""]], ADM1_COLS)
    (data / "BBB" / "cholera_adm2_weekly_BBB.csv").write_text("LINE LIST - NOT FOR EXPORT\x00\n")
    # CCC: no district series at all
    write_csv(data / "CCC" / "cholera_weekly_CCC.csv", national_rows("CCC"), NAT_COLS)
    write_csv(data / "CCC" / "cholera_adm1_weekly_CCC.csv",
              [["CCC", "R1", "2000-01-03", 0, "documented_zero", 0, ""]], ADM1_COLS)
    ref.mkdir()
    pd.DataFrame([["AAA", "A-1", "P1", "province"], ["AAA", "A-2", "P2", "province"],
                  ["AAA", "", "P3", "province"],
                  ["BBB", "B-1", "Q1", "region"], ["CCC", "C-1", "R1", "county"]],
                 columns=["iso", "adm1_code", "adm1_name", "unit_type"]).to_csv(ref / "adm1_units.csv", index=False)
    pd.DataFrame([["AAA", "", "D1", "P1", "district"], ["AAA", "", "D2", "P1", "district"],
                  ["AAA", "", "D3", "P2", "district"], ["AAA", "", "D4", "P2", "district"],
                  ["BBB", "", "SECRET", "Q1", "sub-county (IEBC constituency)"]],
                 columns=["iso", "adm2_code", "adm2_name", "adm1_name", "unit_type"]).to_csv(
        ref / "adm2_units.csv", index=False)
    (fig / "province" / "countries").mkdir(parents=True)
    (fig / "province" / "countries" / "province_series_AAA.png").write_bytes(b"\x89PNG fake")
    out.mkdir()
    kw = dict(isos=["AAA", "BBB", "CCC"], local_only={"BBB"}, data_root=data, ref_dir=ref,
              fig_root=fig, out_dir=out, names={"AAA": "Aland", "BBB": "Bland", "CCC": "Cland"},
              today=TODAY)
    return {"data": data, "ref": ref, "fig": fig, "out": out, "kw": kw}


def load(out, name):
    return json.loads((out / name).read_text(encoding="utf-8"))


def test_export_levels_local_only_and_missing(world):
    out = world["out"]
    # leftovers that must not survive: a local-only file, a stale country, any
    # other JSON, a temp file. Files that are not JSON are left alone.
    (out / "BBB_adm2.json").write_text("{}")
    (out / "ZZZ_adm1.json").write_text("{}")
    (out / "manifest.json").write_text("{}")
    (out / "AAA_adm1.json.tmp").write_text("partial")    # replaced by the atomic write
    (out / "ZZZ_adm1.json.tmp").write_text("partial")    # left by an interrupted run
    (out / "README.txt").write_text("notes")
    res = esd.export(**world["kw"])
    files = sorted(p.name for p in out.iterdir())
    assert files == ["AAA_adm1.json", "AAA_adm2.json", "BBB_adm1.json", "CCC_adm1.json",
                     "README.txt", "index.json"]
    assert res["removed"] == ["ZZZ_adm1.json", "ZZZ_adm1.json.tmp", "manifest.json"]
    idx = load(out, "index.json")
    c = idx["countries"]
    assert list(c) == ["AAA", "BBB", "CCC"]
    assert c["BBB"]["adm2"] == {"local_only": True}
    assert c["CCC"]["adm2"] is None
    assert c["AAA"]["adm1"]["file"] == "AAA_adm1.json" and c["AAA"]["adm2"]["file"] == "AAA_adm2.json"
    # the local-only unit never appears anywhere in the output
    blob = "".join(p.read_text(encoding="utf-8") for p in out.iterdir())
    assert "SECRET" not in blob and "sub-count" not in blob
    # nor does its input enter the digest
    files_in = esd.input_files(["BBB"], {"BBB"}, world["data"], world["ref"], world["fig"])
    assert not any("adm2_weekly_BBB" in str(p) for p in files_in)


def test_export_units_months_and_totals(world):
    esd.export(**world["kw"])
    out = world["out"]
    doc = load(out, "AAA_adm1.json")
    assert doc["iso"] == "AAA" and doc["level"] == "adm1" and doc["schema"] == esd.SCHEMA
    assert doc["noun"] == ["province", "provinces"]
    names = [u["n"] for u in doc["units"]]
    assert names == ["P1", "P2", "P3"]
    p1, p2, p3 = doc["units"]
    assert p1["c"] == "A-1" and "c" not in p3 and "p" not in p1     # empty keys are omitted
    assert p1["o"][:2] == [month_index(2000, 1), 60]
    assert p1["t"] == 160 and p2["t"] == 84.5 and p3["t"] == 7
    assert p1["pw"] == 2 and p1["ow"] == 2 and p2["pw"] == 1 + 13 + 8 and p2["ow"] == 1
    assert p1["f"] == month_index(2000, 1) and p1["fp"] == month_index(2000, 1)
    assert p1["lp"] == month_index(2003, 1) and p1["l"] == month_index(2003, 1)
    # spread (short) in 2002, spread from a > LONG_DAYS total in 2004
    assert p2["s"][0::2] == [month_index(2002, m) for m in (1, 2, 3, 4)]
    assert p2["x"][0::2] == [month_index(2004, 1), month_index(2004, 2)]
    # P1's 2005 inferred zeros are coded 5 (read as missing): no data months
    runs = list(zip(p1["r"][0::3], p1["r"][1::3], p1["r"][2::3]))
    assert (month_index(2005, 1), 2, 5) in runs
    assert (month_index(2001, 1), 12, 4) in runs
    # district series: the week of Monday 2000-01-31 counts in February
    d = load(out, "AAA_adm2.json")
    assert d["noun"] == ["district", "districts"] and d["pnoun"] == ["province", "provinces"]
    assert "pnoun" not in doc
    d2 = next(u for u in d["units"] if u["n"] == "D2")
    assert d2["p"] == "P1" and d2["o"] == [month_index(2000, 2), 4]
    assert [u["n"] for u in d["units"]] == ["D1", "D2", "D3", "D4"]
    d4 = next(u for u in d["units"] if u["n"] == "D4")
    assert d4 == {"n": "D4", "p": "P2", "t": 0, "pw": 0, "ow": 0}  # listed, never reported
    # the national series rides along in each level file
    assert doc["nat"]["t"] == 1100 and d["nat"] == doc["nat"]


def test_export_year_table(world):
    esd.export(**world["kw"])
    idx = load(world["out"], "index.json")
    lv = idx["countries"]["AAA"]["adm1"]
    y = lv["y"]
    assert idx["y0"] == 1970 and idx["start"] == "1970-01"
    assert y[30] == [6, 100, 100, 100, 2, 100, 1]           # 2000: units = national
    assert y[31] == [1, None, 0, 0, 1, None, 1]             # 2001: both zero
    assert y[32] == [2, None, 32.5, 0, 1, 0, 1]             # 2002: units > 0, national 0
    assert y[33] == [3, 11, 107, 1000, 2, 100, 1]           # 2003: units 10.7% of national
    assert y[34] == [8, None, 12, None, 1, 0, 0]            # 2004: no national data
    assert y[35] == 0                                        # 2005: inferred only = no data
    assert all(v == 0 for v in y[:30])
    assert lv["units"] == 3 and lv["data"] == 3 and lv["pos"] == 3 and lv["cases"] == 251.5
    assert lv["png"] is not None and len(lv["png"]) == 12
    assert len(lv["csv"]) == 12 and len(idx["countries"]["AAA"]["ncsv"]) == 12
    assert lv["noun"] == ["province", "provinces"] and "pnoun" not in lv
    a2 = idx["countries"]["AAA"]["adm2"]
    assert a2["png"] is None                                 # no district figure on disk
    assert a2["pnoun"] == ["province", "provinces"]
    assert idx["countries"]["CCC"]["adm1"]["noun"] == ["county", "counties"]
    assert idx["long_days"] == esd.LONG_DAYS
    assert idx["data_through"] == "2005-12-25"            # Sunday ending the last week (Mon 2005-12-19)
    assert idx["nm"] == month_index(2005, 12) + 1


def test_export_deaths(world):
    esd.export(**world["kw"])
    out = world["out"]
    doc = load(out, "AAA_adm1.json")
    p1, p2, p3 = doc["units"]
    triples = lambda r: list(zip(r[0::3], r[1::3], r[2::3]))     # noqa: E731
    # P1 reports deaths wherever it reports cases: its deaths codes are its
    # cases codes, so "dr" is left out
    assert p1["td"] == 7 and p1["tc"] == 160 and "dr" not in p1 and "nr" not in p1
    assert p1["do"] == [month_index(2000, 1), 3, month_index(2003, 1), 4]
    # P2: January 2000 and the 2004 spread months have cases and no deaths figure (6)
    assert triples(p2["dr"]) == [(month_index(2000, 1), 1, 6), (month_index(2002, 1), 4, 2),
                                 (month_index(2004, 1), 2, 6)]
    assert p2["ds"] == [month_index(2002, 1), 0.4, month_index(2002, 2), 0.4,
                        month_index(2002, 3), 0.4, month_index(2002, 4), 0.1]
    assert p2["td"] == 1.3 and p2["tc"] == 32.5 and "do" not in p2 and "nr" not in p2
    assert p3["td"] == 0 and p3["tc"] == 0 and p3["dr"] == [month_index(2003, 1), 1, 6]
    # national: January 2003's 1,000 cases have no deaths figure
    nat = doc["nat"]
    assert nat["td"] == 5 and nat["tc"] == 100 and nat["do"] == [month_index(2000, 1), 5]
    assert (month_index(2003, 1), 1, 6) in triples(nat["dr"])
    # a unit with no data has no deaths fields
    d4 = next(u for u in load(out, "AAA_adm2.json")["units"] if u["n"] == "D4")
    assert not set(d4) & {"td", "tc", "dr", "do", "ds", "dx", "nr"}


def test_export_deaths_year_table(world):
    esd.export(**world["kw"])
    lv = load(world["out"], "index.json")["countries"]["AAA"]["adm1"]
    yd = lv["yd"]
    assert len(yd) == len(lv["y"])
    assert yd[30] == [5, 60, 3, 5, 1, 100, 1, 60, 100]       # 2000: P2's cases have no deaths figure
    assert yd[31] == [1, None, 0, 0, 1, None, 1, None, None]  # 2001: no cases, no deaths, both sides
    assert yd[32] == [2, None, 1.3, 0, 1, 0, 1, 100, None]   # 2002: unit deaths, none nationally
    assert yd[33] == [8, None, 4, None, 1, 100, 0, 93, None]  # 2003: national cases, no deaths figure
    assert yd[34] == 0                                         # 2004: unit cases, no deaths figure
    assert yd[35] == 0                                         # 2005: inferred only
    assert all(v == 0 for v in yd[:30])


def test_export_is_deterministic_and_rewrites_nothing_unchanged(world):
    esd.export(**world["kw"])
    before = {p.name: p.read_bytes() for p in world["out"].iterdir()}
    res = esd.export(**world["kw"])
    assert res["written"] == 0
    assert {p.name: p.read_bytes() for p in world["out"].iterdir()} == before
    # a changed input changes the digest and rewrites what depends on it
    p = world["data"] / "CCC" / "cholera_adm1_weekly_CCC.csv"
    p.write_text(p.read_text().replace(",0,documented_zero", ",2,observed"))
    res = esd.export(**world["kw"])
    assert res["written"] == 2                               # CCC_adm1.json + index.json
    assert load(world["out"], "index.json")["inputs"] != json.loads(before["index.json"])["inputs"]


def test_export_refuses_pilots_and_duplicates(world):
    with pytest.raises(esd.ExportError, match="pilot"):
        esd.export(**dict(world["kw"], isos=["AAA", "NPL"]))
    p = world["data"] / "AAA" / "cholera_adm1_weekly_AAA.csv"
    rows = pd.read_csv(p, dtype=str, keep_default_na=False)
    pd.concat([rows, rows.iloc[:1]]).to_csv(p, index=False)
    with pytest.raises(esd.ExportError, match="duplicate unit-weeks"):
        esd.export(**world["kw"])


def test_export_rejects_weeks_after_today(world):
    with pytest.raises(esd.ExportError, match="after the current week"):
        esd.export(**dict(world["kw"], today=date(2004, 6, 1)))
    # the last week (Monday 2005-12-19) is accepted from its own Monday on
    esd.export(**dict(world["kw"], today=date(2005, 12, 19)))
    with pytest.raises(esd.ExportError, match="after the current week"):
        esd.export(**dict(world["kw"], today=date(2005, 12, 18)))


def test_export_rejects_units_missing_from_the_unit_list(world):
    p = world["data"] / "AAA" / "cholera_adm1_weekly_AAA.csv"
    rows = pd.read_csv(p, dtype=str, keep_default_na=False)
    extra = rows.iloc[:1].assign(adm1_name="Atlantis")
    pd.concat([rows, extra]).to_csv(p, index=False)
    with pytest.raises(esd.ExportError, match="not in adm1_units.csv"):
        esd.export(**world["kw"])


def test_export_fails_on_an_unreadable_file(world):
    (world["data"] / "AAA" / "cholera_adm1_weekly_AAA.csv").write_text("")
    with pytest.raises(esd.ExportError, match="cannot read"):
        esd.export(**world["kw"])


WEEKLY_HEAD = "iso_code,adm1_name,week_start,sCh,disaggregation_method,source_span_days\n"


@pytest.mark.parametrize("body, msg", [
    # an unquoted comma in one row
    (WEEKLY_HEAD + "AAA,P1,2000-01-03,60,observed,0\nAAA,P1, east,2000-01-10,1,observed,0\n",
     "cannot read"),
    # one in every row: pandas would take the first column for an index and shift the rest
    (WEEKLY_HEAD + "AAA,P1, east,2000-01-03,60,observed,0\nAAA,P2, west,2000-01-03,40,observed,0\n",
     "cannot read"),
    # a value after the last column in every row
    (WEEKLY_HEAD + "AAA,P1,2000-01-03,60,observed,0,x\nAAA,P2,2000-01-03,40,observed,0,y\n",
     "cannot read"),
    # a write cut off part-way through the last row
    (WEEKLY_HEAD + "AAA,P1,2000-01-03,60,observed,0\nAAA,P2,2000-01-03,40,obs", "part-way through a row"),
    # a column gone
    ("iso_code,adm1_name,week_start,sCh,source_span_days\nAAA,P1,2000-01-03,60,0\n",
     "missing column.*disaggregation_method"),
    # not UTF-8
    (WEEKLY_HEAD.encode() + b"AAA,P\xe9,2000-01-03,60,observed,0\n", "cannot read"),
])
def test_export_reads_weekly_files_strictly(world, body, msg):
    p = world["data"] / "AAA" / "cholera_adm1_weekly_AAA.csv"
    if isinstance(body, bytes):
        p.write_bytes(body)
    else:
        p.write_text(body)
    with pytest.raises(esd.ExportError, match=msg):
        esd.export(**world["kw"])


def test_export_reads_a_trailing_comma_in_place(world):
    # an empty field after the last column in every row is read with the columns
    # where they belong (index_col=False), not shifted
    out = world["out"]
    esd.export(**world["kw"])
    before = load(out, "AAA_adm1.json")
    p = world["data"] / "AAA" / "cholera_adm1_weekly_AAA.csv"
    lines = p.read_text().splitlines()
    p.write_text(lines[0] + "\n" + "".join(line + ",\n" for line in lines[1:]))
    esd.export(**world["kw"])
    assert load(out, "AAA_adm1.json") == before


@pytest.mark.parametrize("name", ["cholera_weekly_AAA.csv", "cholera_adm1_weekly_AAA.csv",
                                  "cholera_adm2_weekly_AAA.csv"])
def test_export_refuses_an_input_that_is_not_a_file(world, name):
    p = world["data"] / "AAA" / name
    p.unlink()
    p.mkdir()
    with pytest.raises(esd.ExportError, match="not a file"):
        esd.export(**world["kw"])


@pytest.mark.parametrize("change, msg", [
    (lambda t: t.replace("unit_type", "kind"), "missing column.*unit_type"),
    (lambda t: t.replace("adm1_code", "code"), "missing column.*adm1_code"),
    (lambda t: t.replace("A-1,P1", "A-1,P1,extra"), "cannot read"),
])
def test_export_checks_the_unit_lists(world, change, msg):
    p = world["ref"] / "adm1_units.csv"
    p.write_text(change(p.read_text()))
    with pytest.raises(esd.ExportError, match=msg):
        esd.export(**world["kw"])


def test_export_reads_unit_lists_without_a_final_newline(world):
    p = world["ref"] / "adm1_units.csv"
    p.write_text(p.read_text().rstrip("\n"))         # as an editor may save it
    esd.export(**world["kw"])
    p.write_bytes(p.read_bytes().replace(b"P2", b"P\xff"))
    with pytest.raises(esd.ExportError, match="cannot read"):
        esd.export(**world["kw"])


def test_export_version_is_part_of_the_digest(world, monkeypatch):
    d1, _ = esd.inputs_digest(["AAA"], set(), world["data"], world["ref"], world["fig"])
    monkeypatch.setattr(esd, "EXPORT_VERSION", esd.EXPORT_VERSION + 1)
    d2, _ = esd.inputs_digest(["AAA"], set(), world["data"], world["ref"], world["fig"])
    assert d1 != d2


@pytest.mark.parametrize("text, msg", [
    ("[]", "not a JSON object"), ("null", "not a JSON object"), ('"x"', "not a JSON object"),
    ("{", "does not parse"), (b"\xff\xfe{}", "does not parse"),
])
def test_check_reports_a_bad_index(tmp_path, text, msg):
    p = tmp_path / "index.json"
    if isinstance(text, bytes):
        p.write_bytes(text)
    else:
        p.write_text(text)
    assert msg in esd.check(tmp_path)
    assert "is missing" in esd.check(tmp_path / "nowhere")


def test_export_skips_a_stale_district_file(world, capsys):
    # CCC has no districts in adm2_units.csv: a district file for it is stale
    write_csv(world["data"] / "CCC" / "cholera_adm2_weekly_CCC.csv",
              [["CCC", "R1", "Old", "2000-01-03", 9, "observed", 0, ""]], ADM2_COLS)
    esd.export(**world["kw"])
    assert load(world["out"], "index.json")["countries"]["CCC"]["adm2"] is None
    assert not (world["out"] / "CCC_adm2.json").exists()
    assert "stale" in capsys.readouterr().err


def test_unknown_unit_type_falls_back_with_a_warning(capsys):
    assert esd.noun_for(["sub-district"] * 3 + ["district"], "adm2") == ["sub-district", "sub-districts"]
    assert esd.noun_for(["zila"] * 2, "adm2", "XXX adm2") == ["district", "districts"]
    assert "zila" in capsys.readouterr().err
    assert esd.noun_for([], "adm1") == ["province", "provinces"]


def test_digest_ignores_line_endings_but_not_content(world):
    d1, _ = esd.inputs_digest(["AAA"], set(), world["data"], world["ref"], world["fig"])
    p = world["data"] / "AAA" / "cholera_adm1_weekly_AAA.csv"
    p.write_bytes(p.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    d2, _ = esd.inputs_digest(["AAA"], set(), world["data"], world["ref"], world["fig"])
    assert d1 == d2
    p.write_bytes(p.read_bytes().replace(b"P2", b"P9"))
    d3, _ = esd.inputs_digest(["AAA"], set(), world["data"], world["ref"], world["fig"])
    assert d3 != d1
    # a PNG is hashed byte for byte
    png = world["fig"] / "province" / "countries" / "province_series_AAA.png"
    png.write_bytes(png.read_bytes() + b"\r\n")
    d4, _ = esd.inputs_digest(["AAA"], set(), world["data"], world["ref"], world["fig"])
    assert d4 != d3


# ---------------------------------------------------------------------------
# stamp and validator
# ---------------------------------------------------------------------------

def test_subnational_url_carries_its_own_stamp():
    html = ("const snUrl = file => `./subnational/${file}?v=000000000000`;\n"
            '<img src="../figures/dashboard/plots/a.png?v=111111111111">\n'
            '<a href="../subnational/x.json">not the tab URL</a>')
    out = sfv.stamp(html, "aaaaaaaaaaaa", None, "cccccccccccc")
    assert "`./subnational/${file}?v=cccccccccccc`" in out
    assert "../figures/dashboard/plots/a.png?v=aaaaaaaaaaaa" in out
    assert '"../subnational/x.json"' in out                 # only ./subnational/ is stamped
    assert sfv.stale_refs(out, "aaaaaaaaaaaa", None, "cccccccccccc") == []
    assert sfv.stale_refs(out, "aaaaaaaaaaaa", None, "dddddddddddd") == ["./subnational/${file}?v=cccccccccccc"]
    # without a subnational version the URL is left alone and not checked
    assert sfv.stamp(html, "aaaaaaaaaaaa").count("?v=000000000000") == 1
    # a non-hex stamp is replaced; a closing bracket or other parameters are kept
    assert sfv.stamp("(./subnational/a.json?v=zz)", "a", None, "c") == "(./subnational/a.json?v=c)"
    assert sfv.stamp("'./subnational/a.json?v=1&k=2'", "a", None, "c") == "'./subnational/a.json?v=c&k=2'"


def test_subnational_version_follows_index_and_listed_files(tmp_path):
    assert sfv.subnational_version(tmp_path) is None
    (tmp_path / "index.json").write_text(json.dumps(
        {"countries": {"AAA": {"name": "A", "adm1": {"file": "AAA_adm1.json"}, "adm2": None},
                       "KEN": {"name": "K", "adm1": {"file": "KEN_adm1.json"},
                               "adm2": {"local_only": True}}}}))
    (tmp_path / "AAA_adm1.json").write_text("{}")
    (tmp_path / "KEN_adm1.json").write_text("{}")
    v1 = sfv.subnational_version(tmp_path)
    (tmp_path / "KEN_adm2.json").write_text("{}")              # unlisted: ignored
    assert sfv.subnational_version(tmp_path) == v1
    (tmp_path / "AAA_adm1.json").write_text('{"x":1}')          # listed: changes it
    assert sfv.subnational_version(tmp_path) != v1


@pytest.mark.parametrize("index", [[], None, {"countries": []}, {"countries": None},
                                   {"countries": {"AAA": "x", "BBB": None}}])
def test_subnational_version_survives_an_odd_index(tmp_path, index):
    (tmp_path / "index.json").write_text(json.dumps(index))
    v = sfv.subnational_version(tmp_path)
    assert isinstance(v, str) and len(v) == 12
    (tmp_path / "index.json").write_text(json.dumps(index) + " ")
    assert sfv.subnational_version(tmp_path) != v           # still follows the index itself


@pytest.mark.parametrize("index, name", [
    ([], "subnational: index.json is an object with a countries object"),
    ({"countries": []}, "subnational: index.json is an object with a countries object"),
])
def test_validator_flags_an_odd_index(tmp_path, index, name):
    (tmp_path / "index.json").write_text(json.dumps(index))
    assert name in _validate(tmp_path)


def _validate(data_dir):
    fails = []
    vd.check_subnational(vd.make_ok(fails), data_dir)
    return fails


@pytest.fixture
def export_copy(tmp_path):
    src = PY.parent / "dashboard" / "subnational"
    if not (src / "index.json").exists():
        pytest.skip("no dashboard/subnational export in this checkout")
    dst = tmp_path / "subnational"
    shutil.copytree(src, dst)
    return dst


def test_validator_flags_a_local_only_district_file(export_copy):
    (export_copy / "KEN_adm2.json").write_text("{}")
    fails = _validate(export_copy)
    assert "subnational: no local-only district series (Kenya)" in fails
    assert "subnational: no unlisted data files" in fails


def test_validator_flags_a_local_only_entry_with_data(export_copy):
    p = export_copy / "index.json"
    idx = json.loads(p.read_text(encoding="utf-8"))
    idx["countries"]["KEN"]["adm2"] = {"file": "KEN_adm2.json"}
    p.write_text(json.dumps(idx), encoding="utf-8")
    assert "subnational: every listed file exists and parses" in _validate(export_copy)


def test_validator_flags_scope_and_missing_files(export_copy):
    p = export_copy / "index.json"
    idx = json.loads(p.read_text(encoding="utf-8"))
    idx["countries"]["NPL"] = idx["countries"]["AGO"]
    p.write_text(json.dumps(idx), encoding="utf-8")
    (export_copy / "AGO_adm2.json").unlink()
    fails = _validate(export_copy)
    assert "subnational: countries = the 40 MOSAIC countries" in fails
    assert "subnational: no pilot country" in fails
    assert "subnational: every listed file exists and parses" in fails


def test_validator_passes_the_current_export(export_copy):
    if esd.check() is not None:
        pytest.skip("dashboard/subnational is stale in this checkout (re-run the exporter)")
    assert _validate(export_copy) == []
