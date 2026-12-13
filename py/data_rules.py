#!/usr/bin/env python3
"""
Shared data rules for the AI cholera layer (./data/{ISO}/*_ai.csv).

One definition of each rule, imported by every tool that writes or checks the
AI-layer files:

  py/add_observation.py        new rows: refuses a violation before it lands
  py/revise_observation.py     edits: re-checks the edited row with the same rules
  py/repair_data_integrity.py  mechanical repairs: applies the same thresholds
  py/validate_quality.py       the completion gate: reports every violation

Before this module each tool carried its own copy of the column lists, the
prohibited-location tokens, the zero-evidence labels and the confidence bands,
and the copies had drifted apart. The writer matched prohibited tokens as raw
substrings, so "age_" fired on "Village_East"; the validator still accepted
Surveillance_Gap as a zero label that the writer rejected; the CFR tolerance
was 0.6 percentage points in the validator and exact in the writers.

Constants and pure functions only. Nothing here reads or writes a file.

Citation format for a zero row that a positive count contradicts
-----------------------------------------------------------------
py/validate_quality.py warns (zero_contradicted) when a zero row (sCh = 0)
fully contains a positive count (JHU, WHO or AI layer) or a presence record at
the same or a nested location. Once the conflict has been adjudicated against
the sources, the zero row's processing_notes must cite each contradicting
record in this exact form, followed by the reason:

    contradicted by AI 3361
    contradicted by JHU 37, 38
    contradicted by WHO 183
    contradicted by PRESENCE 2008-01-01..2008-12-31

LAYER is JHU, WHO or AI and the numbers are that file's Index values
(./data/{ISO}/cholera_data_jhu.csv, cholera_data_who.csv, cholera_data_ai.csv).
Presence records have no Index, so they are cited by their TL..TR window.
Matching ignores case. py/revise_observation.py --append-note writes it.
"""

import math
import re
from datetime import date, datetime
from urllib.parse import urlsplit, urlunsplit

# ---------------------------------------------------------------------------
# File schemas
# ---------------------------------------------------------------------------
DATA_COLUMNS = [
    "Index", "Location", "TL", "TR", "deaths", "sCh", "cCh", "CFR",
    "reporting_date", "source_index", "source", "confidence_weight",
    "processing_notes", "source_database",
]
META_COLUMNS = [
    "Index", "Source", "URL", "Description", "Date_Range", "Data_Type", "Status",
    "Reliability_Level", "Validation_Status", "Search_Technique",
    "Language_Original", "Citation_Depth", "Cross_References",
    "Discovery_Method", "source_database",
]
# ./data/{ISO}/cholera_presence_ai.csv: cholera confirmed present, count
# unknown. Nothing else belongs there: a period nobody reported on is a
# surveillance gap, recorded in the search log, not presence.
PRESENCE_COLUMNS = [
    "Location", "TL", "TR", "evidence", "source_index", "source",
    "confidence_weight", "processing_notes", "source_database", "moved_from_row",
]
PRESENCE_EVIDENCE = "presence_confirmed_count_unknown"
# Tombstones: ./data/{ISO}/retracted_rows_ai.csv and retracted_presence_ai.csv.
RETRACT_COLUMNS = DATA_COLUMNS + ["retracted_on", "retracted_reason"]
RETRACT_PRESENCE_COLUMNS = PRESENCE_COLUMNS + ["retracted_on", "retracted_reason"]
VALID_SOURCE_DB = {"JHU", "WHO", "AI"}

# Every per-country file of the AI layer that agents or tools write. All of
# them are tracked and published, so none may carry a local home path.
AI_LAYER_FILES = [
    "cholera_data_ai.csv", "metadata_ai.csv", "cholera_presence_ai.csv",
    "retracted_rows_ai.csv", "retracted_presence_ai.csv",
    "attribution_review.csv", "sentinel_positivity_ai.csv",
]

# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_date(s):
    """A zero-padded YYYY-MM-DD date, or None. '2024-1-5' is rejected: the
    builders compare dates as text in places, where it sorts wrongly."""
    s = (s or "").strip()
    if not DATE_RE.match(s):
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Counts (sCh, cCh, deaths): non-negative integers written as digits, or blank
# ---------------------------------------------------------------------------
COUNT_FIELDS = ("sCh", "cCh", "deaths")
_INT_RE = re.compile(r"^\d+$")


def parse_count(s):
    """Return (value, problem).

    value is an int, or None when the field is blank or unreadable. problem
    is None for a well-formed count, else one of:
      'nonnumeric'  not a number at all
      'negative'    below zero (value is still returned)
      'fractional'  not a whole number (value is the float)
      'format'      a whole number written as a float, e.g. '1793.0'
                    (value is the int; canonical_count() gives the repair)
    """
    s = (s or "").strip()
    if s == "":
        return None, None
    if _INT_RE.match(s):
        return int(s), None
    try:
        v = float(s)
    except ValueError:
        return None, "nonnumeric"
    if not math.isfinite(v):
        return None, "nonnumeric"
    if v < 0:
        return (int(v) if v == int(v) else v), "negative"
    if v != int(v):
        return v, "fractional"
    return int(v), "format"


def canonical_count(s):
    """Digits-only text for a count stored as a whole-number float ('1793.0'
    -> '1793'); None when the value is not a well-defined whole number."""
    v, prob = parse_count(s)
    if prob == "format":
        return str(v)
    return None


def is_zero_row(sch, cch=None, deaths=None):
    """A zero-transmission row as py/build_weekly_timeseries.py reads it: an
    explicit sCh of 0 (a blank sCh is skipped by the builder, not zero-filled)
    with no positive cCh or deaths."""
    return sch == 0 and not any(v is not None and v > 0 for v in (cch, deaths))


def all_counts_zero(sch, cch=None, deaths=None):
    """Every count that is present is 0 (and at least one is present). Such a
    row asserts absence, so it is exempt from the multi-year aggregate cap: a
    decade-long absence attested by one source is not an aggregate."""
    present = [v for v in (sch, cch, deaths) if v is not None]
    return bool(present) and all(v == 0 for v in present)


# ---------------------------------------------------------------------------
# Zero rows: evidence labels
# ---------------------------------------------------------------------------
# Surveillance_Gap is deliberately NOT a zero label: a gap means nobody was
# looking, which is missing data, not absence of disease. The weekly builder
# would render such a row as a reported 0.
ZERO_EVIDENCE = ["Documented_Absence", "Inferred_Absence"]
ZERO_EVIDENCE_REJECTED = {
    "Surveillance_Gap": (
        "a surveillance gap is missing data, not a zero. Nobody was looking, so "
        "there is no evidence either way. Record it in the search log and leave "
        "the period genuinely empty; writing sCh=0 tells the model the disease "
        "was absent when it was merely unobserved."
    ),
}
ZERO_LABELS_OK = {"documented", "inferred"}
_CANON_EVIDENCE_RE = re.compile(r"evidence type:\s*([a-z_]+)")


def zero_evidence(notes):
    """'documented', 'inferred', 'gap' or 'none', read exactly as
    py/build_weekly_timeseries.py reads it: the FIRST 'Evidence type: X'
    sentence wins (later adjudication prose cannot regrade the row); a note
    with no such sentence falls back to a substring scan."""
    note = (notes or "").lower()
    canon = _CANON_EVIDENCE_RE.search(note)
    tok = canon.group(1) if canon else note
    if "documented_absence" in tok:
        return "documented"
    if "inferred_absence" in tok:
        return "inferred"
    if "surveillance_gap" in tok:
        return "gap"
    return "none"


# ---------------------------------------------------------------------------
# CFR: computed from the row's own counts, never typed
# ---------------------------------------------------------------------------
CFR_TOLERANCE_PP = 0.1       # |CFR - deaths/sCh*100| allowed, percentage points
CFR_HIGH = 15.0              # flag for review above this
CFR_SMALL_DENOM = 25         # below this many cases a CFR is not informative
CFR_MAX_CONFIDENCE = 0.7     # confidence cap for a row with CFR above CFR_HIGH


def cfr_expected(sch, deaths):
    """deaths/sCh x 100; 0.0 for a zero row; None when either count is blank."""
    if sch is None or deaths is None:
        return None
    if sch == 0:
        return 0.0
    return deaths / sch * 100


def format_cfr(sch, deaths):
    """The CFR text a row should carry ('' when it cannot be computed)."""
    v = cfr_expected(sch, deaths)
    if v is None:
        return ""
    return "0.0" if sch == 0 else f"{v:.2f}"


def cfr_problem(cfr_text, sch, deaths):
    """None, or (code, message) for the row's CFR field."""
    s = (cfr_text or "").strip()
    if s == "":
        return None
    try:
        cfr = float(s)
    except ValueError:
        return "CFR_nonnumeric", f"CFR={s!r} is not numeric"
    if not math.isfinite(cfr):
        return "CFR_nonnumeric", f"CFR={s!r} is not numeric"
    if not 0 <= cfr <= 100:
        return "CFR_out_of_range", f"CFR={cfr:g} outside 0-100"
    exp = cfr_expected(sch, deaths)
    if exp is None:
        missing = "sCh" if sch is None else "deaths"
        return ("CFR_uncomputable",
                f"CFR={s} but {missing} is blank, so CFR cannot be computed from "
                f"the row (CFR = deaths/sCh x 100); clear it and keep any "
                f"source-stated CFR in processing_notes")
    if abs(cfr - exp) > CFR_TOLERANCE_PP:
        return ("CFR_inconsistent",
                f"CFR={s} but deaths/sCh gives {exp:.2f} (tolerance "
                f"{CFR_TOLERANCE_PP} percentage points)")
    return None


# ---------------------------------------------------------------------------
# Confidence: reliability bands, zero-row scale and caps
# ---------------------------------------------------------------------------
# Count rows (CLAUDE.md "Source Reliability Levels"). The band is a CEILING:
# claiming less confidence than the tier allows is always permitted (the cap
# rules below require it), claiming more is the error.
RELIABILITY_WEIGHT = {1: (0.9, 1.0), 2: (0.7, 0.9), 3: (0.3, 0.6), 4: (0.1, 0.3)}
# Zero rows (CLAUDE.md "Quality Standards for Absence Documentation"):
# WHO official 1.0 and academic 0.9 (Level 1), government 0.8 (Level 2),
# inferred absence from regional patterns 0.7 (Level 3). A zero row's ceiling
# is the higher of this scale and the count band for the same level.
ZERO_ROW_WEIGHT = {1: 1.0, 2: 0.8, 3: 0.7}
CONFIDENCE_MIN, CONFIDENCE_MAX = 0.1, 1.0
MULTIYEAR_MAX_DAYS = 760          # ~2 years + slack ("1 week to 104 weeks")
MULTIYEAR_MAX_CONFIDENCE = 0.7    # multi-year aggregates of COUNTS
_LEVEL_RE = re.compile(r"Level\s*([1-4])\b")


def reliability_level(text):
    """1-4 from a metadata Reliability_Level such as 'Level 2', else None."""
    m = _LEVEL_RE.search(text or "")
    return int(m.group(1)) if m else None


def confidence_ceiling(level, zero_row=False):
    """Highest confidence_weight a row citing a Level `level` source may carry."""
    if level not in RELIABILITY_WEIGHT:
        return None
    hi = RELIABILITY_WEIGHT[level][1]
    if zero_row:
        hi = max(hi, ZERO_ROW_WEIGHT.get(level, hi))
    return hi


def parse_confidence(s):
    """(value, problem): problem is None, 'blank', 'nonnumeric' or 'range'."""
    s = (s if isinstance(s, str) else ("" if s is None else str(s))).strip()
    if s == "":
        return None, "blank"
    try:
        v = float(s)
    except ValueError:
        return None, "nonnumeric"
    if not math.isfinite(v):
        return None, "nonnumeric"
    if not CONFIDENCE_MIN <= v <= CONFIDENCE_MAX:
        return v, "range"
    return v, None


def format_confidence(v):
    """Shortest text for a weight: 0.7 -> '0.7', 0.25 -> '0.25'."""
    return f"{round(float(v), 4):g}"


# ---------------------------------------------------------------------------
# Locations
# ---------------------------------------------------------------------------
LOCATION_RE = re.compile(r"^(AFR|EMR|SEAR)::[A-Z]{3}(::[^:]+)*$")

# Non-geographic categories CLAUDE.md prohibits as Location components. They
# are matched as whole WORDS of a component (words split on '_', spaces,
# hyphens, punctuation and camelCase), never as substrings, so
# 'Mbabane_Village_East' ('vill-age') and 'Heritage_Park' pass while
# 'Age_Under_5', 'OCV_Campaign' and 'Health_Workers' are rejected.
PROHIBITED_LOCATION_WORDS = {
    "vaccination", "vaccinations", "immunization", "immunisation", "ocv",
    "training", "trainings", "demographics", "demographic", "laboratory",
    "laboratories", "surveillance", "population", "capacity", "strategy",
    "wash", "funding", "coverage", "beneficiaries", "doses",
}
PROHIBITED_LOCATION_PHRASES = [
    ("oral", "cholera", "vaccine"), ("health", "worker"), ("health", "workers"),
    ("age", "group"), ("age", "groups"), ("age", "band"), ("age", "bands"),
    ("treatment", "center"), ("treatment", "centre"), ("ctc", "beds"),
    ("attack", "rate"),
]
# Words that are prohibited only as a component's FIRST word ('Age_5_14').
PROHIBITED_LOCATION_LEADING = {"age", "ages"}


def _words(component):
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", component)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", s)
    return [w for w in re.split(r"[\W_]+", s.lower()) if w]


def prohibited_location_token(location):
    """The offending word or phrase if any component below the country is a
    non-geographic category, else None."""
    for comp in (location or "").split("::")[2:]:
        words = _words(comp)
        if not words:
            continue
        if words[0] in PROHIBITED_LOCATION_LEADING:
            return words[0]
        for w in words:
            if w in PROHIBITED_LOCATION_WORDS:
                return w
        for ph in PROHIBITED_LOCATION_PHRASES:
            n = len(ph)
            if any(tuple(words[i:i + n]) == ph for i in range(len(words) - n + 1)):
                return "_".join(ph)
    return None


def location_key(location):
    """Comparable key for a Location: components after the region prefix,
    case-folded, with spaces, hyphens and underscores unified. The prefix is
    dropped because JHU codes Somalia as EMR::SOM where the AI layer has
    AFR::SOM."""
    parts = (location or "").split("::")[1:]
    return tuple(re.sub(r"[\s_-]+", "_", p.strip().lower()) for p in parts)


def location_within(inner, outer):
    """True when Location `inner` is `outer` or lies inside it."""
    ik, ok = location_key(inner), location_key(outer)
    return len(ik) >= len(ok) and ik[:len(ok)] == ok


# ---------------------------------------------------------------------------
# Source URLs: matching key for source reuse
# ---------------------------------------------------------------------------
_DEFAULT_PORT = {"http": 80, "https": 443}


def url_match_key(url):
    """Key under which two URLs name the same source for register-source reuse:
    http and https are equivalent, the host is case-folded, a default port, a
    trailing slash and a #fragment are ignored. Path and query are kept
    exactly. The URL itself is always STORED as given; this key is only
    compared. Anything that is not an http(s) URL is compared as typed."""
    u = (url or "").strip()
    try:
        p = urlsplit(u)
        port = p.port
    except ValueError:
        return u
    scheme = p.scheme.lower()
    if scheme not in _DEFAULT_PORT or not p.hostname:
        return u
    host = p.hostname.lower()
    if port is not None and port != _DEFAULT_PORT[scheme]:
        host = f"{host}:{port}"
    return urlunsplit(("http", host, p.path.rstrip("/"), p.query, ""))


# ---------------------------------------------------------------------------
# Absolute local paths
# ---------------------------------------------------------------------------
# A home-directory path (/Users/<name>/, /home/<name>/, C:\Users\<name>\) in a
# tracked file publishes the maintainer's account name and points nowhere on
# any other machine. Case-sensitive and anchored at a token start, so URL
# paths such as 'arcgis.com/home/item.html' are not matched.
_TOKEN_START = r"(?:^|(?<=[\s'\"`(\[{<=,;|]))"
ABS_HOME_PATH_RE = re.compile(
    _TOKEN_START + r"(?:file://)?(?:/Users/[^/\s]+|/home/[^/\s]+|"
    r"[A-Za-z]:\\[Uu]sers\\[^\\\s]+)")
_HOME_PATH_RE = re.compile(
    _TOKEN_START + r"(?:file://)?"
    r"(?P<home>/Users/[^/\s]+|/home/[^/\s]+|[A-Za-z]:\\[Uu]sers\\[^\\\s]+)"
    r"(?:[/\\]MOSAIC[/\\](?P<repo>[^/\\\s'\"`)\]}>,;|]+?)(?P<after>[/\\]|(?=[\s'\"`)\]}>,;|.]|$)))?")
THIS_REPO = "ai-cholera-data-mining"


def find_abs_paths(text):
    """Every home-directory path start in `text` (with a little context)."""
    t = text or ""
    return [t[m.start():m.start() + 70] for m in ABS_HOME_PATH_RE.finditer(t)]


def relativise_home_paths(text, this_repo=THIS_REPO):
    """Rewrite home-directory paths so they no longer name a local account:

      /Users/<n>/MOSAIC/ai-cholera-data-mining/data/X  ->  ./data/X
      /Users/<n>/MOSAIC/<repo>/...                     ->  <repo>/...
      any other /Users/<n>/..., /home/<n>/...          ->  ~/...

    MOSAIC sibling repositories are named relative to the MOSAIC folder that
    holds all of them (see /CLAUDE.md of that folder)."""
    def sub(m):
        repo = m.group("repo")
        if repo == this_repo:
            return "./" if m.group("after") else "."
        if repo:
            return repo + (m.group("after") or "")
        return "~"
    return _HOME_PATH_RE.sub(sub, text or "")


# ---------------------------------------------------------------------------
# Presence records
# ---------------------------------------------------------------------------
# Text that says a period was not reported on. A presence record must assert
# that cholera WAS present; a non-reporting period belongs in the search log.
PRESENCE_NON_REPORTING_RE = re.compile(
    r"(?i)\bsurveillance[\s_-]+gaps?\b|\bnon[\s_-]?reporting\b")


# ---------------------------------------------------------------------------
# Zero rows contradicted by a positive count: citations
# ---------------------------------------------------------------------------
_CITE_INDEX_RE = re.compile(
    r"(?i)\bcontradicted by (JHU|WHO|AI)\s+(?:Index\s+)?(\d+(?:\s*,\s*\d+)*)")
_CITE_PRESENCE_RE = re.compile(
    r"(?i)\bcontradicted by PRESENCE\s+(\d{4}-\d{2}-\d{2})\s*\.\.\s*(\d{4}-\d{2}-\d{2})")


def contradiction_citations(notes):
    """{('JHU'|'WHO'|'AI', '<Index>'), ('PRESENCE', 'TL..TR')} cited in notes
    (see the module docstring for the format)."""
    out = set()
    for m in _CITE_INDEX_RE.finditer(notes or ""):
        layer = m.group(1).upper()
        for n in re.split(r"\s*,\s*", m.group(2)):
            out.add((layer, str(int(n))))
    for m in _CITE_PRESENCE_RE.finditer(notes or ""):
        out.add(("PRESENCE", f"{m.group(1)}..{m.group(2)}"))
    return out


# ---------------------------------------------------------------------------
# Row rules shared by the writers
# ---------------------------------------------------------------------------
def row_violations(row, iso, meta_entry, today=None):
    """Every rule a cholera_data_ai.csv row must satisfy on its own, as a list
    of messages (empty when acceptable). Used by py/add_observation.py before
    an insert and by py/revise_observation.py after an edit, so a revision
    cannot leave a row the writer would have refused."""
    import scope  # local import: scope reads reference/ files on first use

    out = []
    today = today or date.today()
    loc = (row.get("Location") or "").strip()
    if not scope.location_belongs(loc, iso) or not LOCATION_RE.match(loc):
        out.append(f"Location {loc!r} must be {' or '.join(scope.national_codes(iso))}"
                   f"[::unit...]")
    tok = prohibited_location_token(loc)
    if tok:
        out.append(f"Location {loc!r} names a non-geographic category ({tok!r}); "
                   f"CLAUDE.md prohibits these")

    tl, tr = parse_date(row.get("TL")), parse_date(row.get("TR"))
    for name, v, raw in (("TL", tl, row.get("TL")), ("TR", tr, row.get("TR"))):
        if v is None:
            out.append(f"{name}={raw!r} must be YYYY-MM-DD")
        elif v > today:
            out.append(f"{name} {v} is in the future (today {today})")
    if tl and tr and tl > tr:
        out.append(f"TL {tl} is after TR {tr}")
    rep_raw = (row.get("reporting_date") or "").strip()
    if rep_raw:
        rd = parse_date(rep_raw)
        if rd is None:
            out.append(f"reporting_date={rep_raw!r} must be YYYY-MM-DD")
        else:
            if rd > today:
                out.append(f"reporting_date {rd} is in the future")
            if tr and rd < tr:
                out.append(f"reporting_date {rd} precedes TR {tr}")

    vals = {}
    for f in COUNT_FIELDS:
        v, prob = parse_count(row.get(f))
        if prob:
            out.append(f"{f}={row.get(f)!r} is not a non-negative integer ({prob})")
        vals[f] = v if prob is None else None
    sch, cch, deaths = vals["sCh"], vals["cCh"], vals["deaths"]
    if all((row.get(f) or "").strip() == "" for f in COUNT_FIELDS):
        out.append("row has no sCh, cCh or deaths; a source that confirms cholera "
                   "without a count belongs in cholera_presence_ai.csv")
    if deaths is not None and sch is not None and deaths > sch:
        out.append(f"deaths {deaths} exceeds sCh {sch}")
    if cch is not None and sch is not None and cch > sch:
        out.append(f"cCh {cch} exceeds sCh {sch}")
    if deaths is not None and sch is None and cch is not None and deaths > cch:
        out.append(f"deaths {deaths} exceeds cCh {cch} and no sCh is recorded")

    zero = is_zero_row(sch, cch, deaths)
    if zero:
        if scope.settings(iso)["zero_policy"] == "none":
            out.append(f"{iso} takes no zero rows (zero_policy none in "
                       f"reference/pipeline_countries.json)")
        if zero_evidence(row.get("processing_notes")) not in ZERO_LABELS_OK:
            out.append("a zero row (sCh=0) needs a canonical 'Evidence type: "
                       "Documented_Absence' or 'Evidence type: Inferred_Absence'")

    prob = cfr_problem(row.get("CFR"), sch, deaths)
    if prob:
        out.append(prob[1])

    cw, cprob = parse_confidence(row.get("confidence_weight"))
    if cprob:
        out.append(f"confidence_weight={row.get('confidence_weight')!r} must be a "
                   f"number in {CONFIDENCE_MIN}-{CONFIDENCE_MAX}")
    else:
        lvl_txt = (meta_entry or {}).get("Reliability_Level") or ""
        hi = confidence_ceiling(reliability_level(lvl_txt), zero_row=zero)
        if hi is not None and cw > hi + 1e-9:
            out.append(f"confidence_weight {cw:g} exceeds the ceiling {hi:g} for a "
                       f"{'zero' if zero else 'count'} row citing a {lvl_txt.strip()} "
                       f"source; a row cannot be more reliable than its source")
        if tl and tr and (tr - tl).days > MULTIYEAR_MAX_DAYS \
                and not all_counts_zero(sch, cch, deaths) \
                and cw > MULTIYEAR_MAX_CONFIDENCE:
            out.append(f"period spans {(tr - tl).days} days (>2 years) with confidence "
                       f"{cw:g}; multi-year aggregates are capped at "
                       f"{MULTIYEAR_MAX_CONFIDENCE}")
        exp = cfr_expected(sch, deaths)
        if sch is not None and sch >= CFR_SMALL_DENOM and exp is not None \
                and exp > CFR_HIGH and cw > CFR_MAX_CONFIDENCE:
            out.append(f"CFR {exp:.1f}% exceeds {CFR_HIGH:g}% with confidence {cw:g}; "
                       f"downweight to <={CFR_MAX_CONFIDENCE} and document the context")
    return out
