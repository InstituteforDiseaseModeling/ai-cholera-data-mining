#!/usr/bin/env python3
"""
Export the province (ADM1) and district (ADM2) weekly series as compact monthly
JSON for the dashboard's Subnational tab (dashboard/dashboard.html).

  dashboard/subnational/index.json        countries, levels, per-year coverage
  dashboard/subnational/{ISO}_adm1.json   national + province monthly series
  dashboard/subnational/{ISO}_adm2.json   national + district monthly series

Inputs, for the 40 MOSAIC countries only (pilot countries are never exported):
  data/{ISO}/cholera_weekly_{ISO}.csv        national weekly series
  data/{ISO}/cholera_adm1_weekly_{ISO}.csv   province weekly series
  data/{ISO}/cholera_adm2_weekly_{ISO}.csv   district weekly series
  reference/subnational/adm1_units.csv, adm2_units.csv   current unit lists
Every unit in a weekly file must be in the unit list, as the series validators
(py/validate_province_series.py, py/validate_district_series.py) also require.
The export fails (ExportError; the dashboard rebuild then fails) on a row it
cannot read rather than skipping it: a disaggregation_method other than
observed, documented_zero, inferred_zero or fourier_* (national files also
assumed_zero and undistributed); an sCh that is not a number, or is blank on a
row not read as missing (kind 5 below); cases on a row read as missing; a
negative or infinite sCh; a deaths value that is not a number, negative or
infinite, or deaths on a row read as missing; a week_start that is blank, not a
Monday or after the current week; a duplicate week; or an unreadable file. Files are read whole and
strictly: a row with more fields than the header (an unquoted comma), a weekly
file that ends part-way through a row (a write that did not finish), a missing
column, text that is not UTF-8, or an input path that is not a file all fail.
A district file for a country with no districts in adm2_units.csv is stale: it
is skipped with a warning and the country is shown without a district series.

LOCAL ONLY. Kenya's district series (build_district_weekly.LOCAL_ONLY) is built
from line-list data that must stay on this machine. It is never read here and
never written; any {ISO}_adm2*.json of a local-only country found in the output
folder is deleted, and index.json records only {"local_only": true} for it.

Monthly binning
---------------
A week belongs to the calendar month holding its Thursday (the ISO rule: the
month with most of its days), so the year of a month always equals the ISO year
of its weeks. Weeks whose Thursday falls before 1970 are dropped. A week that
starts after the current week is an error.

Each week has an evidence kind, as in py/plot_province_series.kind():
  1 observed     reported weekly count (> 0)
  2 spread       part of a multi-week total spread by a seasonal template
  3 spread_long  the same, from a total covering more than LONG_DAYS days
  4 zero         reported or documented zero
  5 inferred     inferred zero. For the national series also assumed_zero (a
                 gap fill with no source) and undistributed.
The national file has no source_span_days, so its spread weeks are all kind 2;
the tab shows national spread cases as one series either way.
The tab shows kind 5 as missing. (The model input, MOSAIC-pkg, keeps inferred
zeros as zeros at a low confidence weight and blanks only assumed_zero.)
A unit-month's code is the kind contributing most of its cases (ties: 1>2>3);
in a month with no cases, the most common non-inferred kind (ties: 2>3>4);
5 if every week in it is inferred; 0 (absent) if the unit has no week in it.

Deaths
------
A week's deaths figure is its deaths value, or zero for a week with no cases
(no cases, no deaths). A week with cases and a blank deaths value has no deaths
figure: its deaths were not reported. A week's deaths have an evidence kind as
its cases do: read as missing (5) where the cases are; spread (2 or 3) where the
cases were spread from a total (the deaths are spread with them); otherwise 1 or
4 by the deaths value. A unit-month's deaths code follows the rule for cases
over the weeks with a deaths figure, with one more code:
  6 not reported   the month has cases, and no deaths in any week: none of its
                   weeks with cases reports a deaths figure.
A month where only some weeks with cases report deaths shows the deaths
reported; "nr" (below) gives the month's cases in weeks without a deaths
figure, so the tab can say what the deaths cover and divide them by the cases
that have a figure (the case fatality ratio).

Level file
----------
  {"schema", "iso", "level", "start": "1970-01", "nm", "noun": [one, many],
   "pnoun": [one, many] (district files: the country's noun for its provinces),
   "nat": unit, "units": [unit, ...]}
  unit = {"t": cases, "pw": weeks with cases, "ow": weeks with cases reported
          weekly, and, when not empty:
          "n": name, "c": code, "p": province (district files),
          "f"/"l": first/last month with data, "fp"/"lp": first/last month with cases,
          "r": [start, length, code, ...]   runs of month codes (code 0 not stored),
          "o"/"s"/"x": [month, cases, ...] reported / spread / spread-long cases,
          and, for a unit with any month of data:
          "td": deaths, "tc": cases in weeks with a deaths figure,
          "dr": runs of deaths month codes, only where they differ from "r",
          "do"/"ds"/"dx": [month, deaths, ...] reported / spread / spread-long deaths,
          "nr": [month, cases, ...] cases in weeks without a deaths figure, in the
                months with a deaths figure (codes 1-4) where some weeks lack one}
  Months are indices from 1970-01 (0). Case values keep one decimal from 1 and
  two below 1 (never rounded down to zero), so each is within 0.05 of the exact
  value; whole numbers are written as integers. "t" is the exact total, rounded
  the same way, so it can differ slightly from the sum of the monthly values.

index.json
----------
  {"schema", "start", "nm", "y0", "data_through", "long_days", "inputs",
   "countries": {ISO: {"name", "ncsv", "adm1": level,
                       "adm2": level | null | {"local_only": true}}}}
  level = {"file", "units", "data", "pos", "cases", "noun", "pnoun" (districts),
           "png", "csv", "y": [year, ...], "yd": [year, ...]}
  year  = 0 (no unit data that year) or [code, pct, units_cases, national_cases,
          units_with_data, pct_reported_weekly, national_has_data]
  "yd" is the same table for deaths (units' deaths against national deaths)
  with two more values per year, units_cover_pct and national_cover_pct: the
  share of the units' and of the national cases that year in weeks that report
  deaths (whole percentages, 0 or 100 only when exact; null with no cases, and
  national_cover_pct null with no national data). A side has deaths data in a
  year when one of its months has a deaths figure (deaths codes 1-4) and, if it
  had cases that year, some of them have one: a year whose cases have no deaths
  figure at all is a year without deaths data (code 0 for the units, 8 for the
  national series), not a year of zero deaths.
  code  1 units and national both zero; 2 units > 0, national zero;
        3-7 units as a share of national: < 25%, 25-50%, 50-80%, 80-125%, > 125%;
        8 no national data that year (pct and national_cases are null).
  pct   units as a percentage of national, one decimal below 10, whole above;
        the band (3-7) is taken from this rounded value.
  png, csv, ncsv: 12-hex content hashes of figures/{province,district}/countries/
  *_{ISO}.png, the level's weekly CSV and the national weekly CSV (used as
  cache-busting query strings), or null when the file does not exist.
  inputs: digest of every input file and of the export's settings;
  py/validate_dashboard.py recomputes it and fails when the export is stale.
  Text files are hashed with line endings normalised, so a checkout with CRLF
  line endings gives the same digest.

Output is deterministic (no timestamps): an unchanged input set rewrites nothing.
Every other *.json in the output folder is deleted.

Usage: python py/export_subnational_dashboard.py [--check]
  --check   exit 1 if dashboard/subnational/index.json is missing or stale
"""

import argparse
import hashlib
import json
import os
import sys
import warnings
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "py"))
import scope  # noqa: E402
from build_district_weekly import LOCAL_ONLY  # noqa: E402  (Kenya: line-list data, local only)
from plot_province_series import LONG_DAYS  # noqa: E402  (spread from totals over 2 years)

DATA = ROOT / "data"
REF = ROOT / "reference" / "subnational"
FIG = ROOT / "figures"
OUT = ROOT / "dashboard" / "subnational"

SCHEMA = 1           # the page's data format (SN_SCHEMA in dashboard.html); additions keep it
EXPORT_VERSION = 4   # part of the inputs digest: bump when a change here alters the output
Y0 = 1970
OBS, SPR, SPL, ZERO, INF = 1, 2, 3, 4, 5
DNR = 6              # deaths code: a week or month with cases and no deaths figure
NO_NATIONAL = 8      # year code: units have data, the national series has none that year
UNIT_INFERRED = ("inferred_zero",)                                     # read as missing
NATIONAL_INFERRED = ("inferred_zero", "assumed_zero", "undistributed")
KNOWN_METHODS = ("observed", "documented_zero")      # + the inferred ones + fourier_*
UNIT_COLUMNS = ("iso", "unit_type")                  # + the level's name, code, parent
TEXT_SUFFIXES = {".csv", ".json", ".txt"}

LEVELS = {
    "adm1": {"csv": "cholera_adm1_weekly_{iso}.csv", "units": "adm1_units.csv",
             "name": "adm1_name", "code": "adm1_code", "parent": None,
             "png": "province/countries/province_series_{iso}.png", "noun": "province"},
    "adm2": {"csv": "cholera_adm2_weekly_{iso}.csv", "units": "adm2_units.csv",
             "name": "adm2_name", "code": "adm2_code", "parent": "adm1_name",
             "png": "district/countries/district_series_{iso}.png", "noun": "district"},
}
NATIONAL_CSV = "cholera_weekly_{iso}.csv"

# unit_type (reference/subnational/adm*_units.csv) -> the noun the dashboard uses.
# A country-level takes the noun of its most common unit_type; a type missing
# here falls back to "province"/"district" with a warning.
NOUN = {
    "province": "province", "region": "region", "county": "county", "state": "state",
    "department": "department", "departement": "department", "district": "district",
    "prefecture": "prefecture", "wilaya": "wilaya", "regional state": "regional state",
    "administrative region": "region", "LGA": "LGA", "health_zone": "health zone",
    "municipio": "municipality", "municipality": "municipality", "cercle": "cercle",
    "distrito": "district", "district_council": "district", "statutory district": "district",
    "rural district": "district", "municipal district": "district",
    "district municipality": "district", "sub-district": "sub-district", "commune": "commune",
    "constituency": "constituency", "zone": "zone", "sous-prefecture": "sub-prefecture",
    "moughataa": "moughataa", "subzoba": "subzoba", "inkhundla": "inkhundla", "sector": "sector",
}
PLURAL = {"county": "counties", "municipality": "municipalities", "constituency": "constituencies",
          "inkhundla": "tinkhundla"}


class ExportError(Exception):
    pass


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def rnd(v):
    """Case value for JSON: whole numbers as integers, other values from 1 to
    one decimal, below 1 to two decimals (never rounded down to zero)."""
    v = float(v)
    if not v > 0:
        return 0
    r = round(v, 1) if v >= 1 else max(round(v, 2), 0.01)
    return int(r) if r == int(r) else r


def pct_value(p):
    """A percentage: one decimal below 10, whole numbers from 10."""
    r = round(p, 1) if p < 10 else round(p)
    return int(r) if r == int(r) else r


def band(pct):
    """Year code 3-7 for units as a percentage of national."""
    return 3 if pct < 25 else 4 if pct < 50 else 5 if pct < 80 else 6 if pct <= 125 else 7


def noun_for(types, level, label=""):
    """(singular, plural) for a country-level, from its most common unit_type."""
    one = LEVELS[level]["noun"]
    if len(types):
        top = pd.Series(list(types)).value_counts()
        best = sorted(top[top == top.max()].index)[0]
        if best in NOUN:
            one = NOUN[best]
        else:
            print(f"  WARNING {label}: unit type {best!r} has no dashboard noun, so "
                  f"{one!r} is used (add it to NOUN in {Path(__file__).name})", file=sys.stderr)
    return [one, PLURAL.get(one, one + "s")]


def file_hash(path):
    """sha256 of a file. Text files are hashed with CRLF normalised to LF, so a
    Windows checkout (core.autocrlf) gives the same digest."""
    data = Path(path).read_bytes()
    if Path(path).suffix.lower() in TEXT_SUFFIXES:
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def input_files(isos, local_only, data_root=DATA, ref_dir=REF, fig_root=FIG):
    """Every file the export reads or links to. Local-only district files are
    excluded, so the digest is the same on any clone of the repository."""
    files = [scope.MAPPING, scope.OVERLAY, ref_dir / LEVELS["adm1"]["units"],
             ref_dir / LEVELS["adm2"]["units"]]
    for iso in isos:
        files.append(data_root / iso / NATIONAL_CSV.format(iso=iso))
        for level, spec in LEVELS.items():
            if level == "adm2" and iso in local_only:
                continue
            files.append(data_root / iso / spec["csv"].format(iso=iso))
            files.append(fig_root / spec["png"].format(iso=iso))
    return files


def inputs_digest(isos=None, local_only=LOCAL_ONLY, data_root=DATA, ref_dir=REF, fig_root=FIG):
    """(digest, {path: sha256 or None}) over the input files, plus the settings
    that change the output (this export's version, the country list, the
    local-only set and LONG_DAYS)."""
    isos = scope.mosaic_isos() if isos is None else isos
    h, hashes = hashlib.sha256(), {}
    h.update(f"export={EXPORT_VERSION};schema={SCHEMA};countries={','.join(isos)};"
             f"local_only={','.join(sorted(local_only))};long_days={LONG_DAYS}\n".encode())
    for p in input_files(isos, local_only, data_root, ref_dir, fig_root):
        try:
            rel = p.resolve().relative_to(ROOT).as_posix()
        except ValueError:
            rel = p.name
        try:
            digest = file_hash(p) if p.is_file() else None
        except OSError as e:
            raise ExportError(f"{p}: cannot read ({e})")
        hashes[p] = digest
        h.update(f"{rel}\0{digest or '-'}\n".encode())
    return h.hexdigest()[:12], hashes


def short_hash(hashes, path):
    return (hashes.get(path) or "")[:12] or None


# ---------------------------------------------------------------------------
# weekly -> monthly
# ---------------------------------------------------------------------------

def read_csv_strict(path, whole_lines=False):
    """A CSV as strings, every column. Fails on a row with more fields than the
    header (an unquoted comma), including when every row has one more: pandas
    would then take the first column for an index and shift the rest, so the
    columns are kept in place (index_col=False) and its warning is an error.
    whole_lines: the file must also end in a newline, as the builders' files
    do; one that does not was cut off part-way through a row (a write that did
    not finish), and its last row would read as blanks."""
    try:
        if whole_lines:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                if fh.tell():
                    fh.seek(-1, os.SEEK_END)
                    if fh.read(1) != b"\n":
                        raise ExportError(f"{path}: cannot read (it ends part-way through a row)")
        with warnings.catch_warnings():
            warnings.simplefilter("error", pd.errors.ParserWarning)
            return pd.read_csv(path, dtype=str, keep_default_na=False, index_col=False)
    except (OSError, pd.errors.EmptyDataError, pd.errors.ParserError, pd.errors.ParserWarning,
            ValueError, UnicodeDecodeError) as e:
        raise ExportError(f"{path}: cannot read ({e})")


def read_weekly(path, name_col=None, parent_col=None, span=False):
    cols = ["week_start", "sCh", "deaths", "disaggregation_method"]
    cols += [c for c in (parent_col, name_col) if c]
    if span:
        cols.append("source_span_days")
    d = read_csv_strict(path, whole_lines=True)
    missing = [c for c in cols if c not in d.columns]
    if missing:
        raise ExportError(f"{path}: missing column(s) {', '.join(missing)}")
    return d[cols]


def classify(method, sch, span, inferred):
    """Evidence kind per week, vectorised plot_province_series.kind()."""
    m = np.asarray(method, dtype=object)
    is_inf = np.isin(m, inferred)
    is_fourier = np.array([s.startswith("fourier") for s in m], dtype=bool)
    spread = np.where(span > LONG_DAYS, SPL, SPR)
    return np.where(is_inf, INF, np.where(is_fourier, spread, np.where(sch == 0, ZERO, OBS)))


def weekly_frame(d, inferred, label, last_monday):
    """Parsed columns of one weekly file: month index, kind, cases, week start,
    and the mask of rows kept (weeks whose Thursday is in 1970 or later). Fails
    on malformed rows rather than dropping them. last_monday: the Monday of the
    current week (numpy datetime64[D]); a later week is an error."""
    n = len(d)
    if n == 0:
        return (np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros(0),
                np.zeros(0, "datetime64[D]"), np.zeros(0, bool))
    try:
        ws = d["week_start"].to_numpy().astype("datetime64[D]")
    except ValueError as e:
        raise ExportError(f"{label}: unparseable week_start ({e})")
    if np.isnat(ws).any():
        raise ExportError(f"{label}: blank week_start")
    day = ws.astype(np.int64)
    if np.any((day - 4) % 7 != 0):           # 1970-01-05 (day 4) was a Monday
        bad = d["week_start"][(day - 4) % 7 != 0].iloc[0]
        raise ExportError(f"{label}: week_start {bad} is not a Monday")
    late = ws > last_monday
    if late.any():
        raise ExportError(f"{label}: week {ws[late].max()} starts after the current week")
    method = d["disaggregation_method"].str.strip().to_numpy()
    is_inf = np.isin(method, inferred)
    known = is_inf | np.isin(method, KNOWN_METHODS) | np.array(
        [m.startswith("fourier") for m in method], dtype=bool)
    if not known.all():
        first = int(np.flatnonzero(~known)[0])
        raise ExportError(f"{label}: {int((~known).sum())} rows with an unknown "
                          f"disaggregation_method (first: {method[first]!r}, week "
                          f"{d['week_start'].iloc[first]})")
    raw = d["sCh"].str.strip()
    blank = (raw == "").to_numpy()
    sch = pd.to_numeric(raw.mask(raw == ""), errors="coerce").to_numpy(dtype=float)
    nonnum = np.isnan(sch) & ~blank
    if nonnum.any():
        first = int(np.flatnonzero(nonnum)[0])
        raise ExportError(f"{label}: {int(nonnum.sum())} rows with a non-numeric sCh "
                          f"(first: {raw.iloc[first]!r}, week {d['week_start'].iloc[first]})")
    bad = blank & ~is_inf                         # a blank count only where it is read as missing
    if bad.any():
        raise ExportError(f"{label}: {int(bad.sum())} rows with a missing sCh "
                          f"(first: week {d['week_start'][bad].iloc[0]})")
    sch = np.where(blank, 0.0, sch)
    if not np.all(np.isfinite(sch)):
        raise ExportError(f"{label}: non-finite sCh")
    if np.any(sch < 0):
        raise ExportError(f"{label}: negative sCh")
    hidden = is_inf & (sch > 0)                   # cases on a row the tab reads as missing
    if hidden.any():
        first = int(np.flatnonzero(hidden)[0])
        raise ExportError(f"{label}: {int(hidden.sum())} {method[first]} rows with cases "
                          f"(first: week {d['week_start'].iloc[first]}, sCh {raw.iloc[first]}); "
                          f"these rows are read as missing")
    if "source_span_days" in d:
        raw = d["source_span_days"]
        span = pd.to_numeric(raw.replace("", "0"), errors="coerce")
        if span.isna().any():
            raise ExportError(f"{label}: non-numeric source_span_days "
                              f"(first: {raw[span.isna()].iloc[0]!r})")
        span = span.to_numpy(dtype=float)
    else:
        span = np.zeros(n)
    kind = classify(method, sch, span, inferred)
    month = (ws + np.timedelta64(3, "D")).astype("datetime64[M]").astype(np.int64)  # Thursday
    keep = month >= 0
    return month[keep], kind[keep], sch[keep], ws[keep], keep


def weekly_deaths(d, keep, kind, sch, ws, label):
    """Deaths of the kept weeks of one weekly file: (value, has a deaths
    figure). A blank deaths value is no figure, except in a week with no cases,
    whose figure is zero; a week read as missing has none. Fails on a value that
    is not a number, negative or infinite (in any row), and on deaths in a week
    read as missing."""
    if len(d) == 0:
        return np.zeros(0), np.zeros(0, bool)
    raw = d["deaths"].str.strip()
    blank = (raw == "").to_numpy()
    val = pd.to_numeric(raw.mask(raw == ""), errors="coerce").to_numpy(dtype=float)
    nonnum = np.isnan(val) & ~blank
    if nonnum.any():
        first = int(np.flatnonzero(nonnum)[0])
        raise ExportError(f"{label}: {int(nonnum.sum())} rows with a non-numeric deaths value "
                          f"(first: {raw.iloc[first]!r}, week {d['week_start'].iloc[first]})")
    val = np.where(blank, 0.0, val)
    if not np.all(np.isfinite(val)):
        raise ExportError(f"{label}: non-finite deaths")
    if np.any(val < 0):
        raise ExportError(f"{label}: negative deaths")
    val, blank = val[keep], blank[keep]
    hidden = (kind == INF) & (val > 0)            # deaths on a row the tab reads as missing
    if hidden.any():
        first = int(np.flatnonzero(hidden)[0])
        raise ExportError(f"{label}: {int(hidden.sum())} rows read as missing carry deaths "
                          f"(first: week {ws[first]}, deaths {val[first]:g})")
    has = (kind != INF) & (~blank | (sch == 0))
    return val, has


def deaths_kind(kind, dval, dhas):
    """Evidence kind of each week's deaths: read as missing (5) where its cases
    are; 6 where the week has no deaths figure; spread (2, 3) where its cases
    were spread; otherwise reported (1) or zero (4) by the deaths value."""
    spread = (kind == SPR) | (kind == SPL)
    return np.where(kind == INF, INF, np.where(~dhas, DNR,
                    np.where(spread, kind, np.where(dval > 0, OBS, ZERO))))


def aggregate(uidx, month, kind, sch, n_units, nm):
    """Per (unit, month): case sums by kind, total cases, and the month code."""
    key = uidx * nm + month
    size = n_units * nm
    sums = np.zeros((4, size))
    counts = np.zeros((6, size), dtype=np.int64)
    for k in (OBS, SPR, SPL):
        m = kind == k
        sums[k] = np.bincount(key[m], weights=sch[m], minlength=size)
    for k in (OBS, SPR, SPL, ZERO, INF):
        counts[k] = np.bincount(key[kind == k], minlength=size)
    sums = sums.reshape(4, n_units, nm)
    counts = counts.reshape(6, n_units, nm)
    tot = sums[OBS] + sums[SPR] + sums[SPL]
    # code: dominant kind by cases; else by week count (ties to the first listed)
    by_cases = np.argmax(np.stack([sums[OBS], sums[SPR], sums[SPL]]), axis=0) + 1
    by_weeks = np.argmax(np.stack([counts[SPR], counts[SPL], counts[ZERO]]), axis=0) + 2
    has = (counts[OBS] + counts[SPR] + counts[SPL] + counts[ZERO]) > 0
    code = np.where(tot > 0, by_cases, np.where(has, by_weeks, np.where(counts[INF] > 0, INF, 0)))
    return sums, tot, code.astype(np.int64)


def aggregate_deaths(uidx, month, dkind, dval, sch, n_units, nm):
    """Per (unit, month) deaths, as aggregate() gives cases: sums by kind,
    total and month code, the code 6 (not reported) where the month has cases
    and none of its weeks with cases reports deaths. Also the cases in weeks
    with a deaths figure (cw) and in weeks without one (nr)."""
    sums, tot, code = aggregate(uidx, month, dkind, dval, n_units, nm)
    key = uidx * nm + month
    size = n_units * nm
    fig = (dkind >= OBS) & (dkind <= ZERO)
    cw = np.bincount(key[fig], weights=sch[fig], minlength=size).reshape(n_units, nm)
    gap = dkind == DNR
    nr = np.bincount(key[gap], weights=sch[gap], minlength=size).reshape(n_units, nm)
    code = np.where((nr > 0) & (cw == 0) & (tot == 0), DNR, code)
    return {"sums": sums, "tot": tot, "code": code, "cw": cw, "nr": nr}


def deaths_at(dd, i):
    """One unit's slice of aggregate_deaths()."""
    return {"sums": dd["sums"][:, i], "tot": dd["tot"][i], "code": dd["code"][i],
            "cw": dd["cw"][i], "nr": dd["nr"][i]}


def runs(codes):
    """[start, length, code, ...] for the non-zero runs of a month-code vector."""
    out = []
    n = len(codes)
    if not n:
        return out
    change = np.flatnonzero(np.diff(codes)) + 1
    starts = np.concatenate(([0], change))
    ends = np.concatenate((change, [n]))
    for s, e in zip(starts, ends):
        c = int(codes[s])
        if c:
            out += [int(s), int(e - s), c]
    return out


def sparse(values):
    """[month, value, ...] for the months with cases, values rounded by rnd()."""
    out = []
    for i in np.flatnonzero(values > 0):
        out += [int(i), rnd(values[i])]
    return out


def unit_json(code, sums, tot, pos_weeks, obs_weeks, name="", ucode="", parent="", deaths=None):
    u = {}
    for key, value in (("n", name), ("c", ucode), ("p", parent)):
        if value:
            u[key] = value
    u["t"] = rnd(tot.sum())
    u["pw"] = int(pos_weeks)
    u["ow"] = int(obs_weeks)
    has = np.flatnonzero((code >= 1) & (code <= 4))
    pos = np.flatnonzero(tot > 0)
    if len(has):
        u["f"], u["l"] = int(has[0]), int(has[-1])
    if len(pos):
        u["fp"], u["lp"] = int(pos[0]), int(pos[-1])
    r = runs(code)
    if r:
        u["r"] = r
    for key, k in (("o", OBS), ("s", SPR), ("x", SPL)):
        sp = sparse(sums[k])
        if sp:
            u[key] = sp
    if deaths is not None and len(has):
        dc = deaths["code"]
        u["td"] = rnd(deaths["tot"].sum())
        u["tc"] = rnd(deaths["cw"].sum())
        if not np.array_equal(dc, code):
            u["dr"] = runs(dc)
        for key, k in (("do", OBS), ("ds", SPR), ("dx", SPL)):
            sp = sparse(deaths["sums"][k])
            if sp:
                u[key] = sp
        sp = sparse(np.where((dc >= OBS) & (dc <= ZERO), deaths["nr"], 0.0))
        if sp:
            u["nr"] = sp
    return u


def positive_week_counts(uidx, kind, sch, n_units):
    pos = (sch > 0) & np.isin(kind, (OBS, SPR, SPL))
    pw = np.bincount(uidx[pos], minlength=n_units)
    ow = np.bincount(uidx[pos & (kind == OBS)], minlength=n_units)
    return pw, ow


def check_totals(label, sch, kind, tot):
    expect = float(sch[np.isin(kind, (OBS, SPR, SPL))].sum())
    got = float(tot.sum())
    if abs(expect - got) > 1e-6 * max(1.0, expect):
        raise ExportError(f"{label}: monthly total {got} != weekly total {expect}")


# ---------------------------------------------------------------------------
# per country
# ---------------------------------------------------------------------------

def national(path, iso, last_monday, max_month):
    d = read_weekly(path)
    label = f"{iso} national"
    month, kind, sch, ws, keep = weekly_frame(d, NATIONAL_INFERRED, label, last_monday)
    if len(np.unique(ws)) != len(ws):
        raise ExportError(f"{label}: duplicate weeks")
    dval, dhas = weekly_deaths(d, keep, kind, sch, ws, label)
    dkind = deaths_kind(kind, dval, dhas)
    uidx = np.zeros(len(month), dtype=np.int64)
    sums, tot, code = aggregate(uidx, month, kind, sch, 1, max_month)
    check_totals(label, sch, kind, tot)
    dd = aggregate_deaths(uidx, month, dkind, dval, sch, 1, max_month)
    check_totals(f"{label} deaths", dval, dkind, dd["tot"])
    pw, ow = positive_week_counts(uidx, kind, sch, 1)
    nat = unit_json(code[0], sums[:, 0], tot[0], pw[0], ow[0], deaths=deaths_at(dd, 0))
    last_week = ws.max() if len(ws) else None
    return nat, tot[0], code[0], deaths_at(dd, 0), last_week


def read_units(path, spec):
    """A unit list (reference/subnational/adm*_units.csv), checked for its columns."""
    ref = read_csv_strict(path)
    need = [c for c in UNIT_COLUMNS + (spec["name"], spec["code"], spec["parent"]) if c]
    missing = [c for c in need if c not in ref.columns]
    if missing:
        raise ExportError(f"{path}: missing column(s) {', '.join(missing)}")
    return ref


def level_units(ref, iso, spec):
    u = ref[ref.iso == iso]
    keys = list(zip(u[spec["parent"]] if spec["parent"] else [""] * len(u), u[spec["name"]]))
    return keys, dict(zip(keys, u[spec["code"]])), list(u.unit_type)


def subnational(path, iso, level, spec, ref, last_monday, max_month):
    """One country-level, or None for a stale district file (no districts listed)."""
    keys, codes, types = level_units(ref, iso, spec)
    label = f"{iso} {level}"
    if not keys:
        if level == "adm2":
            print(f"  WARNING {label}: no districts for {iso} in {spec['units']}; "
                  f"{path.name} is stale and is not exported", file=sys.stderr)
            return None
        raise ExportError(f"{label}: no units for {iso} in {spec['units']}")
    d = read_weekly(path, spec["name"], spec["parent"], span=True)
    month, kind, sch, ws, keep = weekly_frame(d, UNIT_INFERRED, label, last_monday)
    names = d[spec["name"]].to_numpy()[keep]
    parents = d[spec["parent"]].to_numpy()[keep] if spec["parent"] else np.full(len(names), "")
    data_keys = list(zip(parents, names))
    unlisted = sorted(set(data_keys) - set(keys))
    if unlisted:
        raise ExportError(f"{label}: {len(unlisted)} unit(s) in {path.name} are not in "
                          f"{spec['units']}, e.g. {unlisted[:3]}")
    all_keys = sorted(set(keys))
    index = {k: i for i, k in enumerate(all_keys)}
    uidx = np.fromiter((index[k] for k in data_keys), dtype=np.int64, count=len(data_keys))
    if len(uidx):                                  # one row per unit-week
        uk = uidx * 1_000_000 + ws.astype(np.int64)
        if len(np.unique(uk)) != len(uk):
            raise ExportError(f"{label}: duplicate unit-weeks")
    n = len(all_keys)
    dval, dhas = weekly_deaths(d, keep, kind, sch, ws, label)
    dkind = deaths_kind(kind, dval, dhas)
    sums, tot, code = aggregate(uidx, month, kind, sch, n, max_month)
    check_totals(label, sch, kind, tot)
    dd = aggregate_deaths(uidx, month, dkind, dval, sch, n, max_month)
    check_totals(f"{label} deaths", dval, dkind, dd["tot"])
    pw, ow = positive_week_counts(uidx, kind, sch, n)
    units = [unit_json(code[i], sums[:, i], tot[i], pw[i], ow[i], name=name,
                       ucode=codes.get((parent, name), ""), parent=parent,
                       deaths=deaths_at(dd, i))
             for i, (parent, name) in enumerate(all_keys)]
    last_week = ws.max() if len(ws) else None
    return units, sums, tot, code, dd, noun_for(types, level, label), last_week


def cover_pct(part, whole):
    """part as a whole percentage of whole, 0 and 100 only when exact; None
    when whole is 0."""
    if not whole > 0:
        return None
    if part >= whole:
        return 100
    return min(99, max(1, int(round(100 * part / whole)))) if part > 0 else 0


def year_table(nat_tot, nat_code, sums, tot, code, n_years, cover=None):
    """Per-year coverage of a level against the national series. cover, for
    deaths: per month, (the units' cases, those in weeks with a deaths figure,
    the national cases, those in weeks with a deaths figure). A side whose cases
    in a year have no deaths figure then has no deaths data that year, and each
    year gets the two shares of cases with a figure (see "yd" above)."""
    out = []
    for y in range(n_years):
        sl = slice(12 * y, 12 * y + 12)
        has_unit = ((code[:, sl] >= 1) & (code[:, sl] <= 4)).any(axis=1)
        if not has_unit.any():
            out.append(0)
            continue
        usum = float(tot[:, sl].sum())
        obs = float(sums[OBS][:, sl].sum())
        nsum = float(nat_tot[sl].sum())
        nhas = int(((nat_code[sl] >= 1) & (nat_code[sl] <= 4)).any())
        if cover is not None:
            uc, ucw, nc, ncw = (float(a[..., sl].sum()) for a in cover)
            if uc > 0 and ucw == 0 and usum == 0:     # unit cases, none with a deaths figure
                out.append(0)
                continue
            if nc > 0 and ncw == 0 and nsum == 0:     # the same, nationally
                nhas = 0
        pct = None
        if not nhas:
            c = NO_NATIONAL
        elif nsum > 0:
            pct = pct_value(100 * usum / nsum)
            c = band(pct)
        else:
            c = 2 if usum > 0 else 1
        obs_pct = int(round(100 * obs / usum)) if usum > 0 else None
        row = [c, pct, rnd(usum), rnd(nsum) if nhas else None, int(has_unit.sum()), obs_pct, nhas]
        if cover is not None:
            row += [cover_pct(ucw, uc), cover_pct(ncw, nc) if nhas else None]
        out.append(row)
    return out


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def write_atomic(path, text):
    """Write only if the content changed; atomically (no half-written file is
    ever served)."""
    data = text.encode("utf-8")
    if path.exists() and path.read_bytes() == data:
        return False
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return True


def remove_local_only(out_dir, local_only):
    for iso in local_only:
        for p in out_dir.glob(f"{iso}_adm2*"):
            p.unlink()
            print(f"  removed local-only export {p}")


def current_week(today):
    """(Monday of today's week as datetime64[D], exclusive month bound): the
    bound is the month after the one holding that week's Thursday."""
    monday = today - timedelta(days=today.weekday())
    thursday = monday + timedelta(days=3)
    return np.datetime64(monday.isoformat(), "D"), (thursday.year - Y0) * 12 + thursday.month


# ---------------------------------------------------------------------------

def export(isos=None, local_only=LOCAL_ONLY, data_root=DATA, ref_dir=REF, fig_root=FIG,
           out_dir=OUT, names=None, today=None):
    isos = scope.mosaic_isos() if isos is None else list(isos)
    if not isos:
        raise ExportError("no countries to export")
    leaked = sorted(set(isos) & set(scope.pilot_isos()))
    if leaked:
        raise ExportError(f"pilot countries are never exported to the dashboard: {leaked}")
    names = names or {iso: scope.country_name(iso) for iso in isos}
    last_monday, max_month = current_week(today or date.today())
    out_dir.mkdir(parents=True, exist_ok=True)
    remove_local_only(out_dir, local_only)
    digest, hashes = inputs_digest(isos, local_only, data_root, ref_dir, fig_root)
    refs = {lv: read_units(ref_dir / spec["units"], spec) for lv, spec in LEVELS.items()}

    results, last_weeks, written = {}, [], set()
    for iso in isos:
        nat_path = data_root / iso / NATIONAL_CSV.format(iso=iso)
        if not nat_path.is_file():
            raise ExportError(f"{iso}: missing {nat_path}"
                              + (" (not a file)" if nat_path.exists() else ""))
        nat, nat_tot, nat_code, nat_d, lw = national(nat_path, iso, last_monday, max_month)
        if lw is not None:
            last_weeks.append(lw)
        results[iso] = {"name": names.get(iso, iso), "nat": (nat, nat_tot, nat_code, nat_d),
                        "ncsv": short_hash(hashes, nat_path)}
        for level, spec in LEVELS.items():
            if level == "adm2" and iso in local_only:
                results[iso][level] = "local_only"
                continue
            path = data_root / iso / spec["csv"].format(iso=iso)
            if path.exists() and not path.is_file():
                raise ExportError(f"{iso}: {path} is not a file")
            if not path.is_file():
                if level == "adm2":
                    results[iso][level] = None
                    continue
                raise ExportError(f"{iso}: missing {path}")
            res = subnational(path, iso, level, spec, refs[level], last_monday, max_month)
            if res is None:
                results[iso][level] = None
                continue
            units, sums, tot, code, dd, noun, lw = res
            if lw is not None:
                last_weeks.append(lw)
            results[iso][level] = {"units": units, "sums": sums, "tot": tot, "code": code,
                                   "deaths": dd, "noun": noun, "path": path}

    if not last_weeks:
        raise ExportError("no weekly data at all")
    last_week = max(last_weeks)
    nm = int((last_week + np.timedelta64(3, "D")).astype("datetime64[M]").astype(np.int64)) + 1
    n_years = (nm - 1) // 12 + 1
    data_through = str(last_week + np.timedelta64(6, "D"))

    index = {"schema": SCHEMA, "start": f"{Y0}-01", "nm": nm, "y0": Y0,
             "data_through": data_through, "long_days": LONG_DAYS, "inputs": digest,
             "countries": {}}
    n_written = 0
    for iso in isos:
        r = results[iso]
        nat, nat_tot, nat_code, nat_d = r["nat"]
        entry = {"name": r["name"], "ncsv": r["ncsv"]}
        adm1 = r["adm1"]
        for level, spec in LEVELS.items():
            lv = r[level]
            if lv == "local_only":
                entry[level] = {"local_only": True}
                continue
            if lv is None:
                entry[level] = None
                continue
            fname = f"{iso}_{level}.json"
            doc = {"schema": SCHEMA, "iso": iso, "level": level, "start": f"{Y0}-01", "nm": nm,
                   "noun": lv["noun"]}
            if level == "adm2":
                doc["pnoun"] = adm1["noun"]
            doc.update({"nat": nat, "units": lv["units"]})
            n_written += write_atomic(out_dir / fname, dumps(doc))
            written.add(fname)
            units = lv["units"]
            e = {
                "file": fname,
                "units": len(units),
                "data": sum(1 for u in units if "f" in u),
                "pos": sum(1 for u in units if "fp" in u),
                "cases": rnd(float(lv["tot"].sum())),
                "noun": lv["noun"],
            }
            if level == "adm2":
                e["pnoun"] = adm1["noun"]
            e.update({
                "png": short_hash(hashes, fig_root / spec["png"].format(iso=iso)),
                "csv": short_hash(hashes, lv["path"]),
                "y": year_table(nat_tot, nat_code, lv["sums"], lv["tot"], lv["code"], n_years),
                "yd": year_table(nat_d["tot"], nat_d["code"], lv["deaths"]["sums"],
                                 lv["deaths"]["tot"], lv["deaths"]["code"], n_years,
                                 cover=(lv["tot"], lv["deaths"]["cw"], nat_tot, nat_d["cw"])),
            })
            entry[level] = e
        index["countries"][iso] = entry

    n_written += write_atomic(out_dir / "index.json", dumps(index))
    keep = written | {"index.json"}
    stale = [p for p in out_dir.iterdir()
             if p.is_file() and ((p.suffix == ".json" and p.name not in keep)
                                 or p.name.endswith(".json.tmp"))]
    for p in stale:
        p.unlink()
    remove_local_only(out_dir, local_only)
    return {"index": index, "written": n_written, "files": len(keep),
            "removed": sorted(p.name for p in stale)}


def check(out_dir=OUT):
    """None if dashboard/subnational/index.json is current, else the reason."""
    p = out_dir / "index.json"
    if not p.exists():
        return f"{p} is missing"
    try:
        idx = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:            # UnicodeDecodeError is a ValueError
        return f"{p} does not parse: {e}"
    if not isinstance(idx, dict):
        return f"{p} is not a JSON object"
    try:
        digest, _ = inputs_digest()
    except ExportError as e:
        return f"cannot compute the input digest: {e}"
    if idx.get("inputs") != digest:
        return (f"stale: built from inputs {idx.get('inputs')}, current inputs {digest} "
                f"(run python py/export_subnational_dashboard.py)")
    return None


def month_text(m):
    return f"{Y0 + m // 12}-{m % 12 + 1:02d}"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if the export is missing or stale")
    args = ap.parse_args()
    if args.check:
        reason = check()
        print(reason or "subnational export is current")
        return 1 if reason else 0
    try:
        res = export()
    except ExportError as e:
        print(f"❌ subnational export failed: {e}", file=sys.stderr)
        return 1
    idx = res["index"]
    lv = [c.get(k) for c in idx["countries"].values() for k in LEVELS]
    n_levels = sum(1 for x in lv if isinstance(x, dict) and "file" in x)
    size = sum(p.stat().st_size for p in OUT.glob("*.json"))
    removed = f", removed {', '.join(res['removed'])}" if res["removed"] else ""
    print(f"✅ subnational export: {len(idx['countries'])} countries, {n_levels} country-levels, "
          f"months {month_text(0)} to {month_text(idx['nm'] - 1)}, data through "
          f"{idx['data_through']}; {size / 1e6:.1f} MB in {OUT.relative_to(ROOT)}/ "
          f"({res['written']} file(s) changed{removed})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
