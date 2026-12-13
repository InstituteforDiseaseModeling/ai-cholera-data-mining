#!/usr/bin/env python3
"""
Build national-level weekly cholera time series for all 40 MOSAIC countries.

Method:
  - National rows only: Location is one of scope.national_codes(ISO) - AFR::{ISO};
    Somalia also EMR::SOM (JHU files it under WHO EMRO)
  - Seasonal template: Fourier K selected per country by BIC (K=1..floor(n_yrs/3))
      fitted to case-weighted mean of year-normalised weekly fractions
      * Built from national-level weekly observations only (sub-national used as fallback)
      * Regional pooled fallback for countries with < MIN_YEARS outbreak-years of weekly data
  - Disaggregation rules:
      * sCh == 0 over any interval  → zero-fill every covered ISO week
      * sCh  > 0, already weekly    → direct assignment
      * sCh  > 0, non-weekly        → Fourier template slice + renormalise
  - Evidence before provenance: observed weeks (any source) > aggregates by
    span, finest first, distributing only their residual > inferred zeros.
    Source priority WHO > JHU > AI only breaks ties (see process_country)
  - Sub-weekly rows (daily feeds, 24-hour bulletins) are summed per ISO week

Outputs per country:
  data/{ISO}/cholera_weekly_{ISO}.csv
  figures/dashboard/timeseries/cholera_timeseries_{ISO}.png
"""

import csv
import json
import math
import re
import warnings
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import matplotlib.ticker as mticker
import matplotlib.patches as mpatches
from pathlib import Path
from datetime import date, timedelta
from collections import defaultdict
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scope  # noqa: E402  (per-country prefixes, pilot settings)

# ---------------------------------------------------------------------------
# Paths & constants
# ---------------------------------------------------------------------------

BASE_DIR   = Path(__file__).parent.parent
DATA_DIR   = BASE_DIR / "data"
REF_DIR    = BASE_DIR / "reference"
FIG_DIR    = BASE_DIR / "figures" / "dashboard" / "timeseries"   # created when a plot is saved

# Source colours — matches dashboard heatmap legend
COLORS = {
    "JHU": "#0167af",
    "WHO": "#E74C3C",
    "AI":  "#2ECC71",
}
SOURCE_PRIORITY = {"WHO": 3, "JHU": 2, "AI": 1}

MIN_YEARS = 3   # minimum outbreak-years of weekly data for country-specific template
K_MAX     = 8   # maximum harmonics considered during BIC selection

# All time series start from this date regardless of when source data begins.
SERIES_START = date(1970, 1, 1)
# Upper clip: never emit weeks beyond the current date. Observed surveillance data
# cannot exist for the future; this guards against source rows with future/typo/
# aspirational TR dates (e.g. multi-year "elimination strategy" targets) leaking
# future observed/zero/fourier weeks into the series.
SERIES_END = date.today()
# Confidence ceiling for inferred_zero (explicit 0 without a source-documented absence,
# incl. JHU annual zeros), so an inferred zero never outranks assumed_zero's 0.5 by
# much, whatever the source row states. documented_zero keeps its row's own weight,
# which is NOT guaranteed higher (7,279 of 21,074 documented_zero weeks were below
# 0.8 in 2026-12, 43 below 0.5).
INFERRED_ZERO_MAX = 0.6

# Aggregate-row skip threshold: if this fraction of weeks in a non-weekly row's
# span are already covered by JHU observed weekly data, skip the aggregate row
# entirely. Weekly data and annual summaries in JHU come from different reporting
# streams and cannot be reliably reconciled by subtraction; when weekly coverage
# is sufficient, the aggregate row adds noise rather than signal.
COVERAGE_THRESHOLD = 0.50

# Presence rows (data/{ISO}/cholera_presence_ai.csv: cholera confirmed, count
# unknown). A national row always vetoes inferred and assumed zeros in its span. A
# sub-national row does too (cholera in a province is cholera in the country) when
# it spans at most this many days; longer sub-national rows are period summaries
# (TGO district incidence maps 2006-2017, "occasional cases in Luanda 1996-2006")
# that do not place cases in any given week. None = every sub-national row.
PRESENCE_SUBNATIONAL_MAX_DAYS = 366
PRESENCE_COLS = ["iso_code", "year", "iso_week", "week_start", "week_end", "sCh",
                 "disaggregation_method", "source", "presence_rows", "presence_Location",
                 "presence_TL", "presence_TR", "presence_source_index", "presence_source"]

# Gap-filling: weeks with no source data between existing observations are labelled
# assumed_zero only for periods this many weeks before the most recent observation.
# Weeks more recent than this are left as NA (could be delayed reporting).
ASSUMED_ZERO_LAG_WEEKS = 52

# ---------------------------------------------------------------------------
# Date / ISO-week utilities
# ---------------------------------------------------------------------------

def parse_date(s):
    """ISO date, or None when blank or unreadable (callers report the row)."""
    if not s:
        return None
    try:
        return date.fromisoformat(s.strip())
    except ValueError:
        return None


def _number(v):
    """Finite non-negative float of a CSV cell; None when blank; ValueError otherwise."""
    v = (v or "").strip()
    if not v:
        return None
    x = float(v)
    if not math.isfinite(x) or x < 0:
        raise ValueError(v)
    return x


def _bad_row(iso, f, row, problem, action):
    print(f"  {iso}: {f.parent.name}/{f.name} Index {row.get('Index', '?')}: {problem} - {action}")

def week_monday(d):
    """Return the Monday of the ISO week containing d."""
    return d - timedelta(days=d.weekday())

def weeks_in_range(tl, tr):
    """
    Return list of (iso_year, iso_week) tuples whose Monday falls within [tl, tr].
    Starts from the Monday of the week containing tl.
    """
    result = []
    monday = week_monday(tl)
    while monday <= tr:
        result.append(monday.isocalendar()[:2])
        monday += timedelta(weeks=1)
    return result

def isoweek_bounds(year, week):
    """Return (monday, sunday) for an ISO (year, week)."""
    # ISO week 1 contains Jan 4
    jan4   = date(year, 1, 4)
    w1_mon = jan4 - timedelta(days=jan4.weekday())
    monday = w1_mon + timedelta(weeks=week - 1)
    return monday, monday + timedelta(days=6)

# ---------------------------------------------------------------------------
# Fourier template — BIC-selected K
# ---------------------------------------------------------------------------

def _fourier_design(k):
    """Design matrix for K-harmonic Fourier series over 52 weeks."""
    weeks = np.arange(1, 53, dtype=float)
    cols  = [np.ones(52)]
    for i in range(1, k + 1):
        cols.append(np.cos(2 * np.pi * i * weeks / 52))
        cols.append(np.sin(2 * np.pi * i * weeks / 52))
    return np.column_stack(cols)   # shape (52, 2k+1)


def _fit_one_k(median_fracs, k):
    """Fit a single K, return (fitted_52, bic)."""
    n = 52
    X = _fourier_design(k)
    p = X.shape[1]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        coeffs, _, _, _ = np.linalg.lstsq(X, median_fracs, rcond=None)
    fitted = X @ coeffs
    rss    = float(np.sum((median_fracs - fitted) ** 2))
    sigma2 = rss / n
    ll     = (-0.5 * n * np.log(2 * np.pi * sigma2) - rss / (2 * sigma2)
              if sigma2 > 0 else 0.0)
    bic    = p * np.log(n) - 2 * ll
    return fitted, bic


def fit_fourier_bic(median_fracs, k_max=K_MAX):
    """
    Fit K=1..k_max Fourier series, select by BIC.
    Returns (normalised_weights_52, best_k).
    """
    best_k, best_bic, best_fitted = 1, np.inf, None
    for k in range(1, k_max + 1):
        fitted, bic = _fit_one_k(median_fracs, k)
        if bic < best_bic:
            best_bic, best_k, best_fitted = bic, k, fitted
    fitted_pos = np.maximum(best_fitted, 0.0)
    total = fitted_pos.sum()
    weights = fitted_pos / total if total > 0 else np.full(52, 1 / 52)
    return weights, best_k


def build_template_from_data(data_rows):
    """
    data_rows: list of (tl, tr, sch) tuples — sCh > 0, weekly only.
    Returns (template_52, valid_years, best_k).

    Fixes applied vs naive approach:
      - Week 53 folded into week 52 (prevents silent denominator inflation)
      - Case-weighted mean replaces unweighted median (sparse years no longer
        dominate when their fractions are atypical)
      - K_MAX capped at floor(valid_years / 3) to prevent overfitting when
        only a few outbreak-years of data are available
    """
    cases_by_year_week = defaultdict(float)
    for tl, tr, sch in data_rows:
        if (tr - tl).days <= 7 and sch > 0:
            # midpoint week, as in Tier 1 and _sum_subweekly (a Sunday-Saturday
            # reporting week belongs to the ISO week holding most of its days)
            y, w = (tl + (tr - tl) / 2).isocalendar()[:2]
            w = min(w, 52)          # fold week 53 into week 52
            cases_by_year_week[(y, w)] += sch

    if not cases_by_year_week:
        return np.full(52, 1 / 52), 0, 1

    by_year = defaultdict(dict)
    for (y, w), c in cases_by_year_week.items():
        by_year[y][w] = c

    # Store (fraction, year_total) so we can compute a case-weighted mean
    fracs_by_week = defaultdict(list)   # week → [(frac, ytot), ...]
    valid_years   = 0
    for y, wk_cases in by_year.items():
        ytot = sum(wk_cases.values())
        if ytot == 0:
            continue
        valid_years += 1
        for w, c in wk_cases.items():
            fracs_by_week[w].append((c / ytot, ytot))

    # Case-weighted mean: years with more cases exert proportionally more influence
    weighted_fracs = np.zeros(52)
    for w in range(1, 53):
        entries = fracs_by_week.get(w, [])
        if entries:
            fracs = np.array([f for f, _ in entries])
            wts   = np.array([wt for _, wt in entries])
            weighted_fracs[w - 1] = float(np.average(fracs, weights=wts))

    # Cap K at floor(valid_years / 3) to prevent overfitting on sparse data
    k_cap = max(1, valid_years // 3)
    weights, best_k = fit_fourier_bic(weighted_fracs, k_max=min(K_MAX, k_cap))
    return weights, valid_years, best_k


def load_all_weekly_rows(iso, data_dir, national_only=False):
    """
    Load weekly (≤7 day) non-zero rows from JHU + WHO for template building.
    national_only=True: restrict to the national code(s) (avoids sub-national bias).
    national_only=False: include all geographic levels (used for regional/continental pools).
    """
    national = set(scope.national_codes(iso))
    rows = []
    for src in ("jhu", "who"):
        f = data_dir / f"cholera_data_{src}.csv"
        if not f.exists():
            continue
        with open(f, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                loc = row.get("Location", "").strip()
                # Another country's row filed here (ZAF JHU #55 is Zimbabwe's
                # 2008 outbreak) must not shape this country's template or the
                # regional pools.
                if not scope.location_belongs(loc, iso):
                    continue
                if national_only and loc not in national:
                    continue
                tl = parse_date(row.get("TL", ""))
                tr = parse_date(row.get("TR", ""))
                if not tl or not tr:
                    continue
                try:
                    sch = float(row.get("sCh", "") or 0)
                except ValueError:
                    continue
                rows.append((tl, tr, sch))
    return rows


def build_all_templates(country_map):
    """
    Build BIC-selected Fourier templates for all MOSAIC countries.
    Falls back to regional pooled template for countries with < MIN_YEARS.
    Returns dict: {iso: (template_52, method_str)}
      method_str encodes both scope and K, e.g. "country_k4", "regional_West Africa_k3"
    """
    # Per-country templates — national rows preferred; sub-national as fallback
    per_country = {}
    for iso in sorted(country_map):
        # Only countries in the African template pool share regional and
        # continental templates (reference/pipeline_countries.json). Pilot
        # countries are never in country_map and are added at the end.
        if scope.settings(iso)["template_pool"] != "africa":
            continue
        d = DATA_DIR / iso
        if not d.is_dir():
            continue
        rows = load_all_weekly_rows(iso, d, national_only=True)
        tmpl, n_yrs, k = build_template_from_data(rows)
        if n_yrs < MIN_YEARS:
            # Not enough national-only data; include sub-national rows as fallback
            rows = load_all_weekly_rows(iso, d, national_only=False)
            tmpl, n_yrs, k = build_template_from_data(rows)
        per_country[iso] = (tmpl, n_yrs, k, country_map[iso].get("subregion", "Africa"))

    # Regional pooled templates (for fallback)
    regional_rows = defaultdict(list)
    for iso, (_, n_yrs, _k, subregion) in per_country.items():
        if n_yrs >= MIN_YEARS:
            regional_rows[subregion].extend(
                load_all_weekly_rows(iso, DATA_DIR / iso)
            )

    regional_templates = {}
    for subregion, rows in regional_rows.items():
        tmpl, _, k = build_template_from_data(rows)
        regional_templates[subregion] = (tmpl, k)

    # Continental fallback
    all_rows = []
    for iso in per_country:
        all_rows.extend(load_all_weekly_rows(iso, DATA_DIR / iso))
    continental, _, k_cont = build_template_from_data(all_rows)

    # Assign final templates
    templates = {}
    for iso, (tmpl, n_yrs, k, subregion) in per_country.items():
        if n_yrs >= MIN_YEARS:
            templates[iso] = (tmpl, f"country_k{k}")
        elif subregion in regional_templates:
            reg_tmpl, reg_k = regional_templates[subregion]
            templates[iso] = (reg_tmpl, f"regional_{subregion}_k{reg_k}")
        else:
            templates[iso] = (continental, f"continental_k{k_cont}")

    # Pilot countries with template_pool "none" get no seasonal template: their
    # multi-week totals are written undistributed (process_country_typed).
    for iso in scope.pilot_isos():
        if (DATA_DIR / iso).is_dir() and scope.settings(iso)["template_pool"] == "none":
            templates[iso] = (None, "undistributed")

    return templates

# ---------------------------------------------------------------------------
# Per-country national weekly series
# ---------------------------------------------------------------------------

def load_national_rows(iso, src, data_dir):
    """
    Load all rows whose Location is the country's national code exactly, for
    each prefix it accepts (AFR::{iso} for the 40; SEAR::NPL for the pilot).
    Returns list of dicts with keys: tl, tr, sch, deaths, confidence, source_db.
    """
    national = set(scope.national_codes(iso))
    rows = []
    f = data_dir / f"cholera_data_{src}.csv"
    if not f.exists():
        return rows
    with open(f, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row.get("Location", "").strip() not in national:
                continue
            tl = parse_date(row.get("TL", ""))
            tr = parse_date(row.get("TR", ""))
            if not tl or not tr or tr < tl:
                _bad_row(iso, f, row, f"dates {row.get('TL')!r}..{row.get('TR')!r}", "row skipped")
                continue
            # Distinguish a blank sCh (no count reported → no information) from an
            # explicit 0 (a reported/documented zero). A blank must NOT be treated
            # as a zero observation.
            try:
                sch = _number(row.get("sCh"))
            except ValueError:
                _bad_row(iso, f, row, f"sCh {row.get('sCh')!r}", "row skipped")
                continue
            has_count = sch is not None
            sch = sch if has_count else 0.0
            deaths_raw = (row.get("deaths") or "").strip()
            try:
                deaths = _number(deaths_raw)
            except ValueError:
                _bad_row(iso, f, row, f"deaths {deaths_raw!r}", "deaths unknown")
                deaths = None
            # Deaths above cases is impossible (6 JHU COD weekly rows in 2015-16,
            # e.g. 148 cases / 495 deaths - likely cumulative deaths). Treat the
            # deaths as missing rather than propagate them; the source is untouched.
            if deaths is not None and has_count and deaths > sch:
                deaths = None
            try:
                conf = _number(row.get("confidence_weight"))
            except ValueError:
                conf = None
            if conf is None or not 0 < conf <= 1:
                _bad_row(iso, f, row, f"confidence_weight {row.get('confidence_weight')!r}",
                         "row skipped")
                continue
            # Evidence type for zero-rows, parsed from processing_notes. Only a
            # source-confirmed absence may be labelled documented_zero.
            #
            # Read the row's OWN canonical label — the first "Evidence type: X"
            # sentence, which add_observation.py's add-zero writes at insert
            # time — in preference to a bare substring scan. A bare scan reads
            # the whole note, including later agents' adjudication prose, so a
            # row saying "UPGRADE TO Documented_Absence REJECTED ... stays
            # Inferred_Absence" was being graded documented_zero: the exact
            # inverse of the adjudication. That silently discarded deliberate
            # absence grading (12 rows in TGO, 1 each in ERI and NER, all of
            # them over-claiming). Rows with no canonical token fall back to the
            # original substring behaviour.
            note = (row.get("processing_notes", "") or "").lower()
            _canon = re.search(r"evidence type:\s*([a-z_]+)", note)
            _tok = _canon.group(1) if _canon else note
            if   "documented_absence" in _tok: evidence = "documented"
            elif "inferred_absence"   in _tok: evidence = "inferred"
            elif "surveillance_gap"   in _tok: evidence = "gap"
            elif _canon:                       evidence = "none"
            elif "documented_absence" in note: evidence = "documented"
            elif "inferred_absence"   in note: evidence = "inferred"
            elif "surveillance_gap"   in note: evidence = "gap"
            else:                              evidence = "none"
            # JHU's flags, from the converter's own "Primary: X, Phantom: Y"
            # marker. An AI note quoting a JHU row's flags must not set them
            # (7 AI notes say "Phantom: True"; BWA #81 lost its documented zeros).
            jhu = re.search(r"primary: (true|false), phantom: (true|false)", note) \
                if src.startswith("jhu") else None
            try:
                cch = _number(row.get("cCh"))
            except ValueError:
                _bad_row(iso, f, row, f"cCh {row.get('cCh')!r}", "cCh unknown")
                cch = None
            rows.append({"tl": tl, "tr": tr, "sch": sch, "has_count": has_count,
                         "evidence": evidence, "deaths": deaths, "conf": conf,
                         "primary": not (jhu and jhu.group(1) == "false"),
                         "phantom": bool(jhu) and jhu.group(2) == "true",
                         # Used only by the pilot path (process_country_typed):
                         "cch": cch, "deaths_raw": deaths_raw,
                         "src_name": (row.get("source", "") or "").strip(),
                         "src_index": (row.get("source_index", "") or "").strip(),
                         "row_index": (row.get("Index", "") or "").strip(),
                         "location": row.get("Location", "").strip()})
    return rows


def _midpoint_week(r):
    """ISO (year, week) containing the midpoint of a row's [TL, TR] span."""
    return (r["tl"] + (r["tr"] - r["tl"]) / 2).isocalendar()[:2]


def _half_open_end(r):
    """End of [TL, TR] as a half-open interval, so TR = TL + 1 daily rows chain
    without overlapping."""
    return max(r["tr"], r["tl"] + timedelta(days=1))


def jhu_nonprimary_duplicate(r, jhu_primary):
    """
    True when r is a JHU "Primary: False" row that restates primary JHU rows.

    JHU flags the reports it did not select for a place and period as
    non-primary. Such a row is a duplicate when one primary JHU row covers at
    least half of it and
      - r is a multi-week total (span > 7 days), whatever the primary's span.
        A shorter non-primary total inside a longer primary one is a restatement
        of the same period, not finer evidence: ZAF's Jan-May 2002 row (28,000)
        inside the primary 2002 annual (10,004; NDoH 16,394) made 2002 28,994,
        and AGO's 2007-05-10..12-31 row carried the whole 2007 annual (18,422).
      - or r is weekly or shorter and the primary row is of comparable span
        (within 2x). A primary ANNUAL row does not make non-primary WEEKLY rows
        duplicates: they are the only weekly detail.
    """
    if r["source"] != "JHU" or r["primary"]:
        return False
    span = max(r["span"], 1)
    length = (_half_open_end(r) - r["tl"]).days
    for p in jhu_primary:
        overlap = (min(_half_open_end(p), _half_open_end(r)) - max(p["tl"], r["tl"])).days
        if overlap < 0.5 * length:
            continue
        p_span = max(p["span"], 1)
        if r["span"] > 7 or (p_span <= 2 * span and span <= 2 * p_span):
            return True
    return False


def jhu_phantom_zero(r):
    """
    A JHU "Phantom: True" zero: the country was missing from a WHO annual
    report, which is not a reported zero (convert_jhu_to_workflow.py notes it
    "zero not verified"). Never a zero week at any level; positive phantom rows
    are kept. 282 national rows; ERI 2016, ETH 2011 and SLE Nov-Dec 2011 zero
    weeks contradicted presence evidence.
    """
    return r["phantom"] and r["sch"] == 0


def tier1_zero(r):
    """
    Whether a weekly zero row may stand as an observed zero week. A WHO or JHU
    weekly row is the source's own weekly report; an AI zero must be tagged
    Documented_Absence. Other AI zeros (Inferred_Absence, untagged) take the
    tier-3 inferred_zero path: 87 weekly Inferred_Absence rows were becoming
    observed zeros, which MOSAIC reads as tier-1 data.
    """
    return r["source"] != "AI" or r["evidence"] == "documented"


def load_presence(iso, data_dir):
    """
    Presence rows of this country that veto inferred and assumed zeros: every
    national row, and sub-national rows spanning at most
    PRESENCE_SUBNATIONAL_MAX_DAYS. A row with unreadable dates is skipped and
    reported, never guessed.
    """
    f = data_dir / "cholera_presence_ai.csv"
    if not f.exists():
        return []
    national = re.compile(scope.national_re(iso).pattern)
    out = []
    with open(f, newline="", encoding="utf-8") as fh:
        for n, row in enumerate(csv.DictReader(fh), start=2):
            loc = (row.get("Location") or "").strip()
            if not scope.location_belongs(loc, iso):
                continue
            tl, tr = parse_date(row.get("TL", "")), parse_date(row.get("TR", ""))
            if not tl or not tr or tr < tl:
                print(f"  {iso}: presence row at line {n} skipped (dates {row.get('TL')!r}, "
                      f"{row.get('TR')!r})")
                continue
            is_national = bool(national.match(loc))
            if not is_national and PRESENCE_SUBNATIONAL_MAX_DAYS is not None \
                    and (tr - tl).days > PRESENCE_SUBNATIONAL_MAX_DAYS:
                continue
            out.append({"tl": tl, "tr": tr, "location": loc,
                        "source_index": (row.get("source_index") or "").strip(),
                        "source": (row.get("source") or "").strip()})
    return out


def tier1_rank(e):
    """
    Rank of one source's observed value for a week. A positive count beats a
    zero from a higher-priority source (finding #6: 111 weeks lost 2,212 cases,
    e.g. NGA 2023-W25 WHO 0 vs JHU 26); otherwise WHO > JHU > AI.
    """
    return ((e["sch"] or 0) > 0, SOURCE_PRIORITY[e["source"]])


def _sum_subweekly(rows):
    """
    Collapse sub-weekly rows (span < 6 days) of ONE source into per-ISO-week
    totals. Daily feeds (JHU daily rows, MoH "last 24 hours" bulletins, WHO
    WER 5-day windows) report successive non-overlapping counts, so the week's
    value is their SUM - the old builder kept only the largest single day.

    Exact (TL, TR) duplicates are collapsed to one row (max sCh). Rows whose
    half-open span [TL, max(TR, TL+1)) overlaps an already-kept row are dropped
    so nested restatements are not double-counted; the half-open form lets the
    "TL = day, TR = next day" 24-hour convention chain without overlapping.
    Each row is credited to the ISO week holding its midpoint.

    Returns {week_key: {"sch", "deaths", "conf", "days"}} and the number
    dropped; "days" counts the calendar days of the week the rows cover.
    """
    by_span = {}
    for r in rows:
        k = (r["tl"], r["tr"])
        if k not in by_span or r["sch"] > by_span[k]["sch"]:
            by_span[k] = r
    kept, dropped, last_end = [], 0, None
    for r in sorted(by_span.values(), key=lambda r: (r["tl"], -(r["tr"] - r["tl"]).days)):
        end = max(r["tr"], r["tl"] + timedelta(days=1))
        if last_end is not None and r["tl"] < last_end:
            dropped += 1
            continue
        kept.append(r)
        last_end = end
    dropped += len(rows) - len(by_span)
    weeks = defaultdict(list)
    for r in kept:
        weeks[_midpoint_week(r)].append(r)
    return ({k: {"sch": sum(r["sch"] for r in rs), "deaths": sum_part_deaths(rs),
                 "conf": sum(r["conf"] for r in rs) / len(rs),
                 "days": _days_in_week(rs, k)} for k, rs in weeks.items()},
            dropped)


def _days_in_week(rows, key):
    """Calendar days of ISO week `key` that the rows' [TL, TR] spans cover."""
    mon, sun = isoweek_bounds(*key)
    days = set()
    for r in rows:
        d = max(r["tl"], mon)
        while d <= min(r["tr"], sun):
            days.add(d)
            d += timedelta(days=1)
    return len(days)


def sum_part_deaths(parts):
    """
    Deaths of a count built from several parts (days of a week, districts of a
    province, increments of a chain): their sum when every part with cases
    reports deaths, else None. A sum over only the parts that report deaths
    would be read as the total's deaths (AGO Bengo 2025-03-07: 30 cases from 5
    districts, 2 deaths from 2 of them). Parts without cases need no deaths;
    when no part reports deaths at all the deaths are unknown.
    """
    known = [p["deaths"] for p in parts if p["deaths"] is not None]
    if not known or any(p["deaths"] is None and (p["sch"] or 0) > 0 for p in parts):
        return None
    return sum(known)


def _place(r):
    """Prefix-blind place of a row; a sub-national rollup's place is its part set."""
    loc = (r.get("location") or "")
    if loc.startswith("ROLLUP::"):
        return frozenset(loc[len("ROLLUP::"):].split("|"))
    return loc.split("::", 1)[-1]


def _same_or_inside(earlier, later):
    """An earlier cumulative report chains into a later one for the same place,
    or - for rollups - when its parts are a subset of the later report's (a
    situation report listing more districts as an outbreak spreads)."""
    if isinstance(earlier, frozenset) and isinstance(later, frozenset):
        return earlier <= later
    return earlier == later


def _decumulate(rows):
    """
    Convert cumulative reporting chains into increments, within ONE source.

    Situation reports and bulletins mostly give totals "since 1 January" or
    "since the outbreak began": NGA 2010 has Jan 1 -> Aug 19 = 4,665,
    -> Aug 25 = 6,437, ... -> Oct 22 = 40,000, -> Dec 31 = 44,456. Each later
    row restates the earlier ones. A row B is replaced by the increment over
    the latest row A that starts within 3 days of B, ends before B, and has
    0 < A.sCh <= B.sCh: span (A.TR, B.TR], count B.sCh - A.sCh. Non-monotone
    pairs (conflicting reports) are left as they are. A zero increment carries
    no usable information and is dropped rather than turned into a zero.

    Rows with identical (TL, TR) are conflicting restatements of one period;
    only the largest is kept, so the increment is taken against the same row
    that is placed (otherwise Jan-Mar 100 and 120 + Jan-Jun 250 gave 230).
    """
    best = {}
    for r in rows:
        k = (r["tl"], r["tr"])
        if k not in best or (r["sch"], r["conf"]) > (best[k]["sch"], best[k]["conf"]):
            best[k] = r
    rows = list(best.values())
    out = []
    for b in rows:
        b["chain_tl"] = b["tl"]   # cumulative series are identified by their start date
        # Only reports of the same place chain (prefix-blind, so AFR::SOM and
        # EMR::SOM are one place). In sub-national builds, reports for different
        # places mapped to one unit must not difference against each other;
        # rollups carry a place key built from their part set. Two series filed
        # under the SAME location can still chain (NGA Maiduguri 2026, a known
        # data conflict).
        place = _place(b)
        prev = [a for a in rows
                if a is not b and abs((a["tl"] - b["tl"]).days) <= 3
                and a["tr"] < b["tr"] and 0 < a["sch"] <= b["sch"]
                and _same_or_inside(_place(a), place)]
        if not prev:
            out.append(b)
            continue
        a = max(prev, key=lambda a: (a["tr"], a["sch"]))
        inc = b["sch"] - a["sch"]
        if inc <= 0:
            continue
        nb = dict(b)
        nb["tl"] = a["tr"] + timedelta(days=1)
        nb["sch"] = inc
        nb["deaths"] = None
        if b["deaths"] is not None and a["deaths"] is not None:
            d_inc = max(b["deaths"] - a["deaths"], 0.0)
            # Deaths reaching the increment's cases were updated on another
            # schedule than the cases (CMR JHU 2024-10-28..11-24: 32 more cases,
            # 50 more deaths), so they are not this increment's deaths.
            if d_inc < inc:
                nb["deaths"] = d_inc
        nb["span"] = (nb["tr"] - nb["tl"]).days
        # Rank by how specific the original statement was, not the derived
        # increment: CMR 1983's AI annual (4,534) became a May-Dec increment and
        # outranked JHU's official annual (55).
        nb["order_span"] = b.get("order_span", b["span"])
        nb["increment"] = True
        nb["chain_tl"] = b["tl"]
        out.append(nb)
    return out


def process_country(iso, template_info, diag=None, presence=None):
    """
    Build the national weekly time series dict for one country.
    Returns dict: {(iso_year, iso_week): entry_dict}
    where entry_dict has: sch, deaths, source, confidence, method, monday, sunday

    Evidence beats provenance. Every week is filled by the most direct evidence
    available from ANY source, and source priority (WHO > JHU > AI) only breaks
    ties between equally direct evidence:

      1. observed      weekly rows (6-7 day span), or the SUM of a source's
                       sub-weekly rows in that week; a source's own weekly row
                       beats its daily sum; across sources, WHO > JHU > AI.
                       A zero is observed only if tier1_zero() accepts it and
                       its rows cover at least 6 days of the week.
      2. aggregates    multi-week rows, shortest span first (a month before a
                       year before a decade). Positive rows distribute only the
                       RESIDUAL - their total minus what finer evidence already
                       placed inside their span - over still-empty weeks, so
                       nested or cumulative rows cannot inflate the series.
                       A positive row whose span is >= COVERAGE_THRESHOLD
                       observed is skipped. Documented zeros fill empty weeks.
      3. inferred_zero weakest; fills only weeks nothing else reached (zero
                       rows without a documented absence, incl. weekly AI zeros
                       tier1_zero() rejects).

    The previous version ranked by source first, so a JHU annual total spread by
    the Fourier template overrode AI weekly observations of the same weeks, and
    overlapping aggregates each spread their FULL total (the larger per week
    kept): AGO 2006 summed to 118,764 against WHO's 67,257.

    Method labels are unchanged ("observed", "documented_zero", "fourier_*",
    "inferred_zero", "assumed_zero"); MOSAIC-pkg's process_AI_cholera_data()
    filters on them.

    presence (national builds; load_presence): no inferred_zero or assumed_zero
    week is emitted where a presence row says cholera was there - the week is
    left absent. Zero weeks from documented or observed rows keep their value
    and are listed in diag["presence_conflicts"] for review.
    """
    if diag is None:
        diag = {}
    if _is_typed(iso):
        return process_country_typed(iso, diag)
    template, tmpl_method = template_info
    d = DATA_DIR / iso
    merged = {}   # {(year, week): entry}
    diag.update(subweekly_dropped=0, residual_skipped=0, coverage_skipped=0,
                partial_zero_weeks=0)

    rows = []
    for src_name, src_label in [("who", "WHO"), ("jhu", "JHU"), ("ai", "AI")]:
        for r in load_national_rows(iso, src_name, d):
            if not r["has_count"]:
                continue   # blank sCh = no count reported = no information
            r["source"] = src_label
            r["span"] = (r["tr"] - r["tl"]).days
            rows.append(r)

    # JHU non-primary rows restating primary JHU rows (jhu_nonprimary_duplicate).
    jhu_primary = [r for r in rows if r["source"] == "JHU" and r["primary"]]
    n_before = len(rows)
    rows = [r for r in rows if not jhu_nonprimary_duplicate(r, jhu_primary)]
    diag["jhu_nonprimary_dropped"] = n_before - len(rows)
    n_before = len(rows)
    rows = [r for r in rows if not jhu_phantom_zero(r)]
    diag["phantom_zero_dropped"] = n_before - len(rows)

    def entry(key, sch, deaths, source, conf, method, origin=None, chain=None):
        # _origin = the [TL, TR] span of the row that filled this week; Tier 2
        # uses it to tell weeks filled by rows nested inside an aggregate's own
        # span (parts of its total) from weeks taken by rows reaching outside it.
        mon, sun = isoweek_bounds(*key)
        return {"sch": sch, "deaths": deaths, "source": source,
                "confidence": conf, "method": method, "monday": mon, "sunday": sun,
                "_origin": origin or (mon, sun), "_chain": chain}

    # ── Tier 1: observed weeks ──────────────────────────────────────────────
    candidates = defaultdict(dict)   # key -> {source: entry}
    for label in ("WHO", "JHU", "AI"):
        src_rows = [r for r in rows if r["source"] == label]
        for r in (r for r in src_rows if 6 <= r["span"] <= 7 and (r["sch"] > 0 or tier1_zero(r))):
            # Key a weekly row by the ISO week holding its midpoint, as
            # _sum_subweekly does for sub-weekly rows. Keying by TL put every
            # Sunday-Saturday reporting week (about 5,800 sub-national and
            # many national rows) one ISO week early, and let two consecutive
            # Sun-start and Mon-start rows collide in one week (max kept).
            key = _midpoint_week(r)
            prev = candidates[key].get(label)
            if prev is None or prev.get("_daily") or r["sch"] > prev["sch"]:
                candidates[key][label] = entry(key, r["sch"], r["deaths"], label,
                                               r["conf"], "observed")
        sums, dropped = _sum_subweekly([r for r in src_rows if r["span"] < 6
                                        and (r["sch"] > 0 or tier1_zero(r))])
        diag["subweekly_dropped"] += dropped
        for key, v in sums.items():
            if label in candidates.get(key, ()):
                continue   # the source's own weekly row beats its daily sum
            if v["sch"] == 0 and v["days"] < 6:
                # Zero rows covering part of a week do not make it a zero week
                # (one quiet day is not a quiet week); seven daily zeros do.
                diag["partial_zero_weeks"] += 1
                continue
            e = entry(key, v["sch"], v["deaths"], label, v["conf"], "observed")
            e["_daily"] = True
            candidates[key][label] = e
    for key, by_src in candidates.items():
        best = max(by_src.values(), key=tier1_rank)
        best.pop("_daily", None)
        merged[key] = best

    def zero_evidence(e):
        # A reported or documented zero week. It never makes a positive total
        # skip (coverage) or shrink (taken); the total's residual goes to the
        # empty weeks of its span. It is not overwritten: letting totals take
        # zero weeks when no empty week was left put +13,000 cases into weekly
        # zero reports, moving 49 country-years away from WHO's annual (UGA
        # 2018 2,860 -> 6,728, WHO 4,440). An inferred_zero week claimed by a
        # positive total whose count finer rows used up is not zero evidence.
        return (e["sch"] or 0) == 0 and e["method"] in ("observed", "documented_zero")

    # ── Tier 2: aggregates, finest span first ───────────────────────────────
    def agg_order(r):
        # Spans within a factor of ~1.5 count as equally specific; only clearly
        # finer evidence (a month vs a year) wins on span alone. Otherwise an
        # AI Nov-2021..Oct-2022 season (353 d) outranked JHU's official 2021
        # annual row (364 d) and put 1,406 cases into a year JHU reports as 2.
        span = r.get("order_span", r["span"])
        bucket = int(math.log(max(span, 1)) / math.log(1.5))
        kind = 0 if r["sch"] == 0 else 1   # documented zero before positive on ties
        return (bucket, -SOURCE_PRIORITY[r["source"]], kind, -r["conf"], span)

    aggregates = [r for r in rows if r["span"] > 7 and r["sch"] == 0
                  and r["evidence"] == "documented"]
    for label in ("WHO", "JHU", "AI"):
        aggregates += _decumulate([r for r in rows if r["source"] == label
                                   and r["span"] > 7 and r["sch"] > 0])
    for r in sorted(aggregates, key=agg_order):
        weeks = weeks_in_range(r["tl"], r["tr"])
        if not weeks:
            continue
        if r["sch"] == 0:
            # Same Monday-inside-span rule as positive rows: a 2016 zero must
            # not claim 2015-W53 (Monday 28 Dec 2015).
            for key in [k for k in weeks if isoweek_bounds(*k)[0] >= r["tl"]] or weeks:
                if key not in merged:
                    merged[key] = entry(key, 0.0, 0.0, r["source"], r["conf"],
                                        "documented_zero", (r["tl"], r["tr"]))
            continue

        # Coverage counts positive observed weeks only: a zero-filled weekly
        # table must not make the engine skip a positive total.
        covered = sum(1 for k in weeks if k in merged and merged[k]["method"] == "observed"
                      and (merged[k]["sch"] or 0) > 0) / len(weeks)
        if covered >= COVERAGE_THRESHOLD:
            diag["coverage_skipped"] += 1
            continue
        # Only weeks whose Monday is inside the span (no Jan-1 spillover into
        # the previous ISO year's last week).
        # A short increment starting mid-week may hold no Monday; then use the
        # week containing it.
        in_span = [k for k in weeks if isoweek_bounds(*k)[0] >= r["tl"]] or weeks
        eligible = [k for k in in_span if k not in merged]
        if not eligible:
            # A short increment of a cumulative chain (sitreps every 2-3 days)
            # often lands in a week an earlier increment of the same chain
            # already filled; add to it rather than drop the cases.
            if r.get("increment"):
                # Only weeks filled by the SAME cumulative series (same source,
                # start within 3 days); adding to weeks another row of that
                # source filled double-counted (AGO 2006 rose to 76,975).
                def same_chain(c):
                    return (c is not None and c[0] == r["source"]
                            and abs((c[1] - r["chain_tl"]).days) <= 3)
                chain = [k for k in in_span if merged[k]["method"].startswith("fourier")
                         and same_chain(merged[k].get("_chain"))]
                if chain:
                    part = {"sch": r["sch"] / len(chain),
                            "deaths": None if r["deaths"] is None else r["deaths"] / len(chain)}
                    for k in chain:
                        merged[k]["deaths"] = sum_part_deaths([merged[k], part])
                        merged[k]["sch"] += part["sch"]
                    continue
            diag["residual_skipped"] += 1
            continue
        def tmpl(keys):
            return template[[min(w, 52) - 1 for _, w in keys]]   # clamp week 53 → 52
        # 3-day tolerance: an observed ISO week straddling Dec 31 belongs to
        # the calendar-year total it mostly falls in.
        tol = timedelta(days=3)
        nested = [k for k in weeks if k in merged
                  and merged[k]["_origin"][0] >= r["tl"] - tol
                  and merged[k]["_origin"][1] <= r["tr"] + tol]
        taken = {k for k in in_span if k in merged and k not in nested
                 and not zero_evidence(merged[k])}
        # Weeks taken by rows reaching outside this span keep their values, and
        # this row keeps only its seasonal share of the weeks NOT taken. Weeks
        # filled by rows nested inside the span are parts of this total, so they
        # are subtracted (the residual). Without the share, MWI's Nov-2011..
        # Oct-2012 season (1,806) - whose 2012 weeks were taken by JHU's 2012
        # annual row - dumped 1,560 cases into the last two weeks of 2011.
        w_all = tmpl(in_span)
        w_free = tmpl([k for k in in_span if k not in taken]) if len(taken) < len(in_span) else np.zeros(0)
        # Fall back to week counts when the template gives the free weeks no
        # weight (the fitted template is clipped at 0); otherwise the whole
        # count would vanish.
        if w_all.sum() > 0 and w_free.sum() > 0:
            share = w_free.sum() / w_all.sum()
        else:
            share = (len(in_span) - len(taken)) / len(in_span)
        amount = r["sch"] * share - sum(merged[k]["sch"] for k in nested)
        # Tolerance: float residue (~1e-15) must not turn intended
        # inferred_zero weeks into fourier_* weeks MOSAIC reads as data.
        if amount <= 1e-6 * max(r["sch"], 1.0):
            # Finer evidence already accounts for this total, so the row asserts
            # the rest of its span is empty. Claim those weeks as inferred_zero
            # so a lower-confidence row for the same span cannot override it.
            # MOSAIC has kept inferred_zero as tier-3 imputed zeros since v1.0.1
            # (dropped only within 28 days of a positive week); do not rename.
            diag["residual_skipped"] += 1
            for key in eligible:
                merged[key] = entry(key, 0.0, 0.0, r["source"],
                                    min(r["conf"], INFERRED_ZERO_MAX), "inferred_zero",
                                    (r["tl"], r["tr"]))
            continue
        d_res = None
        if r["deaths"] is not None:
            # The residual's deaths are the total's share less the deaths finer
            # rows placed, but never more than the residual cases at the total's
            # own CFR. Finer rows often carry cases without deaths, and
            # subtracting only their (absent) deaths left the whole death count on
            # a small case residual: 261 fourier weeks at 100% CFR, TCD 1991 899
            # cases / 899 deaths against AI observed weeks of 12,136 / 163.
            d_res = max(r["deaths"] * share - sum(merged[k]["deaths"] or 0.0 for k in nested), 0.0)
            d_res = min(d_res, amount * r["deaths"] / r["sch"])
        residual = amount
        w_elig = tmpl(eligible)

        wt_sum = w_elig.sum()
        weights = (np.ones(len(eligible)) / len(eligible)) if wt_sum <= 0 else w_elig / wt_sum

        # Confidence scales with the number of weeks being disaggregated.
        n_elig = len(eligible)
        conf_factor = 0.9 if n_elig <= 4 else 0.8 if n_elig <= 13 else 0.7 if n_elig <= 26 else 0.5
        for key, wt in zip(eligible, weights):
            # Deaths and cases residuals are computed separately, so cap the
            # week's deaths at its cases (133 weeks had deaths > sCh).
            merged[key] = entry(key, residual * float(wt),
                                min(d_res * float(wt), residual * float(wt))
                                if d_res is not None else None,
                                r["source"], r["conf"] * conf_factor,
                                f"fourier_{tmpl_method}", (r["tl"], r["tr"]),
                                (r["source"], r["chain_tl"]) if "chain_tl" in r else None)

    # ── Tier 3: inferred zeros ──────────────────────────────────────────────
    # An explicit 0 without a source-confirmed absence (inferred, surveillance
    # gap or untagged, incl. JHU annual zeros, and weekly AI zeros failing
    # tier1_zero) only fills what nothing else did.
    inferred = [r for r in rows if r["sch"] == 0 and
                (r["span"] >= 5 and not tier1_zero(r) if r["span"] <= 7
                 else r["evidence"] != "documented")]
    for r in sorted(inferred, key=agg_order):
        if r["span"] <= 7:
            wks = [_midpoint_week(r)]   # keyed like a tier-1 weekly row
        else:
            wks = weeks_in_range(r["tl"], r["tr"])
            wks = [k for k in wks if isoweek_bounds(*k)[0] >= r["tl"]] or wks
        for key in wks:
            if key not in merged:
                merged[key] = entry(key, 0.0, 0.0, r["source"],
                                    min(r["conf"], INFERRED_ZERO_MAX), "inferred_zero",
                                    (r["tl"], r["tr"]))

    # ── Clip to [SERIES_START, SERIES_END] (drop pre-1970 and future weeks) ──
    series_start_monday = week_monday(SERIES_START)
    series_end_monday   = week_monday(SERIES_END)
    merged = {k: v for k, v in merged.items()
              if series_start_monday <= v["monday"] <= series_end_monday}

    # ── Assumed-zero gap fill ──────────────────────────────────────────────
    # For historical periods: any ISO week that lies between the series start
    # (or earliest sourced observation, whichever is later) and the cutoff but
    # has NO source entry is labelled assumed_zero (confidence 0.5).
    # Weeks within ASSUMED_ZERO_LAG_WEEKS of the most recent observation are
    # left as NA to avoid masking delayed reporting.
    if merged:
        mondays     = [e["monday"] for e in merged.values()]
        earliest    = max(min(mondays), series_start_monday)
        latest      = max(mondays)
        cutoff      = latest - timedelta(weeks=ASSUMED_ZERO_LAG_WEEKS)

        current = earliest
        while current <= cutoff:
            key = current.isocalendar()[:2]
            if key not in merged:
                mon, sun = isoweek_bounds(*key)
                merged[key] = {
                    "sch":        0.0,
                    "deaths":     0.0,
                    "source":     "none",
                    "confidence": 0.5,
                    "method":     "assumed_zero",
                    "monday":     mon,
                    "sunday":     sun,
                    "_origin":    (mon, sun),
                }
            current += timedelta(weeks=1)

    # ── Presence evidence (national builds) ─────────────────────────────────
    diag["presence_zero_dropped"] = 0
    diag["presence_conflicts"] = []
    for key in sorted(merged) if presence else ():
        e = merged[key]
        if e["sch"] != 0:
            continue
        hits = [p for p in presence if p["tl"] <= e["sunday"] and p["tr"] >= e["monday"]]
        if not hits:
            continue
        if e["method"] in ("inferred_zero", "assumed_zero"):
            del merged[key]
            diag["presence_zero_dropped"] += 1
        else:
            diag["presence_conflicts"].append((key, e, hits))

    return merged

# ---------------------------------------------------------------------------
# Typed path: countries whose count type varies by source and year (pilots)
# ---------------------------------------------------------------------------
#
# Used for a country whose settings (reference/pipeline_countries.json) set
# count_basis_table, zero_policy "none" or template_pool "none" - currently the
# Nepal pilot only. The 40 MOSAIC countries never reach this code.
#
# Why a separate path (docs/technical/nepal-integration-plan.md, Phase 3):
#   * Nepal's sources switch between counting suspected and lab-confirmed
#     cases, and WHO's annual totals put confirmed-only figures in sCh in some
#     years (2016: 169 = the confirmed count of the 2016 outbreak). MOSAIC
#     models suspected cases with one reporting rate, so the two must never be
#     mixed in one series. Each row's count type comes from a curated table,
#     reference/count_basis/{ISO}.csv, not from which column it sits in.
#   * Sentinel-site zero weeks and national-zero years are not evidence of
#     absence: no zero row enters either series (zero_policy "none"), and no
#     inferred or assumed zeros are generated. Weeks with no data stay absent.
#   * Weekly data come from one or two outbreaks, too few for a seasonal
#     template, so multi-week totals are not spread across weeks: their weeks
#     are written "undistributed" with a blank sCh, the total on the first
#     claimed week, and every total listed in cholera_period_totals_{ISO}.csv.

COUNT_BASIS_DIR  = REF_DIR / "count_basis"
VALID_BASIS      = {"suspected", "confirmed", "age", "mixed", "unknown"}
VALID_STATUS     = {"verified", "inferred", "provisional"}
# Optional column. "national" (default when blank or absent) or a count of part
# of the country stored at the national code: "subset" (camps, one district or
# city) or "sample" (sentinel sites, systematic samples). Any non-national
# entry holds the whole row out of both national series (Bangladesh pilot).
VALID_COVERAGE   = {"national", "subset", "sample"}


def _is_typed(iso):
    st = scope.settings(iso)
    return bool(st["count_basis_table"] or st["zero_policy"] == "none"
                or st["template_pool"] == "none")


def load_count_basis(iso):
    """Entries of reference/count_basis/{ISO}.csv, validated."""
    f = COUNT_BASIS_DIR / f"{iso}.csv"
    if not f.exists():
        raise SystemExit(f"{iso}: count_basis_table is set but {f.relative_to(BASE_DIR)} is missing")
    out = []
    with open(f, newline="", encoding="utf-8") as fh:
        for i, r in enumerate(csv.DictReader(fh), start=2):
            if not (r.get("source_key") or "").strip() or r["source_key"].lstrip().startswith("#"):
                continue
            try:
                e = {"key": r["source_key"].strip(), "y0": int(r["year_from"]), "y1": int(r["year_to"]),
                     "field": r["field"].strip(), "basis": r["basis"].strip(),
                     "status": r["status"].strip(),
                     "coverage": (r.get("coverage") or "").strip() or "national", "line": i}
            except (KeyError, ValueError) as ex:
                raise SystemExit(f"{f.name} line {i}: {ex}")
            if e["field"] not in ("sCh", "cCh") or e["basis"] not in VALID_BASIS \
                    or e["status"] not in VALID_STATUS or e["y0"] > e["y1"] \
                    or e["coverage"] not in VALID_COVERAGE:
                raise SystemExit(f"{f.name} line {i}: bad field/basis/status/coverage/years: {dict(r)}")
            out.append(e)
    return out


def source_key(label, r):
    """Count-basis key of a loaded row: JHU:<collection UID>, WHO:dashboard, AI:<metadata Index>."""
    if label == "WHO":
        return "WHO:dashboard"
    if label == "JHU":
        m = re.search(r"UID:\s*(\d+)", r.get("src_name", ""))
        return f"JHU:{m.group(1)}" if m else "JHU:?"
    return f"AI:{r.get('src_index', '')}"


def resolve_basis(entries, key, field, tl, tr):
    """(basis, status) for every calendar year a row touches, or ("unresolved", "").

    A row spanning two years needs an entry for each, with the same basis."""
    found = []
    for y in range(tl.year, tr.year + 1):
        hit = [e for e in entries if e["key"] == key and e["field"] == field and e["y0"] <= y <= e["y1"]]
        if len(hit) != 1:
            return ("unresolved" if not hit else "ambiguous"), ""
        found.append(hit[0])
    bases = {e["basis"] for e in found}
    if len(bases) != 1:
        return "mixed", ""
    order = ["provisional", "inferred", "verified"]          # weakest status wins
    return bases.pop(), min((e["status"] for e in found), key=order.index)


def resolve_coverage(entries, key, tl, tr):
    """The first non-national coverage of any entry (either field) for this
    source key in any year the row touches, else "national"."""
    for y in range(tl.year, tr.year + 1):
        for e in entries:
            if e["key"] == key and e["y0"] <= y <= e["y1"] and e["coverage"] != "national":
                return e["coverage"]
    return "national"


def _typed_observed(rows, value_key, merged, diag):
    """Tier 1 (observed weeks) over rows already filtered to one count type."""
    def entry(key, v, deaths, source, conf):
        mon, sun = isoweek_bounds(*key)
        return {"sch": v, "deaths": deaths, "source": source, "confidence": conf,
                "method": "observed", "monday": mon, "sunday": sun, "_origin": (mon, sun)}
    candidates = defaultdict(dict)
    for label in ("WHO", "JHU", "AI"):
        src_rows = [dict(r, sch=r[value_key]) for r in rows if r["source"] == label]
        for r in (r for r in src_rows if 6 <= r["span"] <= 7):
            key = _midpoint_week(r)   # see process_country Tier 1
            prev = candidates[key].get(label)
            if prev is None or prev.get("_daily") or r["sch"] > prev["sch"]:
                candidates[key][label] = entry(key, r["sch"], r["deaths"], label, r["conf"])
        sums, dropped = _sum_subweekly([r for r in src_rows if r["span"] < 6])
        diag["subweekly_dropped"] = diag.get("subweekly_dropped", 0) + dropped
        for key, v in sums.items():
            if label in candidates[key]:
                continue
            e = entry(key, v["sch"], v["deaths"], label, v["conf"])
            e["_daily"] = True
            candidates[key][label] = e
    for key, by_src in candidates.items():
        best = max(by_src.values(), key=tier1_rank)
        best.pop("_daily", None)
        merged[key] = best


def _typed_periods(rows, value_key, series_name, merged, claim, periods):
    """Multi-week totals: recorded in `periods`; when `claim`, their still-empty
    weeks become "undistributed" (blank count, total on the first claimed week)."""
    # Cumulative chains are decumulated within ONE source document (count-basis
    # key: JHU collection, WHO dashboard, AI source), not across a whole layer:
    # pooled by layer, JHU 21508's cumulative 2024 chain (95 to 29 Dec) absorbed
    # WHO-annual collection 436's separate 2024 total of 95 as a zero increment.
    aggs = []
    for key in sorted({r["skey"] for r in rows}):
        aggs += _decumulate([dict(r, sch=r[value_key]) for r in rows
                             if r["skey"] == key and r["span"] > 7])
    def order(r):
        return (r.get("order_span", r["span"]), -SOURCE_PRIORITY[r["source"]], -r["conf"])
    for r in sorted(aggs, key=order):
        weeks = weeks_in_range(r["tl"], r["tr"])
        in_span = [k for k in weeks if isoweek_bounds(*k)[0] >= r["tl"]] or weeks
        observed_in_span = sum(merged[k]["sch"] for k in in_span
                               if k in merged and merged[k]["method"] == "observed")
        # Only weeks inside the series window, so the total sits on the first
        # week that survives the clip (NPL's 1969-70 total of 226 was dropped
        # with its 1969 week, leaving 1970-W01 undistributed without a total).
        lo, hi = week_monday(SERIES_START), week_monday(SERIES_END)
        eligible = [k for k in in_span if k not in merged
                    and lo <= isoweek_bounds(*k)[0] <= hi] if claim else []
        for j, k in enumerate(eligible):
            mon, sun = isoweek_bounds(*k)
            merged[k] = {"sch": None, "deaths": None, "source": r["source"],
                         "confidence": r["conf"], "method": "undistributed",
                         "monday": mon, "sunday": sun, "_origin": (r["tl"], r["tr"]),
                         "period_total": r["sch"] if j == 0 else None,
                         "period_deaths": r["deaths"] if j == 0 else None,
                         "period_start": r["tl"] if j == 0 else None,
                         "period_end": r["tr"] if j == 0 else None}
        periods.append({
            "series": series_name, "source": r["source"], "source_key": r["skey"],
            "row_index": r.get("row_index", ""), "TL": r["tl"].isoformat(), "TR": r["tr"].isoformat(),
            "total": r["sch"], "deaths": "" if r["deaths"] is None else r["deaths"],
            "basis": r["basis"], "status": r["bstatus"],
            "decumulated_increment": bool(r.get("increment")),
            "weeks_in_span": len(in_span), "weeks_claimed_undistributed": len(eligible),
            "observed_cases_in_span": round(observed_in_span, 4),
        })


def process_country_typed(iso, diag):
    """Suspected series (returned) plus confirmed series, period totals and
    held-out rows (in diag) for a country on the typed path."""
    st = scope.settings(iso)
    if st["zero_policy"] != "none":
        raise SystemExit(f"{iso}: the typed builder path supports zero_policy 'none' only")
    entries = load_count_basis(iso) if st["count_basis_table"] else []
    d = DATA_DIR / iso
    diag.update(subweekly_dropped=0, residual_skipped=0, coverage_skipped=0,
                jhu_nonprimary_dropped=0)
    holdout, susp, conf = [], [], []

    def hold(r, field, value, reason, basis="", status=""):
        holdout.append({"source": r["source"], "source_key": r["skey"], "row_index": r["row_index"],
                        "Location": r["location"], "TL": r["tl"].isoformat(), "TR": r["tr"].isoformat(),
                        "field": field, "value": value, "basis": basis, "status": status,
                        "reason": reason})

    rows = []
    for src_name, label in [("who", "WHO"), ("jhu", "JHU"), ("ai", "AI")]:
        for r in load_national_rows(iso, src_name, d):
            r["source"], r["span"] = label, (r["tr"] - r["tl"]).days
            r["skey"] = source_key(label, r)
            rows.append(r)

    # Same JHU non-primary de-duplication as the 40-country path.
    jhu_primary = [r for r in rows if r["source"] == "JHU" and r["primary"]]
    kept = []
    for r in rows:
        if jhu_nonprimary_duplicate(r, jhu_primary):
            hold(r, "sCh", r["sch"] if r["has_count"] else "", "JHU non-primary duplicate of a primary row")
            diag["jhu_nonprimary_dropped"] += 1
        else:
            kept.append(r)

    strict = bool(st.get("strict_basis"))
    for r in kept:
        sch = r["sch"] if r["has_count"] else None
        cch = r["cch"]
        cov = resolve_coverage(entries, r["skey"], r["tl"], r["tr"]) if entries else "national"
        if cov != "national":
            for field, v in (("sCh", sch), ("cCh", cch)):
                if v is not None:
                    hold(r, field, v, f"coverage {cov} - not a national count")
            continue
        # -- suspected: the sCh value, when its source-year is typed suspected
        s_basis = s_status = ""
        if sch is not None:
            if r["source"] == "AI" and not strict \
                    and not any(e["key"] == r["skey"] and e["field"] == "sCh" for e in entries):
                s_basis, s_status = "suspected", "agent"      # agents assign columns by definition
            elif st["count_basis_table"]:
                s_basis, s_status = resolve_basis(entries, r["skey"], "sCh", r["tl"], r["tr"])
            else:
                s_basis, s_status = "suspected", "column"
        # -- confirmed: cCh when present; else sCh when its basis is confirmed
        c_val, c_basis, c_status = None, "", ""
        if cch is not None:
            if st["count_basis_table"] and (strict or any(e["key"] == r["skey"] and e["field"] == "cCh"
                                                          for e in entries)):
                c_basis, c_status = resolve_basis(entries, r["skey"], "cCh", r["tl"], r["tr"])
            else:
                c_basis, c_status = "confirmed", "column"     # cCh is lab-confirmed by definition
            c_val = cch
        elif s_basis == "confirmed":
            c_val, c_basis, c_status = sch, "confirmed", s_status

        if sch is not None and s_basis != "confirmed":
            if s_basis != "suspected":
                hold(r, "sCh", sch, f"count type {s_basis or 'unresolved'} - not suspected cholera",
                     s_basis, s_status)
            elif sch == 0:
                hold(r, "sCh", 0, "zero row (zero_policy none)", s_basis, s_status)
            else:
                rr = dict(r, v=sch, basis=s_basis, bstatus=s_status)
                if rr["deaths"] is not None and rr["deaths"] > sch:
                    rr["deaths"] = None
                susp.append(rr)
        if c_val is not None:
            field = "cCh" if cch is not None else "sCh"
            if c_basis != "confirmed":
                hold(r, field, c_val, f"count type {c_basis or 'unresolved'} - not confirmed cholera",
                     c_basis, c_status)
            elif c_val == 0:
                hold(r, field, 0, "zero row (zero_policy none)", c_basis, c_status)
            else:
                rr = dict(r, v=c_val, basis=c_basis, bstatus=c_status)
                if rr["deaths"] is not None and rr["deaths"] > c_val:
                    rr["deaths"] = None
                conf.append(rr)
        if sch is None and cch is None:
            hold(r, "", "", "no case count (deaths only)")

    periods = []
    merged_s, merged_c = {}, {}
    _typed_observed(susp, "v", merged_s, diag)
    _typed_periods(susp, "v", "suspected", merged_s, claim=(st["template_pool"] == "none"), periods=periods)
    _typed_observed(conf, "v", merged_c, diag)
    _typed_periods(conf, "v", "confirmed", merged_c, claim=False, periods=periods)

    lo, hi = week_monday(SERIES_START), week_monday(SERIES_END)
    merged_s = {k: v for k, v in merged_s.items() if lo <= v["monday"] <= hi}
    merged_c = {k: v for k, v in merged_c.items() if lo <= v["monday"] <= hi}
    diag.update(confirmed=merged_c, periods=periods, holdout=holdout, typed=True)
    return merged_s

# ---------------------------------------------------------------------------
# Write CSV
# ---------------------------------------------------------------------------

WEEKLY_COLS = [
    "iso_code", "year", "iso_week", "week_start", "week_end",
    "sCh", "deaths", "source", "confidence_weight", "disaggregation_method",
]

def write_weekly_csv(iso, series, out_dir=None):
    base = (out_dir / iso) if out_dir else (DATA_DIR / iso)
    base.mkdir(parents=True, exist_ok=True)
    out = base / f"cholera_weekly_{iso}.csv"
    with open(out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=WEEKLY_COLS)
        writer.writeheader()
        for (yr, wk), e in sorted(series.items()):
            sch_val    = round(e["sch"],    4) if e["sch"]    is not None else ""
            deaths_val = round(e["deaths"], 4) if e["deaths"] is not None else ""
            writer.writerow({
                "iso_code": iso,
                "year": yr,
                "iso_week": wk,
                "week_start": e["monday"].isoformat(),
                "week_end":   e["sunday"].isoformat(),
                "sCh":    sch_val,
                "deaths": deaths_val,
                "source": e["source"],
                "confidence_weight": round(e["confidence"], 3),
                "disaggregation_method": e["method"],
            })
    return out

def write_presence_review(iso, conflicts, out_dir=None):
    """
    data/{ISO}/builder_presence_review.csv: zero weeks from documented or
    observed rows that a presence row contradicts (values unchanged; for
    review). Removed when there are none, so no stale list survives.
    """
    base = (out_dir / iso) if out_dir else (DATA_DIR / iso)
    path = base / "builder_presence_review.csv"
    if not conflicts:
        path.unlink(missing_ok=True)
        return None
    base.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=PRESENCE_COLS)
        w.writeheader()
        for (yr, wk), e, hits in conflicts:
            h = min(hits, key=lambda p: (p["tr"] - p["tl"]).days)   # the most specific row
            w.writerow({"iso_code": iso, "year": yr, "iso_week": wk,
                        "week_start": e["monday"].isoformat(), "week_end": e["sunday"].isoformat(),
                        "sCh": e["sch"], "disaggregation_method": e["method"], "source": e["source"],
                        "presence_rows": len(hits), "presence_Location": h["location"],
                        "presence_TL": h["tl"].isoformat(), "presence_TR": h["tr"].isoformat(),
                        "presence_source_index": h["source_index"], "presence_source": h["source"]})
    return path


TYPED_EXTRA_COLS = ["period_total", "period_deaths", "period_start", "period_end"]
CONFIRMED_COLS = [
    "iso_code", "year", "iso_week", "week_start", "week_end",
    "cCh", "deaths", "source", "confidence_weight", "disaggregation_method",
]
PERIOD_COLS = ["series", "source", "source_key", "row_index", "TL", "TR", "total", "deaths",
               "basis", "status", "decumulated_increment", "weeks_in_span",
               "weeks_claimed_undistributed", "observed_cases_in_span"]
HOLDOUT_COLS = ["source", "source_key", "row_index", "Location", "TL", "TR", "field", "value",
                "basis", "status", "reason"]


def _r4(v):
    return round(v, 4) if v is not None else ""


def write_typed_outputs(iso, series, diag, out_dir=None):
    """Typed-path outputs (pilot countries):
      cholera_weekly_{ISO}.csv            suspected series; undistributed weeks have a
                                          blank sCh and the total on the first claimed week
      cholera_weekly_confirmed_{ISO}.csv  confirmed series, observed weeks only. Its count
                                          column is cCh, so MOSAIC-pkg's reader (which needs
                                          sCh) never ingests it.
      cholera_period_totals_{ISO}.csv     every multi-week total used, both series
      builder_holdout.csv                 every national row held out, with the reason
    """
    base = (out_dir / iso) if out_dir else (DATA_DIR / iso)
    base.mkdir(parents=True, exist_ok=True)
    out = base / f"cholera_weekly_{iso}.csv"
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=WEEKLY_COLS + TYPED_EXTRA_COLS)
        w.writeheader()
        for (yr, wk), e in sorted(series.items()):
            ps, pe = e.get("period_start"), e.get("period_end")
            w.writerow({"iso_code": iso, "year": yr, "iso_week": wk,
                        "week_start": e["monday"].isoformat(), "week_end": e["sunday"].isoformat(),
                        "sCh": _r4(e["sch"]), "deaths": _r4(e["deaths"]), "source": e["source"],
                        "confidence_weight": round(e["confidence"], 3),
                        "disaggregation_method": e["method"],
                        "period_total": _r4(e.get("period_total")),
                        "period_deaths": _r4(e.get("period_deaths")),
                        "period_start": ps.isoformat() if ps else "",
                        "period_end": pe.isoformat() if pe else ""})
    with open(base / f"cholera_weekly_confirmed_{iso}.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=CONFIRMED_COLS)
        w.writeheader()
        for (yr, wk), e in sorted(diag["confirmed"].items()):
            w.writerow({"iso_code": iso, "year": yr, "iso_week": wk,
                        "week_start": e["monday"].isoformat(), "week_end": e["sunday"].isoformat(),
                        "cCh": _r4(e["sch"]), "deaths": _r4(e["deaths"]), "source": e["source"],
                        "confidence_weight": round(e["confidence"], 3),
                        "disaggregation_method": e["method"]})
    with open(base / f"cholera_period_totals_{iso}.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=PERIOD_COLS)
        w.writeheader()
        for r in sorted(diag["periods"], key=lambda r: (r["series"], r["TL"], r["TR"], r["source"])):
            w.writerow(r)
    with open(base / "builder_holdout.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=HOLDOUT_COLS)
        w.writeheader()
        for r in sorted(diag["holdout"], key=lambda r: (r["TL"], r["source"], r["row_index"])):
            w.writerow(r)
    return out


def plot_typed_series(iso, series, confirmed, country_name, fig_dir):
    """Two panels: suspected (observed bars; undistributed totals drawn as a
    flat band at their mean weekly level) and confirmed (observed bars)."""
    fig, (ax_s, ax_c) = plt.subplots(2, 1, figsize=(22, 7.5), sharex=True,
                                     gridspec_kw={"height_ratios": [2, 1.4], "hspace": 0.12})
    fig.patch.set_facecolor("white")
    for ax, ser, label in ((ax_s, series, "Suspected cases / week"),
                           (ax_c, confirmed, "Confirmed cases / week")):
        for e in ser.values():
            if e["method"] == "observed" and e["sch"]:
                ax.bar(mdates.date2num(e["monday"]), e["sch"], width=5.5, color=COLORS[e["source"]],
                       alpha=0.85, linewidth=0, align="edge")
            elif e["method"] == "undistributed" and e.get("period_total"):
                claimed = sorted(x["monday"] for x in ser.values() if x["method"] == "undistributed"
                                 and x["_origin"] == e["_origin"] and x["source"] == e["source"])
                o0, o1 = e["_origin"]
                # Draw only the part of the total not already shown as observed
                # weeks inside its span (2010: 1,790 annual, 937 observed weekly).
                seen = sum(x["sch"] for x in ser.values() if x["method"] == "observed"
                           and o0 <= x["monday"] <= o1)
                rest = max(e["period_total"] - seen, 0.0)
                x0 = mdates.date2num(claimed[0])
                span_days = (claimed[-1] - claimed[0]).days + 7
                ax.add_patch(mpatches.Rectangle((x0, 0), span_days, rest / max(len(claimed), 1),
                                                facecolor=COLORS[e["source"]], alpha=0.25, hatch="//",
                                                edgecolor=COLORS[e["source"]], linewidth=0))
        _style_xaxis(ax)
        _fmt_yaxis(ax)
        ax.set_ylabel(label, fontsize=10)
        ax.autoscale_view()
    ax_s.set_xlim(mdates.date2num(SERIES_START), mdates.date2num(SERIES_END + timedelta(weeks=4)))
    n_obs = sum(1 for e in series.values() if e["method"] == "observed")
    n_und = sum(1 for e in series.values() if e["method"] == "undistributed")
    n_conf = len(confirmed)
    ax_s.text(0.0, 1.01, f"Suspected: observed {n_obs} wks | undistributed {n_und} wks (hatched: "
              f"period total less observed weeks, at its mean weekly level)   Confirmed: observed {n_conf} wks   "
              f"No zero weeks (zero_policy none); no seasonal template", transform=ax_s.transAxes,
              fontsize=8, color="#888", va="bottom", ha="left")
    ax_s.set_title(f"{country_name}  ({iso})  -  Weekly Cholera Surveillance (PILOT: count types "
                   f"kept separate)", fontsize=13, fontweight="bold", color="#222", pad=22, loc="left")
    handles = [mpatches.Patch(facecolor=COLORS[k], alpha=0.85, label=k) for k in ("JHU", "WHO", "AI")]
    ax_s.legend(handles=handles, loc="upper right", fontsize=9, frameon=False, ncol=3)
    fig_dir.mkdir(parents=True, exist_ok=True)
    out = fig_dir / f"cholera_timeseries_{iso}.png"
    fig.savefig(out, dpi=150, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return out

# ---------------------------------------------------------------------------
# Plot
# ---------------------------------------------------------------------------

plt.rcParams.update({
    "font.family":        "sans-serif",
    "font.size":          10,
    "axes.spines.top":    False,
    "axes.spines.right":  False,
    "axes.grid":          True,
    "axes.grid.axis":     "y",
    "grid.alpha":         0.25,
    "grid.linewidth":     0.6,
    "figure.facecolor":   "white",
    "axes.facecolor":     "white",
    "xtick.major.size":   4,
    "ytick.major.size":   3,
})


def _draw_bars(ax, x, vals, srcs, meths, bar_width=5.5):
    """Draw coloured bars on ax, skipping assumed_zero (always sCh=0)."""
    for xi, yi, src, meth in zip(x, vals, srcs, meths):
        if meth == "assumed_zero" or yi is None:
            continue
        alpha = 0.85 if meth == "observed" else 0.45
        ax.bar(xi, yi, width=bar_width, color=COLORS[src], alpha=alpha,
               linewidth=0, align="edge")


def _style_xaxis(ax):
    ax.xaxis.set_major_locator(mdates.YearLocator(5))
    ax.xaxis.set_minor_locator(mdates.YearLocator(1))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    ax.tick_params(axis="x", which="minor", length=2, color="#aaa")
    ax.tick_params(axis="x", which="major", length=5)


def _fmt_yaxis(ax):
    ax.yaxis.set_major_formatter(mticker.FuncFormatter(
        lambda v, _: f"{int(v):,}" if v >= 1 else ("0" if v == 0 else f"{v:.1f}")))


def plot_weekly_series(iso, series, country_name, template_method):
    if not series:
        return

    # Sort and build arrays
    items   = sorted(series.items())
    mondys  = [e["monday"]           for _, e in items]
    schs    = [e["sch"]              for _, e in items]
    deaths  = [e.get("deaths")       for _, e in items]   # may be None
    srcs    = [e["source"]           for _, e in items]
    meths   = [e["method"]           for _, e in items]

    x         = mdates.date2num(mondys)
    bar_width = 5.5
    x_min     = mdates.date2num(SERIES_START)
    x_max     = mdates.date2num((mondys[-1] + timedelta(weeks=4)) if mondys else SERIES_START)

    has_deaths = any(d is not None and d > 0 for d in deaths)

    # ── Figure: two panels if deaths data exists, one panel otherwise ──────
    if has_deaths:
        fig, (ax_top, ax_bot) = plt.subplots(
            2, 1, figsize=(22, 7.5), sharex=True,
            gridspec_kw={"height_ratios": [3, 1.5], "hspace": 0.08},
        )
    else:
        fig, ax_top = plt.subplots(figsize=(22, 4.5))
        ax_bot = None
    fig.patch.set_facecolor("white")

    # ── Top panel: suspected cases ─────────────────────────────────────────
    _draw_bars(ax_top, x, schs, srcs, meths, bar_width)
    _style_xaxis(ax_top)
    _fmt_yaxis(ax_top)
    ax_top.set_ylabel("Suspected cases / week", fontsize=10)
    ax_top.set_xlim(x_min, x_max)
    if any(v > 0 for v in schs):
        ax_top.set_ylim(0, max(schs) * 1.12)

    # ── Bottom panel: reported deaths ──────────────────────────────────────
    if ax_bot is not None:
        _draw_bars(ax_bot, x, deaths, srcs, meths, bar_width)
        _style_xaxis(ax_bot)
        _fmt_yaxis(ax_bot)
        ax_bot.set_ylabel("Deaths / week", fontsize=10)
        ax_bot.set_xlim(x_min, x_max)
        nonnull = [d for d in deaths if d is not None]
        if nonnull and max(nonnull) > 0:
            ax_bot.set_ylim(0, max(nonnull) * 1.15)
        ax_bot.set_xlabel("")

    # ── Legend — shared, drawn on top panel ───────────────────────────────
    obs_srcs    = {e["source"] for e in series.values() if e["method"] == "observed"}
    disagg_srcs = {e["source"] for e in series.values()
                   if e["method"] not in ("observed", "documented_zero", "assumed_zero")}
    legend_items = []
    for src_label in ("JHU", "WHO", "AI"):
        color = COLORS[src_label]
        if src_label in obs_srcs:
            legend_items.append(mpatches.Patch(
                facecolor=color, alpha=0.85, label=f"{src_label} (observed)"))
        if src_label in disagg_srcs:
            legend_items.append(mpatches.Patch(
                facecolor=color, alpha=0.45, label=f"{src_label} (Fourier disaggregated)"))
    ax_top.legend(handles=legend_items, loc="upper right", fontsize=9,
                  frameon=False, ncol=len(legend_items))

    # ── Subtitle & title on top panel ─────────────────────────────────────
    n_obs      = sum(1 for m in meths if m == "observed")
    n_disagg   = sum(1 for m in meths if m.startswith("fourier"))
    n_doc_zero = sum(1 for m in meths if m == "documented_zero")
    n_assumed  = sum(1 for m in meths if m == "assumed_zero")
    src_counts = {s: sum(1 for ss in srcs if ss == s) for s in ("JHU", "WHO", "AI")}
    src_parts  = [f"{s}: {n} wks" for s, n in src_counts.items() if n > 0]

    _km = re.search(r'_k(\d+)$', template_method)
    _k_str = f"K={_km.group(1)}" if _km else ""
    if template_method.startswith("country"):
        tmpl_label = f"country-specific seasonal template ({_k_str})"
    elif template_method.startswith("regional_"):
        region = re.sub(r'_k\d+$', '', template_method).replace("regional_", "")
        tmpl_label = f"regional seasonal template — {region} ({_k_str})"
    else:
        tmpl_label = f"continental seasonal template ({_k_str})"

    sub = (f"Observed: {n_obs}  |  Fourier disaggregated: {n_disagg}  |  "
           f"Documented zero: {n_doc_zero}  |  Assumed zero: {n_assumed}  |  "
           f"{tmpl_label}  |  " + "  ".join(src_parts))
    ax_top.text(0.0, 1.01, sub, transform=ax_top.transAxes,
                fontsize=8, color="#888", va="bottom", ha="left")
    ax_top.set_title(
        f"{country_name}  ({iso})  —  Weekly Cholera Surveillance",
        fontsize=13, fontweight="bold", color="#222", pad=22, loc="left",
    )

    fig.tight_layout()
    FIG_DIR.mkdir(parents=True, exist_ok=True)
    out = FIG_DIR / f"cholera_timeseries_{iso}.png"
    fig.savefig(out, dpi=150, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return out

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def load_country_map():
    with open(REF_DIR / "country_mapping.json") as f:
        raw = json.load(f)
    return {
        iso: meta
        for iso, meta in raw["countries"].items()
        if meta.get("mosaic_framework")
    }


def parse_args(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iso", nargs="+", metavar="ISO",
                    help="build only these countries (default: all 40 MOSAIC). "
                         "Seasonal templates are still built from the full pool.")
    ap.add_argument("--as-of", metavar="YYYY-MM-DD",
                    help="series end date (default: today). Pin it for "
                         "reproducible output (py/regression_snapshot.py).")
    ap.add_argument("--out-dir", metavar="DIR",
                    help="write weekly CSVs to DIR/{ISO}/ instead of data/{ISO}/")
    ap.add_argument("--no-plots", action="store_true", help="skip the PNG figures")
    return ap.parse_args(argv)


def main(argv=None):
    global SERIES_END
    args = parse_args(argv)
    if args.as_of:
        SERIES_END = date.fromisoformat(args.as_of)
    out_dir = Path(args.out_dir) if args.out_dir else None

    country_map = load_country_map()
    iso_to_name = {
        iso: meta.get("name", iso) for iso, meta in country_map.items()
    }
    targets = sorted(country_map)
    if args.iso:
        # MOSAIC or named pilot countries (reference/pipeline_countries.json).
        # A pilot is built only when named; the default run is the 40.
        try:
            targets = scope.resolve_isos(args.iso)
        except ValueError as e:
            raise SystemExit(str(e))
    for iso in targets:
        iso_to_name.setdefault(iso, scope.country_name(iso))

    print(f"Building seasonal templates for {len(country_map)} countries…")
    templates = build_all_templates(country_map)

    n_country  = sum(1 for _, (_, m) in templates.items() if m.startswith("country"))
    n_regional = sum(1 for _, (_, m) in templates.items() if m.startswith("regional"))
    n_cont     = sum(1 for _, (_, m) in templates.items() if m.startswith("continental"))
    print(f"  Country-specific: {n_country}  |  Regional: {n_regional}  "
          f"|  Continental fallback: {n_cont}")

    csvs, plots = [], []
    for iso in targets:
        d = DATA_DIR / iso
        if not d.is_dir():
            continue

        template_info = templates.get(iso)
        if template_info is None:
            continue

        diag = {}
        presence = None if _is_typed(iso) else load_presence(iso, d)
        series = process_country(iso, template_info, diag, presence=presence)
        if diag.get("typed"):
            csv_path = write_typed_outputs(iso, series, diag, out_dir)
            csvs.append(csv_path)
            if not args.no_plots:
                plots.append(plot_typed_series(iso, series, diag["confirmed"],
                                               iso_to_name.get(iso, iso),
                                               BASE_DIR / "figures" / "pilot" / iso))
            n_obs = sum(1 for e in series.values() if e["method"] == "observed")
            n_und = sum(1 for e in series.values() if e["method"] == "undistributed")
            prov = sorted({f"{p['source_key']}:{p['TL'][:4]}" for p in diag["periods"]
                           if p["status"] == "provisional"})
            print(f"  {iso} [typed pilot path]: suspected {n_obs} observed + {n_und} undistributed wks; "
                  f"confirmed {len(diag['confirmed'])} observed wks; "
                  f"{len(diag['periods'])} period totals; {len(diag['holdout'])} rows held out "
                  f"(see data/{iso}/builder_holdout.csv)")
            if prov:
                print(f"      {len(prov)} period totals rest on PROVISIONAL count types "
                      f"(status column of data/{iso}/cholera_period_totals_{iso}.csv), e.g. "
                      f"{', '.join(prov[-5:])}")
            continue
        if not series:
            # A header-only file, so a stale series from an earlier build cannot
            # survive for MOSAIC to read.
            csvs.append(write_weekly_csv(iso, series, out_dir))
            write_presence_review(iso, [], out_dir)
            print(f"  {iso}: no data (header-only CSV written)")
            continue

        n_weeks  = len(series)
        n_nonzero = sum(1 for e in series.values() if e["sch"] > 0)
        tmpl_meth = template_info[1]

        csv_path = write_weekly_csv(iso, series, out_dir)
        csvs.append(csv_path)
        write_presence_review(iso, diag["presence_conflicts"], out_dir)

        if not args.no_plots:
            fig_path = plot_weekly_series(
                iso, series,
                country_name=iso_to_name.get(iso, iso),
                template_method=tmpl_meth,
            )
            plots.append(fig_path)

        print(f"  {iso}: {n_weeks} weeks total, {n_nonzero} non-zero  "
              f"[template: {tmpl_meth}]  (sub-weekly dropped {diag['subweekly_dropped']}, "
              f"aggregates skipped: residual {diag['residual_skipped']}, "
              f"coverage {diag['coverage_skipped']}; JHU non-primary dropped "
              f"{diag['jhu_nonprimary_dropped']}; presence: {diag['presence_zero_dropped']} "
              f"inferred/assumed zeros left out, {len(diag['presence_conflicts'])} zero weeks "
              f"to review)")

    print(f"\nDone.  {len(csvs)} CSVs and {len(plots)} plots written.")
    print(f"  CSVs:  {out_dir or 'data'}/{{ISO}}/cholera_weekly_{{ISO}}.csv")
    for d in sorted({str(Path(p).parent.relative_to(BASE_DIR)) for p in plots if p}):
        print(f"  Plots: {d}/")


if __name__ == "__main__":
    main()
