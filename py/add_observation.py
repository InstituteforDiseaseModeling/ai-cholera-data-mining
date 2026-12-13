#!/usr/bin/env python3
"""
Safe, validating writer for cholera_data_ai.csv and metadata_ai.csv.

Agents previously hand-edited these CSVs. That is the root cause of most of the
bookkeeping defects found in the existing data: source_index values pointing at
the wrong metadata entry, `source` text drifting away from the metadata Source
it claims to cite, duplicated or skipped Index numbers, and rows written with no
case value at all.

This tool makes the correct thing the easy thing:
  * allocates the next metadata Index atomically, or reuses an existing source
    when the same URL is registered again
  * writes the `source` column FROM the metadata entry, so the two can never
    disagree
  * refuses rows that violate a CLAUDE.md MANDATORY rule, before they land
  * preserves column order and never rewrites unrelated rows

Register a source, then add observations against it:

    python py/add_observation.py register-source ETH \\
        --name "WHO AFRO Ethiopia Cholera Situation Report 12" \\
        --url "https://example.who.int/..." \\
        --reliability 1 --date-range "2026-01-01 to 2026-06-30" \\
        --discovery "WebSearch: Ethiopia cholera 2026 WHO AFRO"

    python py/add_observation.py add ETH --source-index 18 \\
        --location "AFR::ETH::Oromia" --tl 2026-03-01 --tr 2026-05-31 \\
        --sch 412 --deaths 9 --reporting-date 2026-06-04 \\
        --confidence 0.9 \\
        --quote "Oromia region reported 412 cholera cases and 9 deaths"

    python py/add_observation.py add-zero ETH --source-index 18 \\
        --tl 2026-01-01 --tr 2026-02-28 --evidence Documented_Absence \\
        --confidence 0.9 --surveillance operational \\
        --quote "no cholera cases were reported in Ethiopia in January-February"

    python py/add_observation.py add-presence ETH --source-index 18 \\
        --location "AFR::ETH::Amhara" --tl 2026-03-01 --tr 2026-03-31 \\
        --confidence 0.6 --quote "cholera cases were reported in Amhara in March"

A zero (sCh = 0) is written only by add-zero, which records the evidence label
the weekly builder reads; `add --sch 0` is refused. The row rules themselves
live in py/data_rules.py, shared with py/revise_observation.py,
py/repair_data_integrity.py and py/validate_quality.py.

Exit codes: 0 written, 1 rejected by validation, 2 usage error.
"""

import argparse
import csv
import fcntl
import json
import re
import shutil
import sys
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).parent.parent
DATA = ROOT / "data"
REF = ROOT / "reference"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scope  # noqa: E402  (MOSAIC + named pilot countries, per-country settings)
# Column lists, zero-evidence labels and reliability bands are defined once in
# py/data_rules.py and re-exported here, because other tools import them from
# this module.
from data_rules import (  # noqa: E402,F401
    CONFIDENCE_MAX, CONFIDENCE_MIN, DATA_COLUMNS, META_COLUMNS,
    PRESENCE_COLUMNS, PRESENCE_EVIDENCE, PRESENCE_NON_REPORTING_RE,
    RELIABILITY_WEIGHT, ZERO_EVIDENCE, ZERO_EVIDENCE_REJECTED,
    confidence_ceiling, format_cfr, format_confidence,
    prohibited_location_token, reliability_level, row_violations,
    url_match_key,
)


def die(msg, code=1):
    print(f"REJECTED: {msg}", file=sys.stderr)
    sys.exit(code)


def load(path, columns):
    if not path.exists():
        return [], columns
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rdr = csv.DictReader(fh)
        rows = list(rdr)
        return rows, list(rdr.fieldnames or columns)


@contextmanager
def locked(path):
    """Hold an exclusive lock across a read-modify-write of `path`.

    Without this, two agents adding rows concurrently both read the same file,
    both append, and the second write silently discards the first agent's row -
    while both print "ADDED". Measured: 6 concurrent adds produced 1 surviving
    row and 6 success messages.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.parent / f".{path.name}.lock"
    fh = open(lock, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


BACKUP_KEEP = 20


def prune_backups(path, keep=BACKUP_KEEP):
    """Keep only the newest `keep` .backup_{stem}_{stamp}.csv copies of `path`.

    Every write copies the whole file, so unbounded backups grow with
    writes x file size: data/AGO reached 10,786 copies and 51 GB on 2026-09-30.
    Git checkpoints (every ~30 min during runs) are the durable restore point;
    these are only a short undo window.
    """
    pat = re.compile(rf"^\.backup_{re.escape(path.stem)}_(\d{{8}}-\d{{6,12}})\.csv$")
    found = sorted((m.group(1), p) for p in path.parent.iterdir()
                   if (m := pat.match(p.name)))
    for _, p in found[:-keep] if keep > 0 else found:
        try:
            p.unlink()
        except FileNotFoundError:
            pass    # a concurrent writer pruned it first


def save(path, rows, fields):
    # Refuse to write a row carrying a key the header does not have. The old
    # filter-and-continue silently dropped the value - including reporting a
    # cCh it had not written - and, because the whole file is re-serialised,
    # permanently stripped that column from every other row too.
    unknown = set()
    for r in rows:
        unknown |= {k for k in r if k not in fields and k is not None}
    if unknown:
        die(f"{path.name} header is missing column(s) {sorted(unknown)}; "
            f"refusing to write, because doing so would drop them from every "
            f"row in the file. Fix the header first.")
    if any(None in r for r in rows):
        die(f"{path.name} contains a ragged row with more fields than its "
            f"header; refusing to rewrite the file.")

    if path.exists():
        # Microsecond stamp: a second-granular name let two writes in the same
        # second overwrite each other, so the backup was not a restore point.
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S%f")
        shutil.copy2(path, path.parent / f".backup_{path.stem}_{stamp}.csv")
        prune_backups(path)
    tmp = path.with_suffix(".csv.tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})
    tmp.replace(path)


def check_scope(iso):
    if not scope.in_scope(iso):
        die(f"{iso} is not one of the 40 MOSAIC framework countries or a named "
            f"pilot country (reference/pipeline_countries.json); CLAUDE.md "
            f"restricts collection to those", code=2)


def check_location(loc, iso):
    if not scope.location_belongs(loc, iso):
        die(f"Location {loc!r} must start with "
            f"{' or '.join(scope.national_codes(iso))}")


def zero_policy_none(iso):
    return scope.settings(iso)["zero_policy"] == "none"


def parse_d(s, field):
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s or ""):
            raise ValueError
        return datetime.strptime(s, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        die(f"{field}={s!r} must be YYYY-MM-DD", code=2)


def confidence_arg(text):
    """argparse type for --confidence: a number in 0.1-1.0, or a clean usage
    error (exit 2) instead of a ValueError traceback."""
    try:
        v = float(text)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a number; give a weight such as 0.8")
    if not CONFIDENCE_MIN <= v <= CONFIDENCE_MAX:
        raise argparse.ArgumentTypeError(
            f"{v:g} is outside {CONFIDENCE_MIN}-{CONFIDENCE_MAX}")
    return v


def source_level(entry):
    """(level, label) of a metadata entry's Reliability_Level."""
    txt = (entry.get("Reliability_Level") or "").strip()
    return reliability_level(txt), txt


def cmd_register_source(a):
    check_scope(a.iso)
    path = DATA / a.iso / "metadata_ai.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with locked(path):
        return _register_source_locked(a, path)


def _register_source_locked(a, path):
    rows, fields = load(path, META_COLUMNS)

    # Reuse an entry for the same URL. An exact match wins; otherwise URLs
    # differing only in http/https, host case, a default port, a trailing
    # slash or a #fragment count as the same source (data_rules.url_match_key).
    # The new URL is not stored, and existing near-duplicate entries are left
    # as they are.
    if a.url and a.url.strip():
        exact = [r for r in rows if (r.get("URL") or "").strip() == a.url.strip()]
        key = url_match_key(a.url)
        near = [r for r in rows if (r.get("URL") or "").strip()
                and url_match_key(r.get("URL")) == key]
        if exact or near:
            r = (exact or near)[0]
            how = ("same URL" if exact else "same URL up to http/https, host "
                   "case, default port, trailing slash or #fragment")
            print(f"EXISTS index={r['Index']} ({how} already registered)")
            print(f"  Source: {r.get('Source')}")
            if not exact:
                print(f"  Registered URL: {r.get('URL')}")
            return 0

    used = {int(r["Index"]) for r in rows if (r.get("Index") or "").strip().isdigit()}
    idx = max(used) + 1 if used else 1
    if any(r.get("Source", "").strip() == a.name.strip() for r in rows):
        die(f"a different metadata entry already uses the Source name {a.name!r}; "
            f"names must be unique to keep the dual-reference system unambiguous")

    lo, hi = RELIABILITY_WEIGHT[a.reliability]
    rows.append({
        "Index": str(idx), "Source": a.name.strip(), "URL": a.url.strip(),
        "Description": a.description, "Date_Range": a.date_range,
        "Data_Type": a.data_type, "Status": "Active",
        "Reliability_Level": f"Level {a.reliability}",
        "Validation_Status": "Pending", "Search_Technique": a.discovery,
        "Language_Original": a.language, "Citation_Depth": str(a.citation_depth),
        "Cross_References": a.cross_references, "Discovery_Method": a.discovery,
        "source_database": "AI",
    })
    save(path, rows, fields)
    print(f"REGISTERED index={idx} in data/{a.iso}/metadata_ai.csv")
    print(f"  Source          : {a.name}")
    print(f"  Reliability     : Level {a.reliability} -> confidence_weight {lo}-{hi} "
          f"(zero rows up to {confidence_ceiling(a.reliability, zero_row=True)})")
    print(f"  Use --source-index {idx} when adding observations.")
    return 0


def _append_row(a, row, sch, deaths, cch):
    check_scope(a.iso)
    dpath = DATA / a.iso / "cholera_data_ai.csv"
    with locked(dpath):
        return _append_row_locked(a, row, sch, deaths, cch, dpath)


def _append_row_locked(a, row, sch, deaths, cch, dpath):
    mpath = DATA / a.iso / "metadata_ai.csv"
    meta, _ = load(mpath, META_COLUMNS)
    midx = {(m.get("Index") or "").strip(): m for m in meta}

    si = str(a.source_index)
    if si not in midx:
        die(f"source_index {si} is not registered in data/{a.iso}/metadata_ai.csv. "
            f"Run `register-source` first. Known: "
            f"{sorted(midx, key=lambda x: int(x)) if midx else 'none'}")

    src_entry = midx[si]
    # The source column is written FROM metadata, never supplied by the caller:
    # this makes the source_index <-> Source mismatch class structurally
    # impossible rather than merely discouraged.
    row["source_index"] = si
    row["source"] = (src_entry.get("Source") or "").strip()
    row["source_database"] = "AI"

    # Dates are checked here first only for a usage-style message (exit 2) on
    # a malformed value; every rule is then applied by data_rules.row_violations.
    parse_d(row["TL"], "--tl")
    parse_d(row["TR"], "--tr")
    if row.get("reporting_date"):
        parse_d(row["reporting_date"], "--reporting-date")

    cw = float(a.confidence)
    row["confidence_weight"] = format_confidence(cw)
    # CFR is computed from the row's own counts, never typed: deaths/sCh x 100,
    # 0.0 for a zero row, blank when either count is missing.
    row["CFR"] = format_cfr(sch, deaths)
    tag = scope.pilot_tag(a.iso)
    if tag and tag not in row["processing_notes"]:
        row["processing_notes"] = f"{tag} {row['processing_notes']}"

    # One rule set for every writer (py/data_rules.py): location (country and
    # prohibited non-geographic categories, matched as whole words), dates,
    # integer counts and their arithmetic, the zero-row evidence label and the
    # pilot no-zero rule, CFR, and confidence. The reliability band is a
    # CEILING, not a window: claiming more confidence than the source tier
    # justifies is the error, claiming less is always allowed (the multi-year
    # and high-CFR caps require it). Zero rows use the absence scale (WHO 1.0,
    # academic 0.9, government 0.8, inferred 0.7). There is no override.
    problems = row_violations(row, a.iso, src_entry)
    if problems:
        die("row violates the data rules:\n  - " + "\n  - ".join(problems))
    lvl, lvl_txt = source_level(src_entry)
    if lvl and cw < RELIABILITY_WEIGHT[lvl][0]:
        print(f"NOTE: confidence {cw:g} is below the usual {lvl_txt} floor "
              f"({RELIABILITY_WEIGHT[lvl][0]}) - recorded as a deliberate downgrade.")

    rows, fields = load(dpath, DATA_COLUMNS)
    key = ("Location", "TL", "TR", "sCh", "deaths", "cCh")
    for i, ex in enumerate(rows, start=2):
        if all((ex.get(k) or "").strip() == (row.get(k) or "").strip() for k in key):
            die(f"identical row already present at line {i} "
                f"(same location, period, sCh, deaths and cCh). If this is "
                f"independent corroboration, record it in that row's "
                f"processing_notes instead of adding a duplicate.")

    used = {int(r["Index"]) for r in rows if (r.get("Index") or "").strip().isdigit()}
    # Never reuse the Index of a retracted row. py/revise_observation.py --delete
    # moves the row to retracted_rows_ai.csv under the same lock; allocating from
    # live rows alone handed a tombstoned Index to a new, unrelated row whenever
    # the highest row was retracted (32 collisions across 7 countries found
    # 2026-09-30), so a tombstone could describe a different live row.
    tomb = dpath.parent / "retracted_rows_ai.csv"
    if tomb.exists():
        with open(tomb, newline="", encoding="utf-8-sig") as fh:
            used |= {int(t["Index"]) for t in csv.DictReader(fh)
                     if (t.get("Index") or "").strip().isdigit()}
    row["Index"] = str(max(used) + 1 if used else 1)

    rows.append(row)
    save(dpath, rows, fields)
    print(f"ADDED row Index={row['Index']} to data/{a.iso}/cholera_data_ai.csv")
    print(f"  {row['Location']}  {row['TL']}..{row['TR']}  "
          f"sCh={row['sCh'] or '-'} cCh={row['cCh'] or '-'} deaths={row['deaths'] or '-'} "
          f"CFR={row['CFR'] or '-'}")
    print(f"  source[{si}] {row['source']}  (confidence {cw})")
    return 0


def cmd_add(a):
    if a.sch == 0:
        die("--sch 0 records a zero-transmission period. Use `add-zero` with "
            "--evidence Documented_Absence or Inferred_Absence and "
            "--surveillance: it writes the canonical 'Evidence type:' label "
            "that py/build_weekly_timeseries.py reads, without which a zero "
            "cannot be told apart from missing data.")
    if a.sch is None and a.cch is None and a.deaths is None:
        die("a row needs at least one of --sch, --cch or --deaths. A source that "
            "confirms cholera was present but gives no numbers belongs in "
            "cholera_presence_ai.csv: CLAUDE.md prohibits count-less rows in the "
            "data file, and coverage analysis discards them as non-informative, so "
            "they would read as data while contributing none.")
    if not a.quote.strip():
        die("--quote is mandatory: processing_notes must carry the exact source "
            "text supporting the interpretation")
    notes = f"Source states: '{a.quote.strip()}' - interpreted as "
    parts = []
    if a.sch is not None:
        parts.append(f"{a.sch} sCh cases")
    if a.cch is not None:
        parts.append(f"{a.cch} cCh confirmed cases")
    if a.deaths is not None:
        parts.append(f"{a.deaths} deaths")
    notes += ", ".join(parts) + "."
    if a.note:
        notes += " " + a.note.strip()
    row = {
        "Location": a.location, "TL": a.tl, "TR": a.tr,
        "deaths": "" if a.deaths is None else str(a.deaths),
        "sCh": "" if a.sch is None else str(a.sch),
        "cCh": "" if a.cch is None else str(a.cch),
        "CFR": "", "reporting_date": a.reporting_date or "",
        "processing_notes": notes,
    }
    return _append_row(a, row, a.sch, a.deaths, a.cch)


def cmd_add_zero(a):
    if zero_policy_none(a.iso):
        die(f"{a.iso} takes no zero rows (zero_policy none in "
            f"reference/pipeline_countries.json): no Documented_Absence or "
            f"Inferred_Absence rows. Record the period in the search log "
            f"instead (cholera_presence_ai.csv is only for cholera confirmed "
            f"present).")
    if a.evidence in ZERO_EVIDENCE_REJECTED:
        die(f"--evidence {a.evidence} cannot back a zero row: "
            f"{ZERO_EVIDENCE_REJECTED[a.evidence]}")
    if a.evidence not in ZERO_EVIDENCE:
        die(f"--evidence must be one of {ZERO_EVIDENCE}")
    if not a.quote.strip():
        die("--quote is mandatory for a zero row: an undocumented zero is "
            "indistinguishable from missing data downstream")
    notes = (f"Source confirms zero cholera transmission {a.tl}..{a.tr}. "
             f"Source states: '{a.quote.strip()}'. "
             f"Evidence type: {a.evidence}. "
             f"Surveillance system status during absence: {a.surveillance}.")
    if a.note:
        notes += " " + a.note.strip()
    row = {
        "Location": a.location or f"{scope.location_prefix(a.iso)}::{a.iso}", "TL": a.tl, "TR": a.tr,
        "deaths": "0", "sCh": "0", "cCh": "", "CFR": "0.0",
        "reporting_date": a.reporting_date or "", "processing_notes": notes,
    }
    return _append_row(a, row, 0, 0, None)


def cmd_add_presence(a):
    """Record cholera confirmed present with no usable count.

    Only that. A period nobody reported on is a surveillance gap: it goes in
    the search log, never here, because the status page and gap analysis
    read every presence record as cholera present."""
    check_scope(a.iso)
    if not a.quote.strip():
        die("--quote is mandatory: record what the source actually said")
    ppath = DATA / a.iso / "cholera_presence_ai.csv"
    mpath = DATA / a.iso / "metadata_ai.csv"
    with locked(ppath):
        meta, _ = load(mpath, META_COLUMNS)
        midx = {(m.get("Index") or "").strip(): m for m in meta}
        si = str(a.source_index)
        if si not in midx:
            die(f"source_index {si} is not registered in data/{a.iso}/metadata_ai.csv")
        tl, tr = parse_d(a.tl, "--tl"), parse_d(a.tr, "--tr")
        if tl > tr:
            die(f"TL {tl} is after TR {tr}")
        if tr > date.today():
            die(f"TR {tr} is in the future")
        check_location(a.location, a.iso)
        tok = prohibited_location_token(a.location)
        if tok:
            die(f"Location {a.location!r} names a non-geographic category "
                f"({tok!r}); CLAUDE.md prohibits these")
        cw = float(a.confidence)
        lvl, lvl_txt = source_level(midx[si])
        hi = confidence_ceiling(lvl)
        if hi is not None and cw > hi + 1e-9:
            die(f"--confidence {cw:g} exceeds the ceiling {hi:g} for a {lvl_txt} "
                f"source; a record cannot be more reliable than its source")
        if PRESENCE_NON_REPORTING_RE.search(a.quote):
            print("NOTE: the quote mentions non-reporting or a surveillance gap. "
                  "A presence record must assert that cholera WAS present; a "
                  "period nobody reported on belongs in the search log.",
                  file=sys.stderr)

        rows, fields = load(ppath, PRESENCE_COLUMNS)
        key = (a.location, a.tl, a.tr, si)
        for r in rows:
            if (r.get("Location"), r.get("TL"), r.get("TR"),
                    r.get("source_index")) == key:
                die("an identical presence record is already on file")
        notes = (f"Source states: '{a.quote.strip()}' - cholera confirmed "
                 f"present; no case count available.")
        tag = scope.pilot_tag(a.iso)
        if tag:
            notes = f"{tag} {notes}"
        rows.append({
            "Location": a.location, "TL": a.tl, "TR": a.tr,
            "evidence": PRESENCE_EVIDENCE,
            "source_index": si,
            "source": (midx[si].get("Source") or "").strip(),
            "confidence_weight": format_confidence(cw),
            "processing_notes": notes,
            "source_database": "AI", "moved_from_row": "",
        })
        save(ppath, rows, fields)
    print(f"RECORDED presence in data/{a.iso}/cholera_presence_ai.csv")
    print(f"  {a.location}  {a.tl}..{a.tr}  (no count available)")
    print("  This is NOT a data row and will not enter the time series. It is "
          "evidence for gap classification.")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    rs = sub.add_parser("register-source", help="register a source in metadata_ai.csv")
    rs.add_argument("iso")
    rs.add_argument("--name", required=True)
    rs.add_argument("--url", required=True)
    rs.add_argument("--reliability", type=int, required=True, choices=[1, 2, 3, 4])
    rs.add_argument("--description", default="")
    rs.add_argument("--date-range", default="")
    rs.add_argument("--data-type", default="Surveillance")
    rs.add_argument("--discovery", default="", help="query or method that found it")
    rs.add_argument("--language", default="en")
    rs.add_argument("--citation-depth", type=int, default=0)
    rs.add_argument("--cross-references", default="")
    rs.set_defaults(func=cmd_register_source)

    common = dict(required=False)
    ad = sub.add_parser("add", help="add an observation with case counts")
    ad.add_argument("iso")
    ad.add_argument("--source-index", required=True)
    ad.add_argument("--location", required=True)
    ad.add_argument("--tl", required=True)
    ad.add_argument("--tr", required=True)
    ad.add_argument("--sch", type=int, **common)
    ad.add_argument("--cch", type=int, **common)
    ad.add_argument("--deaths", type=int, **common)
    ad.add_argument("--reporting-date", default="")
    ad.add_argument("--confidence", required=True, type=confidence_arg,
                    help="0.1-1.0, at most the cited source's reliability ceiling")
    ad.add_argument("--quote", required=True, help="exact source text")
    ad.add_argument("--note", default="", help="extra interpretation notes")
    ad.set_defaults(func=cmd_add)

    az = sub.add_parser("add-zero", help="add a validated zero-transmission period")
    az.add_argument("iso")
    az.add_argument("--source-index", required=True)
    az.add_argument("--location", default="")
    az.add_argument("--tl", required=True)
    az.add_argument("--tr", required=True)
    az.add_argument("--evidence", required=True,
                    choices=ZERO_EVIDENCE + list(ZERO_EVIDENCE_REJECTED),
                    help="Surveillance_Gap is accepted by the parser only so it "
                         "can be rejected with an explanation")
    az.add_argument("--surveillance", required=True,
                    choices=["operational", "partial", "disrupted", "unknown"])
    az.add_argument("--reporting-date", default="")
    az.add_argument("--confidence", required=True, type=confidence_arg,
                    help="0.1-1.0; zero-row ceiling: Level 1 1.0, Level 2 0.9, "
                         "Level 3 0.7, Level 4 0.3")
    az.add_argument("--quote", required=True)
    az.add_argument("--note", default="")
    az.set_defaults(func=cmd_add_zero)

    pr = sub.add_parser("add-presence",
                        help="record cholera confirmed present with no usable "
                             "count (never a period that was not reported on)")
    pr.add_argument("iso")
    pr.add_argument("--source-index", required=True)
    pr.add_argument("--location", required=True)
    pr.add_argument("--tl", required=True)
    pr.add_argument("--tr", required=True)
    pr.add_argument("--confidence", default=0.5, type=confidence_arg,
                    help="0.1-1.0 (default 0.5), at most the source's ceiling")
    pr.add_argument("--quote", required=True)
    pr.set_defaults(func=cmd_add_presence)

    a = ap.parse_args()
    a.iso = a.iso.upper()
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
