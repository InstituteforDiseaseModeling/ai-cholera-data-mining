"""py/validate_quality.py rules added with py/data_rules.py: integer counts,
CFR tolerance, the confidence ceiling (zero-row scale), zero-row evidence
labels as the builder reads them, whole-word prohibited locations, local
paths, presence-file checks, retracted-presence schema, reused tombstone
Indices, and zero rows contradicted by positive records. Synthetic fixtures in
a temp dir; never ./data/."""
import csv
import importlib.util
import sys
from pathlib import Path

PY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PY))
import data_rules  # noqa: E402

ISO = "KEN"
HOME = "/Users/" + "someone"


def _load():
    spec = importlib.util.spec_from_file_location("vq_rules", PY / "validate_quality.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def write(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def row(i, **kw):
    base = {"Index": i, "Location": f"AFR::{ISO}", "TL": "2020-01-01", "TR": "2020-01-31",
            "deaths": 1, "sCh": 10, "cCh": "", "CFR": "10.00", "reporting_date": "2020-02-05",
            "source_index": 1, "source": "MoH report", "confidence_weight": 0.8,
            "processing_notes": "Source states: 'x' - interpreted as 10 sCh",
            "source_database": "AI"}
    base.update(kw)
    return base


def zero(i, **kw):
    return row(i, **{"sCh": 0, "deaths": 0, "CFR": "0.0", "TL": "2019-01-01",
                     "TR": "2019-12-31", "reporting_date": "2020-01-05",
                     "processing_notes": "Source confirms zero. Evidence type: "
                                         "Documented_Absence.", **kw})


def run(tmp, data, presence=None, jhu=None, tomb=None, rpres=None, rpres_fields=None,
        iso=ISO):
    d = tmp / iso
    write(d / "metadata_ai.csv", data_rules.META_COLUMNS, [
        {"Index": 1, "Source": "MoH report", "URL": "https://x.maps.arcgis.com/home/item.html?id=1",
         "Reliability_Level": "Level 2", "source_database": "AI"},
        {"Index": 2, "Source": "News item", "URL": "https://example.org/2",
         "Reliability_Level": "Level 3", "source_database": "AI"}])
    write(d / "cholera_data_ai.csv", data_rules.DATA_COLUMNS, data)
    if presence is not None:
        write(d / "cholera_presence_ai.csv", data_rules.PRESENCE_COLUMNS, presence)
    if jhu is not None:
        write(d / "cholera_data_jhu.csv", data_rules.DATA_COLUMNS, jhu)
    if tomb is not None:
        write(d / "retracted_rows_ai.csv", data_rules.RETRACT_COLUMNS, tomb)
    if rpres is not None:
        write(d / "retracted_presence_ai.csv",
              rpres_fields or data_rules.RETRACT_PRESENCE_COLUMNS, rpres)
    vq = _load()
    vq.DATA = tmp
    rep = vq.Report({})
    vq.validate_country(iso, rep)
    return rep.findings


def checks(findings, sev=None):
    return {(f["severity"], f["check"]) for f in findings
            if sev is None or f["severity"] == sev}


def pres(**kw):
    base = {"Location": f"AFR::{ISO}::Nairobi", "TL": "2019-03-01", "TR": "2019-03-31",
            "evidence": data_rules.PRESENCE_EVIDENCE, "source_index": 1,
            "source": "MoH report", "confidence_weight": 0.7,
            "processing_notes": "Source states: 'cholera in Nairobi'",
            "source_database": "AI", "moved_from_row": ""}
    base.update(kw)
    return base


def test_clean_fixture_has_no_errors(tmp_path):
    f = run(tmp_path, [row(1), zero(2)], presence=[pres(TL="2021-01-01", TR="2021-01-31")])
    assert not checks(f, "ERROR")


def test_counts_must_be_integers(tmp_path):
    f = run(tmp_path, [row(1, sCh="10.0"), row(2, deaths="1.5", TL="2020-02-01",
                                                  TR="2020-02-28", reporting_date="2020-03-05")])
    assert ("ERROR", "sCh_noninteger") in checks(f)
    assert ("ERROR", "deaths_noninteger") in checks(f)


def test_cfr_rules(tmp_path):
    f = run(tmp_path, [row(1, CFR="10.05"), row(2, CFR="10.2", TL="2020-02-01", TR="2020-02-28",
                                                 reporting_date="2020-03-05")])
    cfr = [x["row"] for x in f if x["check"] == "CFR_inconsistent"]
    assert cfr == [3]
    f = run(tmp_path / "b", [row(1, sCh="", cCh=3, deaths=0, CFR="0.0")])
    assert ("ERROR", "CFR_uncomputable") in checks(f)


def test_confidence_ceiling_with_zero_scale(tmp_path):
    f = run(tmp_path, [row(1, source_index=2, source="News item", confidence_weight=0.7)])
    assert ("ERROR", "confidence_above_ceiling") in checks(f)
    f = run(tmp_path / "b", [zero(1, source_index=2, source="News item", confidence_weight=0.7)])
    assert ("ERROR", "confidence_above_ceiling") not in checks(f)
    f = run(tmp_path / "c", [zero(1, source_index=2, source="News item", confidence_weight=0.75)])
    assert ("ERROR", "confidence_above_ceiling") in checks(f)


def test_zero_label_read_as_the_builder_reads_it(tmp_path):
    gap = "Source confirms zero. Evidence type: Surveillance_Gap."
    other = "Evidence type: this period. Later prose mentions Documented_Absence."
    f = run(tmp_path, [zero(1, processing_notes=gap)])
    assert ("ERROR", "zero_row_no_evidence_type") in checks(f)
    f = run(tmp_path / "b", [zero(1, processing_notes=other)])
    assert ("ERROR", "zero_row_no_evidence_type") in checks(f)
    # sCh blank with deaths 0: not a zero row for the builder, so no label rule
    f = run(tmp_path / "c", [row(1, sCh="", cCh=0, deaths=0, CFR="",
                                 processing_notes="Source states: '0 deaths'")])
    assert ("ERROR", "zero_row_no_evidence_type") not in checks(f)


def test_prohibited_location_whole_words(tmp_path):
    f = run(tmp_path, [row(1, Location=f"AFR::{ISO}::Nairobi::Heritage_Park"),
                       row(2, Location=f"AFR::{ISO}::Health_Workers", TL="2020-02-01",
                           TR="2020-02-28", reporting_date="2020-03-05")])
    assert [x["row"] for x in f if x["check"] == "location_prohibited"] == [3]


def test_absolute_paths(tmp_path):
    f = run(tmp_path, [row(1, processing_notes=f"Source states: 'x' (raw: {HOME}/MOSAIC/x.csv)")],
            tomb=[dict(row(7, processing_notes=f"see {HOME}/Downloads/y"),
                       retracted_on="2026-01-01", retracted_reason="r")])
    hits = [x for x in f if x["check"] == "absolute_local_path"]
    assert len(hits) == 2 and all(x["severity"] == "ERROR" for x in hits)
    # the metadata URL '.../home/item.html' is not a local path
    assert not any("metadata_ai.csv" in x["message"] for x in hits)


def test_presence_checks(tmp_path):
    f = run(tmp_path, [row(1)], presence=[
        pres(source="Some other label"),
        pres(TL="2019-05-01", TR="2019-05-31", evidence="surveillance_gap"),
        pres(TL="2019-06-01", TR="2019-06-30", source_index=2, source="News item",
             confidence_weight=0.9),
        pres(TL="2019-07-01", TR="2019-07-31",
             processing_notes="Classification: Surveillance_Gap (non-reporting)"),
    ])
    c = checks(f)
    assert ("ERROR", "presence_source_mismatch") in c
    assert ("ERROR", "presence_evidence") in c
    assert ("ERROR", "presence_confidence_above_ceiling") in c
    assert ("WARN", "presence_non_reporting") in c


def test_pilot_presence_needs_tag(tmp_path):
    d = [row(1, Location="SEAR::NPL", processing_notes="[NPL-PILOT] Source states: 'x'")]
    f = run(tmp_path, d, presence=[pres(Location="SEAR::NPL::Bagmati")], iso="NPL")
    assert ("ERROR", "pilot_tag_missing_presence") in checks(f)
    f = run(tmp_path / "b", d, presence=[pres(Location="SEAR::NPL::Bagmati",
            processing_notes="[NPL-PILOT] Source states: 'x'")], iso="NPL")
    assert ("ERROR", "pilot_tag_missing_presence") not in checks(f)


def test_retracted_presence_schema_and_reused_index(tmp_path):
    fields = data_rules.PRESENCE_COLUMNS + ["retracted_on", "retracted_by_agent",
                                            "retracted_reason"]
    f = run(tmp_path, [row(1)], rpres=[{"Location": f"AFR::{ISO}", "retracted_by_agent": 5}],
            rpres_fields=fields,
            tomb=[dict(row(1), retracted_on="2026-01-01", retracted_reason="r")])
    c = checks(f)
    assert ("ERROR", "retracted_presence_format") in c
    assert ("INFO", "retracted_index_reused") in c
    f = run(tmp_path / "b", [row(1)], rpres=[{"Location": f"AFR::{ISO}"}])
    assert ("ERROR", "retracted_presence_format") not in checks(f)


def test_zero_contradicted(tmp_path):
    inside = row(2, Location=f"AFR::{ISO}::Nairobi", TL="2019-03-01", TR="2019-03-07",
                 reporting_date="2019-03-10")
    f = run(tmp_path, [zero(1), inside])
    z = [x for x in f if x["check"] == "zero_contradicted"]
    assert len(z) == 1 and z[0]["severity"] == "WARN" and "AI 2" in z[0]["message"]
    # cited in the canonical form: silent
    f = run(tmp_path / "b", [zero(1, processing_notes=zero(1)["processing_notes"]
                                  + " Contradicted by AI 2: press report, superseded."), inside])
    assert not [x for x in f if x["check"] == "zero_contradicted"]
    # baseline positive inside, presence inside, and the citation format for each
    jhu = [row(37, TL="2019-07-27", TR="2019-08-02", reporting_date="2019-08-02",
               source_database="JHU")]
    f = run(tmp_path / "c", [zero(1)], jhu=jhu, presence=[pres()])
    msg = [x["message"] for x in f if x["check"] == "zero_contradicted"][0]
    assert "JHU 37" in msg and "PRESENCE 2019-03-01..2019-03-31" in msg
    note = (zero(1)["processing_notes"] + " contradicted by JHU 37 and contradicted by "
            "PRESENCE 2019-03-01..2019-03-31 (reasons).")
    f = run(tmp_path / "d", [zero(1, processing_notes=note)], jhu=jhu, presence=[pres()])
    assert not [x for x in f if x["check"] == "zero_contradicted"]
    # partial overlap, a parent location, or a deaths-free zero elsewhere: silent
    f = run(tmp_path / "e", [zero(1, Location=f"AFR::{ISO}::Nairobi"),
                             row(2, TL="2019-03-01", TR="2019-03-07", reporting_date="2019-03-10"),
                             row(3, Location=f"AFR::{ISO}::Nairobi", TL="2018-12-20",
                                 TR="2019-01-05", reporting_date="2019-01-10")])
    assert not [x for x in f if x["check"] == "zero_contradicted"]
