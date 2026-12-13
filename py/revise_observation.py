#!/usr/bin/env python3
"""
Safe, validating editor for EXISTING rows of data/{ISO}/cholera_data_ai.csv
and data/{ISO}/cholera_presence_ai.csv.

py/add_observation.py is the writer for NEW rows. It has no verb for the other
half of the job: retracting a row the evidence contradicts, re-weighting a row
that turned out to be conflicted, or appending an adjudication to
processing_notes. Agents needing those have been hand-editing the CSVs, which
CLAUDE.md forbids and which is the documented root cause of the mismatched
citations, ragged rows and reversed dates already in this dataset.

This tool closes that gap. It reuses add_observation.py's file lock, timestamped
backup and header-integrity guard, so a revision is exactly as safe as an
insert, and it re-checks the edited row against the same rule set the writer
applies (py/data_rules.py: integer counts, zero-padded ISO dates, prohibited
locations, confidence ceilings and caps, the zero-row evidence label, the pilot
no-zero rule, CFR). A revision that would leave a row the writer refuses is
itself refused. CFR is recomputed whenever sCh or deaths change, and the
revision stamp appended to processing_notes records every old -> new value.

--agent is required: it is stamped into the note or the tombstone.

    # append an adjudication to processing_notes (never overwrites)
    python py/revise_observation.py TGO --index 6 --agent 5 \\
        --append-note "CONFLICT: Rebaudet 2018 Table 1 gives 194 for 2013." \\
        --reason "Agent 5 cross-reference"

    # re-weight a row that stays in the file but is now known to be conflicted
    python py/revise_observation.py TGO --index 122 --agent 5 --confidence 0.4 \\
        --append-note "..." --reason "..."

    # retract a row the evidence contradicts (writes a tombstone to
    # data/{ISO}/retracted_rows_ai.csv so the value is never silently lost)
    python py/revise_observation.py TGO --index 51 --agent 7 --delete \\
        --reason "superseded by Index 103, named district health director"

    # retract a presence record (tombstone: data/{ISO}/retracted_presence_ai.csv).
    # --location/--tl/--tr SELECT the record; --source-index or --line narrow
    # the choice when several records match.
    python py/revise_observation.py GIN --presence --agent 7 --delete \\
        --location AFR::GIN --tl 1971-01-01 --tr 1977-12-31 \\
        --reason "records non-reporting, not presence"

Exit codes: 0 written, 1 rejected by validation, 2 usage error.
"""

import argparse
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from add_observation import (  # noqa: E402
    DATA, DATA_COLUMNS, META_COLUMNS, check_scope, die, load, locked, save,
)
from data_rules import (  # noqa: E402
    PRESENCE_COLUMNS, RETRACT_COLUMNS, RETRACT_PRESENCE_COLUMNS, format_cfr,
    format_confidence, parse_confidence, parse_count, row_violations,
)

_AGENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,19}$")
SHOWN = ("Location", "TL", "TR", "sCh", "cCh", "deaths", "CFR",
         "reporting_date", "confidence_weight", "evidence_label")


def _show(v):
    return repr(v) if v != "" else "(blank)"


def _evidence_label(note):
    m = re.search(r"Evidence type:\s*([A-Za-z_]+)", note or "")
    return m.group(1) if m else ""


def _tombstone_reason(a):
    return f"[AGENT {a.agent}] {a.reason}"


def revise_metadata(a, iso):
    if not (a.set_description or a.set_status):
        die("--meta-index requires --set-description and/or --set-status",
            code=2)
    mpath = DATA / iso / "metadata_ai.csv"

    # Retiring a source is only safe if nothing still cites it. Check the
    # data file BEFORE taking the metadata lock, so a stale citation can
    # never be laundered into a clean-looking Superseded entry.
    if a.set_status and a.set_status.strip().lower() != "active":
        dpath = DATA / iso / "cholera_data_ai.csv"
        if dpath.exists():
            drows, _ = load(dpath, DATA_COLUMNS)
            citing = [r.get("Index") for r in drows
                      if (r.get("source_index") or "").strip()
                      == str(a.meta_index)]
            if citing:
                die(f"refusing to set Status='{a.set_status}' on metadata "
                    f"Index {a.meta_index}: {len(citing)} live row(s) still "
                    f"cite it (Index {', '.join(map(str, citing[:10]))}). "
                    f"Re-point or retract those rows first.", code=1)

    with locked(mpath):
        mrows, mfields = load(mpath, META_COLUMNS)
        hit = [r for r in mrows
               if (r.get("Index") or "").strip() == str(a.meta_index)]
        if len(hit) != 1:
            die(f"metadata Index {a.meta_index} not found exactly once "
                f"in {mpath}", code=2)
        print(f"REVISED metadata Index {a.meta_index} in {mpath}")
        if a.set_description:
            old = hit[0].get("Description", "")
            hit[0]["Description"] = a.set_description
            print(f"  old Description ({len(old)} chars): {old[:160]}...")
        if a.set_status:
            old_st = hit[0].get("Status", "")
            hit[0]["Status"] = a.set_status
            print(f"  Status: '{old_st}' -> '{a.set_status}'")
        save(mpath, mrows, mfields)
        print(f"  reason: {a.reason} (agent {a.agent})")
    return 0


def delete_presence(a, iso):
    """Move one presence record to retracted_presence_ai.csv.

    Records are selected by content (--location, --tl, --tr, optionally
    --source-index), not by a line number alone, so a selection cannot drift
    onto a different record after an earlier deletion shortened the file.
    --line (the physical CSV line, as py/validate_quality.py reports it)
    only narrows a selection that matches several records."""
    if not a.delete:
        die("--presence supports only --delete: presence records are written "
            "by `py/add_observation.py add-presence` and retracted here", code=2)
    if not (a.location and a.tl and a.tr):
        die("--presence --delete needs --location, --tl and --tr to select the "
            "record", code=2)
    path = DATA / iso / "cholera_presence_ai.csv"
    if not path.exists():
        die(f"{path} does not exist", code=2)
    with locked(path):
        rows, fields = load(path, PRESENCE_COLUMNS)
        # Physical line of each record (header is line 1; no embedded newlines
        # are written by the tools, but count them anyway).
        line, lines = 2, []
        for r in rows:
            lines.append(line)
            line += 1 + sum((v or "").count("\n") for v in r.values()
                            if isinstance(v, str))
        hits = [(ln, r) for ln, r in zip(lines, rows)
                if (r.get("Location") or "").strip() == a.location
                and (r.get("TL") or "").strip() == a.tl
                and (r.get("TR") or "").strip() == a.tr
                and (not a.source_index
                     or (r.get("source_index") or "").strip() == str(a.source_index))
                and (not a.line or ln == a.line)]
        if not hits:
            die(f"no presence record {a.location} {a.tl}..{a.tr}"
                + (f" source_index {a.source_index}" if a.source_index else "")
                + (f" at line {a.line}" if a.line else "") + f" in {path}", code=2)
        if len(hits) > 1:
            die(f"{len(hits)} presence records match (lines "
                f"{', '.join(str(ln) for ln, _ in hits)}); add --source-index or "
                f"--line to choose one", code=2)
        ln, row = hits[0]
        rows.remove(row)
        tomb = path.parent / "retracted_presence_ai.csv"
        existing, tfields = load(tomb, RETRACT_PRESENCE_COLUMNS)
        rec = {k: row.get(k, "") for k in PRESENCE_COLUMNS}
        rec["retracted_on"] = date.today().isoformat()
        rec["retracted_reason"] = _tombstone_reason(a)
        existing.append(rec)
        # Tombstone first: a failure between the two writes leaves the record
        # in both files, never in neither.
        save(tomb, existing, tfields if tomb.exists() else RETRACT_PRESENCE_COLUMNS)
        save(path, rows, fields)
    print(f"RETRACTED presence record (line {ln}) from {path}")
    print(f"  {row.get('Location')} {row.get('TL')}..{row.get('TR')} "
          f"source_index {row.get('source_index')}")
    print(f"  tombstone -> {tomb}")
    print(f"  reason: {rec['retracted_reason']}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("iso")
    ap.add_argument("--index", help="value of the Index column in cholera_data_ai.csv")
    ap.add_argument("--meta-index",
                    help="value of the Index column in metadata_ai.csv; with "
                         "--set-description, corrects a source Description "
                         "without touching any data row")
    ap.add_argument("--set-description", default="",
                    help="replacement Description for --meta-index")
    ap.add_argument("--set-status", default="", dest="set_status",
                    help="replacement Status for --meta-index. Use 'Superseded' "
                         "to retire a source whose URL or attribution was found "
                         "wrong, so no future agent re-cites it. Refuses if any "
                         "live row in cholera_data_ai.csv still cites the entry")
    ap.add_argument("--presence", action="store_true",
                    help="act on cholera_presence_ai.csv (with --delete only); "
                         "--location/--tl/--tr then SELECT the record")
    ap.add_argument("--source-index", default="", dest="source_index",
                    help="with --presence: narrow the selection to this source_index")
    ap.add_argument("--line", type=int, default=0,
                    help="with --presence: narrow the selection to this physical "
                         "CSV line (as py/validate_quality.py reports it)")
    ap.add_argument("--append-note", default="",
                    help="text appended to processing_notes; never overwrites")
    ap.add_argument("--confidence", default="", help="new confidence_weight")
    ap.add_argument("--sch", default="")
    ap.add_argument("--cch", default="")
    ap.add_argument("--deaths", default="")
    ap.add_argument("--tl", default="")
    ap.add_argument("--tr", default="")
    ap.add_argument("--reporting-date", default="", dest="reporting_date",
                    help="new reporting_date (YYYY-MM-DD); must be >= TR")
    ap.add_argument("--location", default="")
    ap.add_argument("--set-evidence", default="", dest="set_evidence",
                    choices=["", "Documented_Absence", "Inferred_Absence"],
                    help="rewrite the row's CANONICAL 'Evidence type: X' token "
                         "(the first occurrence, written at insert time and the "
                         "one py/build_weekly_timeseries.py reads). Later "
                         "adjudication prose in the note is left untouched")
    ap.add_argument("--agent", required=True,
                    help="agent number (or short name) stamped into the note or "
                         "tombstone, e.g. --agent 7")
    ap.add_argument("--delete", action="store_true",
                    help="retract the row; a tombstone is kept")
    ap.add_argument("--reason", required=True,
                    help="why, in one line; stamped into the row or tombstone")
    a = ap.parse_args()

    if not _AGENT_RE.match(a.agent.strip()):
        die(f"--agent {a.agent!r}: give the agent number or a short name "
            f"(letters, digits, space, '_', '.', '-'; at most 20 characters)", code=2)
    a.agent = a.agent.strip()
    if not a.reason.strip():
        die("--reason must not be empty", code=2)

    iso = a.iso.upper()
    check_scope(iso)

    if a.meta_index:
        return revise_metadata(a, iso)
    if a.presence:
        return delete_presence(a, iso)

    if not a.index:
        die("one of --index, --meta-index or --presence is required", code=2)
    path = DATA / iso / "cholera_data_ai.csv"
    if not path.exists():
        die(f"{path} does not exist", code=2)

    with locked(path):
        rows, fields = load(path, DATA_COLUMNS)
        hits = [r for r in rows if (r.get("Index") or "").strip() == str(a.index)]
        if not hits:
            die(f"no row with Index {a.index} in {path}", code=2)
        if len(hits) > 1:
            die(f"Index {a.index} is not unique in {path}; fix that first")
        row = hits[0]
        stamp = date.today().isoformat()

        if a.delete:
            rows.remove(row)
            tomb = path.parent / "retracted_rows_ai.csv"
            existing, tfields = load(tomb, RETRACT_COLUMNS)
            rec = {k: row.get(k, "") for k in DATA_COLUMNS}
            rec["retracted_on"] = stamp
            rec["retracted_reason"] = _tombstone_reason(a)
            existing.append(rec)
            save(tomb, existing, tfields if tomb.exists() else RETRACT_COLUMNS)
            save(path, rows, fields)
            print(f"RETRACTED Index {a.index} from {path}")
            print(f"  tombstone -> {tomb}")
            print(f"  reason: {rec['retracted_reason']}")
            return 0

        def snapshot():
            s = {k: (row.get(k) or "") for k in SHOWN if k != "evidence_label"}
            s["evidence_label"] = _evidence_label(row.get("processing_notes"))
            return s

        before = snapshot()
        for opt, col in (("location", "Location"), ("tl", "TL"), ("tr", "TR"),
                         ("sch", "sCh"), ("cch", "cCh"), ("deaths", "deaths"),
                         ("reporting_date", "reporting_date"),
                         ("confidence", "confidence_weight")):
            val = getattr(a, opt).strip()
            if val != "":
                if col == "confidence_weight":
                    cw, prob = parse_confidence(val)
                    val = format_confidence(cw) if prob is None else val
                row[col] = val
        if a.set_evidence:
            note = row.get("processing_notes") or ""
            m = re.search(r"Evidence type:\s*([A-Za-z_]+)", note)
            if not m:
                die(f"Index {a.index}: no canonical 'Evidence type: X' token to "
                    f"rewrite; use add_observation.py add-zero instead", code=2)
            if m.group(1) == a.set_evidence:
                die(f"Index {a.index}: canonical evidence label is already "
                    f"{m.group(1)}", code=2)
            row["processing_notes"] = (
                note[:m.start(1)] + a.set_evidence + note[m.end(1):])

        # CFR is computed, never typed: recompute it whenever a count it
        # depends on changes. Otherwise the stored value is kept (and checked).
        if (row.get("sCh") or "") != before["sCh"] or \
                (row.get("deaths") or "") != before["deaths"]:
            sch, sp = parse_count(row.get("sCh"))
            deaths, dp = parse_count(row.get("deaths"))
            if not sp and not dp:
                row["CFR"] = format_cfr(sch, deaths)

        after = snapshot()
        changed = {k: (before[k], after[k]) for k in SHOWN if before[k] != after[k]}
        if not changed and not a.append_note:
            die("nothing to change", code=2)

        meta, _ = load(DATA / iso / "metadata_ai.csv", META_COLUMNS)
        entry = next((m for m in meta if (m.get("Index") or "").strip()
                      == (row.get("source_index") or "").strip()), None)
        problems = row_violations(row, iso, entry)
        if problems:
            die(f"Index {a.index}: the revised row would violate the data "
                f"rules:\n  - " + "\n  - ".join(problems))

        parts = []
        if changed:
            parts.append("changed " + "; ".join(
                f"{k} {_show(o)} -> {_show(n)}" for k, (o, n) in changed.items()) + ".")
        if a.append_note:
            parts.append(a.append_note.strip())
        note = (row.get("processing_notes") or "").rstrip()
        row["processing_notes"] = (
            f"{note} [AGENT {a.agent} REVISION {stamp}] {' '.join(parts)} "
            f"(reason: {a.reason})").strip()

        save(path, rows, fields)
        print(f"REVISED Index {a.index} in {path}")
        for k, (old, new) in changed.items():
            print(f"  {k}: {_show(old)} -> {_show(new)}")
        if a.append_note:
            print(f"  processing_notes: appended {len(a.append_note)} chars")
    return 0


if __name__ == "__main__":
    sys.exit(main())
