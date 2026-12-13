"""The baseline converters and the WHO epi-week calendar fetcher, on temporary
copies only (never ./data/ or ./reference/).

convert_who_to_workflow.py: a week missing from the calendar stops the run
before anything is written (unless --allow-iso-fallback); --refresh rebuilds
both files instead of appending; a read-only (locked) target is refused with
the unlock instruction; --help and unknown flags write nothing.

convert_jhu_to_workflow.py: rows naming another country are skipped and
logged, impossible values are kept and logged, a failed country makes the run
exit non-zero, a locked target is refused, --help and unknown flags write
nothing.

fetch_who_epiweek_calendar.py: fetched weeks are merged into the cache, which
never shrinks; a changed date is refused unless accepted; writes are atomic.
"""
import csv
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PY = Path(__file__).resolve().parent.parent
WHO = PY / "convert_who_to_workflow.py"
JHU = PY / "convert_jhu_to_workflow.py"


def run(script, *args, env=None, cwd=None):
    e = dict(os.environ)
    e.update(env or {})
    return subprocess.run([sys.executable, "-I", "-B", str(script), *map(str, args)],
                          capture_output=True, text=True, env=e, cwd=cwd)


def read_rows(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def snapshot(root):
    """{relative path: bytes} for every file under root."""
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


# --------------------------------------------------------------------------
# WHO converter
# --------------------------------------------------------------------------

# 2026: WHO week N starts on the Monday of ISO week N+1, so calendar dates
# differ from the ISO arithmetic by a week - the bug the calendar fixes.
CALENDAR = {"2025-52": "2025-12-22", "2026-01": "2026-01-05", "2026-02": "2026-01-12",
            "2026-03": "2026-01-19"}


def who_fixture(tmp_path, extra_rows=(), calendar=CALENDAR):
    extract = tmp_path / "cholera_country_weekly.csv"
    rows = [("NIGERIA", 2025, 52, "40.0", "2.0"),
            ("NIGERIA", 2026, 1, "72.0", "1.0"),
            ("NIGERIA", 2026, 2, "0.0", "0.0"),      # reported zero: data, not missing
            ("NIGERIA", 2026, 3, "58.0", ""),        # deaths not reported
            ("KENYA", 2026, 1, "10.0", "0.0"),
            ("FRANCE", 2026, 1, "1.0", "0.0"),       # not a MOSAIC country: ignored
            *extra_rows]
    with open(extract, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["country", "year", "week", "cases_by_week", "deaths_by_week"])
        w.writerows(rows)
    cal = tmp_path / "calendar.json"
    cal.write_text(json.dumps({"weeks": calendar}))
    return extract, cal


def who(tmp_path, *args, extract=None, cal=None):
    extract = extract or tmp_path / "cholera_country_weekly.csv"
    cal = cal or tmp_path / "calendar.json"
    return run(WHO, "--who-data", extract, "--calendar", cal, "--data-dir",
               tmp_path / "data", *args)


def test_who_help_prints_usage_and_writes_nothing(tmp_path):
    who_fixture(tmp_path)
    r = who(tmp_path, "--help")
    assert r.returncode == 0
    assert "usage:" in r.stdout and "--refresh" in r.stdout
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize("args", [["--bogus"], ["--refreshh"], ["--only", "XYZ"], ["--only", ","]])
def test_who_usage_errors_exit_2_and_write_nothing(tmp_path, args):
    who_fixture(tmp_path)
    r = who(tmp_path, *args)
    assert r.returncode == 2, r.stderr
    assert not (tmp_path / "data").exists()


def test_who_writes_calendar_dates_zeros_and_blanks(tmp_path):
    who_fixture(tmp_path)
    r = who(tmp_path, "--only", "NGA,KEN")
    assert r.returncode == 0, r.stderr
    data = read_rows(tmp_path / "data/NGA/cholera_data_who.csv")
    meta = read_rows(tmp_path / "data/NGA/metadata_who.csv")
    assert [m["Source"] for m in meta] == ["WHO Cholera Surveillance Dashboard (2025)",
                                           "WHO Cholera Surveillance Dashboard (2026)"]
    assert [m["Index"] for m in meta] == ["1", "2"]
    assert [d["Index"] for d in data] == ["1", "2", "3", "4"]
    by_tl = {d["TL"]: d for d in data}
    # dates come from the calendar (ISO arithmetic would give 2025-12-29 for 2026-01)
    assert set(by_tl) == {"2025-12-22", "2026-01-05", "2026-01-12", "2026-01-19"}
    assert by_tl["2026-01-05"]["TR"] == "2026-01-11"
    assert by_tl["2026-01-05"]["source_index"] == "2"
    assert by_tl["2026-01-12"]["sCh"] == "0" and by_tl["2026-01-12"]["deaths"] == "0"
    assert by_tl["2026-01-19"]["sCh"] == "58" and by_tl["2026-01-19"]["deaths"] == ""
    assert by_tl["2026-01-05"]["CFR"] == "1.39"
    assert "72.0 cases, 1.0 deaths" in by_tl["2026-01-05"]["processing_notes"]
    assert (tmp_path / "data/KEN/cholera_data_who.csv").exists()
    assert not (tmp_path / "data/FRA").exists()
    assert not list((tmp_path / "data").rglob("*.tmp"))


def test_who_default_skips_existing_and_refresh_rebuilds_without_appending(tmp_path):
    extract, _ = who_fixture(tmp_path)
    assert who(tmp_path, "--only", "NGA").returncode == 0
    target = tmp_path / "data/NGA/cholera_data_who.csv"
    first = target.read_bytes()

    # a new week upstream; without --refresh the existing file is left alone
    who_fixture(tmp_path, extra_rows=[("NIGERIA", 2026, 3, "5.0", "0.0")])
    r = who(tmp_path, "--only", "NGA")
    assert r.returncode == 0, r.stderr
    assert "already exists; skipped" in r.stderr
    assert target.read_bytes() == first

    # replace the extract with a revised one: --refresh rebuilds, never appends
    with open(extract, "w", newline="", encoding="utf-8") as fh:
        fh.write("country,year,week,cases_by_week,deaths_by_week\n"
                 "NIGERIA,2026,1,80.0,1.0\nNIGERIA,2026,2,3.0,0.0\n")
    r = who(tmp_path, "--only", "NGA", "--refresh")
    assert r.returncode == 0, r.stderr
    data = read_rows(target)
    assert [(d["Index"], d["TL"], d["sCh"]) for d in data] == [("1", "2026-01-05", "80"),
                                                               ("2", "2026-01-12", "3")]
    meta = read_rows(tmp_path / "data/NGA/metadata_who.csv")
    assert [(m["Index"], m["Source"]) for m in meta] == [
        ("1", "WHO Cholera Surveillance Dashboard (2026)")]

    # --force is a deprecated alias of --refresh: a second run does not double rows
    r = who(tmp_path, "--only", "NGA", "--force")
    assert r.returncode == 0, r.stderr
    assert "deprecated" in r.stderr
    assert len(read_rows(target)) == 2


def test_who_duplicate_week_in_extract_refused(tmp_path):
    who_fixture(tmp_path, extra_rows=[("NIGERIA", 2026, 1, "72.0", "1.0")])
    r = who(tmp_path, "--only", "NGA")
    assert r.returncode == 1
    assert "repeats" in r.stderr
    assert not (tmp_path / "data").exists()


def test_who_missing_calendar_week_refuses_and_writes_nothing(tmp_path):
    cal = dict(CALENDAR)
    del cal["2026-02"]
    who_fixture(tmp_path, calendar=cal)
    r = who(tmp_path)
    assert r.returncode == 1
    assert "2026-02 (NGA)" in r.stderr
    assert "fetch_who_epiweek_calendar.py" in r.stderr
    assert not (tmp_path / "data").exists()

    # an unreadable calendar is refused the same way
    r = who(tmp_path, cal=tmp_path / "no_such_calendar.json")
    assert r.returncode == 1 and "calendar not readable" in r.stderr
    assert not (tmp_path / "data").exists()

    # --allow-iso-fallback converts and labels the arithmetic date
    r = who(tmp_path, "--only", "NGA", "--allow-iso-fallback")
    assert r.returncode == 0, r.stderr
    data = {d["sCh"]: d for d in read_rows(tmp_path / "data/NGA/cholera_data_who.csv")}
    assert data["0"]["TL"] == "2026-01-05"   # ISO week 2 of 2026: a week early
    assert "ISO-week arithmetic" in data["0"]["processing_notes"]
    assert "ISO-week arithmetic" not in data["72"]["processing_notes"]


def test_who_read_only_target_refused_with_unlock_hint(tmp_path):
    who_fixture(tmp_path)
    assert who(tmp_path, "--only", "NGA,KEN").returncode == 0
    locked = tmp_path / "data/NGA/cholera_data_who.csv"
    before = snapshot(tmp_path / "data")
    os.chmod(locked, 0o444)
    try:
        r = who(tmp_path, "--only", "KEN,NGA", "--refresh")
        assert r.returncode == 1
        assert "python3 py/protect_baselines.py unlock" in r.stderr
        assert str(locked) in r.stderr
        assert snapshot(tmp_path / "data") == before      # KEN not written either
    finally:
        os.chmod(locked, 0o644)


def test_who_missing_extract_exits_1(tmp_path):
    _, cal = who_fixture(tmp_path)
    r = who(tmp_path, extract=tmp_path / "missing.csv", cal=cal)
    assert r.returncode == 1
    assert not (tmp_path / "data").exists()


def test_who_refresh_keeps_file_permissions(tmp_path):
    who_fixture(tmp_path)
    assert who(tmp_path, "--only", "NGA").returncode == 0
    target = tmp_path / "data/NGA/cholera_data_who.csv"
    os.chmod(target, 0o640)
    assert who(tmp_path, "--only", "NGA", "--refresh").returncode == 0
    assert (target.stat().st_mode & 0o777) == 0o640


# --------------------------------------------------------------------------
# JHU converter
# --------------------------------------------------------------------------

JHU_META_COLS = ["UID", "Tags", "Earliest observation", "Latest observation",
                 "# of observations", "Observation Frequency", "Updated On"]


def jhu_country(root, name, uid, obs_rows):
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "metadata.csv", "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(JHU_META_COLS)
        w.writerow([uid, "WHOannual", "2008-01-01", "2009-12-31", len(obs_rows), "yearly",
                    "2024-01-01"])
    with open(d / f"ObservationCollection{uid}.csv", "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["Location", "TL", "TR", "deaths", "sCh", "Primary", "Phantom"])
        w.writerows(obs_rows)


@pytest.fixture
def jhu_src(tmp_path):
    src = tmp_path / "jhu"
    jhu_country(src, "South Africa", 11481, [
        ["AFR::ZAF", "2008-01-01", "2008-12-31", "10", "100", "True", "False"],
        ["AFR::ZWE", "2008-08-01", "2009-01-08", "1778", "35931", "False", "False"],
        ["AFR::ZAF::Limpopo", "2009-01-01", "2009-01-31", "9", "3", "True", "False"],
    ])
    jhu_country(src, "Somalia", 34, [
        ["EMR::SOM", "1994-01-01", "1994-12-31", "1206", "28334", "True", "False"],
    ])
    return src


def jhu(tmp_path, src, *args):
    return run(JHU, "--out-dir", tmp_path / "out", *args, env={"JHU_DATA_PATH": str(src)})


def test_jhu_help_and_unknown_flags_write_nothing(tmp_path, jhu_src):
    r = jhu(tmp_path, jhu_src, "--help")
    assert r.returncode == 0 and "usage:" in r.stdout
    for bad in (["--bogus"], ["--iso", "XYZ"], ["--iso", ","]):
        r = jhu(tmp_path, jhu_src, *bad)
        assert r.returncode == 2, (bad, r.stderr)
    assert not (tmp_path / "out").exists()


def test_jhu_skips_foreign_rows_and_logs_impossible_values(tmp_path, jhu_src):
    r = jhu(tmp_path, jhu_src, "--iso", "ZAF,SOM")
    assert r.returncode == 0, r.stderr
    data = read_rows(tmp_path / "out/ZAF/cholera_data_jhu.csv")
    assert [d["Location"] for d in data] == ["AFR::ZAF", "AFR::ZAF::Limpopo"]
    assert [d["Index"] for d in data] == ["1", "2"]
    log = read_rows(tmp_path / "out/ZAF/jhu_skipped_rows.csv")
    assert [(e["Location"], e["action"]) for e in log] == [("AFR::ZWE", "skipped"),
                                                          ("AFR::ZAF::Limpopo", "kept")]
    assert "deaths 9 > sCh 3" in log[1]["reason"]
    # Somalia's JHU rows are EMR::SOM, a prefix scope accepts for Somalia:
    # kept, not logged, no prefix warning
    som = read_rows(tmp_path / "out/SOM/cholera_data_jhu.csv")
    assert [d["Location"] for d in som] == ["EMR::SOM"]
    assert not (tmp_path / "out/SOM/jhu_skipped_rows.csv").exists()
    assert "region prefix" not in r.stderr


def test_jhu_keeps_and_warns_on_unaccepted_region_prefix(tmp_path):
    src = tmp_path / "jhu"
    jhu_country(src, "South Africa", 11481, [
        ["AFR::ZAF", "2008-01-01", "2008-12-31", "10", "100", "True", "False"],
        ["EMR::ZAF", "2009-01-01", "2009-12-31", "1", "5", "True", "False"],
    ])
    r = jhu(tmp_path, src, "--iso", "ZAF")
    assert r.returncode == 0, r.stderr
    data = read_rows(tmp_path / "out/ZAF/cholera_data_jhu.csv")
    assert [d["Location"] for d in data] == ["AFR::ZAF", "EMR::ZAF"]
    assert "region prefix" in r.stderr


def test_jhu_failed_country_exits_nonzero(tmp_path, jhu_src):
    # Botswana has no JHU directory in the fixture
    r = jhu(tmp_path, jhu_src, "--iso", "ZAF,BWA")
    assert r.returncode == 1
    assert "BWA" in r.stderr
    assert (tmp_path / "out/ZAF/cholera_data_jhu.csv").exists()
    assert not (tmp_path / "out/BWA/cholera_data_jhu.csv").exists()


def test_jhu_unreadable_collection_leaves_country_unwritten(tmp_path, jhu_src):
    # a collection with no metadata entry: the country is not written at all
    (jhu_src / "South Africa" / "ObservationCollection999.csv").write_text(
        "Location,TL,TR,deaths,sCh\nAFR::ZAF,2010-01-01,2010-01-31,1,5\n")
    r = jhu(tmp_path, jhu_src, "--iso", "ZAF")
    assert r.returncode == 1
    assert not (tmp_path / "out/ZAF/cholera_data_jhu.csv").exists()


def test_jhu_read_only_target_refused(tmp_path, jhu_src):
    assert jhu(tmp_path, jhu_src, "--iso", "ZAF").returncode == 0
    target = tmp_path / "out/ZAF/cholera_data_jhu.csv"
    before = target.read_bytes()
    os.chmod(target, 0o444)
    try:
        r = jhu(tmp_path, jhu_src, "--iso", "ZAF")
        assert r.returncode == 1
        assert "python3 py/protect_baselines.py unlock" in r.stderr
        assert target.read_bytes() == before
    finally:
        os.chmod(target, 0o644)


def test_jhu_stale_log_removed_when_nothing_to_list(tmp_path, jhu_src):
    assert jhu(tmp_path, jhu_src, "--iso", "ZAF").returncode == 0
    assert (tmp_path / "out/ZAF/jhu_skipped_rows.csv").exists()
    jhu_country(jhu_src, "South Africa", 11481, [
        ["AFR::ZAF", "2008-01-01", "2008-12-31", "10", "100", "True", "False"]])
    assert jhu(tmp_path, jhu_src, "--iso", "ZAF").returncode == 0
    assert not (tmp_path / "out/ZAF/jhu_skipped_rows.csv").exists()


# --------------------------------------------------------------------------
# WHO epi-week calendar fetcher
# --------------------------------------------------------------------------

@pytest.fixture
def fetcher(monkeypatch):
    spec = importlib.util.spec_from_file_location("fetch_cal", PY / "fetch_who_epiweek_calendar.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def cache(path, weeks):
    path.write_text(json.dumps({"description": "x", "weeks": weeks}, indent=2) + "\n")


def test_fetch_merges_and_never_shrinks(tmp_path, fetcher, monkeypatch):
    out = tmp_path / "cal.json"
    cache(out, {"2025-01": "2024-12-30", "2025-02": "2025-01-06"})
    # the service returns only part of the history plus a new week
    monkeypatch.setattr(fetcher, "fetch", lambda: {"2025-02": "2025-01-06",
                                                   "2025-03": "2025-01-13"})
    assert fetcher.main(["--calendar", str(out)]) == 0
    weeks = json.loads(out.read_text())["weeks"]
    assert weeks == {"2025-01": "2024-12-30", "2025-02": "2025-01-06", "2025-03": "2025-01-13"}
    assert not list(tmp_path.glob("*.tmp"))


def test_fetch_refuses_changed_date_unless_accepted(tmp_path, fetcher, monkeypatch):
    out = tmp_path / "cal.json"
    cache(out, {"2026-17": "2026-04-20"})
    before = out.read_bytes()
    monkeypatch.setattr(fetcher, "fetch", lambda: {"2026-17": "2026-04-27",
                                                   "2026-18": "2026-05-04"})
    assert fetcher.main(["--calendar", str(out)]) == 1
    assert out.read_bytes() == before
    assert fetcher.main(["--calendar", str(out), "--accept-date-changes"]) == 0
    assert json.loads(out.read_text())["weeks"] == {"2026-17": "2026-04-27",
                                                    "2026-18": "2026-05-04"}


def test_fetch_check_and_up_to_date_write_nothing(tmp_path, fetcher, monkeypatch):
    out = tmp_path / "cal.json"
    cache(out, {"2025-01": "2024-12-30"})
    before = out.read_bytes()
    monkeypatch.setattr(fetcher, "fetch", lambda: {"2025-01": "2024-12-30",
                                                   "2025-02": "2025-01-06"})
    assert fetcher.main(["--calendar", str(out), "--check"]) == 1
    assert out.read_bytes() == before
    monkeypatch.setattr(fetcher, "fetch", lambda: {"2025-01": "2024-12-30"})
    assert fetcher.main(["--calendar", str(out), "--check"]) == 0
    assert fetcher.main(["--calendar", str(out)]) == 0
    assert out.read_bytes() == before


def test_fetch_refuses_unreadable_cache_and_service_failure(tmp_path, fetcher, monkeypatch):
    out = tmp_path / "cal.json"
    out.write_text("{not json")
    monkeypatch.setattr(fetcher, "fetch", lambda: {"2025-01": "2024-12-30"})
    assert fetcher.main(["--calendar", str(out)]) == 1
    assert out.read_text() == "{not json"

    cache(out, {"2025-01": "2024-12-30"})
    before = out.read_bytes()

    def boom():
        raise OSError("network down")
    monkeypatch.setattr(fetcher, "fetch", boom)
    assert fetcher.main(["--calendar", str(out)]) == 2
    assert out.read_bytes() == before
