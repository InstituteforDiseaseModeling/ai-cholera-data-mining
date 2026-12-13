#!/usr/bin/env python3
"""
Checks for the national weekly series, data/{ISO}/cholera_weekly_{ISO}.csv,
which MOSAIC-pkg reads (R/process_AI_cholera_data.R reads EVERY file named
^cholera_weekly_.*\\.csv$ under data/). Exits non-zero on any ERROR.

ERROR
  files    a file MOSAIC would read that is not a country's series (or a typed
           pilot's cholera_weekly_confirmed_{ISO}.csv); a missing series; rows
           whose iso_code is not the file's country
  weeks    duplicate (year, iso_week); an invalid ISO week; week_start/week_end
           not its Monday/Sunday; a week before 1970 or starting after --as-of
  values   unreadable, NaN or negative numbers; blank sCh (except a pilot's
           undistributed weeks); deaths > sCh
  domains  disaggregation_method observed, documented_zero, inferred_zero,
           assumed_zero or fourier_* (typed pilots: undistributed; no zeros
           under zero_policy none), and zero methods carry sCh 0; source WHO,
           JHU or AI, and "none" exactly for assumed_zero; confidence_weight in
           (0, 1], 0.5 for assumed_zero, at most 0.6 for inferred_zero
  presence an inferred_zero or assumed_zero week overlapping presence evidence
           in data/{ISO}/cholera_presence_ai.csv (national rows, and
           sub-national rows of at most 366 days, the rule the builder applies)
  CFR      a fourier week with deaths == sCh > 0 unless a national row of the
           same source overlapping it reports as many deaths as cases
WARN
  annual   a calendar year whose series total is more than 25% above its best
           annual row (WHO > JHU > AI, then confidence), or below 90% of its
           smallest. Annual rows run 1 Jan - 31 Dec with a positive count; JHU
           rows marked Primary: False are not used.
INFO
  presence per country, the zero weeks the builder keeps although presence
           evidence overlaps them (documented_zero, observed or fourier weeks
           with sCh 0; same presence rows as the ERROR check), by method. They
           are for the data lane to review in the source rows.

The rules are re-implemented here from the CSVs, not imported from the builder,
so a builder bug cannot hide itself.

Usage: python3 -B py/validate_weekly_series.py [ISO ...] [--out-dir DIR] [--as-of YYYY-MM-DD]
  ISO       default: the 40 MOSAIC countries (pilots only when named)
  --out-dir the series to check, as DIR/{ISO}/ (default data/); source rows
            and presence evidence are always read from data/{ISO}/
"""

import argparse
import csv
import math
import os
import re
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scope  # noqa: E402

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SERIES_RE = re.compile(r"^cholera_weekly_.*\.csv$")   # MOSAIC's list.files pattern
FIRST_YEAR = 1970
ZERO_METHODS = {"documented_zero", "inferred_zero", "assumed_zero"}
FOURIER_RE = re.compile(r"^fourier_(country|regional_[A-Za-z ]+)_k\d+$")
PRIORITY = {"WHO": 3, "JHU": 2, "AI": 1}
SOURCE_FILES = {"WHO": "who", "JHU": "jhu", "AI": "ai"}
ASSUMED_ZERO_CONF = 0.5
INFERRED_ZERO_MAX = 0.6
PRESENCE_SUBNATIONAL_MAX_DAYS = 366
ANNUAL_ABOVE, ANNUAL_BELOW = 1.25, 0.90
COLS = ["iso_code", "year", "iso_week", "week_start", "week_end", "deaths", "source",
        "confidence_weight", "disaggregation_method"]
EXAMPLES = 3


def num(v):
    """Float of a cell; None when blank; ValueError when unreadable, NaN, infinite or < 0."""
    v = (v or "").strip()
    if not v:
        return None
    x = float(v)
    if not math.isfinite(x) or x < 0:
        raise ValueError(v)
    return x


def day(v):
    try:
        return date.fromisoformat((v or "").strip())
    except ValueError:
        return None


def is_typed(iso):
    st = scope.settings(iso)
    return bool(st["count_basis_table"] or st["zero_policy"] == "none"
                or st["template_pool"] == "none")


class Report:
    def __init__(self):
        self.found = defaultdict(list)   # (level, iso, what) -> examples
        self.order = []
        self.presence_zero_weeks = {}    # iso -> zero weeks overlapping presence (INFO)

    def add(self, level, iso, what, example=""):
        k = (level, iso, what)
        if k not in self.found:
            self.order.append(k)
        self.found[k].append(example)

    def lines(self, level):
        out = []
        for k in self.order:
            if k[0] != level:
                continue
            ex = [e for e in self.found[k] if e]
            n = len(self.found[k])
            more = f", e.g. {'; '.join(ex[:EXAMPLES])}" if ex else ""
            out.append(f"{k[1]}: {k[2]}" + (f" ({n})" if n > 1 else "") + more)
        return out


# ---------------------------------------------------------------------------
# Inputs: source rows and presence evidence, read straight from data/{ISO}/
# ---------------------------------------------------------------------------

def national_rows(iso, data_dir):
    """National rows with a readable count: source, tl, tr, sch, deaths, conf, primary."""
    nat = set(scope.national_codes(iso))
    out = []
    for label, stem in SOURCE_FILES.items():
        f = data_dir / iso / f"cholera_data_{stem}.csv"
        if not f.exists():
            continue
        with open(f, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                if (r.get("Location") or "").strip() not in nat:
                    continue
                tl, tr = day(r.get("TL")), day(r.get("TR"))
                try:
                    sch, deaths, conf = (num(r.get(c)) for c in ("sCh", "deaths", "confidence_weight"))
                except ValueError:
                    continue
                if not tl or not tr or tr < tl or sch is None:
                    continue
                note = (r.get("processing_notes") or "").lower()
                jhu = re.search(r"primary: (true|false), phantom: (true|false)", note) \
                    if label == "JHU" else None
                out.append({"source": label, "tl": tl, "tr": tr, "sch": sch, "deaths": deaths,
                            "conf": conf or 0.0,
                            "primary": not (jhu and jhu.group(1) == "false")})
    return out


def presence_rows(iso, data_dir):
    f = data_dir / iso / "cholera_presence_ai.csv"
    if not f.exists():
        return []
    nat = set(scope.national_codes(iso))
    out = []
    with open(f, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            loc = (r.get("Location") or "").strip()
            tl, tr = day(r.get("TL")), day(r.get("TR"))
            if not scope.location_belongs(loc, iso) or not tl or not tr or tr < tl:
                continue
            if loc in nat or (tr - tl).days <= PRESENCE_SUBNATIONAL_MAX_DAYS:
                out.append((tl, tr, loc))
    return out


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

def stray_files(out_dir, isos_in_scope, rep):
    """Every file MOSAIC would read must be a country's own series."""
    for root, _, files in os.walk(out_dir):
        for name in files:
            if not SERIES_RE.match(name):
                continue
            p = Path(root) / name
            iso = p.parent.name
            ok = p.parent.parent == out_dir and iso in isos_in_scope and (
                name == f"cholera_weekly_{iso}.csv"
                or (name == f"cholera_weekly_confirmed_{iso}.csv" and is_typed(iso)))
            if not ok:
                rep.add("ERROR", iso if iso in isos_in_scope else "-",
                        "file MOSAIC would read that is not a country series",
                        str(p.relative_to(out_dir)))


def check_series(iso, path, value_col, as_of, rep, presence=(), source_rows=()):
    """Row checks for one file; returns {(year, week): row} of readable rows."""
    typed = is_typed(iso)
    zero_policy = scope.settings(iso)["zero_policy"]
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in COLS + [value_col] if c not in (reader.fieldnames or [])]
        if missing:
            rep.add("ERROR", iso, f"{path.name} lacks columns {missing}")
            return {}
        rows = list(reader)
    weeks = {}
    for r in rows:
        tag = f"{r['year']}-W{r['iso_week']}"
        if r["iso_code"] != iso:
            rep.add("ERROR", iso, f"{path.name}: iso_code is not {iso}", f"{tag} {r['iso_code']!r}")
        try:
            mon = date.fromisocalendar(int(r["year"]), int(r["iso_week"]), 1)
        except (TypeError, ValueError):
            rep.add("ERROR", iso, f"{path.name}: invalid ISO week", tag)
            continue
        key = (int(r["year"]), int(r["iso_week"]))
        if key in weeks:
            rep.add("ERROR", iso, f"{path.name}: duplicate week", tag)
            continue
        if (r["week_start"], r["week_end"]) != (mon.isoformat(), (mon + timedelta(6)).isoformat()):
            rep.add("ERROR", iso, f"{path.name}: week_start/week_end are not the ISO week's "
                    "Monday/Sunday", f"{tag} {r['week_start']}..{r['week_end']}")
        if key[0] < FIRST_YEAR:
            rep.add("ERROR", iso, f"{path.name}: week before {FIRST_YEAR}", tag)
        if mon > as_of:
            rep.add("ERROR", iso, f"{path.name}: week starts after {as_of}", tag)
        try:
            v, deaths, conf = (num(r[c]) for c in (value_col, "deaths", "confidence_weight"))
        except ValueError:
            rep.add("ERROR", iso, f"{path.name}: unreadable, NaN or negative number",
                    f"{tag} {value_col}={r[value_col]!r} deaths={r['deaths']!r} "
                    f"confidence_weight={r['confidence_weight']!r}")
            continue
        m, src = r["disaggregation_method"], r["source"]
        weeks[key] = {"mon": mon, "v": v, "deaths": deaths, "method": m, "source": src}

        if v is None and not (typed and m == "undistributed"):
            rep.add("ERROR", iso, f"{path.name}: blank {value_col}", f"{tag} {m}")
        if m == "undistributed" and v is not None:
            rep.add("ERROR", iso, f"{path.name}: undistributed week carries a value", tag)
        if deaths is not None and v is not None and deaths > v:
            rep.add("ERROR", iso, f"{path.name}: deaths > {value_col}", f"{tag} {deaths:g} > {v:g}")
        known = m in ("observed",) or m in ZERO_METHODS or FOURIER_RE.match(m) \
            or (typed and m == "undistributed")
        if not known or (m in ZERO_METHODS and zero_policy == "none"):
            rep.add("ERROR", iso, f"{path.name}: disaggregation_method not allowed", f"{tag} {m!r}")
        if m in ZERO_METHODS and (v or deaths):
            rep.add("ERROR", iso, f"{path.name}: {m} week with cases or deaths", tag)
        if (src == "none") != (m == "assumed_zero") or (src != "none" and src not in PRIORITY):
            rep.add("ERROR", iso, f"{path.name}: source not allowed for its method",
                    f"{tag} {m} {src!r}")
        if conf is None or not 0 < conf <= 1 \
                or (m == "assumed_zero" and conf != ASSUMED_ZERO_CONF) \
                or (m == "inferred_zero" and conf > INFERRED_ZERO_MAX):
            rep.add("ERROR", iso, f"{path.name}: confidence_weight out of range for its method",
                    f"{tag} {m} {r['confidence_weight']!r}")

        sun = mon + timedelta(6)
        if m in ("inferred_zero", "assumed_zero"):
            hit = next((p for p in presence if p[0] <= sun and p[1] >= mon), None)
            if hit:
                rep.add("ERROR", iso, f"{path.name}: {m} week overlaps presence evidence",
                        f"{tag} vs {hit[2]} {hit[0]}..{hit[1]}")
        if FOURIER_RE.match(m) and v and deaths is not None and deaths >= v:
            if not any(s["source"] == src and s["tl"] <= sun and s["tr"] >= mon and s["sch"] > 0
                       and s["deaths"] == s["sch"] for s in source_rows):
                rep.add("ERROR", iso, f"{path.name}: 100% CFR fourier week with no 100% CFR "
                        "source row", f"{tag} {src} {v:g}/{deaths:g}")
    return weeks


def presence_info(iso, weeks, presence, rep):
    """INFO: zero weeks other than inferred/assumed zeros that presence evidence
    overlaps. The builder keeps their value; the count goes to the data lane."""
    by_method, first = defaultdict(int), None
    for (y, wk), w in sorted(weeks.items()):
        if w["v"] != 0 or w["method"] in ("inferred_zero", "assumed_zero"):
            continue
        sun = w["mon"] + timedelta(6)
        hit = next((p for p in presence if p[0] <= sun and p[1] >= w["mon"]), None)
        if hit:
            by_method[w["method"]] += 1
            first = first or f"{y}-W{wk} {w['method']} vs {hit[2]} {hit[0]}..{hit[1]}"
    if by_method:
        n = sum(by_method.values())
        rep.presence_zero_weeks[iso] = n
        split = ", ".join(f"{m} {c}" for m, c in sorted(by_method.items()))
        rep.add("INFO", iso, f"{n} zero week{'s' if n > 1 else ''} overlap presence "
                f"evidence ({split})", first)


def annual_check(iso, weeks, source_rows, as_of, rep):
    totals = defaultdict(float)
    for w in weeks.values():
        totals[w["mon"].year] += w["v"] or 0.0
    annual = defaultdict(list)
    for s in source_rows:
        y = s["tl"].year
        if s["primary"] and s["sch"] > 0 and (s["tl"], s["tr"]) == (date(y, 1, 1), date(y, 12, 31)):
            annual[y].append(s)
    for y, rows in sorted(annual.items()):
        if y < FIRST_YEAR or date(y, 12, 31) > as_of:
            continue
        t = totals.get(y, 0.0)
        best = max(rows, key=lambda s: (PRIORITY[s["source"]], s["conf"], s["sch"]))
        low = min(rows, key=lambda s: s["sch"])
        if t > ANNUAL_ABOVE * best["sch"]:
            rep.add("WARN", iso, "annual series total > 125% of the best annual row",
                    f"{y} {t:,.0f} vs {best['source']} {best['sch']:,.0f}")
        elif t < ANNUAL_BELOW * low["sch"]:
            rep.add("WARN", iso, "annual series total < 90% of the smallest annual row",
                    f"{y} {t:,.0f} vs {low['source']} {low['sch']:,.0f}")


def validate(isos, out_dir, data_dir=DATA_DIR, as_of=None):
    """Run every check; returns a Report."""
    as_of = as_of or date.today()
    out_dir, data_dir = Path(out_dir), Path(data_dir)
    rep = Report()
    stray_files(out_dir, set(scope.mosaic_isos()) | set(scope.pilot_isos()), rep)
    for iso in isos:
        path = out_dir / iso / f"cholera_weekly_{iso}.csv"
        if not path.exists():
            rep.add("ERROR", iso, f"missing {path.name}")
            continue
        src, presence = national_rows(iso, data_dir), presence_rows(iso, data_dir)
        weeks = check_series(iso, path, "sCh", as_of, rep, presence, src)
        presence_info(iso, weeks, presence, rep)
        if is_typed(iso):
            conf_path = out_dir / iso / f"cholera_weekly_confirmed_{iso}.csv"
            if conf_path.exists():
                check_series(iso, conf_path, "cCh", as_of, rep)
        else:
            annual_check(iso, weeks, src, as_of, rep)
    return rep


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("iso", nargs="*", help="countries (default: the 40 MOSAIC countries)")
    ap.add_argument("--out-dir", default=str(DATA_DIR), help="series root, DIR/{ISO}/")
    ap.add_argument("--as-of", help="latest allowed week start (default today)")
    args = ap.parse_args(argv)
    try:
        isos = scope.resolve_isos(args.iso)
    except ValueError as e:
        raise SystemExit(str(e))
    rep = validate(isos, args.out_dir, DATA_DIR,
                   date.fromisoformat(args.as_of) if args.as_of else None)
    infos, warns, errors = rep.lines("INFO"), rep.lines("WARN"), rep.lines("ERROR")
    for i in infos:
        print("INFO ", i)
    for w in warns:
        print("WARN ", w)
    for e in errors:
        print("ERROR", e)
    pz = rep.presence_zero_weeks
    print(f"\n{len(isos)} countries: {len(errors)} errors, {len(warns)} warnings; "
          f"INFO: {sum(pz.values())} zero weeks overlap presence evidence in {len(pz)} countries")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
