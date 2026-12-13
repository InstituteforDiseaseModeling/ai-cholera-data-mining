"""py/add_observation.py on a temporary data directory (never ./data/).

Covers the shared-rules refactor: sCh=0 only through add-zero, --confidence
parsed as a number with a clean usage error, the reliability ceiling (with
the zero-row scale) and no override flag, whole-word prohibited locations,
cCh in the duplicate key, URL normalisation for source reuse, presence
confidence and the pilot tag on presence records."""
import csv
import importlib.util
import sys
from pathlib import Path

import pytest

PY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PY))


def _load(tmp):
    spec = importlib.util.spec_from_file_location("ao_test", PY / "add_observation.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.DATA = tmp
    return m


def run(m, *argv):
    old = sys.argv
    sys.argv = ["add_observation.py", *map(str, argv)]
    try:
        return m.main()
    except SystemExit as e:
        return e.code
    finally:
        sys.argv = old


def rows(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def register(m, iso="KEN", level=1, url="https://example.org/report", name=None):
    return run(m, "register-source", iso, "--name", name or f"Report L{level} {url}",
               "--url", url, "--reliability", level, "--date-range", "2020-01-01 to 2020-12-31")


ADD = ["--location", "AFR::KEN", "--tl", "2020-01-01", "--tr", "2020-01-31",
       "--reporting-date", "2020-02-05", "--quote", "x cases"]


@pytest.fixture
def m(tmp_path):
    return _load(tmp_path)


def test_dead_mosaic_isos_removed(m):
    assert not hasattr(m, "mosaic_isos")


def test_add_rejects_sch_zero_and_points_to_add_zero(m, tmp_path, capsys):
    register(m)
    assert run(m, "add", "KEN", "--source-index", 1, "--sch", 0, "--deaths", 0,
               "--confidence", 0.9, *ADD) == 1
    assert "add-zero" in capsys.readouterr().err
    assert not (tmp_path / "KEN" / "cholera_data_ai.csv").exists()


def test_confidence_must_be_a_number(m, capsys):
    register(m)
    assert run(m, "add", "KEN", "--source-index", 1, "--sch", 5,
               "--confidence", "high", *ADD) == 2
    err = capsys.readouterr().err
    assert "is not a number" in err and "Traceback" not in err
    assert run(m, "add", "KEN", "--source-index", 1, "--sch", 5,
               "--confidence", 1.5, *ADD) == 2


def test_ceiling_enforced_without_override(m, tmp_path, capsys):
    register(m, level=3)
    assert run(m, "add", "KEN", "--source-index", 1, "--sch", 5,
               "--confidence", 0.7, *ADD) == 1
    assert "exceeds the ceiling 0.6" in capsys.readouterr().err
    # the old override flag no longer exists
    assert run(m, "add", "KEN", "--source-index", 1, "--sch", 5,
               "--confidence", 0.7, "--force-confidence", *ADD) == 2
    assert run(m, "add", "KEN", "--source-index", 1, "--sch", 5,
               "--confidence", 0.6, *ADD) == 0
    assert rows(tmp_path / "KEN" / "cholera_data_ai.csv")[0]["confidence_weight"] == "0.6"


def test_zero_rows_use_the_absence_scale(m, tmp_path, capsys):
    register(m, level=3)
    z = ["add-zero", "KEN", "--source-index", 1, "--tl", "2019-01-01", "--tr", "2019-12-31",
         "--evidence", "Inferred_Absence", "--surveillance", "operational",
         "--reporting-date", "2020-01-05", "--quote", "no cases"]
    assert run(m, *z, "--confidence", 0.75) == 1
    assert run(m, *z, "--confidence", 0.7) == 0
    r = rows(tmp_path / "KEN" / "cholera_data_ai.csv")[0]
    assert (r["sCh"], r["deaths"], r["CFR"]) == ("0", "0", "0.0")
    assert "Evidence type: Inferred_Absence" in r["processing_notes"]


@pytest.mark.parametrize("loc,ok", [
    ("AFR::SWZ::Hhohho::Mbabane_Village_East", True),
    ("AFR::ZAF::Gauteng::Heritage_Park", True),
    ("AFR::NGA::Lagos::Agege", True),
    ("AFR::KEN::Vaccination", False),
    ("AFR::KEN::OCV_Campaign", False),
    ("AFR::KEN::Training", False),
    ("AFR::KEN::Health_Workers", False),
    ("AFR::KEN::Demographics_Female", False),
    ("AFR::KEN::Age_Under_5", False),
    ("AFR::KEN::Laboratory_Confirmed", False),
    ("AFR::KEN::Surveillance_Sites", False),
    ("AFR::KEN::WASH", False),
    ("AFR::KEN::Coverage", False),
    ("AFR::KEN::Strategy", False),
    ("AFR::KEN::Doses", False),
])
def test_prohibited_locations_match_whole_words(m, loc, ok):
    iso = loc.split("::")[1]
    register(m, iso=iso)
    args = list(ADD)
    args[1] = loc
    assert (run(m, "add", iso, "--source-index", 1, "--sch", 5, "--confidence", 0.9,
                *args) == 0) is ok


def test_duplicate_key_includes_cch(m, tmp_path, capsys):
    register(m)
    base = ["add", "KEN", "--source-index", 1, "--sch", 10, "--deaths", 1,
            "--confidence", 0.9, *ADD]
    assert run(m, *base, "--cch", 2) == 0
    assert run(m, *base, "--cch", 3) == 0          # different cCh: not a duplicate
    assert run(m, *base, "--cch", 2) == 1          # identical: rejected
    assert "identical row already present" in capsys.readouterr().err
    got = rows(tmp_path / "KEN" / "cholera_data_ai.csv")
    assert [r["Index"] for r in got] == ["1", "2"]
    assert got[0]["CFR"] == "10.00"


def test_url_reuse_is_normalised_but_url_stored_as_given(m, tmp_path, capsys):
    assert register(m, url="https://Example.org:443/a/b/", name="First") == 0
    capsys.readouterr()
    assert register(m, url="http://example.org/a/b#section", name="Second") == 0
    out = capsys.readouterr().out
    assert "EXISTS index=1" in out
    assert register(m, url="https://example.org/a/c", name="Third") == 0
    meta = rows(tmp_path / "KEN" / "metadata_ai.csv")
    assert [(r["Index"], r["URL"]) for r in meta] == [
        ("1", "https://Example.org:443/a/b/"), ("2", "https://example.org/a/c")]


def test_presence_confidence_validated_against_ceiling(m, tmp_path, capsys):
    register(m, level=4)
    p = ["add-presence", "KEN", "--source-index", 1, "--location", "AFR::KEN::Nairobi",
         "--tl", "2020-01-01", "--tr", "2020-01-31", "--quote", "cholera in Nairobi"]
    assert run(m, *p) == 1                          # default 0.5 > Level 4 ceiling 0.3
    assert run(m, *p, "--confidence", "abc") == 2
    assert run(m, *p, "--confidence", 0.3) == 0
    r = rows(tmp_path / "KEN" / "cholera_presence_ai.csv")[0]
    assert (r["evidence"], r["confidence_weight"]) == ("presence_confirmed_count_unknown", "0.3")
    assert not r["processing_notes"].startswith("[")


def test_pilot_presence_rows_are_tagged(m, tmp_path):
    register(m, iso="NPL")
    assert run(m, "add-presence", "NPL", "--source-index", 1, "--location", "SEAR::NPL::Bagmati",
               "--tl", "2020-01-01", "--tr", "2020-01-31", "--quote", "cholera in Bagmati",
               "--confidence", 0.9) == 0
    r = rows(tmp_path / "NPL" / "cholera_presence_ai.csv")[0]
    assert r["processing_notes"].startswith("[NPL-PILOT] ")
