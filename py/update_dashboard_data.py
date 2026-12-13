#!/usr/bin/env python3
"""Dashboard data: the completion checklist and the blobs embedded in
dashboard/dashboard.html.

1. dashboard/completion_checklist.csv, one row per MOSAIC country: status
   from the canonical agent logs (search_log_agent_{1..7}.txt), the time of
   the last run from the run manifests, counts from the AI layer, and the
   query metrics recorded in the logs.
2. In dashboard/dashboard.html:
     completionChecklistCSV   country, iso, status
     embeddedMetadata         every MOSAIC country's metadata_ai.csv, in the
                              eight columns the page reads (by header name):
                              METADATA_FIELDS. Runs of whitespace, line breaks
                              included, become single spaces.
     embeddedCholeraData      an empty stub: the page fetches
                              data/{ISO}/cholera_data_ai.csv itself.

The page is written through a temp file and rename. Any failure exits non-zero.
Run from update_dashboard.sh, after the figures and before
generate_country_status_page.py.

Usage:
    python py/update_dashboard_data.py
"""
import csv
import io
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "py"))
import generate_country_status_page as gcs  # noqa: E402  (last_runs(): the manifests)
import scope  # noqa: E402

DASHBOARD = ROOT / "dashboard" / "dashboard.html"
CHECKLIST = ROOT / "dashboard" / "completion_checklist.csv"
CHECKLIST_FIELDS = ["country", "iso", "status", "datetime", "sources", "observations",
                    "date_range", "priority", "execution_time", "queries", "yield_pct"]
EMBEDDED_CHECKLIST_FIELDS = ["country", "iso", "status"]
# The metadata_ai.csv columns the page reads, by header name (the sources
# table; the observations table reads Index and URL). A column missing here
# would render empty without an error, so a source file without one fails the
# build instead.
METADATA_FIELDS = ["Index", "Source", "URL", "Description", "Date_Range", "Data_Type",
                   "Reliability_Level", "Discovery_Method"]
AGENT_LOGS = [f"search_log_agent_{k}.txt" for k in range(1, 8)]


class EmbedError(RuntimeError):
    pass


# ------------------------------------------------------------------ checklist --

def read_rows(path):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def date_range(rows):
    years = [v[:4] for r in rows for v in ((r.get("TL") or "").strip(), (r.get("TR") or "").strip())
             if re.fullmatch(r"\d{4}-\d\d-\d\d", v)]
    if not years:
        return ""
    lo, hi = min(years), max(years)
    return lo if lo == hi else f"{lo}-{hi}"


def priority(n_rows):
    return "" if n_rows == 0 else "HIGH" if n_rows < 15 else "MEDIUM" if n_rows < 30 else "LOW"


# Structured batch-log fields emitted by templates/template_search_protocol.txt.
_RE_SUCCESSFUL = re.compile(r"Successful queries\s*:\s*(\d+)\s*/\s*(\d+)", re.I)
_RE_QUERIES = re.compile(r"^\s*Queries\s*:\s*(\d+)\s*$", re.I | re.M)


def execution_metrics(logs):
    """(queries, estimated minutes, yield %) from the agents' structured batch
    records (`Successful queries: k/20`), or None for what the logs do not
    record. Yield is the share of queries that added at least one row, as
    CLAUDE.md defines it; free-text logs that predate the format give None
    rather than a made-up number."""
    total = successful = 0
    structured = False
    for log in logs:
        text = log.read_text(encoding="utf-8", errors="replace")
        pairs = [(int(k), int(n)) for k, n in _RE_SUCCESSFUL.findall(text)]
        pairs = [(k, n) for k, n in pairs if 0 < n and k <= n]
        if pairs:
            structured = True
            successful += sum(k for k, _ in pairs)
            total += sum(n for _, n in pairs)
        elif not structured:
            total += sum(int(n) for n in _RE_QUERIES.findall(text))
    yield_pct = min(100.0, successful / total * 100) if structured and total else None
    return (total or None, int(total * 0.3) if total else None, yield_pct)   # ~18 s per query


def checklist_row(iso, last_run):
    d = ROOT / "data" / iso
    logs = [d / name for name in AGENT_LOGS if (d / name).exists()]
    has_ai = (d / "cholera_data_ai.csv").exists() and (d / "metadata_ai.csv").exists()
    status = ("COMPLETED" if len(logs) == 7 and has_ai
              else "PENDING" if logs else "NOT_STARTED")
    rows = read_rows(d / "cholera_data_ai.csv") if (d / "cholera_data_ai.csv").exists() else []
    sources = len(read_rows(d / "metadata_ai.csv")) if (d / "metadata_ai.csv").exists() else 0
    queries, minutes, yield_pct = execution_metrics(logs)
    blank = lambda v: "" if v is None else str(v)
    return {
        "country": scope.country_name(iso), "iso": iso, "status": status,
        "datetime": (last_run or {}).get("finished", ""),
        "sources": str(sources) if d.is_dir() else "",
        "observations": str(len(rows)) if d.is_dir() else "",
        "date_range": date_range(rows), "priority": priority(len(rows)),
        "execution_time": blank(minutes), "queries": blank(queries),
        "yield_pct": "" if yield_pct is None else f"{yield_pct:.1f}",
    }


def write_checklist(rows):
    tmp = CHECKLIST.with_name(f".{CHECKLIST.name}.{os.getpid()}.tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=CHECKLIST_FIELDS)
        w.writeheader()
        w.writerows(rows)
    tmp.replace(CHECKLIST)


# ---------------------------------------------------------------------- embed --

def csv_text(header, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().rstrip("\n")


def template_literal(text):
    """Escape text for a JS template literal inside an HTML <script>: backslash,
    backtick and ${ for the literal, and every "<" as \\x3C so no field can
    close the script element or open a comment."""
    return (text.replace("\\", "\\\\").replace("`", "\\`").replace("${", "\\${")
            .replace("<", "\\x3C"))


def embedded_metadata(iso):
    path = ROOT / "data" / iso / "metadata_ai.csv"
    if not path.exists():
        raise EmbedError(f"{path.relative_to(ROOT)} is missing: every MOSAIC country's sources are embedded")
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = [f for f in METADATA_FIELDS if f not in (reader.fieldnames or [])]
        if missing:
            raise EmbedError(f"{path.relative_to(ROOT)}: missing column(s) {', '.join(missing)}")
        out = [[" ".join((r.get(f) or "").split()) for f in METADATA_FIELDS] for r in reader]
    return csv_text(METADATA_FIELDS, out), len(out)


def js_object_span(html, decl):
    """(start, end) of `<decl> = { ... };` in html, or None. Braces inside
    template literals (the embedded CSV text, with backslash escapes) are
    skipped. Counting every brace is how the observations embed failed silently
    from Aug 2025: processing_notes contain "{", the closing brace was never
    found, and a stale snapshot stayed in the page."""
    m = re.search(re.escape(decl) + r"\s*=\s*\{", html)
    if not m:
        return None
    depth, in_tpl, i = 1, False, m.end()
    while i < len(html):
        c = html[i]
        if in_tpl:
            if c == "\\":
                i += 2
                continue
            if c == "`":
                in_tpl = False
        elif c == "`":
            in_tpl = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                if html[end:end + 1] == ";":
                    end += 1
                return m.start(), end
        i += 1
    return None


def embed(html, checklist):
    """The page with both blobs replaced. The observations are not embedded
    (all 40 cholera_data_ai.csv files are ~94 MB): the page fetches
    data/{ISO}/cholera_data_ai.csv on demand, and embeddedCholeraData stays an
    empty stub."""
    pattern = re.compile(r"const completionChecklistCSV = `[^`]*`;")
    if not pattern.search(html):
        raise EmbedError("'const completionChecklistCSV = `...`;' not found in dashboard.html")
    blob = template_literal(csv_text(EMBEDDED_CHECKLIST_FIELDS,
                                     [[r[f] for f in EMBEDDED_CHECKLIST_FIELDS] for r in checklist]))
    html = pattern.sub(lambda m: f"const completionChecklistCSV = `{blob}`;", html, count=1)

    lines, total = ["const embeddedMetadata = {"], 0
    isos = scope.mosaic_isos()
    for i, iso in enumerate(isos):
        text, n = embedded_metadata(iso)
        total += n
        lines.append(f"            '{iso}': `{template_literal(text)}`{',' if i < len(isos) - 1 else ''}")
    lines.append("        };")
    span = js_object_span(html, "const embeddedMetadata")
    if not span:
        raise EmbedError("'const embeddedMetadata = {...};' not found in dashboard.html")
    html = html[:span[0]] + "\n".join(lines) + html[span[1]:]

    stub = "const embeddedCholeraData = {};"
    span = js_object_span(html, "const embeddedCholeraData")
    if span:
        html = html[:span[0]] + stub + html[span[1]:]
    else:
        end = js_object_span(html, "const embeddedMetadata")[1]
        html = html[:end] + "\n        " + stub + html[end:]
    return html, total


def main():
    last = gcs.last_runs()
    checklist = [checklist_row(iso, last.get(iso)) for iso in scope.mosaic_isos()]
    try:
        html, n_sources = embed(DASHBOARD.read_text(encoding="utf-8"), checklist)
    except (EmbedError, OSError) as e:
        print(f"ERROR: dashboard data: {e}", file=sys.stderr)
        return 1
    write_checklist(checklist)
    gcs.write_atomic(DASHBOARD, html)
    done = sum(1 for r in checklist if r["status"] == "COMPLETED")
    print(f"Completion checklist: {CHECKLIST.relative_to(ROOT)} ({done} of {len(checklist)} completed)")
    print(f"Embedded in {DASHBOARD.relative_to(ROOT)}: checklist ({len(checklist)} countries), "
          f"metadata ({len(checklist)} countries, {n_sources:,} sources); observations load on "
          f"demand from data/{{ISO}}/cholera_data_ai.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
