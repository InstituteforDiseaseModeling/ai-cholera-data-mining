#!/usr/bin/env python3
"""
Convert WHO dashboard data to the AI cholera data mining workflow format.

Reads WHO's weekly cholera extract from ees-cholera-mapping
(cholera_country_weekly.csv) and writes, for each selected country,
data/{ISO}/cholera_data_who.csv and data/{ISO}/metadata_who.csv.

WHO EPI-WEEKS ARE NOT ISO WEEKS - dates come from WHO, not from arithmetic
--------------------------------------------------------------------------
This script used to turn a WHO week number into ISO week N of the same year.
WHO's epi-week numbering is its own, and for 2026 it is offset by one, so every
2026 row landed a week early: data/NGA/cholera_data_who.csv showed 855 cases at
ISO week 18 where the true value for that week is 56.

Week start dates are read from reference/who_epiweek_calendar.json, cached from
the date_wk field of WHO's own cholera_adm0_week FeatureServer by
py/fetch_who_epiweek_calendar.py. Measured offset (ISO week - WHO epiwk) over
5,118 service records: 2023 = 0, 2024 = 0, 2025 = 0, 2026 = +1.

A missing calendar week stops the run. If any week to be converted is absent
from the calendar (or the calendar cannot be read), the converter lists the
missing weeks, writes nothing and exits 1. Refresh the calendar with
`python3 py/fetch_who_epiweek_calendar.py` and run again. --allow-iso-fallback
converts anyway and dates those weeks by ISO-week arithmetic, which is right
for 2023-2025 and a week early for 2026; every such row says so in its
processing_notes.

The 336 rows generated with the old arithmetic were repaired once by
py/fix_who_week_shift.py. That one-off script has since been removed; it
remains in git history (added in commit e9099917).

Writing
-------
Nothing is ever appended. (Earlier versions concatenated onto an existing
cholera_data_who.csv, so a second run duplicated every row.)

  default    countries whose cholera_data_who.csv or metadata_who.csv already
             exists are skipped; only countries with neither file are written.
  --refresh  rebuild both files for the selected countries from the extract.
             Each file is written to a temporary file beside it and moved into
             place with os.replace, so a reader sees the old file or the
             complete new one, never a mix. --force is a deprecated alias.

Every check runs before the first write: extract readable, weeks and counts
well formed, no duplicate country-weeks, every week in the calendar, every
target writable. If one fails, nothing is written.

The baselines are normally locked read-only by py/protect_baselines.py. A run
that would overwrite a locked file stops before writing anything and asks you
to run `python3 py/protect_baselines.py unlock` first. Run
`python3 py/protect_baselines.py lock` afterwards: that makes the files
read-only again and records their new checksums.

Usage:
    python3 py/convert_who_to_workflow.py                       # new countries only
    python3 py/convert_who_to_workflow.py --only NGA,KEN --refresh
    python3 py/convert_who_to_workflow.py --only NPL            # pilots only when named

Exit status: 0 success (including nothing to do); 1 conversion refused or a
write failed; 2 usage error (unknown flag, unknown country code).
"""

import argparse
import csv
import io
import json
import logging
import os
import stat
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scope  # noqa: E402

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = ROOT / "data"
DEFAULT_CALENDAR = ROOT / "reference" / "who_epiweek_calendar.json"
# WHO_DATA_PATH overrides the default location of the extract; --who-data
# overrides both.
DEFAULT_WHO_DATA = Path(os.environ.get(
    "WHO_DATA_PATH",
    ROOT.parent / "ees-cholera-mapping" / "data" / "cholera" / "who" / "awd"
    / "cholera_country_weekly.csv"))

DATA_FILE = "cholera_data_who.csv"
META_FILE = "metadata_who.csv"
DATA_COLUMNS = ['Index', 'Location', 'TL', 'TR', 'deaths', 'sCh', 'cCh', 'CFR',
                'reporting_date', 'source_index', 'source', 'confidence_weight',
                'processing_notes', 'source_database']
META_COLUMNS = ['Index', 'Source', 'URL', 'Description', 'TL', 'TR',
                'Reliability_Level', 'source_database']
EXTRACT_COLUMNS = ('country', 'year', 'week', 'cases_by_week', 'deaths_by_week')
UNLOCK_HINT = ("Run `python3 py/protect_baselines.py unlock` first, then "
               "`python3 py/protect_baselines.py lock` after the conversion to "
               "make the baselines read-only again and record their new checksums.")

# WHO country names to ISO code mapping (MOSAIC framework countries only).
# Keys must match the exact uppercase country names in cholera_country_weekly.csv
# (note CÔTE D'IVOIRE uses a curly apostrophe there).
#
# Audited 2026-09-18 against the live source, which carries 43 countries. A
# previous comment asserted Ghana/Kenya/Togo/Uganda were "not present in WHO
# source data" - they are present. Seven further MOSAIC countries were never
# mapped at all and consequently had no WHO baseline: CAF, CIV, CMR, NER, SWZ,
# TCD, ZAF. Their gap analysis therefore rested on JHU alone, which ends
# 2025-03-27.
#
# Still genuinely absent from the WHO weekly feed (do not add): BEN BFA BWA ERI
# GAB GIN GMB GNB GNQ LBR MLI MRT SEN SLE.
WHO_TO_ISO_MAPPING = {
    "ANGOLA": "AGO",
    "BURUNDI": "BDI",
    "CAMEROON": "CMR",
    "CENTRAL AFRICAN REPUBLIC": "CAF",
    "CHAD": "TCD",
    "CÔTE D’IVOIRE": "CIV",
    "ESWATINI": "SWZ",
    "GHANA": "GHA",
    "KENYA": "KEN",
    "NIGER": "NER",
    "SOUTH AFRICA": "ZAF",
    "TOGO": "TGO",
    "UGANDA": "UGA",
    "CONGO": "COG",  # Republic of the Congo (WHO uses 'CONGO', not 'REPUBLIC OF THE CONGO')
    "DEMOCRATIC REPUBLIC OF THE CONGO": "COD",
    "ETHIOPIA": "ETH",
    "MALAWI": "MWI",
    "MOZAMBIQUE": "MOZ",
    "NAMIBIA": "NAM",
    "NIGERIA": "NGA",
    "RWANDA": "RWA",
    "SOMALIA": "SOM",
    "SOUTH SUDAN": "SSD",
    "UNITED REPUBLIC OF TANZANIA": "TZA",
    "ZAMBIA": "ZMB",
    "ZIMBABWE": "ZWE"
}


class Refused(Exception):
    """A pre-write check failed; nothing has been written."""


def load_calendar(path):
    """WHO epi-week -> week-start date ('YYYY-WW' -> 'YYYY-MM-DD').

    Returns None when the file is missing or unreadable. Raises Refused when a
    date in it is malformed, since a bad entry would mis-date every row of
    that week.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            weeks = json.load(fh).get("weeks", {})
    except (OSError, ValueError, AttributeError):
        return None
    bad = []
    for key, start in weeks.items():
        try:
            datetime.strptime(start, "%Y-%m-%d")
        except (TypeError, ValueError):
            bad.append(f"{key}: {start!r}")
    if bad:
        raise Refused(f"{path} has malformed week-start dates: {bad[:10]}")
    return weeks


def week_key(year, week):
    return f"{int(year)}-{int(week):02d}"


def iso_week_start(year, week):
    """Monday of ISO week `week` of `year` - the old arithmetic.

    Correct whenever WHO's epi-week matches the ISO week (2023-2025); a week
    early for 2026. Used only with --allow-iso-fallback.
    """
    jan1 = datetime(year, 1, 1)
    first_monday = jan1 - timedelta(days=jan1.weekday())
    if jan1.weekday() > 3:  # Jan 1 on Fri/Sat/Sun: ISO week 1 starts after it
        first_monday += timedelta(days=7)
    return first_monday + timedelta(weeks=week - 1)


def week_to_date_range(year, week, calendar, allow_fallback=False):
    """(TL, TR, used_fallback) for a WHO year and epi-week.

    Prefers WHO's own published week-start date. Without a calendar entry it
    raises KeyError unless allow_fallback is set.
    """
    start = (calendar or {}).get(week_key(year, week))
    if start:
        tl = datetime.strptime(start, "%Y-%m-%d")
        fallback = False
    elif allow_fallback:
        tl = iso_week_start(year, week)
        fallback = True
    else:
        raise KeyError(week_key(year, week))
    return (tl.strftime("%Y-%m-%d"), (tl + timedelta(days=6)).strftime("%Y-%m-%d"),
            fallback)


def calculate_cfr(cases, deaths):
    """Case fatality rate as a percentage; None when uncomputable."""
    if cases is None or deaths is None or cases == 0:
        return None
    return round((deaths / cases) * 100, 2)


def _number(text):
    """Extract cell -> float, or None when blank. Raises ValueError otherwise."""
    text = (text or "").strip()
    if text == "" or text.lower() == "nan":
        return None
    return float(text)


def _note_value(value):
    # The note has always quoted the extract's float rendering ("72.0") and
    # pandas' "nan" for a blank cell. Kept byte-for-byte so a refresh of an
    # unchanged week does not rewrite its note.
    return "nan" if value is None else repr(value)


def read_extract(path):
    """Rows of the WHO extract, grouped by uppercase WHO country name.

    Returns {country: [(year, week, cases, deaths), ...]} plus a list of
    problems (malformed cells). Counts are floats or None.
    """
    by_country, problems = defaultdict(list), []
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in EXTRACT_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise Refused(f"{path} lacks columns {missing}")
        for line_no, row in enumerate(reader, start=2):
            country = (row["country"] or "").strip()
            try:
                year, week = int(float(row["year"])), int(float(row["week"]))
                cases, deaths = _number(row["cases_by_week"]), _number(row["deaths_by_week"])
            except (TypeError, ValueError):
                problems.append((country, f"line {line_no}: unreadable year/week/count "
                                          f"{[row.get(c) for c in EXTRACT_COLUMNS[1:]]}"))
                continue
            by_country[country].append((year, week, cases, deaths, line_no))
    return by_country, problems


def check_country_rows(rows):
    """Problems in one country's extract rows that would corrupt the output."""
    problems, seen = [], {}
    for year, week, cases, deaths, line_no in rows:
        if not 1 <= week <= 53:
            problems.append(f"line {line_no}: week {week} of {year} is not 1-53")
        for name, v in (("cases", cases), ("deaths", deaths)):
            if v is not None and (v < 0 or v != int(v)):
                problems.append(f"line {line_no}: {name} {v} is not a non-negative integer")
        if (year, week) in seen:
            problems.append(f"line {line_no}: week {week} of {year} repeats line {seen[(year, week)]}")
        seen.setdefault((year, week), line_no)
    return problems


def convert_country(iso, who_country, rows, calendar, allow_fallback):
    """Build (metadata rows, data rows) for one country, Index columns included."""
    rows = sorted(rows, key=lambda r: (r[0], r[1]))
    years = sorted({r[0] for r in rows})
    location = f"{scope.location_prefix(iso)}::{iso}"
    meta, data = [], []
    for meta_index, year in enumerate(years, start=1):
        year_rows = [r for r in rows if r[0] == year]
        start, _, _ = week_to_date_range(year, year_rows[0][1], calendar, allow_fallback)
        _, end, _ = week_to_date_range(year, year_rows[-1][1], calendar, allow_fallback)
        source = f'WHO Cholera Surveillance Dashboard ({year})'
        meta.append({
            'Index': meta_index,
            'Source': source,
            'URL': 'https://extranet.who.int/publicemergency/',
            'Description': (f'WHO cholera surveillance data for {who_country} in {year}. '
                            f'Weekly reporting from WHO emergency surveillance dashboard. '
                            f'{len(year_rows)} weekly observations.'),
            'TL': start,
            'TR': end,
            'Reliability_Level': 1,
            'source_database': 'WHO',
        })
        for _, week, cases, deaths, _ in year_rows:
            if cases is None and deaths is None:
                continue
            tl, tr, fallback = week_to_date_range(year, week, calendar, allow_fallback)
            cfr = calculate_cfr(cases, deaths)
            # A reported zero is DATA, not a missing value. Writing None for
            # `cases == 0` made a WHO week that explicitly reported no cholera
            # indistinguishable from a week WHO never covered, which silently
            # deleted 622 documented-zero weeks from the coverage analysis and
            # manufactured phantom surveillance gaps in 2025-2026 - the highest
            # search-priority period. Only a genuine blank is missing.
            notes = (f'WHO dashboard data: {_note_value(cases)} cases, {_note_value(deaths)} '
                     f'deaths reported for week {week} of {year}. Converted from weekly '
                     f'surveillance data.')
            if fallback:
                notes += (f' Week start date derived by ISO-week arithmetic: no WHO '
                          f'calendar entry for {week_key(year, week)}, so the date may '
                          f'be a week early.')
            data.append({
                'Index': len(data) + 1,
                'Location': location,
                'TL': tl,
                'TR': tr,
                'deaths': '' if deaths is None else int(deaths),
                'sCh': '' if cases is None else int(cases),
                'cCh': '',  # the WHO dashboard does not separate confirmed cases
                'CFR': '' if cfr is None else cfr,
                'reporting_date': tr,  # end of the week
                'source_index': meta_index,
                'source': source,
                'confidence_weight': 0.9,  # WHO official data
                'processing_notes': notes,
                'source_database': 'WHO',
            })
    return meta, data


def render_csv(columns, rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=columns, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def write_country(country_dir, meta_text, data_text):
    """Write both files via temporary files and os.replace.

    Both temporary files are complete before either target is replaced, so a
    failure while writing leaves both targets untouched.
    """
    country_dir.mkdir(parents=True, exist_ok=True)
    umask = os.umask(0)
    os.umask(umask)
    temps = []
    try:
        for name, text in ((META_FILE, meta_text), (DATA_FILE, data_text)):
            target = country_dir / name
            # mkstemp creates 0600; give the new file the permissions the old
            # one had (or the usual umask default) so readers keep access.
            mode = (stat.S_IMODE(target.stat().st_mode) if target.exists()
                    else 0o666 & ~umask)
            fd, tmp = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=country_dir)
            temps.append((tmp, target))
            os.fchmod(fd, mode)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
        for tmp, target in temps:
            os.replace(tmp, target)
    finally:
        for tmp, _ in temps:
            if os.path.exists(tmp):
                os.unlink(tmp)


def not_writable(country_dir):
    """Paths that block writing this country's files (read-only target or dir)."""
    blocked = [country_dir / n for n in (DATA_FILE, META_FILE)
               if (country_dir / n).exists() and not os.access(country_dir / n, os.W_OK)]
    probe = country_dir if country_dir.exists() else country_dir.parent
    if probe.exists() and not os.access(probe, os.W_OK):
        blocked.append(probe)
    return blocked


def parse_args(argv):
    ap = argparse.ArgumentParser(
        prog="convert_who_to_workflow.py",
        description="Convert WHO's weekly cholera extract into data/{ISO}/cholera_data_who.csv "
                    "and data/{ISO}/metadata_who.csv. Never appends; writes nothing unless "
                    "every check passes.",
        epilog="Without --refresh, countries that already have either file are skipped. "
               "Exit status: 0 success, 1 refused or failed, 2 usage error.")
    ap.add_argument("--only", action="append", metavar="ISO[,ISO...]",
                    help="convert only these countries (comma-separated; repeatable). "
                         "Pilot countries are converted only when named here. "
                         "Default: every MOSAIC country in the WHO feed.")
    ap.add_argument("--refresh", action="store_true",
                    help="rebuild cholera_data_who.csv and metadata_who.csv for the selected "
                         "countries from the extract, replacing existing files atomically")
    ap.add_argument("--force", action="store_true",
                    help="deprecated alias of --refresh")
    ap.add_argument("--allow-iso-fallback", action="store_true",
                    help="convert weeks missing from the WHO epi-week calendar by ISO-week "
                         "arithmetic (a week early in 2026) instead of refusing")
    ap.add_argument("--who-data", type=Path, default=DEFAULT_WHO_DATA, metavar="CSV",
                    help="WHO extract (default: $WHO_DATA_PATH or "
                         "../ees-cholera-mapping/data/cholera/who/awd/cholera_country_weekly.csv)")
    ap.add_argument("--calendar", type=Path, default=DEFAULT_CALENDAR, metavar="JSON",
                    help="WHO epi-week calendar (default: reference/who_epiweek_calendar.json)")
    ap.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR, metavar="DIR",
                    help="output root holding {ISO}/ directories (default: data/)")
    args = ap.parse_args(argv)
    if args.force:
        logger.warning("--force is deprecated: it now means --refresh (rebuild, never append)")
        args.refresh = True
    codes = [c for chunk in (args.only or []) for c in chunk.split(",") if c.strip()]
    if args.only and not codes:
        ap.error("--only needs at least one ISO code")
    try:
        args.isos = scope.resolve_isos(codes) if codes else None
    except ValueError as e:
        ap.error(str(e))
    return args


def main(argv=None):
    args = parse_args(argv)

    # Which countries: every MOSAIC country in the WHO feed by default; with
    # --only, the named ones. Pilots (reference/pipeline_countries.json) only
    # when named; their WHO name comes from the overlay's who_name.
    who_map = {who: iso for who, iso in WHO_TO_ISO_MAPPING.items()
               if iso in set(scope.mosaic_isos())}
    for iso in args.isos or []:
        if scope.is_pilot(iso) and scope.settings(iso).get("who_name"):
            who_map[scope.settings(iso)["who_name"]] = iso
    if args.isos is not None:
        no_feed = sorted(set(args.isos) - set(who_map.values()))
        if no_feed:
            logger.warning(f"No WHO feed name for {no_feed}; skipped")
        who_map = {who: iso for who, iso in who_map.items() if iso in args.isos}

    if not args.who_data.exists():
        logger.error(f"WHO extract not found: {args.who_data} (set --who-data or WHO_DATA_PATH)")
        return 1

    # Decide what will be written before checking anything else.
    todo = []
    for who_country, iso in sorted(who_map.items(), key=lambda kv: kv[1]):
        country_dir = args.data_dir / iso
        existing = [n for n in (DATA_FILE, META_FILE) if (country_dir / n).exists()]
        if existing and not args.refresh:
            logger.info(f"{iso}: {', '.join(existing)} already exists; skipped "
                        f"(use --refresh to rebuild from the extract)")
            continue
        todo.append((who_country, iso, country_dir))
    if not todo:
        logger.info("Nothing to convert.")
        return 0

    try:
        try:
            extract, problems = read_extract(args.who_data)
        except (OSError, UnicodeDecodeError, csv.Error) as e:
            raise Refused(f"cannot read the WHO extract {args.who_data}: {e}")
        wanted = {who for who, _, _ in todo}
        problems = [f"{c}: {p}" for c, p in problems if c in wanted]
        for who_country, iso, _ in todo:
            problems += [f"{iso}: {p}" for p in check_country_rows(extract.get(who_country, []))]
        if problems:
            raise Refused("the extract has rows that cannot be converted:\n  "
                          + "\n  ".join(problems[:50])
                          + (f"\n  ... and {len(problems) - 50} more" if len(problems) > 50 else ""))

        calendar = load_calendar(args.calendar)
        if calendar is None and not args.allow_iso_fallback:
            raise Refused(f"WHO epi-week calendar not readable: {args.calendar}. Run "
                          f"`python3 py/fetch_who_epiweek_calendar.py`, or pass "
                          f"--allow-iso-fallback to date every week by ISO-week arithmetic.")
        missing = defaultdict(set)
        for who_country, iso, _ in todo:
            for year, week, cases, deaths, _ in extract.get(who_country, []):
                if week_key(year, week) not in (calendar or {}):
                    missing[week_key(year, week)].add(iso)
        if missing and not args.allow_iso_fallback:
            listing = "\n  ".join(f"{k} ({', '.join(sorted(v))})" for k, v in sorted(missing.items()))
            raise Refused(f"{len(missing)} WHO epi-week(s) are missing from {args.calendar}:\n  "
                          f"{listing}\nRefresh the calendar with "
                          f"`python3 py/fetch_who_epiweek_calendar.py` and run again, or pass "
                          f"--allow-iso-fallback to date them by ISO-week arithmetic "
                          f"(a week early in 2026).")
        if missing:
            logger.warning(f"--allow-iso-fallback: {len(missing)} week(s) dated by ISO-week "
                           f"arithmetic: {sorted(missing)}")

        blocked = [p for _, _, d in todo for p in not_writable(d)]
        if blocked:
            raise Refused("these targets are read-only (the baseline lock):\n  "
                          + "\n  ".join(str(p) for p in blocked) + "\n" + UNLOCK_HINT)
    except Refused as e:
        logger.error(f"Nothing written: {e}")
        return 1

    written, failed = [], []
    for who_country, iso, country_dir in todo:
        rows = extract.get(who_country, [])
        if not rows:
            logger.warning(f"{iso}: no rows for {who_country!r} in the extract; existing files "
                           f"(if any) left untouched")
            continue
        meta, data = convert_country(iso, who_country, rows, calendar, args.allow_iso_fallback)
        old_rows = None
        if (country_dir / DATA_FILE).exists():
            with open(country_dir / DATA_FILE, newline="", encoding="utf-8") as fh:
                old_rows = sum(1 for _ in csv.DictReader(fh))
        try:
            write_country(country_dir, render_csv(META_COLUMNS, meta),
                          render_csv(DATA_COLUMNS, data))
        except OSError as e:
            logger.error(f"{iso}: write failed, files left as they were: {e}")
            failed.append(iso)
            continue
        written.append(iso)
        change = f"{old_rows} -> {len(data)}" if old_rows is not None else f"{len(data)} (new)"
        logger.info(f"{iso}: wrote {country_dir / DATA_FILE} rows {change}; "
                    f"{country_dir / META_FILE} {len(meta)} sources")

    logger.info(f"WHO conversion: {len(written)} countries written"
                + (f", {len(failed)} failed: {failed}" if failed else ""))
    if written and args.refresh:
        logger.info("If the baselines were locked, run `python3 py/protect_baselines.py lock` "
                    "to re-lock them and record the new checksums.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
