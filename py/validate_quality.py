#!/usr/bin/env python3
"""
MOSAIC AI cholera data - dataset validator.

Replaces the previous stub, which was hardcoded to ``data/AGO/`` and therefore
only ever validated Angola regardless of the country being audited.

Runs the CLAUDE.md validation rules as executable checks across every MOSAIC
country (or a subset), classifies findings by severity, and exits non-zero when
any ERROR-level finding is present so it can gate a workflow.

Usage:
    python py/validate_quality.py                  # all 40 MOSAIC countries
    python py/validate_quality.py ETH KEN          # specific countries
    python py/validate_quality.py --json out.json  # machine-readable report
    python py/validate_quality.py --quiet          # summary only
    python py/validate_quality.py --warn-as-error  # strict gate

Severities:
    ERROR  Violates a MANDATORY rule in CLAUDE.md. Blocks completion.
    WARN   Outside expected bounds or missing recommended documentation.
    INFO   Advisory context; never blocks.

Files read per country: ./data/{ISO}/cholera_data_ai.csv and metadata_ai.csv
(row and dual-reference rules), cholera_presence_ai.csv (schema, source
agreement, presence semantics), the tombstone and review files (format,
local paths), and the JHU/WHO baselines (only to find zero rows that a
positive count contradicts). The rules themselves are shared with the writers
in py/data_rules.py.
"""

import argparse
import csv
import json
import math
import re
import sys
import traceback
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import scope  # noqa: E402  (MOSAIC + named pilot countries, per-country settings)
DATA = ROOT / "data"
MAPPING = ROOT / "reference" / "country_mapping.json"
DEBT = ROOT / "reference" / "validation_debt.json"

# Column lists, location rules, CFR/confidence thresholds and zero-evidence
# labels are defined once in py/data_rules.py, shared with the writers.
from data_rules import (  # noqa: E402
    AI_LAYER_FILES, CFR_HIGH, CFR_MAX_CONFIDENCE, CFR_SMALL_DENOM, DATA_COLUMNS,
    DATE_RE, LOCATION_RE, META_COLUMNS, MULTIYEAR_MAX_CONFIDENCE,
    MULTIYEAR_MAX_DAYS, PRESENCE_COLUMNS, PRESENCE_EVIDENCE,
    PRESENCE_NON_REPORTING_RE, RETRACT_PRESENCE_COLUMNS, VALID_SOURCE_DB,
    ZERO_EVIDENCE, ZERO_LABELS_OK, cfr_problem, confidence_ceiling,
    contradiction_citations, find_abs_paths, is_zero_row, location_key,
    parse_count, prohibited_location_token, reliability_level, zero_evidence,
)

# Epidemiological bounds from CLAUDE.md Stage 2.
#
# CLAUDE.md distinguishes "flag for manual review" from "automatically reject".
# High CFR is explicitly in the *flag* category ("Flag for manual review if CFR
# outside 0.5-10%"), and only CFR > 100% is in the *reject* category. Pre-ORS
# historical epidemics (1970s-80s West Africa) and remote conflict settings
# genuinely reached 20-30%, so a high CFR is not by itself an error. What IS an
# error is carrying a high CFR at high confidence: CLAUDE.md requires such rows
# to be downweighted and their context documented.
CFR_WARN_HIGH = CFR_HIGH            # flag for manual review above this
MAX_OUTBREAK_DAYS = MULTIYEAR_MAX_DAYS  # ~2 years + slack, per "1 week to 104 weeks"

# Evidence labels for zero rows. A zero backed by a WHO statement of "no cases
# reported" is epidemiologically different from a zero inferred from silence;
# the downstream weekly builder ranks them documented > inferred > assumed, so
# an unlabelled zero is indistinguishable from missing data. Surveillance_Gap
# is NOT a zero label: nobody was looking, which is missing data.
ZERO_EVIDENCE_TYPES = list(ZERO_EVIDENCE)


AS_OF = None   # --as-of pins "today" for reproducible output (regression gate)


def today():
    return AS_OF or date.today()


def parse_date(s):
    s = (s or "").strip()
    if not DATE_RE.match(s):
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


def to_num(s):
    s = (s or "").strip()
    if s == "":
        return None
    try:
        v = float(s)
    except (ValueError, TypeError):
        return "BAD"
    # nan/inf are floats and would otherwise survive every downstream guard and
    # then crash on int(v). A pandas round-trip with a non-default na_rep emits
    # them, so this is a reachable input, not a theoretical one.
    if not math.isfinite(v):
        return "BAD"
    return v


def to_index(s):
    """Parse a CSV index field. Returns int or None.

    str.isdigit() is True for characters int() rejects ('2', '1'), so gating
    on isdigit() and then calling int() crashes on a pasted footnote marker.
    """
    s = (s or "").strip()
    try:
        return int(s)
    except (ValueError, TypeError):
        return None


def load_debt():
    """Known accepted debt: (iso, check, data_Index or None) -> reason.

    A lint baseline. Pre-existing problems are reported as tracked WARN so they
    do not block new work at its completion gate, while anything not listed
    still blocks. Without this, three countries could never pass the gate the
    agent definitions require, which pressures an agent into "fixing" a bad
    citation by relabelling it.
    """
    if not DEBT.exists():
        return {}
    try:
        data = json.loads(DEBT.read_text())
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for e in data.get("entries", []):
        out[(e.get("iso"), e.get("check"), str(e.get("data_Index")) if e.get("data_Index") else None)] = e
    return out


class Report:
    def __init__(self, debt=None):
        self.findings = []
        self.debt = debt or {}
        self.debt_hits = set()

    def add(self, severity, iso, check, message, row=None, ident=None):
        if severity == "ERROR":
            for key in ((iso, check, str(ident) if ident is not None else None),
                        (iso, check, None)):
                if key in self.debt:
                    self.debt_hits.add(key)
                    severity = "WARN"
                    message = f"[tracked debt] {message}"
                    break
        self.findings.append({
            "severity": severity, "iso": iso, "check": check,
            "message": message, "row": row,
        })

    def error(self, *a, **k):
        self.add("ERROR", *a, **k)

    def warn(self, *a, **k):
        self.add("WARN", *a, **k)

    def info(self, *a, **k):
        self.add("INFO", *a, **k)

    def counts(self):
        return Counter(f["severity"] for f in self.findings)


def read_csv(path):
    """Return (rows, error). Each row carries `_line`, its true physical line.

    Rows are tagged with csv's own line counter rather than an enumerate()
    index, so a field containing an embedded newline does not silently shift
    every subsequent row number in the report.
    """
    if not path.exists():
        return None, f"file not found: {path.relative_to(ROOT)}"
    try:
        raw = path.read_bytes()
    except Exception as e:  # noqa: BLE001
        return None, f"unreadable: {e}"
    if not raw.strip():
        return None, "file is empty (0 bytes). An empty file silently disables " \
                     "every check that depends on it"
    try:
        with open(path, newline="", encoding="utf-8-sig") as fh:
            rdr = csv.DictReader(fh)
            rows = []
            for r in rdr:
                r["_line"] = rdr.reader.line_num
                rows.append(r)
            fields = rdr.fieldnames
    except Exception as e:  # noqa: BLE001 - surface any parse failure verbatim
        return None, f"parse error: {e}"

    if not fields:
        return None, "file has no header row"

    # An unterminated quote makes csv swallow subsequent lines into one field.
    # Comparing parsed records against physical lines is the only cheap way to
    # notice that records were destroyed rather than merely malformed.
    physical = raw.count(b"\n")
    if raw and not raw.endswith(b"\n"):
        physical += 1
    embedded = sum((r.get("processing_notes") or "").count("\n") +
                   (r.get("Description") or "").count("\n") for r in rows)
    expected = len(rows) + 1 + embedded  # records + header + wrapped newlines
    if physical > expected:
        return rows, (f"CSV parsed {len(rows)} records from {physical} physical "
                      f"lines (expected ~{expected}); an unterminated quote has "
                      f"probably merged or destroyed records")
    return rows, None


# ---- pilot-country rules (reference/pipeline_countries.json) ---------------
# Acute gastroenteritis is reported separately from cholera in Nepal and must
# never be counted. "AGE" is matched case-sensitively and on word boundaries so
# it does not fire on "village", "average" or "stage".
AGE_RE = re.compile(r"\bAGE\b|(?i:\b(?:acute\s+)?gastro-?enteritis\b)|झाडापखाला")
# Whether a row's own value is a WHO/WER annual figure is judged from its
# SOURCE (metadata Source, Data_Type, URL), not from processing_notes. Notes
# routinely quote WER totals as a cross-check; matching them flagged 136 Nepal
# rows on 2026-11-22, of which 4 actually came from a WER report.
WHO_ANNUAL_SOURCE_RE = re.compile(
    r"(?i)\bWeekly\s+Epidemiological\s+Record\b|\bWER\b|\bWHO\s+annual\b|"
    r"\bannual\s+cholera\s+report\b|\bcholera\s+annual\s+report\b|"
    r"\bGlobal\s+Health\s+Observatory\b")
WHO_ANNUAL_URL_RE = re.compile(r"(?i)weekly-epidemiological-record|/wer/|/wer\d")
COUNT_BASIS_DIR = ROOT / "reference" / "count_basis"
# warn_estimate_terms (Bangladesh): a national row whose notes cite an estimate,
# model or burden figure is probably not an observation.
ESTIMATE_RE = re.compile(r"(?i)\b(?:estimat\w*|extrapolat\w*|projected|projections?|"
                         r"modell?ed|model-based|burden)\b")
# Sentinel-positivity sidecar (Bangladesh): tested/positive by site; the
# weekly builder never reads it.
SENTINEL_FILE = "sentinel_positivity_ai.csv"
SENTINEL_COLUMNS = ["Location", "TL", "TR", "site", "tested", "positive", "test_method",
                    "serogroup", "sampling", "source_index", "source", "processing_notes"]


def who_annual_source(m):
    """True when a metadata row is a WHO/WER annual-figure source (any WER
    issue, a WHO annual cholera report, or the WHO Global Health Observatory)."""
    text = f"{m.get('Source') or ''} {m.get('Data_Type') or ''}"
    return bool(WHO_ANNUAL_SOURCE_RE.search(text)
                or WHO_ANNUAL_URL_RE.search(m.get("URL") or ""))


def pilot_context(iso, meta_rows=()):
    keys = set()
    f = COUNT_BASIS_DIR / f"{iso}.csv"
    if f.exists():
        with open(f, newline="", encoding="utf-8") as fh:
            keys = {(r.get("source_key") or "").strip() for r in csv.DictReader(fh)}
    who = {to_index(m.get("Index")) for m in meta_rows if who_annual_source(m)}
    who.discard(None)
    st = scope.settings(iso)
    return {"tag": scope.pilot_tag(iso), "zero_none": st["zero_policy"] == "none",
            "typed_keys": keys, "who_annual_sources": who,
            "strict": bool(st.get("strict_basis")),
            "warn_estimates": bool(st.get("warn_estimate_terms")),
            "national": set(scope.national_codes(iso))}


def check_pilot_row(iso, r, i, notes, is_zero, rep, ctx):
    """Rules for pilot countries (plan Phase 5e). AI rows only: this validator
    reads cholera_data_ai.csv."""
    if ctx["tag"] and ctx["tag"] not in notes:
        rep.error(iso, "pilot_tag_missing",
                  f"AI row lacks the pilot tag {ctx['tag']} in processing_notes "
                  f"(py/add_observation.py adds it; hand-edited rows must too)", row=i)
    if ctx["zero_none"] and is_zero:
        rep.error(iso, "pilot_zero_row",
                  f"{iso} takes no zero rows (zero_policy none in "
                  f"reference/pipeline_countries.json); record the period in "
                  f"the search log instead (cholera_presence_ai.csv is only for "
                  f"cholera confirmed present)", row=i)
    has_count = any((r.get(c) or "").strip() not in ("", "0") for c in ("sCh", "cCh"))
    if has_count and AGE_RE.search(notes):
        rep.warn(iso, "pilot_age_mention",
                 "processing_notes mention acute gastroenteritis (AGE) on a row with a "
                 "case count; confirm the count is cholera, not AGE", row=i)
    si = to_index(r.get("source_index"))
    key = f"AI:{si}"
    national = (r.get("Location") or "").strip() in ctx["national"]
    if has_count and si in ctx["who_annual_sources"] and key not in ctx["typed_keys"]:
        rep.warn(iso, "pilot_count_basis_missing",
                 f"row's value comes from a WHO/WER annual report (metadata Index {si}) "
                 f"but {key} has no entry in reference/count_basis/{iso}.csv; WHO annual "
                 f"totals for {iso} are confirmed-only in some years", row=i)
    elif has_count and national and ctx["strict"] and key not in ctx["typed_keys"]:
        rep.warn(iso, "pilot_count_basis_missing",
                 f"national row with a count but {key} has no entry in "
                 f"reference/count_basis/{iso}.csv; under strict_basis the builder holds it "
                 f"out until its count type and coverage are recorded (Agent 7)", row=i)
    if has_count and national and ctx["warn_estimates"] and ESTIMATE_RE.search(notes):
        rep.warn(iso, "pilot_estimate_mention",
                 "processing_notes mention an estimate, model or burden figure on a national "
                 "row with a count; estimates are never observations", row=i)


def check_sentinel_sidecar(iso, path, meta_rows, rep):
    """./data/{ISO}/sentinel_positivity_ai.csv: columns, integers, positive <=
    tested, ordered ISO dates, a source_index that exists in metadata_ai.csv."""
    rows, err = read_csv(path)
    if err:
        rep.error(iso, "sentinel_readable", err)
        return
    if not rows:
        return
    header = [k for k in rows[0] if k != "_line"]
    missing = [c for c in SENTINEL_COLUMNS if c not in header]
    if missing:
        rep.error(iso, "sentinel_columns", f"{SENTINEL_FILE} missing columns: {missing}")
        return
    meta_idx = {to_index(m.get("Index")) for m in meta_rows}
    for r in rows:
        i = r["_line"]
        vals = {}
        for c in ("tested", "positive"):
            v = (r.get(c) or "").strip()
            if v and not re.fullmatch(r"\d+", v):
                rep.error(iso, "sentinel_integer", f"{SENTINEL_FILE}: {c} {v!r} is not a "
                          f"non-negative integer", row=i)
            vals[c] = int(v) if re.fullmatch(r"\d+", v) else None
        if vals["positive"] is None:
            rep.error(iso, "sentinel_integer", f"{SENTINEL_FILE}: positive is required", row=i)
        elif vals["tested"] is not None and vals["positive"] > vals["tested"]:
            rep.error(iso, "sentinel_positive_gt_tested",
                      f"{SENTINEL_FILE}: positive {vals['positive']} > tested {vals['tested']}", row=i)
        tl, tr = (r.get("TL") or "").strip(), (r.get("TR") or "").strip()
        if not (re.fullmatch(r"\d{4}-\d{2}-\d{2}", tl) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", tr)) \
                or tr < tl:
            rep.error(iso, "sentinel_dates", f"{SENTINEL_FILE}: TL/TR {tl!r}/{tr!r} must be "
                      f"YYYY-MM-DD with TR >= TL", row=i)
        if not scope.location_belongs((r.get("Location") or "").strip(), iso):
            rep.error(iso, "sentinel_location", f"{SENTINEL_FILE}: Location "
                      f"{r.get('Location')!r} is not a {iso} location", row=i)
        if to_index(r.get("source_index")) not in meta_idx:
            rep.error(iso, "sentinel_source_index", f"{SENTINEL_FILE}: source_index "
                      f"{r.get('source_index')!r} is not in metadata_ai.csv", row=i)


# ---- presence records, tombstones, local paths, contradicted zeros ---------

def check_abs_paths(iso, fname, rows, rep, ident_col=None):
    """ERROR for a home-directory path (/Users/<n>/, /home/<n>/, C:\\Users\\<n>\\)
    in any field: every AI-layer file is tracked and published."""
    for r in rows or []:
        for k, v in r.items():
            if k == "_line" or not isinstance(v, str) or not v:
                continue
            hits = find_abs_paths(v)
            if hits:
                who = f"{ident_col} {r.get(ident_col)}" if ident_col else f"line {r.get('_line')}"
                rep.error(iso, "absolute_local_path",
                          f"data/{iso}/{fname} {who}, field {k}: home-directory path "
                          f"{hits[0][:60]!r}; write it relative to the MOSAIC folder "
                          f"(py/repair_data_integrity.py abs_path_relativise)",
                          row=r.get("_line"))


def check_presence(iso, cdir, meta_rows, rep):
    """./data/{ISO}/cholera_presence_ai.csv: cholera confirmed present, count
    unknown. Returns its rows (for the contradicted-zero check)."""
    path = cdir / "cholera_presence_ai.csv"
    if not path.exists():
        return []
    rows, err = read_csv(path)
    if err:
        rep.error(iso, "presence_readable", f"cholera_presence_ai.csv: {err}")
    if not rows:
        return rows or []
    header = [k for k in rows[0] if k != "_line"]
    missing = [c for c in PRESENCE_COLUMNS if c not in header]
    if missing:
        rep.error(iso, "presence_columns",
                  f"cholera_presence_ai.csv missing columns {missing}")
        return []
    extra = [c for c in header if c not in PRESENCE_COLUMNS]
    if extra:
        rep.warn(iso, "presence_extra_columns",
                 f"cholera_presence_ai.csv has unexpected columns {extra}")
    meta = {}
    for m in meta_rows:
        n = to_index(m.get("Index"))
        if n is not None:
            meta[n] = m
    tag = scope.pilot_tag(iso)
    t = today()
    seen = {}
    for r in rows:
        i = r["_line"]
        loc = (r.get("Location") or "").strip()
        if not (LOCATION_RE.match(loc) and scope.location_belongs(loc, iso)):
            rep.error(iso, "presence_location",
                      f"presence Location {loc!r} is not a {iso} location", row=i)
        hit = prohibited_location_token(loc)
        if hit:
            rep.error(iso, "presence_location_prohibited",
                      f"presence Location {loc!r} names a non-geographic category "
                      f"(matched {hit!r})", row=i)
        tl, tr = parse_date(r.get("TL")), parse_date(r.get("TR"))
        if tl is None or tr is None or tl > tr:
            rep.error(iso, "presence_dates",
                      f"presence TL/TR {r.get('TL')!r}/{r.get('TR')!r} must be "
                      f"YYYY-MM-DD with TL <= TR", row=i)
        elif tr > t:
            rep.error(iso, "presence_dates", f"presence TR {tr} is in the future", row=i)
        if (r.get("evidence") or "").strip() != PRESENCE_EVIDENCE:
            rep.error(iso, "presence_evidence",
                      f"presence evidence {r.get('evidence')!r} must be "
                      f"{PRESENCE_EVIDENCE!r}: the file holds only cholera confirmed "
                      f"present with no count", row=i)
        si = to_index(r.get("source_index"))
        if si is None or si not in meta:
            rep.error(iso, "presence_source_index",
                      f"presence source_index {r.get('source_index')!r} is not a "
                      f"metadata_ai.csv Index", row=i)
        else:
            want = (meta[si].get("Source") or "").strip()
            if (r.get("source") or "").strip() != want:
                rep.error(iso, "presence_source_mismatch",
                          f"presence source {r.get('source')!r} != metadata Index {si} "
                          f"Source {want!r}", row=i)
        cw = to_num(r.get("confidence_weight"))
        if not isinstance(cw, float) or not (0.1 <= cw <= 1.0):
            rep.error(iso, "presence_confidence",
                      f"presence confidence_weight {r.get('confidence_weight')!r} must be "
                      f"a number in 0.1-1.0", row=i)
        elif si in meta:
            lvl = reliability_level(meta[si].get("Reliability_Level"))
            hi = confidence_ceiling(lvl)
            if hi is not None and cw > hi + 1e-9:
                rep.error(iso, "presence_confidence_above_ceiling",
                          f"presence confidence_weight={cw:g} exceeds the ceiling {hi:g} "
                          f"for a Level {lvl} source", row=i)
        if (r.get("source_database") or "").strip() != "AI":
            rep.error(iso, "presence_source_database",
                      f"presence source_database {r.get('source_database')!r} must be AI",
                      row=i)
        notes = r.get("processing_notes") or ""
        if tag and tag not in notes:
            rep.error(iso, "pilot_tag_missing_presence",
                      f"presence record lacks the pilot tag {tag} in processing_notes",
                      row=i)
        m = PRESENCE_NON_REPORTING_RE.search(notes)
        if m:
            rep.warn(iso, "presence_non_reporting",
                     f"presence record says {m.group(0)!r}: this file holds only cholera "
                     f"confirmed present; a period that was not reported on belongs in "
                     f"the search log (retract with py/revise_observation.py --presence "
                     f"--delete if the record does not assert presence)", row=i)
        key = (loc, (r.get("TL") or "").strip(), (r.get("TR") or "").strip(),
               (r.get("source_index") or "").strip())
        if key in seen:
            rep.warn(iso, "presence_duplicate",
                     f"same Location, period and source as presence line {seen[key]}", row=i)
        else:
            seen[key] = i
    check_abs_paths(iso, "cholera_presence_ai.csv", rows, rep)
    return rows


def check_side_files(iso, cdir, data_rows, rep):
    """Tombstones and review files: one schema for retracted presence, no
    local paths anywhere, and a note when a live row reuses a retracted Index."""
    tomb, err = read_csv(cdir / "retracted_rows_ai.csv") \
        if (cdir / "retracted_rows_ai.csv").exists() else ([], None)
    if err:
        rep.error(iso, "tombstone_readable", f"retracted_rows_ai.csv: {err}")
    tomb = tomb or []
    check_abs_paths(iso, "retracted_rows_ai.csv", tomb, rep, ident_col="Index")
    live = {to_index(r.get("Index")) for r in data_rows} - {None}
    reused = sorted({to_index(t.get("Index")) for t in tomb} & live)
    if reused:
        rep.info(iso, "retracted_index_reused",
                 f"{len(reused)} live row(s) carry the Index of a retracted row "
                 f"(allocated before add_observation.py skipped tombstoned Indices): "
                 f"{reused[:12]}{'...' if len(reused) > 12 else ''}")
    rp = cdir / "retracted_presence_ai.csv"
    if rp.exists():
        rows, err = read_csv(rp)
        if err:
            rep.error(iso, "retracted_presence_format", f"retracted_presence_ai.csv: {err}")
        header = [k for k in (rows[0] if rows else {}) if k != "_line"]
        if not rows:
            with open(rp, newline="", encoding="utf-8-sig") as fh:
                header = next(csv.reader(fh), [])
        if header != RETRACT_PRESENCE_COLUMNS or b"\r\n" in rp.read_bytes():
            rep.error(iso, "retracted_presence_format",
                      f"retracted_presence_ai.csv must have columns "
                      f"{RETRACT_PRESENCE_COLUMNS} and LF line endings "
                      f"(py/repair_data_integrity.py retracted_presence_normalise)")
        check_abs_paths(iso, "retracted_presence_ai.csv", rows or [], rep)
    for name in ("attribution_review.csv", "sentinel_positivity_ai.csv"):
        if (cdir / name).exists():
            rows, _ = read_csv(cdir / name)
            check_abs_paths(iso, name, rows or [], rep)


def _plain_rows(path):
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def check_zero_contradictions(iso, cdir, zero_rows, ai_rows, pres_rows, rep):
    """WARN zero_contradicted: a zero row (sCh = 0) whose window fully contains
    a positive count (JHU, WHO or AI layer) or a presence record at the same
    or a nested location, unless its processing_notes cite that record in the
    canonical form ('contradicted by AI 3361', 'contradicted by PRESENCE
    2008-01-01..2008-12-31'; see py/data_rules.py)."""
    if not zero_rows:
        return
    recs = []
    for layer, rows in (("JHU", _plain_rows(cdir / "cholera_data_jhu.csv")),
                        ("WHO", _plain_rows(cdir / "cholera_data_who.csv")),
                        ("AI", ai_rows)):
        for r in rows:
            counts = {f: parse_count(r.get(f))[0] for f in ("sCh", "cCh", "deaths")}
            if not any(isinstance(v, (int, float)) and v > 0 for v in counts.values()):
                continue
            tl, tr = parse_date(r.get("TL")), parse_date(r.get("TR"))
            if not tl or not tr or tl > tr:
                continue
            n = to_index(r.get("Index"))
            ident = (layer, str(n) if n is not None else (r.get("Index") or "").strip())
            desc = (f"{layer} {ident[1]} ({(r.get('Location') or '').strip()} {tl}..{tr}, "
                    + ", ".join(f"{k}={v}" for k, v in counts.items() if v) + ")")
            recs.append((location_key(r.get("Location")), tl, tr, ident, desc))
    for r in pres_rows:
        tl, tr = parse_date(r.get("TL")), parse_date(r.get("TR"))
        if not tl or not tr or tl > tr:
            continue
        span = f"{r.get('TL').strip()}..{r.get('TR').strip()}"
        recs.append((location_key(r.get("Location")), tl, tr, ("PRESENCE", span),
                     f"PRESENCE {span} ({(r.get('Location') or '').strip()})"))
    by_prefix = defaultdict(list)
    for rec in recs:
        for n in range(1, len(rec[0]) + 1):
            by_prefix[rec[0][:n]].append(rec)
    starts = {}
    for k, lst in by_prefix.items():
        lst.sort(key=lambda x: x[1])
        starts[k] = [x[1] for x in lst]
    for i, r, ztl, ztr in zero_rows:
        key = location_key(r.get("Location"))
        lst = by_prefix.get(key)
        if not lst:
            continue
        lo, hi = bisect_left(starts[key], ztl), bisect_right(starts[key], ztr)
        hits = [x for x in lst[lo:hi] if x[2] <= ztr]
        if not hits:
            continue
        cited = contradiction_citations(r.get("processing_notes"))
        uncited = [x for x in hits if x[3] not in cited]
        if not uncited:
            continue
        shown = "; ".join(x[4] for x in uncited[:5])
        more = f" and {len(uncited) - 5} more" if len(uncited) > 5 else ""
        first = uncited[0][3]
        rep.warn(iso, "zero_contradicted",
                 f"zero row {(r.get('Location') or '').strip()} {ztl}..{ztr} (Index "
                 f"{(r.get('Index') or '').strip()}) contains {len(uncited)} positive "
                 f"record(s) its notes do not cite: {shown}{more}. Adjudicate against the "
                 f"sources (trim or split the zero window, correct its evidence label, or "
                 f"retract it), then cite each record in its notes as 'contradicted by "
                 f"{first[0]} {first[1]}' with the reason", row=i)


def validate_country(iso, rep):
    cdir = DATA / iso
    data_path = cdir / "cholera_data_ai.csv"
    meta_path = cdir / "metadata_ai.csv"

    # A pilot country before its first run has baselines but no AI layer yet;
    # Agent 1 creates it. That is "not started", not a failed validation.
    if scope.is_pilot(iso) and not data_path.exists() and not meta_path.exists():
        rep.info(iso, "pilot_not_started",
                 "pilot country has no AI layer yet (data/{0}/cholera_data_ai.csv "
                 "and metadata_ai.csv are created by Agent 1)".format(iso))
        return {"rows": 0, "sources": 0}

    meta_rows, err = read_csv(meta_path)
    if err:
        rep.error(iso, "metadata_readable", err)
    # meta_rows is None only when the file could not yield records at all.
    # Previously this fell through to `if meta_rows:` and silently skipped every
    # dual-reference check, so a truncated metadata file turned validation OFF
    # and the country exited clean.
    meta_missing = not meta_rows
    meta_rows = meta_rows or []

    data_rows, err = read_csv(data_path)
    if err:
        rep.error(iso, "data_readable", err)
    if data_rows is None:
        return {"rows": 0, "sources": 0}

    if not data_rows:
        rep.error(iso, "data_empty",
                  "cholera_data_ai.csv has a header but no records; an empty "
                  "file passes every row-level check vacuously")

    # ---- metadata structure & index integrity -------------------------------
    meta_index = {}
    meta_level = {}
    if meta_missing:
        rep.error(iso, "metadata_unusable",
                  "no usable metadata_ai.csv, so dual-reference integrity "
                  "cannot be checked at all; every source_index in the data "
                  "file is unverifiable")
    else:
        header = [k for k in meta_rows[0] if k != "_line"]
        missing_cols = [c for c in META_COLUMNS if c not in header]
        if missing_cols:
            rep.error(iso, "metadata_columns", f"missing columns: {missing_cols}")
        extra_cols = [c for c in header if c not in META_COLUMNS]
        if extra_cols:
            rep.warn(iso, "metadata_extra_columns",
                     f"unexpected columns {extra_cols}; CLAUDE.md requires "
                     f"approval for additional columns")

        seen_idx = set()
        for m in meta_rows:
            i = m["_line"]
            raw = (m.get("Index") or "").strip()
            if not raw:
                rep.error(iso, "metadata_index_blank", "metadata row has blank Index", row=i)
                continue
            n = to_index(raw)
            if n is None:
                rep.error(iso, "metadata_index_nonint",
                          f"Index {raw!r} is not an integer", row=i)
                continue
            if n in seen_idx:
                rep.error(iso, "metadata_index_duplicate",
                          f"Index {n} appears more than once", row=i)
            seen_idx.add(n)
            # Keyed on int, so '01' and '1' resolve to the same source rather
            # than producing a phantom orphan plus a phantom index gap.
            meta_index[n] = (m.get("Source") or "").strip()
            meta_level[n] = reliability_level(m.get("Reliability_Level"))

            url = (m.get("URL") or "").strip()
            if not url:
                rep.warn(iso, "metadata_url_blank",
                         f"Index {n} ({m.get('Source','')[:40]}) has no URL", row=i)

            lvl = (m.get("Reliability_Level") or "").strip()
            if lvl and not re.search(r"Level\s*[1-4]", lvl):
                rep.warn(iso, "metadata_reliability_unparseable",
                         f"Index {n}: Reliability_Level {lvl!r} does not name a "
                         f"level 1-4, so confidence bands cannot be checked", row=i)

            sdb = (m.get("source_database") or "").strip()
            if sdb and sdb not in VALID_SOURCE_DB:
                rep.error(iso, "metadata_source_database",
                          f"Index {n}: source_database {sdb!r} not in {sorted(VALID_SOURCE_DB)}", row=i)

        if seen_idx:
            nums = sorted(seen_idx)
            gaps = [n for n in range(1, nums[-1] + 1) if n not in seen_idx]
            if gaps:
                rep.error(iso, "metadata_index_gaps",
                          f"Index sequence has holes: {gaps[:12]}"
                          f"{'...' if len(gaps) > 12 else ''}. CLAUDE.md: "
                          f"'No index numbers can be duplicated or missing'")

    # ---- data structure -----------------------------------------------------
    if data_rows:
        header = [k for k in data_rows[0] if k != "_line"]
        missing_cols = [c for c in DATA_COLUMNS if c not in header]
        if missing_cols:
            rep.error(iso, "data_columns", f"missing columns: {missing_cols}")
        extra_cols = [c for c in header if c not in DATA_COLUMNS]
        if extra_cols:
            rep.warn(iso, "data_extra_columns",
                     f"unexpected columns {extra_cols}; CLAUDE.md requires "
                     f"approval for additional columns")
        if header[:len(DATA_COLUMNS)] != DATA_COLUMNS and not missing_cols:
            rep.warn(iso, "data_column_order",
                     "column order differs from the specified order")

    pilot = scope.is_pilot(iso)
    pilot_ctx = pilot_context(iso, meta_rows) if pilot else None
    if pilot and (cdir / SENTINEL_FILE).exists():
        check_sentinel_sidecar(iso, cdir / SENTINEL_FILE, meta_rows, rep)
    seen_rows = {}
    seen_periods = {}
    used_sources = set()
    seen_data_idx = set()
    zero_rows = []
    t = today()

    for r in data_rows:
        i = r["_line"]
        loc = (r.get("Location") or "").strip()
        notes_raw = r.get("processing_notes") or ""

        # -- the data file's own Index column ---------------------------------
        draw = (r.get("Index") or "").strip()
        if not draw:
            rep.error(iso, "data_index_blank", "data row has blank Index", row=i)
        else:
            dn = to_index(draw)
            if dn is None:
                rep.error(iso, "data_index_nonint",
                          f"Index {draw!r} is not an integer", row=i)
            elif dn in seen_data_idx:
                rep.error(iso, "data_index_duplicate",
                          f"Index {dn} appears more than once", row=i)
            else:
                seen_data_idx.add(dn)
        tl, tr = parse_date(r.get("TL")), parse_date(r.get("TR"))
        rd = parse_date(r.get("reporting_date"))

        # -- location ---------------------------------------------------------
        if not loc:
            rep.error(iso, "location_blank", "Location is blank", row=i)
        else:
            if not LOCATION_RE.match(loc):
                rep.error(iso, "location_format",
                          f"Location {loc!r} does not match "
                          f"{scope.location_prefix(iso)}::ISO[::unit...]", row=i)
            parts = loc.split("::")
            if len(parts) >= 2 and parts[1] != iso:
                rep.error(iso, "location_iso_mismatch",
                          f"Location {loc!r} does not belong to {iso}", row=i)
            elif LOCATION_RE.match(loc) and parts[0] not in scope.accept_prefixes(iso):
                rep.error(iso, "location_prefix",
                          f"Location {loc!r} uses prefix {parts[0]}::, but {iso} "
                          f"accepts only {scope.accept_prefixes(iso)} "
                          f"(reference/pipeline_countries.json)", row=i)
            # Whole WORDS of each component below the country, never
            # substrings, so a token cannot fire inside a legitimate place
            # name ('Mbabane_Village_East', 'Heritage_Park').
            hit = prohibited_location_token(loc)
            if hit:
                rep.error(iso, "location_prohibited",
                          f"Location {loc!r} names a non-geographic category "
                          f"(matched {hit!r})", row=i)

        # -- dates ------------------------------------------------------------
        if tl is None:
            rep.error(iso, "TL_invalid", f"TL {r.get('TL')!r} is not YYYY-MM-DD", row=i)
        if tr is None:
            rep.error(iso, "TR_invalid", f"TR {r.get('TR')!r} is not YYYY-MM-DD", row=i)
        if tl and tr and tl > tr:
            rep.error(iso, "TL_after_TR", f"TL {tl} is after TR {tr}", row=i)
        if tr and tr > t:
            rep.error(iso, "TR_in_future", f"TR {tr} is in the future (today {t})", row=i)
        if tl and tl > t:
            rep.error(iso, "TL_in_future", f"TL {tl} is in the future (today {t})", row=i)
        if rd and tr and rd < tr:
            rep.warn(iso, "reporting_before_TR",
                     f"reporting_date {rd} precedes TR {tr}", row=i)
        if rd and rd > t:
            rep.error(iso, "reporting_in_future", f"reporting_date {rd} is in the future", row=i)
        if not (r.get("reporting_date") or "").strip():
            rep.warn(iso, "reporting_date_blank",
                     "reporting_date is blank; CLAUDE.md requires it and the "
                     "temporal-ordering rule cannot be checked without it", row=i)
        elif rd is None:
            rep.error(iso, "reporting_date_invalid",
                      f"reporting_date {r.get('reporting_date')!r} is not YYYY-MM-DD", row=i)
        if tl and tr and (tr - tl).days == 0:
            rep.warn(iso, "period_single_day",
                     f"period is a single day ({tl}); CLAUDE.md flags outbreak "
                     f"durations under two weeks for manual review", row=i)

        # -- counts -----------------------------------------------------------
        # Non-negative integers written as digits (CLAUDE.md "Data Type
        # Standards"). A whole number stored as a float ('1793.0') is an ERROR
        # too: py/repair_data_integrity.py rewrites it mechanically.
        vals, unreadable = {}, set()
        for name in ("deaths", "sCh", "cCh"):
            v, prob = parse_count(r.get(name))
            raw = (r.get(name) or "").strip()
            if prob == "nonnumeric":
                unreadable.add(name)
                rep.error(iso, f"{name}_nonnumeric", f"{name}={raw!r} is not numeric", row=i)
            elif prob == "negative":
                rep.error(iso, f"{name}_negative", f"{name}={raw} is negative", row=i)
            elif prob == "fractional":
                rep.error(iso, f"{name}_noninteger", f"{name}={raw} is not a whole number",
                          row=i)
            elif prob == "format":
                rep.error(iso, f"{name}_noninteger",
                          f"{name}={raw!r} is a whole number stored as a float; write "
                          f"{v} (py/repair_data_integrity.py count_float_to_int)", row=i)
            vals[name] = float(v) if v is not None and prob != "nonnumeric" else None
        d, s, c = vals["deaths"], vals["sCh"], vals["cCh"]

        # The `s > 0` guard used to suppress these exactly where they matter
        # most: deaths=500 with sCh=0 is both a mathematical impossibility and
        # the false-zero pattern the weekly builder misreads as a documented
        # absence, yet it passed silently.
        if d is not None and s is not None and d > s:
            rep.error(iso, "deaths_exceed_cases",
                      f"deaths={int(d)} > sCh={int(s)}"
                      + (" - a zero case count with deaths is both impossible "
                         "and reads downstream as a documented absence" if s == 0 else ""),
                      row=i)
        if c is not None and s is not None and c > s:
            rep.error(iso, "confirmed_exceed_suspected", f"cCh={int(c)} > sCh={int(s)}", row=i)
        if d is not None and s is None and c is not None and d > c:
            rep.error(iso, "deaths_exceed_confirmed",
                      f"deaths={int(d)} > cCh={int(c)} with no sCh recorded", row=i)

        if d is None and s is None and c is None:
            rep.error(iso, "no_quantitative_value",
                      "row has no deaths, sCh or cCh - CLAUDE.md prohibits rows "
                      "without a case value or documented zero. Such rows also risk "
                      "being zero-filled into false negatives downstream; move them "
                      "to cholera_presence_ai.csv", row=i)

        # Every count that IS present is 0, and at least one is present: the
        # row asserts absence (exempt from the multi-year aggregate cap; the
        # pilot no-zero rule). Requiring an explicit deaths=0 misclassified
        # real rows.
        present = [v for v in (d, s, c) if v is not None]
        is_zero = bool(present) and all(v == 0 for v in present)
        # A zero row as the weekly builder reads it: explicit sCh = 0 and no
        # positive count. This is what needs an evidence label.
        zero_row = is_zero_row(s, c, d)

        # confidence_weight is needed by the period and CFR rules below.
        cw = to_num(r.get("confidence_weight"))
        if cw == "BAD":
            rep.error(iso, "confidence_nonnumeric",
                      f"confidence_weight={r.get('confidence_weight')!r} is not numeric", row=i)
            cw = None
        elif cw is None:
            rep.error(iso, "confidence_blank", "confidence_weight is blank", row=i)
        elif not (0.1 <= cw <= 1.0):
            rep.error(iso, "confidence_out_of_range",
                      f"confidence_weight={cw} outside 0.1-1.0", row=i)
        else:
            # The reliability band is a ceiling: a row cannot be more reliable
            # than the source it cites. Zero rows use the absence scale (WHO
            # 1.0 / academic 0.9 / government 0.8 / inferred 0.7).
            si_lvl = meta_level.get(to_index(r.get("source_index")))
            hi = confidence_ceiling(si_lvl, zero_row=zero_row)
            if hi is not None and cw > hi + 1e-9:
                rep.error(iso, "confidence_above_ceiling",
                          f"confidence_weight={cw:g} exceeds the ceiling {hi:g} for a "
                          f"{'zero' if zero_row else 'count'} row citing a Level {si_lvl} "
                          f"source (py/repair_data_integrity.py confidence_ceiling_cap; or "
                          f"cite a higher-tier source carrying the same figures)", row=i)

        # -- multi-year aggregation ------------------------------------------
        # Multi-year ZERO rows are mandated by the Agent 3 spec ("create ONE entry
        # for entire multi-year periods"), so they are not flagged. Multi-year
        # rows carrying counts are aggregates and must be downweighted.
        if tl and tr and (tr - tl).days > MAX_OUTBREAK_DAYS and not is_zero:
            span_years = (tr - tl).days / 365.25
            if cw is not None and cw > MULTIYEAR_MAX_CONFIDENCE:
                # WARN, not ERROR. CLAUDE.md phrases this as "should receive
                # confidence_weight <=0.7", scoped to aggregated CFR entries -
                # a recommendation, not a rejection rule. Blocking on it made
                # the validator stricter than the spec it claims to encode.
                rep.warn(iso, "multiyear_confidence_high",
                         f"{span_years:.1f}-year aggregate ({tl}..{tr}) carries "
                         f"confidence_weight={cw}; CLAUDE.md recommends "
                         f"<={MULTIYEAR_MAX_CONFIDENCE} for multi-year aggregates", row=i)
            else:
                rep.warn(iso, "multiyear_aggregate",
                         f"counts span {span_years:.1f} years ({tl}..{tr}); verify the "
                         f"source really reports a period total and not a single year",
                         row=i)

        # -- CFR --------------------------------------------------------------
        # Computed from the row's own counts (deaths/sCh x 100), never typed:
        # within 0.1 percentage points, and blank when sCh or deaths is blank.
        prob = cfr_problem(r.get("CFR"), s, d)
        if prob and not (prob[0] == "CFR_uncomputable" and unreadable & {"sCh", "deaths"}):
            rep.error(iso, prob[0], prob[1], row=i)
        if d is not None and s is not None and s >= CFR_SMALL_DENOM:
            implied = d / s * 100
            # CLAUDE.md puts high CFR in the "flag for manual review" bucket and
            # auto-rejects only CFR > 100%, explicitly allowing ~20% in
            # humanitarian settings. Treating it as blocking invented a rule the
            # spec does not state - and one an agent could not satisfy, since
            # the error demanded "documented context" that the code never read.
            if implied > CFR_WARN_HIGH:
                documented = bool(re.search(
                    r"conflict|humanitarian|famine|displace|remote|no treatment|"
                    r"treatment access|pre-ORS|siege|refugee", notes_raw, re.I))
                msg = (f"implied CFR {implied:.1f}% ({int(d)}/{int(s)}) exceeds "
                       f"{CFR_WARN_HIGH}%; verify deaths and cases share a "
                       f"denominator and period")
                if cw is not None and cw > CFR_MAX_CONFIDENCE and not documented:
                    rep.warn(iso, "CFR_high_undocumented_at_high_confidence",
                             msg + f". confidence_weight={cw} with no humanitarian "
                                   f"or historical context in processing_notes - "
                                   f"downweight to <={CFR_MAX_CONFIDENCE} or document why", row=i)
                else:
                    rep.warn(iso, "CFR_high_flagged_for_review", msg, row=i)

        # -- dual-reference indexing -----------------------------------------
        si_raw = (r.get("source_index") or "").strip()
        si = to_index(si_raw)
        src = (r.get("source") or "").strip()
        if not si_raw:
            rep.error(iso, "source_index_blank", "source_index is blank", row=i)
        elif si is None:
            rep.error(iso, "source_index_nonint",
                      f"source_index {si_raw!r} is not an integer", row=i)
        elif not meta_missing and si not in meta_index:
            rep.error(iso, "source_index_orphan",
                      f"source_index {si} has no matching metadata Index", row=i)
        elif si is not None:
            used_sources.add(si)
            if src and meta_index.get(si) and src != meta_index[si]:
                rep.error(iso, "source_name_mismatch",
                          f"source {src!r} != metadata Index {si} Source "
                          f"{meta_index[si]!r}", row=i,
                          ident=(r.get("Index") or "").strip())
        if not src:
            rep.error(iso, "source_blank", "source is blank", row=i)

        # -- provenance -------------------------------------------------------
        sdb = (r.get("source_database") or "").strip()
        if sdb not in VALID_SOURCE_DB:
            rep.error(iso, "source_database_invalid",
                      f"source_database {sdb!r} not in {sorted(VALID_SOURCE_DB)}", row=i)

        # -- documentation ----------------------------------------------------
        notes = r.get("processing_notes") or ""
        if "Source states" not in notes and "Source confirms" not in notes:
            rep.warn(iso, "notes_missing_quote",
                     "processing_notes lacks the mandated \"Source states: '...'\" "
                     "quote supporting the interpretation", row=i)
        if pilot:
            check_pilot_row(iso, r, i, notes, is_zero, rep, pilot_ctx)
        if zero_row:
            label = zero_evidence(notes)
            if not notes.strip():
                rep.error(iso, "zero_row_undocumented",
                          "zero-transmission row has empty processing_notes; evidence "
                          "type and surveillance status are mandatory", row=i)
            elif label not in ZERO_LABELS_OK:
                why = ("Surveillance_Gap is not a zero label: nobody was looking, which is "
                       "missing data - retract the row and leave the period empty"
                       if label == "gap" else
                       "without one, a documented absence cannot be distinguished from an "
                       "unobserved gap downstream")
                rep.error(iso, "zero_row_no_evidence_type",
                          f"zero row (sCh=0) lacks a canonical 'Evidence type: "
                          f"{'|'.join(ZERO_EVIDENCE_TYPES)}' label as "
                          f"py/build_weekly_timeseries.py reads it (read: {label}); {why}",
                          row=i)
            if tl and tr:
                zero_rows.append((i, r, tl, tr))

        # -- duplicates -------------------------------------------------------
        key = (loc, r.get("TL"), r.get("TR"), r.get("sCh"), r.get("deaths"), r.get("cCh"))
        if key in seen_rows:
            rep.error(iso, "duplicate_row",
                      f"duplicates row {seen_rows[key]} (same location, period and counts)", row=i)
        else:
            seen_rows[key] = i

        # Same place, same period, different numbers. Not a duplicate - two
        # sources genuinely disagree - but it cannot be left unresolved: the
        # weekly builder's try_insert() keeps whichever row reports MORE cases,
        # so an unreconciled disagreement silently biases the series upward
        # rather than being averaged or flagged. Togo 2015 (35 vs 58 cases from
        # two different sources) is the worked example.
        pkey = (loc, r.get("TL"), r.get("TR"))
        if pkey in seen_periods:
            prev_line, prev_counts = seen_periods[pkey]
            if prev_counts != key[3:]:
                rep.warn(iso, "same_period_conflict",
                         f"same location and period as row {prev_line} but different "
                         f"counts ({prev_counts} vs {key[3:]}); resolve per the source "
                         f"hierarchy or mark one row non-primary in processing_notes",
                         row=i)
        else:
            seen_periods[pkey] = (i, key[3:])

    # ---- national vs subnational double-counting ---------------------------
    # Grouping on an exact (TL, TR) match only caught the trivial case. The real
    # double-counting risk is a provincial row nested inside a national period -
    # e.g. national 2017 full-year alongside provincial Mar-Jun 2017 - which an
    # exact-match key never sees. Group by overlap instead.
    nat, sub = [], []
    for r in data_rows:
        loc = (r.get("Location") or "").strip()
        if not scope.location_belongs(loc, iso):
            continue
        tl_, tr_ = parse_date(r.get("TL")), parse_date(r.get("TR"))
        if not tl_ or not tr_:
            continue
        (nat if loc.count("::") == 1 else sub).append((r["_line"], r, tl_, tr_))

    overlaps = defaultdict(lambda: {"nat": [], "sub": []})
    for ni, nr, ntl, ntr in nat:
        hits = [(si, sr) for si, sr, stl, str_ in sub
                if stl <= ntr and str_ >= ntl]
        if hits:
            key = (nr.get("TL"), nr.get("TR"))
            overlaps[key]["nat"].append((ni, nr))
            overlaps[key]["sub"].extend(hits)

    for (tl, tr), grp in sorted(overlaps.items()):
        if grp["nat"] and grp["sub"]:
            seen_lines, uniq = set(), []
            for pair in grp["nat"] + grp["sub"]:
                if pair[0] not in seen_lines:
                    seen_lines.add(pair[0])
                    uniq.append(pair)
            grp = {"nat": grp["nat"], "sub": grp["sub"]}
            rows = [str(x) for x in sorted(seen_lines)]
            # Require an explicit double-counting statement. A bare mention of
            # "national" is not evidence of anything - it matches
            # "international", "sub-national" and most narrative prose.
            documented = all(
                re.search(r"do not sum|national total|provincial subset|"
                          r"includes provinces not individually listed|"
                          r"not additive|primary count",
                          (r.get("processing_notes") or ""), re.I)
                for _, r in grp["nat"] + grp["sub"]
            )
            sev = rep.info if documented else rep.warn
            sev(iso, "national_subnational_overlap",
                f"period {tl}..{tr} has both national and sub-national rows "
                f"(rows {','.join(rows)}); processing_notes must state which level "
                f"is primary to prevent double-counting"
                + (" - documented" if documented else ""))

    # ---- presence records, side files, local paths, contradicted zeros -----
    pres_rows = check_presence(iso, cdir, meta_rows, rep)
    check_side_files(iso, cdir, data_rows, rep)
    check_abs_paths(iso, "cholera_data_ai.csv", data_rows, rep, ident_col="Index")
    check_abs_paths(iso, "metadata_ai.csv", meta_rows, rep, ident_col="Index")
    check_zero_contradictions(iso, cdir, zero_rows, data_rows, pres_rows, rep)

    # ---- orphaned metadata --------------------------------------------------
    for idx, name in sorted(meta_index.items()):
        if idx not in used_sources:
            rep.info(iso, "metadata_unused",
                     f"metadata Index {idx} ({name[:50]}) is not referenced by any data row")

    return {"rows": len(data_rows), "sources": len(meta_index)}


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("countries", nargs="*", help="ISO3 codes (default: all MOSAIC countries)")
    ap.add_argument("--json", metavar="PATH", help="write machine-readable report")
    ap.add_argument("--quiet", action="store_true", help="summary table only")
    ap.add_argument("--warn-as-error", action="store_true", help="treat WARN as blocking")
    ap.add_argument("--show-info", action="store_true", help="include INFO findings in output")
    ap.add_argument("--no-baseline", action="store_true",
                    help="ignore reference/validation_debt.json and report raw severities")
    ap.add_argument("--traceback", action="store_true",
                    help="print tracebacks for per-country validator crashes")
    ap.add_argument("--as-of", metavar="YYYY-MM-DD",
                    help="treat this date as today for the future-date checks "
                         "(reproducible output for py/regression_snapshot.py)")
    args = ap.parse_args()
    global AS_OF
    if args.as_of:
        AS_OF = date.fromisoformat(args.as_of)

    # No argument -> the 40 MOSAIC countries. A pilot country (e.g. NPL) is
    # validated only when named, so the default gate never depends on it.
    try:
        targets = scope.resolve_isos(args.countries)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    debt = {} if args.no_baseline else load_debt()
    rep = Report(debt)
    stats = {}
    crashed = []
    for iso in targets:
        # Isolate per country. Previously one malformed row anywhere raised out
        # of the loop, discarded every accumulated finding, printed nothing, and
        # exited 1 - indistinguishable from an ordinary validation failure.
        try:
            stats[iso] = validate_country(iso, rep)
        except Exception as e:  # noqa: BLE001
            crashed.append(iso)
            stats[iso] = {"rows": 0, "sources": 0}
            rep.error(iso, "validator_crashed",
                      f"{type(e).__name__}: {e} (validation for this country is "
                      f"incomplete; findings below exclude it)")
            if args.traceback:
                traceback.print_exc()

    by_iso = defaultdict(list)
    for f in rep.findings:
        by_iso[f["iso"]].append(f)

    if not args.quiet:
        for iso in targets:
            fs = [f for f in by_iso[iso]
                  if f["severity"] != "INFO" or args.show_info]
            if not fs:
                continue
            print(f"\n=== {iso} ({stats[iso]['rows']} rows, {stats[iso]['sources']} sources) ===")
            for f in fs:
                loc = f" row {f['row']}" if f["row"] else ""
                print(f"  [{f['severity']:5s}] {f['check']}{loc}: {f['message']}")

    counts = rep.counts()
    # Key by (severity, check): a single check can legitimately emit findings at
    # more than one severity, so collapsing to the check name alone would report
    # one severity label for a mixed group.
    by_check = Counter((f["severity"], f["check"]) for f in rep.findings
                       if f["severity"] != "INFO" or args.show_info)

    print("\n" + "=" * 72)
    print(f"Validated {len(targets)} countries | "
          f"{sum(s['rows'] for s in stats.values())} data rows | "
          f"{sum(s['sources'] for s in stats.values())} metadata sources")
    print(f"ERROR {counts['ERROR']}   WARN {counts['WARN']}   INFO {counts['INFO']}")
    if by_check:
        print("\nFindings by check:")
        order = {"ERROR": 0, "WARN": 1, "INFO": 2}
        for (sev, check), n in sorted(by_check.items(),
                                      key=lambda kv: (order[kv[0][0]], -kv[1])):
            isos = sorted({f["iso"] for f in rep.findings
                           if f["check"] == check and f["severity"] == sev})
            shown = " ".join(isos[:8]) + ("..." if len(isos) > 8 else "")
            print(f"  {n:5d}  [{sev:5s}] {check:34s} {shown}")

    if args.json:
        out = Path(args.json)
        out.write_text(json.dumps({
            "generated_at": datetime.now().isoformat(),
            "countries": targets,
            "stats": stats,
            "summary": dict(counts),
            "findings": rep.findings,
        }, indent=2))
        print(f"\nWrote {out}")

    # Scope to what was actually checked. Validating a single country used to
    # report every other country's debt as stale, inviting someone to delete
    # live tracked debt because a run that never looked at AGO said so.
    checked = set(targets)
    stale = {k for k in set(rep.debt) - rep.debt_hits if k[0] in checked}
    if stale and not args.no_baseline:
        print(f"\nSTALE DEBT ENTRIES ({len(stale)}) - the underlying finding no "
              f"longer occurs; remove them from reference/validation_debt.json:")
        for iso, check, ident in sorted(stale, key=lambda k: (k[0] or "", k[1] or "")):
            print(f"  {iso} {check}" + (f" Index {ident}" if ident else ""))
    if rep.debt_hits and not args.no_baseline:
        print(f"\n{len(rep.debt_hits)} finding(s) downgraded to tracked debt "
              f"(reference/validation_debt.json). Run --no-baseline to see raw severities.")

    if crashed:
        print(f"\nVALIDATOR CRASHED on {len(crashed)} country(ies): {' '.join(crashed)}")
        print("Their results are incomplete. Re-run with --traceback for detail.")
        return 2  # distinct from 1 so CI can tell a crash from a failed check

    blocking = counts["ERROR"] + (counts["WARN"] if args.warn_as_error else 0)
    return 1 if blocking else 0


if __name__ == "__main__":
    sys.exit(main())
