#!/usr/bin/env python3
"""
Repair known data-integrity defects in the AI layer of a country:
./data/{ISO}/cholera_data_ai.csv, metadata_ai.csv, cholera_presence_ai.csv
and the files kept beside them (retracted_rows_ai.csv,
retracted_presence_ai.csv, attribution_review.csv,
sentinel_positivity_ai.csv).

Every repair here is either (a) a mechanical application of a rule already
written down in CLAUDE.md and py/data_rules.py, or (b) a correction of an
unambiguous, individually listed transcription error. Anything requiring a
judgement about what a source actually says is NOT auto-applied - it is
written to data/{ISO}/attribution_review.csv for an agent or a human to
resolve against the source.

How it runs
-----------
* --dry-run computes exactly the plan that --apply writes, and prints it:
  every change, every row that would be tombstoned and every file that would
  be rewritten. Nothing is written, not even a lock file.
* --apply holds py/add_observation.py's file lock on every file it may
  rewrite, for the whole read-modify-write of the country, so a row another
  tool adds meanwhile waits for the lock instead of being overwritten.
* A row removed from cholera_data_ai.csv (presence quarantine, duplicate
  merge) is first written to retracted_rows_ai.csv, exactly like
  py/revise_observation.py --delete, so its values survive and its Index is
  never reused.
* attribution_review.csv is append-only here: new flags are added, existing
  entries (resolved or not) are kept, and the file is never renamed or
  deleted. (Earlier versions renamed a fully resolved file to the
  git-ignored *.csv.resolved, which deleted it from the repository.)
* Countries: the 40 MOSAIC countries by default. A pilot country (NPL, BGD)
  is repaired only when named.

Repairs
-------
date_transcription_fix      enumerated, individually justified date fixes
source_label_normalisation  row label drifted from the metadata entry its
                            (verified) source_index cites; original kept
attribution_review_append   label mismatch that needs judgement -> review file
presence_row_quarantine     row with no sCh/cCh/deaths -> presence file
count_float_to_int          '1793.0' -> '1793' in sCh, cCh, deaths
cfr_clear_uncomputable      CFR present but sCh or deaths blank -> cleared
                            (old value kept in processing_notes)
cfr_recompute               CFR off deaths/sCh by more than 0.1 pp -> recomputed
confidence_ceiling_cap      confidence above the cited source's reliability
                            ceiling (zero rows: absence scale) -> capped
multiyear_downweight        multi-year count aggregate above 0.7 -> 0.7
high_cfr_downweight         CFR > 15% on >= 25 cases above 0.7 -> 0.7
duplicate_merge             identical location/period/counts -> one row, the
                            other source recorded as cross-validation
presence_source_label_sync  presence label drifted from its metadata entry
                            (enumerated, content-keyed); original kept
presence_confidence_cap     presence confidence above the source ceiling
presence_pilot_tag          pilot presence record without its [ISO-PILOT] tag
retracted_presence_normalise retracted_presence_ai.csv to the standard schema
                            and LF line endings; extra columns folded into
                            retracted_reason
abs_path_relativise         /Users/<name>/MOSAIC/<repo>/... -> <repo>/...,
                            this repo's own paths -> ./..., other home
                            paths -> ~/..., in every field of every file

Value-changing repairs append "[REPAIR <class> <date>] ..." to the row's
processing_notes with the old value; formatting repairs (integer text, path
rewrites, schema normalisation) do not.

Usage:
    python py/repair_data_integrity.py --dry-run           # 40 countries
    python py/repair_data_integrity.py --apply ETH KEN     # named countries
    python py/repair_data_integrity.py --apply NPL BGD     # pilots, named
"""

import argparse
import contextlib
import csv
import json
import re
import shutil
import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scope  # noqa: E402
from add_observation import locked, prune_backups  # noqa: E402  (same lock and backup cap)
from data_rules import (  # noqa: E402
    CFR_HIGH, CFR_MAX_CONFIDENCE, CFR_SMALL_DENOM, CFR_TOLERANCE_PP,
    COUNT_FIELDS, DATA_COLUMNS, META_COLUMNS, MULTIYEAR_MAX_CONFIDENCE,
    MULTIYEAR_MAX_DAYS, PRESENCE_COLUMNS, PRESENCE_EVIDENCE, RETRACT_COLUMNS,
    RETRACT_PRESENCE_COLUMNS, canonical_count, cfr_expected, confidence_ceiling,
    format_cfr, format_confidence, is_zero_row, parse_count, reliability_level,
    relativise_home_paths,
)

ROOT = Path(__file__).parent.parent
DATA = ROOT / "data"

# Kept as module names for callers of the previous version.
MULTIYEAR_MAX_DAYS = MULTIYEAR_MAX_DAYS
MAX_CONF_MULTIYEAR = MULTIYEAR_MAX_CONFIDENCE
MAX_CONF_HIGH_CFR = CFR_MAX_CONFIDENCE

# --------------------------------------------------------------------------
# (iso, source_index) pairs where the index is verified correct and the row
# label is merely a narrower sub-label of the cited source. Auto-normalisable.
#
# Pairs NOT listed here are left alone and reported for review - including
# cases where the cited source cannot plausibly support the row (e.g. AGO
# index 31 is a 2023 multi-country situation report cited by rows dated 2008
# and 2010, and KEN index 16 is a Homa Bay report cited by a Migori row).
# Silently rewriting those labels would launder a bad citation into an
# apparently valid one.
# --------------------------------------------------------------------------
SUBLABEL_OK = {
    ("AGO", "7"),   # 1974 row vs source dated exactly 1974-01-01..1974-12-31
    ("AGO", "9"),   # 1977 row vs source dated exactly 1977-01-01..1977-12-31
    ("AGO", "16"),  # Soyo/Zaire 2012 row vs a Sitata report naming Soyo, Zaire Province
    ("ETH", "2"),   # 2015-2022 spatiotemporal study; rows inside that window
    ("AGO", "10"),  # per-year labels under "WHO Global Health Data - Angola 1989-1996"
    ("BFA", "11"),  # accent/truncation drift on the same Plateforme Cholera factsheet
    ("KEN", "18"),  # per-county labels under "Trans Nzoia and West Pokot Counties 2015-2017"
    ("KEN", "19"),  # per-county labels under "Kenya County Situation Report June 2015"
    ("KEN", "20"),  # per-region labels under "Kenya Regional Molecular Epidemiology 2009-2010"
    ("KEN", "21"),  # per-camp labels under "Dadaab Refugee Camp Detailed Outbreak 2015-2017"
    # ("ETH", "12") was allowlisted and has been REMOVED. Metadata index 12 is
    # an OCHA flash update covering 8-20 June 2023, but the row citing it covers
    # all of 2023 with 30,000 cases. A June flash update cannot substantiate a
    # full-year total, so "normalising" the label produced a precisely wrong
    # citation from a merely vague one. It now goes to attribution_review.csv.
    ("ETH", "13"),  # paraphrase of "Retrospective Analysis of Cholera AWD Outbreaks in Ethiopia"
}

# --------------------------------------------------------------------------
# Presence records whose `source` label drifted from the metadata entry their
# source_index cites. Each was read against the metadata entry: the index is
# right and the label paraphrases the same document. Keyed on content (iso,
# source_index, current label), so a re-run is a no-op and an unlisted
# mismatch is reported, never rewritten.
# --------------------------------------------------------------------------
PRESENCE_LABEL_FIXES = [
    {"iso": "MWI", "source_index": "8",
     "label": "Cholera endemic pattern seasonal rainy season cases deaths 1998 onwards",
     "why": "label paraphrases metadata Index 8's Description ('Comprehensive review of "
            "endemic cholera patterns in Malawi since 1998'), the PMC10551271 review the "
            "quote comes from"},
    {"iso": "MWI", "source_index": "15",
     "label": "Malawi cholera 1999-2000 outbreak attack rate CFR academic source",
     "why": "label paraphrases metadata Index 15's Description ('1999-2000 outbreak "
            "epidemiological analysis with attack rates and CFR', PubMed 11925988), which "
            "the quoted 1999/2000 attack rate and CFR come from"},
    {"iso": "UGA", "source_index": "1",
     "label": "Burden of Cholera in Uganda (Wamala et al. 2013 PLOS NTD)",
     "why": "same paper (PMC3855006); Agent 7 corrected the metadata author to Bwire et al. "
            "on 2026-09-19 and this presence label kept the old name"},
]

# --------------------------------------------------------------------------
# Individually justified date corrections.
#
# Keyed on a CONTENT signature (iso, Location, source_index, current TL, current
# TR), never a row number. Row numbers are not stable across passes: --apply
# rewrites the file shorter, so a literal ("SOM", 17) key silently points at a
# different row on the next run and "fixes" it with an authoritative-looking
# audit trail. Matching on content makes a re-run a no-op once applied.
# --------------------------------------------------------------------------
DATE_FIXES = [
    {
        "iso": "SOM", "location": "AFR::SOM", "source_index": "16",
        "match_tl": "1997-11-30", "match_tr": "1997-04-15",
        "set_tl": "1996-11-30", "set_tr": "1997-04-15",
        "why": ("The cited WHO Disease Outbreak News (URL slug 1997_04_15a-en) "
                "was PUBLISHED 1997-04-15, which is also this row's "
                "reporting_date, so TR was already correct. The impossible "
                "value is TL: WHO's own text says 'since the first case on 30 "
                "November 1997' in a document issued five months earlier. The "
                "9 May 1997 follow-up DON reports 4,437 cases for the same wave "
                "'since the end of November 1997 to 7 May 1997', which only "
                "parses with a November 1996 onset. Period corrected to "
                "1996-11-30..1997-04-15."),
    },
]

REVIEW_COLUMNS = ["data_Index", "Location", "TL", "TR", "source_index",
                  "row_source_label", "metadata_source", "issue",
                  "action_required", "resolution"]

# Write order: tombstones before the rows leave the data file, and the
# presence file (quarantine target) before the data file is shortened, so a
# failure part-way never leaves a row in neither place.
WRITE_ORDER = ["retracted_rows_ai.csv", "cholera_presence_ai.csv",
               "cholera_data_ai.csv", "metadata_ai.csv", "attribution_review.csv",
               "retracted_presence_ai.csv", "sentinel_positivity_ai.csv"]


# Geography conflict check.
#
# An earlier version treated any capitalised word in a source title as a place
# name, so "Spatiotemporal dynamics of cholera epidemics in Ethiopia" read as a
# location conflict against an Afar row. It now consults the real ADM1 list from
# reference/country_profiles.json, and only fires when the title names an actual
# administrative unit of that country which the row's Location does not contain.
_PROFILES = None


def _adm1_units(iso):
    global _PROFILES
    if _PROFILES is None:
        pth = ROOT / "reference" / "country_profiles.json"
        _PROFILES = json.loads(pth.read_text())["countries"] if pth.exists() else {}
    p = _PROFILES.get(iso, {})
    units = list(p.get("adm1", []))
    for lst in (p.get("adm1_legacy") or {}).values():
        units.extend(lst)
    return [u for u in units if len(u) > 3]


def _geo_conflict(iso, location, source_title):
    loc = location.lower().replace("_", " ")
    title = source_title.lower()
    named = [u for u in _adm1_units(iso) if u.lower() in title]
    if not named:
        return None
    if loc.count("::") >= 2 and not any(u.lower() in loc for u in named):
        return (f"source title names {named[:3]}, which does not match the row's "
                f"Location {location!r}")
    return None


def _parse_range(text):
    """Parse a metadata Date_Range into (start, end, granularity)."""
    t = (text or "").strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})\s*(?:to|-|..)\s*(\d{4})-(\d{2})-(\d{2})$", t)
    if m:
        a = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        b = date(int(m.group(4)), int(m.group(5)), int(m.group(6)))
        return a, b, "day"
    m = re.match(r"^(\d{4})\s*[-–]\s*(\d{4})$", t)
    if m:
        return date(int(m.group(1)), 1, 1), date(int(m.group(2)), 12, 31), "year"
    m = re.match(r"^(\d{4})$", t)
    if m:
        y = int(m.group(1))
        return date(y, 1, 1), date(y, 12, 31), "year"
    return None, None, None


def can_normalize(iso, row, meta_entry):
    """(ok, reason) - may this row's label be rewritten to the cited source's name?

    Two things must hold. The row's period must fall inside the source's
    documented Date_Range, which is what rules out AGO rows dated 2008/2010
    citing a situation report covering 2025. And the source title must not name
    a different place than the row, which is what rules out a Migori row citing
    a Homa Bay report. A year-granular Date_Range cannot validate a full-year
    total against a source whose title carries a specific date.
    """
    tl, tr = d(row.get("TL")), d(row.get("TR"))
    rs, re_, gran = _parse_range(meta_entry.get("Date_Range", ""))
    title = (meta_entry.get("Source") or "").strip()

    if rs and tl and tr:
        if tl < rs or tr > re_:
            return False, (f"row period {tl}..{tr} falls outside the cited source's "
                           f"Date_Range {rs}..{re_}")
    elif rs is None:
        return False, f"cited source has an unparseable Date_Range {meta_entry.get('Date_Range')!r}"

    if gran == "year" and tl and tr and (tr - tl).days > 300 and \
            re.search(r"\b\d{1,2}\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)",
                      title, re.I):
        return False, ("cited source is dated to a single day but this row covers a "
                       "full year; a dated bulletin cannot substantiate an annual total")

    g = _geo_conflict(iso, row.get("Location", ""), title)
    if g:
        return False, g
    return True, ""


def read(path):
    """(rows, fields, has_crlf) of a CSV; ([], [], False) when absent."""
    if not path.exists():
        return [], [], False
    raw = path.read_bytes()
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rdr = csv.DictReader(fh)
        rows = list(rdr)
        return rows, list(rdr.fieldnames or []), b"\r\n" in raw


def load(path):
    """Kept for callers of the previous version: (rows, fields)."""
    rows, fields, _ = read(path)
    return rows, fields


def num(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def d(s):
    s = (s or "").strip()
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


class Plan:
    """Everything one country's repair would change, computed without writing."""

    def __init__(self, iso):
        self.iso = iso
        self.changes = []
        self.writes = {}          # file name -> (rows, fields)
        self.error = None

    def log(self, kind, file, ident, detail):
        self.changes.append({"iso": self.iso, "kind": kind, "file": file,
                             "row": ident, "detail": detail})


def _stamp(kind, today, text):
    return f"[REPAIR {kind} {today}] {text}"


def _append_note(row, text):
    note = (row.get("processing_notes") or "").rstrip()
    row["processing_notes"] = f"{note} {text}".strip()


def _relativise_row(row):
    """Rewrite home paths in every field; True when anything changed."""
    changed = False
    for k, v in list(row.items()):
        if isinstance(v, str) and v:
            nv = relativise_home_paths(v)
            if nv != v:
                row[k] = nv
                changed = True
    return changed


def plan_country(iso, today=None):
    today = (today or date.today()).isoformat()
    cdir = DATA / iso
    p = Plan(iso)
    files = {}
    for name in WRITE_ORDER:
        files[name] = read(cdir / name)
    data_rows, data_fields, _ = files["cholera_data_ai.csv"]
    meta_rows, meta_fields, _ = files["metadata_ai.csv"]
    pres_rows, pres_fields, _ = files["cholera_presence_ai.csv"]
    tomb_rows, tomb_fields, _ = files["retracted_rows_ai.csv"]
    rev_rows, rev_fields, _ = files["attribution_review.csv"]
    rp_rows, rp_fields, rp_crlf = files["retracted_presence_ai.csv"]
    sen_rows, sen_fields, _ = files["sentinel_positivity_ai.csv"]
    dirty = set()

    # ---- metadata: home paths ------------------------------------------------
    for m in meta_rows:
        if _relativise_row(m):
            dirty.add("metadata_ai.csv")
            p.log("abs_path_relativise", "metadata_ai.csv", f"Index {m.get('Index')}",
                  "home-directory path rewritten relative to the MOSAIC folder")
    meta = {(m.get("Index") or "").strip(): (m.get("Source") or "").strip() for m in meta_rows}
    meta_by_idx = {(m.get("Index") or "").strip(): m for m in meta_rows}

    def level_of(si):
        m = meta_by_idx.get(si)
        return (reliability_level(m.get("Reliability_Level")) if m else None,
                ((m or {}).get("Reliability_Level") or "").strip())

    # ---- data rows -------------------------------------------------------------
    keep, new_presence, new_tombs, flags = [], [], [], []
    seen = {}
    for i, r in enumerate(data_rows, start=2):
        ident = f"Index {(r.get('Index') or '').strip() or '?'} (line {i})"
        loc = (r.get("Location") or "").strip()
        si = (r.get("source_index") or "").strip()
        src = (r.get("source") or "").strip()

        # -- date transcription fixes
        for fix in DATE_FIXES:
            if (fix["iso"] != iso or fix["location"] != loc
                    or fix["source_index"] != si
                    or (r.get("TL") or "").strip() != fix["match_tl"]
                    or (r.get("TR") or "").strip() != fix["match_tr"]):
                continue
            r["TL"], r["TR"] = fix["set_tl"], fix["set_tr"]
            _append_note(r, _stamp("date_transcription_fix", today,
                                   f"TL {fix['match_tl']} -> {fix['set_tl']}, TR "
                                   f"{fix['match_tr']} -> {fix['set_tr']}. {fix['why']}"))
            p.log("date_transcription_fix", "cholera_data_ai.csv", ident,
                  f"TL {fix['match_tl']}->{fix['set_tl']}, TR {fix['match_tr']}->{fix['set_tr']}")
            break

        # -- home paths (before label comparison: metadata was rewritten too)
        if _relativise_row(r):
            p.log("abs_path_relativise", "cholera_data_ai.csv", ident,
                  "home-directory path rewritten relative to the MOSAIC folder")
        src = (r.get("source") or "").strip()

        # -- source label normalisation / review flag
        if si and si in meta and src and src != meta[si]:
            ok, why = can_normalize(iso, r, meta_by_idx.get(si, {}))
            if (iso, si) in SUBLABEL_OK and ok:
                marker = f"Original row label: '{src}'."
                if marker not in (r.get("processing_notes") or ""):
                    _append_note(r, marker)
                r["source"] = meta[si]
                p.log("source_label_normalisation", "cholera_data_ai.csv", ident,
                      f"source '{src}' -> '{meta[si]}' (index {si} verified; original label preserved)")
            else:
                # Identified by the stable data Index + content, never a line
                # number: the data file may be rewritten shorter in this pass.
                flags.append({
                    "data_Index": (r.get("Index") or "").strip(),
                    "Location": loc, "TL": r.get("TL"), "TR": r.get("TR"),
                    "source_index": si, "row_source_label": src,
                    "metadata_source": meta.get(si, "<index missing from metadata>"),
                    "issue": (why or "row source label does not match the cited metadata Index"),
                    "action_required": ("verify against the source which entry actually "
                                        "supports this row, then correct source_index or "
                                        "source - do not simply relabel"),
                    "resolution": "",
                })

        # -- presence-only row quarantine
        if all((r.get(c) or "").strip() == "" for c in COUNT_FIELDS):
            new_presence.append({
                "Location": loc, "TL": r.get("TL"), "TR": r.get("TR"),
                "evidence": PRESENCE_EVIDENCE,
                "source_index": si, "source": r.get("source"),
                "confidence_weight": r.get("confidence_weight"),
                "processing_notes": r.get("processing_notes"),
                "source_database": r.get("source_database"),
                "moved_from_row": i,
            })
            new_tombs.append(dict(r, retracted_on=today, retracted_reason=(
                "[REPAIR presence_row_quarantine] no sCh, cCh or deaths; moved to "
                "cholera_presence_ai.csv (count-less rows are prohibited in the data file)")))
            p.log("presence_row_quarantine", "cholera_data_ai.csv", ident,
                  f"{loc} {r.get('TL')}..{r.get('TR')} has no deaths/sCh/cCh -> "
                  f"cholera_presence_ai.csv (tombstoned)")
            continue

        # -- counts written as whole-number floats
        for c in COUNT_FIELDS:
            fixed = canonical_count(r.get(c))
            if fixed is not None:
                p.log("count_float_to_int", "cholera_data_ai.csv", ident,
                      f"{c} {r.get(c)!r} -> {fixed!r}")
                r[c] = fixed
        sch, sp = parse_count(r.get("sCh"))
        cch, cp = parse_count(r.get("cCh"))
        deaths, dp = parse_count(r.get("deaths"))
        clean = not (sp or cp or dp)

        # -- CFR that the row's own counts cannot support, or that disagrees
        cfr_txt = (r.get("CFR") or "").strip()
        if cfr_txt and clean and cfr_expected(sch, deaths) is None:
            missing = "sCh" if sch is None else "deaths"
            r["CFR"] = ""
            _append_note(r, _stamp("cfr_clear_uncomputable", today,
                                   f"CFR '{cfr_txt}' cleared: the row has no {missing} count, "
                                   f"so CFR (deaths/sCh x 100) cannot be computed from it; "
                                   f"the cleared value is kept here."))
            p.log("cfr_clear_uncomputable", "cholera_data_ai.csv", ident,
                  f"CFR {cfr_txt!r} cleared ({missing} blank)")
        elif cfr_txt and clean:
            try:
                cfr_v = float(cfr_txt)
            except ValueError:
                cfr_v = None
            exp = cfr_expected(sch, deaths)
            if cfr_v is not None and abs(cfr_v - exp) > CFR_TOLERANCE_PP:
                new = format_cfr(sch, deaths)
                r["CFR"] = new
                _append_note(r, _stamp("cfr_recompute", today,
                                       f"CFR '{cfr_txt}' -> '{new}' recomputed from "
                                       f"deaths/sCh ({deaths}/{sch})."))
                p.log("cfr_recompute", "cholera_data_ai.csv", ident,
                      f"CFR {cfr_txt!r} -> {new!r}")

        # -- confidence caps
        cw = num(r.get("confidence_weight"))
        zero = clean and is_zero_row(sch, cch, deaths)
        lvl, lvl_txt = level_of(si)
        hi = confidence_ceiling(lvl, zero_row=zero)
        if cw is not None and hi is not None and cw > hi + 1e-9:
            r["confidence_weight"] = format_confidence(hi)
            _append_note(r, _stamp(
                "confidence_ceiling_cap", today,
                f"confidence_weight {format_confidence(cw)} -> {format_confidence(hi)}: "
                f"above the ceiling for a {'zero' if zero else 'count'} row citing a "
                f"{lvl_txt} source (a row cannot be more reliable than the source it "
                f"cites; if a higher-tier source carries the same figures, cite it)."))
            p.log("confidence_ceiling_cap", "cholera_data_ai.csv", ident,
                  f"{'zero' if zero else 'count'} row, {lvl_txt}: confidence "
                  f"{format_confidence(cw)} -> {format_confidence(hi)}")
            cw = hi
        tl, tr = d(r.get("TL")), d(r.get("TR"))
        present = [v for v in (sch, cch, deaths) if v is not None]
        all_zero = clean and bool(present) and all(v == 0 for v in present)
        if tl and tr and (tr - tl).days > MULTIYEAR_MAX_DAYS and not all_zero \
                and cw is not None and cw > MULTIYEAR_MAX_CONFIDENCE:
            r["confidence_weight"] = format_confidence(MULTIYEAR_MAX_CONFIDENCE)
            yrs = (tr - tl).days / 365.25
            _append_note(r, _stamp("multiyear_downweight", today,
                                   f"confidence_weight {format_confidence(cw)} -> "
                                   f"{MULTIYEAR_MAX_CONFIDENCE}: {yrs:.1f}-year aggregate."))
            p.log("multiyear_downweight", "cholera_data_ai.csv", ident,
                  f"{yrs:.1f}-year aggregate: confidence_weight {cw:g} -> {MULTIYEAR_MAX_CONFIDENCE}")
            cw = MULTIYEAR_MAX_CONFIDENCE
        if clean and deaths is not None and sch is not None and sch >= CFR_SMALL_DENOM:
            implied = deaths / sch * 100
            if implied > CFR_HIGH and cw is not None and cw > CFR_MAX_CONFIDENCE:
                r["confidence_weight"] = format_confidence(CFR_MAX_CONFIDENCE)
                _append_note(r, _stamp("high_cfr_downweight", today,
                                       f"confidence_weight {format_confidence(cw)} -> "
                                       f"{CFR_MAX_CONFIDENCE}: implied CFR {implied:.1f}%."))
                p.log("high_cfr_downweight", "cholera_data_ai.csv", ident,
                      f"implied CFR {implied:.1f}% ({deaths}/{sch}): confidence_weight "
                      f"{cw:g} -> {CFR_MAX_CONFIDENCE}")

        # -- duplicate merge (after count normalisation)
        key = (loc, r.get("TL"), r.get("TR"), r.get("sCh"), r.get("deaths"), r.get("cCh"))
        if key in seen:
            first_i, first_r = seen[key]
            add = (f"Cross-validated by independent source '{src}' "
                   f"(index {si}), which reported identical figures.")
            if add not in (first_r.get("processing_notes") or ""):
                _append_note(first_r, add)
            new_tombs.append(dict(r, retracted_on=today, retracted_reason=(
                f"[REPAIR duplicate_merge] identical location, period and counts to "
                f"Index {first_r.get('Index')}; merged there, this source recorded as "
                f"cross-validation")))
            p.log("duplicate_merge", "cholera_data_ai.csv", ident,
                  f"identical to Index {first_r.get('Index')}; merged (tombstoned), second "
                  f"source recorded as cross-validation")
            continue
        seen[key] = (i, r)
        keep.append(r)
    if any(c["file"] == "cholera_data_ai.csv" for c in p.changes):
        dirty.add("cholera_data_ai.csv")

    # ---- tombstones ------------------------------------------------------------
    for t in tomb_rows:
        if _relativise_row(t):
            dirty.add("retracted_rows_ai.csv")
            p.log("abs_path_relativise", "retracted_rows_ai.csv",
                  f"Index {t.get('Index')}", "home-directory path rewritten")
    if new_tombs:
        dirty.add("retracted_rows_ai.csv")
        tomb_rows = tomb_rows + new_tombs

    # ---- presence records --------------------------------------------------------
    tag = scope.pilot_tag(iso)
    for j, r in enumerate(pres_rows, start=2):
        ident = f"line {j} ({r.get('Location')} {r.get('TL')}..{r.get('TR')})"
        if _relativise_row(r):
            dirty.add("cholera_presence_ai.csv")
            p.log("abs_path_relativise", "cholera_presence_ai.csv", ident,
                  "home-directory path rewritten")
        si = (r.get("source_index") or "").strip()
        src = (r.get("source") or "").strip()
        if si in meta and src != meta[si]:
            fix = next((f for f in PRESENCE_LABEL_FIXES if f["iso"] == iso
                        and f["source_index"] == si and f["label"] == src), None)
            if fix:
                marker = f"Original row label: '{src}'."
                if marker not in (r.get("processing_notes") or ""):
                    _append_note(r, marker)
                r["source"] = meta[si]
                dirty.add("cholera_presence_ai.csv")
                p.log("presence_source_label_sync", "cholera_presence_ai.csv", ident,
                      f"source '{src}' -> '{meta[si]}' ({fix['why']})")
            else:
                p.log("presence_attribution_flagged", "-", ident,
                      f"source '{src}' != metadata[{si}] '{meta[si]}'; not listed in "
                      f"PRESENCE_LABEL_FIXES, left for review")
        if tag and tag not in (r.get("processing_notes") or ""):
            r["processing_notes"] = f"{tag} {r.get('processing_notes') or ''}".strip()
            dirty.add("cholera_presence_ai.csv")
            p.log("presence_pilot_tag", "cholera_presence_ai.csv", ident, f"{tag} added")
        cw = num(r.get("confidence_weight"))
        lvl, lvl_txt = level_of(si)
        hi = confidence_ceiling(lvl)
        if cw is not None and hi is not None and cw > hi + 1e-9:
            r["confidence_weight"] = format_confidence(hi)
            _append_note(r, _stamp(
                "presence_confidence_cap", today,
                f"confidence_weight {format_confidence(cw)} -> {format_confidence(hi)}: "
                f"above the ceiling for a {lvl_txt} source."))
            dirty.add("cholera_presence_ai.csv")
            p.log("presence_confidence_cap", "cholera_presence_ai.csv", ident,
                  f"{lvl_txt}: confidence {format_confidence(cw)} -> {format_confidence(hi)}")
    if new_presence:
        have = {(e.get("Location"), e.get("TL"), e.get("TR"), e.get("source_index"))
                for e in pres_rows}
        fresh = [x for x in new_presence
                 if (x["Location"], x["TL"], x["TR"], x["source_index"]) not in have]
        if fresh:
            pres_rows = pres_rows + fresh
            dirty.add("cholera_presence_ai.csv")

    # ---- retracted presence: one schema, LF endings -------------------------------
    if rp_rows or rp_fields:
        extra = [c for c in rp_fields if c not in RETRACT_PRESENCE_COLUMNS]
        if extra or rp_crlf or rp_fields != RETRACT_PRESENCE_COLUMNS:
            for r in rp_rows:
                folded = []
                for c in extra:
                    v = (r.pop(c, "") or "").strip()
                    if not v:
                        continue
                    if c == "retracted_by_agent":
                        folded.append(f"[AGENT {v}]")
                    else:
                        folded.append(f"[{c}: {v}]")
                reason = (r.get("retracted_reason") or "").strip()
                if folded and not reason.startswith(folded[0]):
                    r["retracted_reason"] = " ".join(folded + [reason]).strip()
            dirty.add("retracted_presence_ai.csv")
            what = []
            if extra:
                what.append(f"column(s) {extra} folded into retracted_reason")
            if rp_crlf:
                what.append("CRLF -> LF")
            if rp_fields != RETRACT_PRESENCE_COLUMNS and not extra:
                what.append("columns put in the standard order")
            p.log("retracted_presence_normalise", "retracted_presence_ai.csv",
                  f"{len(rp_rows)} record(s)", "; ".join(what))
            rp_fields = list(RETRACT_PRESENCE_COLUMNS)
        for r in rp_rows:
            if _relativise_row(r):
                dirty.add("retracted_presence_ai.csv")
                p.log("abs_path_relativise", "retracted_presence_ai.csv",
                      f"{r.get('Location')} {r.get('TL')}..{r.get('TR')}",
                      "home-directory path rewritten")

    # ---- review file: append-only --------------------------------------------------
    for r in rev_rows:
        if _relativise_row(r):
            dirty.add("attribution_review.csv")
            p.log("abs_path_relativise", "attribution_review.csv",
                  f"data_Index {r.get('data_Index')}", "home-directory path rewritten")
    have = {((x.get("data_Index") or "").strip(), (x.get("source_index") or "").strip())
            for x in rev_rows}
    new_flags = [f for f in flags if (f["data_Index"], f["source_index"]) not in have]
    for f in new_flags:
        p.log("attribution_review_append", "attribution_review.csv",
              f"Index {f['data_Index']}",
              f"source '{f['row_source_label']}' vs metadata[{f['source_index']}] "
              f"'{f['metadata_source']}': {f['issue']}")
    if new_flags:
        rev_rows = rev_rows + new_flags
        dirty.add("attribution_review.csv")
    p.already_in_review = len(flags) - len(new_flags)

    # ---- sentinel sidecar: home paths only -------------------------------------------
    for r in sen_rows:
        if _relativise_row(r):
            dirty.add("sentinel_positivity_ai.csv")
            p.log("abs_path_relativise", "sentinel_positivity_ai.csv",
                  f"{r.get('Location')} {r.get('TL')}", "home-directory path rewritten")

    out = {
        "cholera_data_ai.csv": (keep, data_fields or DATA_COLUMNS),
        "metadata_ai.csv": (meta_rows, meta_fields or META_COLUMNS),
        "cholera_presence_ai.csv": (pres_rows, pres_fields or PRESENCE_COLUMNS),
        "retracted_rows_ai.csv": (tomb_rows, tomb_fields or RETRACT_COLUMNS),
        "attribution_review.csv": (rev_rows, rev_fields or REVIEW_COLUMNS),
        "retracted_presence_ai.csv": (rp_rows, rp_fields or RETRACT_PRESENCE_COLUMNS),
        "sentinel_positivity_ai.csv": (sen_rows, sen_fields),
    }
    for name in WRITE_ORDER:
        if name in dirty:
            rows, fields = out[name]
            unknown = sorted({k for r in rows for k in r if k not in fields and k is not None})
            if any(None in r for r in rows):
                p.error = f"{name} has a ragged row (more fields than its header)"
            elif unknown:
                p.error = f"{name} rows carry column(s) {unknown} its header lacks"
            else:
                p.writes[name] = (rows, fields)
    if p.error:
        p.writes = {}
    return p


def atomic_write(path, rows, fields, stamp):
    if path.exists():
        shutil.copy2(path, path.parent / f".backup_{path.stem}_{stamp}.csv")
        prune_backups(path)
    tmp = path.with_suffix(".csv.tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        # lineterminator="\n" keeps files LF; csv's default "\r\n" once
        # converted 20 of 26 files to CRLF and made every line a diff.
        w = csv.DictWriter(fh, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})
    tmp.replace(path)


def repair_country(iso, apply, today=None):
    """Plan, and with apply=True write, one country. Returns the Plan."""
    cdir = DATA / iso
    if not cdir.is_dir():
        return Plan(iso)
    if not apply:
        return plan_country(iso, today)
    with contextlib.ExitStack() as stack:
        # Fixed order (data, presence, metadata, review, sentinel); every other
        # tool holds at most one of these at a time, so no lock cycle exists.
        for name in ("cholera_data_ai.csv", "cholera_presence_ai.csv", "metadata_ai.csv",
                     "attribution_review.csv", "sentinel_positivity_ai.csv"):
            stack.enter_context(locked(cdir / name))
        p = plan_country(iso, today)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S%f")
        for name in WRITE_ORDER:
            if name in p.writes:
                rows, fields = p.writes[name]
                atomic_write(cdir / name, rows, fields, stamp)
    return p


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--apply", action="store_true")
    ap.add_argument("countries", nargs="*",
                    help="ISO3 codes (default: the 40 MOSAIC countries; pilots only when named)")
    ap.add_argument("--log", metavar="PATH", help="write the change list as JSON")
    args = ap.parse_args()

    try:
        targets = scope.resolve_isos([c.upper() for c in args.countries])
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    plans = [repair_country(iso, apply=args.apply) for iso in targets]
    changes = [c for p in plans for c in p.changes]
    by_kind = defaultdict(list)
    for c in changes:
        by_kind[c["kind"]].append(c)

    mode = "APPLIED" if args.apply else "DRY RUN - no files written"
    print(f"=== repair_data_integrity: {mode} ===\n")
    for kind in sorted(by_kind):
        items = by_kind[kind]
        isos = defaultdict(int)
        for c in items:
            isos[c["iso"]] += 1
        print(f"{kind}: {len(items)} across {len(isos)} countries "
              f"({' '.join(f'{k}:{v}' for k, v in sorted(isos.items()))})")
        for c in items[:4]:
            print(f"    {c['iso']} {c['file']} {c['row']}: {c['detail'][:150]}")
        if len(items) > 4:
            print(f"    ... and {len(items) - 4} more")
        print()
    verb = "rewrote" if args.apply else "would rewrite"
    for p in plans:
        if p.writes:
            print(f"{p.iso}: {verb} {', '.join(f'data/{p.iso}/{n}' for n in WRITE_ORDER if n in p.writes)}")
        if getattr(p, "already_in_review", 0):
            print(f"{p.iso}: {p.already_in_review} flagged row(s) already listed in "
                  f"data/{p.iso}/attribution_review.csv (left as they are)")
    errors = [p for p in plans if p.error]
    for p in errors:
        print(f"{p.iso}: SKIPPED, nothing written - {p.error}", file=sys.stderr)

    print(f"\nTOTAL: {len(changes)} change(s)")
    if args.log:
        Path(args.log).write_text(json.dumps(changes, indent=2))
        print(f"Wrote change log to {args.log}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
