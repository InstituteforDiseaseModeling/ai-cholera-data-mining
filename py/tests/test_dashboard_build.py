"""The dashboard build's own pieces: the computed coverage figures
(py/coverage_stats.py), the figures' row filter and window stamp
(py/figure_meta.py), the derived-series snapshot (py/derived_outputs.py), the
embedded data (py/update_dashboard_data.py), the Pages allowlist
(py/stage_pages.py) and py/publish.py's branch and pathspec handling.

Everything runs on synthetic files in a temporary directory, except where a
test says it reads the checkout (read only).
"""
import csv
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PY = Path(__file__).resolve().parent.parent
ROOT = PY.parent
sys.path.insert(0, str(PY))

import coverage_stats as cs  # noqa: E402
import derived_outputs  # noqa: E402
import figure_meta  # noqa: E402
import local_only  # noqa: E402
import publish  # noqa: E402
import scope  # noqa: E402
import stage_pages  # noqa: E402
import update_dashboard_data as udd  # noqa: E402

GIT = shutil.which("git")
needs_git = pytest.mark.skipif(GIT is None, reason="git not installed")


def write_csv(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


# ------------------------------------------------------------ coverage_stats --
COV_HEAD = ["country", "iso_code", "total_months", "months_with_data", "percent_coverage", "months_jhu"]


def coverage_files(d, isos, eff, base, total=683):
    """Effective and baseline-only coverage files: eff/base map iso -> (covered, jhu)."""
    for name, cov in ((cs.EFFECTIVE, eff), (cs.BASELINE, base)):
        write_csv(d / name, COV_HEAD,
                  [[iso, iso, total, cov[iso][0], round(cov[iso][0] / total * 100, 1), cov[iso][1]]
                   for iso in isos])


def test_split_tenths_adds_up_and_rounds_half_up():
    for parts, total in (([1, 1, 1], 1000), ([5, 3], 612), ([0, 7], 15), ([2, 2, 2, 1], 1)):
        out = cs.split_tenths(parts, total)
        assert sum(out) == total and all(x >= 0 for x in out)
    assert cs.tenths(1, 3) == 333 and cs.tenths(1, 16) == 63 and cs.pct(899) == "89.9%"


def test_top_countries_include_every_tie_with_competition_ranks():
    rows = [{"iso_code": i, "percent_coverage": p}
            for i, p in zip("ABCDEFGH", (99.9, 99.7, 99.7, 99.7, 99.7, 99.7, 99.7, 98.0))]
    ranked = cs.ranked(rows)
    assert [r for r, _ in ranked] == [1, 2, 2, 2, 2, 2, 2]
    assert [row["iso_code"] for _, row in ranked] == list("ABCDEFG")


def test_live_stats_parts_add_up_to_the_totals(tmp_path):
    isos = scope.mosaic_isos()
    eff = {iso: (600 - k, 0) for k, iso in enumerate(isos)}
    base = {iso: (400 - k, 300 - k) for k, iso in enumerate(isos)}
    coverage_files(tmp_path, isos, eff, base)
    s = cs.live_stats(tmp_path)
    t = lambda k: round(float(s[k].rstrip("%")) * 10)
    assert t("jhu_share") + t("who_share") == t("baseline_coverage")
    assert t("baseline_coverage") + t("ai_only_share") == t("eff_coverage")
    assert t("baseline_coverage") + t("baseline_missing") == 1000


def test_load_refuses_anything_but_the_40(tmp_path):
    isos = scope.mosaic_isos()
    eff = {iso: (10, 0) for iso in isos + ["NPL"]}
    coverage_files(tmp_path, isos + ["NPL"], eff, eff)
    with pytest.raises(cs.StatsError, match="extra"):
        cs.load(tmp_path)
    coverage_files(tmp_path, isos[1:], eff, eff)
    with pytest.raises(cs.StatsError, match="missing"):
        cs.load(tmp_path)


def test_inconsistent_coverage_is_an_error(tmp_path):
    isos = scope.mosaic_isos()
    coverage_files(tmp_path, isos, {i: (10, 0) for i in isos}, {i: (20, 5) for i in isos})
    with pytest.raises(cs.StatsError, match="inconsistent"):
        cs.live_stats(tmp_path)


def test_a_missing_input_is_an_error(tmp_path):
    with pytest.raises(cs.StatsError, match="missing input"):
        cs.live_stats(tmp_path)


# ---------------------------------------------------------------- figure_meta --
@pytest.mark.parametrize("iso, loc, mine", [
    ("ZAF", "AFR::ZAF", True), ("ZAF", "AFR::ZAF::Limpopo", True),
    ("ZAF", "AFR::ZWE", False),                        # the Zimbabwe row in data/ZAF/
    ("ZAF", "AFR::ZAFX", False), ("ZAF", "ZAF", False), ("ZAF", "", False),
    ("SOM", "EMR::SOM::Banaadir", True),               # Somalia's JHU rows
    ("NPL", "SEAR::NPL", True),
])
def test_figures_draw_only_the_countrys_own_rows(iso, loc, mine):
    assert bool(figure_meta.belongs(iso).match(loc)) is mine


def test_figures_record_their_window(tmp_path):
    matplotlib = pytest.importorskip("matplotlib")
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from datetime import date
    fig, ax = plt.subplots(figsize=(2, 1))
    ax.plot([0, 1], [0, 1])
    out = tmp_path / "f.png"
    figure_meta.save_png(fig, out, date(2026, 12, 31), 50)
    plt.close(fig)
    assert figure_meta.window_end(out) == "2026-12-31"
    assert [p.name for p in tmp_path.iterdir()] == ["f.png"]          # no temp file left


def test_the_heatmap_drops_rows_located_in_another_country(tmp_path):
    pytest.importorskip("pandas")
    import generate_coverage_heatmap as h
    p = tmp_path / "cholera_data_jhu.csv"
    write_csv(p, ["Location", "TL", "TR", "sCh", "cCh", "deaths"],
              [["AFR::ZAF", "2008-11-15", "2009-02-01", "12", "", "1"],
               ["AFR::ZWE", "2008-08-01", "2009-01-08", "35931", "", "1778"],
               ["AFR::ZAF::Limpopo", "2010-01-01", "2010-01-31", "3", "", ""],
               ["AFR::ZAF", "2011-01-01", "bad", "3", "", ""]])
    df, other, bad = h.load_layer(p, "ZAF", "JHU")
    assert (other, bad) == (1, 1)
    assert sorted(zip(df["national"], df["y0"], df["y1"])) == [(False, 2010, 2010), (True, 2008, 2009)]


def test_timeline_names_match_the_pages_and_the_allowlists():
    pytest.importorskip("matplotlib")
    import generate_dual_timeline_plots as g
    assert g.file_name("CIV", "Côte d'Ivoire") == "CIV_Côte_d'Ivoire_dual_timeline.png"
    assert g.file_name("CAF", "Central  African\tRepublic") == "CAF_Central_African_Republic_dual_timeline.png"
    want = {f"figures/dashboard/timelines/{g.file_name(i, scope.country_name(i))}" for i in scope.mosaic_isos()}
    assert stage_pages.expand("timelines") == want


# ------------------------------------------------------------ derived_outputs --
def test_a_failed_build_gets_the_last_good_series_back(tmp_path, monkeypatch):
    monkeypatch.setattr(derived_outputs, "ROOT", tmp_path)
    monkeypatch.setattr(derived_outputs.scope, "mosaic_isos", lambda: ["AGO", "KEN"])
    weekly = tmp_path / "data" / "AGO" / "cholera_weekly_AGO.csv"
    summary = tmp_path / "reference" / "subnational" / "province_build_summary.csv"
    secret = tmp_path / "data" / "KEN" / "cholera_adm2_weekly_KEN.csv"     # local-only by name
    for p, text in ((weekly, "old"), (summary, "old"), (secret, "kept")):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    saved = derived_outputs.save(tmp_path / "snap")
    assert saved == ["data/AGO/cholera_weekly_AGO.csv",
                     "reference/subnational/province_build_summary.csv"]
    assert not list((tmp_path / "snap").rglob("*KEN*"))                    # never copied

    weekly.write_text("new")                                                # the failed build
    created = tmp_path / "data" / "AGO" / "cholera_adm1_weekly_AGO.csv"
    created.write_text("new")
    secret.write_text("rebuilt")
    restored, removed = derived_outputs.restore(tmp_path / "snap")
    assert weekly.read_text() == "old" and summary.read_text() == "old"
    assert removed == ["data/AGO/cholera_adm1_weekly_AGO.csv"] and not created.exists()
    assert secret.read_text() == "rebuilt"                                  # never touched


def test_restore_needs_a_complete_copy(tmp_path):
    (tmp_path / "files").mkdir()
    with pytest.raises(RuntimeError, match="no complete saved copy"):
        derived_outputs.restore(tmp_path)


# ---------------------------------------------------------- embedded metadata --
def test_embedded_metadata_has_exactly_the_columns_the_page_reads(tmp_path, monkeypatch):
    monkeypatch.setattr(udd, "ROOT", tmp_path)
    full = ["Index", "Source", "URL", "Description", "Date_Range", "Data_Type", "Status",
            "Reliability_Level", "Validation_Status", "Search_Technique", "Language_Original",
            "Citation_Depth", "Cross_References", "Discovery_Method", "source_database"]
    row = {k: "" for k in full}
    row.update(Index="1", Source="WHO `report`", URL="https://who.int/x",
               Description="two\nlines </script> ${x}", Reliability_Level="Level 1",
               Discovery_Method="Agent 3, batch 2", Status="unused")
    write_csv(tmp_path / "data" / "AGO" / "metadata_ai.csv", full, [[row[k] for k in full]])
    text, n = udd.embedded_metadata("AGO")
    parsed = list(csv.reader(text.splitlines()))
    assert n == 1 and parsed[0] == udd.METADATA_FIELDS
    assert parsed[1][3] == "two lines </script> ${x}" and "unused" not in text
    lit = udd.template_literal(text)
    assert "<" not in lit and "${" not in lit.replace("\\${", "")
    assert all(lit[i - 1] == "\\" for i, c in enumerate(lit) if c == "`")

    write_csv(tmp_path / "data" / "AGO" / "metadata_ai.csv", full[:5], [["1", "a", "b", "c", "d"]])
    with pytest.raises(udd.EmbedError, match="Data_Type"):
        udd.embedded_metadata("AGO")


# ---------------------------------------------------------------- stage_pages --
def test_the_allowlist_comes_from_the_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(stage_pages, "ROOT", tmp_path)
    monkeypatch.setattr(stage_pages, "PAGES", ["dashboard/p.html"])
    page = tmp_path / "dashboard" / "p.html"
    page.parent.mkdir(parents=True)
    page.write_text("""<html><body><img src="../figures/a.png?v=1"><a href="https://x.org/">x</a>
<script>
const embeddedMetadata = {
  'AGO': `Index,Source\n1,"see ../figures/not_a_link.png"`
};
fetch(`../figures/new/${iso}.png`);
const f = '../data/KEN/cholera_adm2_weekly_KEN.csv';
</script></body></html>""")
    (tmp_path / "figures").mkdir()
    (tmp_path / "figures" / "a.png").write_text("png")
    files, problems = stage_pages.required_files()
    assert "figures/a.png" in files and "figures/not_a_link.png" not in files
    assert any("unknown template '../figures/new/${iso}.png'" in p for p in problems)
    assert any(p == "refusing to stage a local-only file: data/KEN/cholera_adm2_weekly_KEN.csv"
               for p in problems)
    with pytest.raises(stage_pages.StageError, match="cannot stage"):
        stage_pages.stage(tmp_path / "out")


def test_links_outside_the_site_are_refused():
    with pytest.raises(stage_pages.StageError, match="outside the site"):
        stage_pages.resolve("dashboard/p.html", "../../secret.txt")
    assert stage_pages.resolve("dashboard/p.html", "mailto:a@b.c") is None
    assert stage_pages.resolve("dashboard/p.html", "./subnational/x.json?v=2") == "dashboard/subnational/x.json"


# -------------------------------------------------------------------- publish --
@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A throwaway checkout with a bare remote, publish.py and local_only.py
    pointed at it, and git without the user's configuration."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    for k in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{k}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{k}_EMAIL", "test@example.invalid")
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    git = lambda *a, cwd=work: subprocess.run([GIT, *a], cwd=cwd, check=True, capture_output=True, text=True)
    git("init", "-q", "--bare", "-b", "main", str(remote), cwd=tmp_path)
    git("init", "-q", "-b", "main", str(work), cwd=tmp_path)
    git("remote", "add", "origin", str(remote))
    (work / "reference").mkdir()
    (work / ".gitignore").write_text("reference/.git_publish.lock\n")
    (work / "data" / "AGO").mkdir(parents=True)
    (work / "data" / "AGO" / "cholera_data_ai.csv").write_text("a\n")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("push", "-q", "origin", "main")
    monkeypatch.setattr(publish, "ROOT", work)
    monkeypatch.setattr(publish, "LOCK", work / "reference" / ".git_publish.lock")
    monkeypatch.setattr(local_only, "ROOT", work)
    return work, git


@needs_git
def test_publish_refuses_to_push_from_another_branch(repo):
    work, git = repo
    git("checkout", "-q", "-b", "feature")
    (work / "data" / "AGO" / "cholera_data_ai.csv").write_text("b\n")
    head = git("rev-parse", "HEAD").stdout
    result = publish.publish(["data/"], "m")
    assert result.startswith("not committed: on branch 'feature'") and not publish.succeeded(result)
    assert git("rev-parse", "HEAD").stdout == head
    assert publish.publish(["data/"], "m", push=False) == "committed (not pushed)"


@needs_git
def test_publish_leaves_excluded_files_out(repo):
    work, git = repo
    (work / "data" / "AGO" / "cholera_data_ai.csv").write_text("b\n")
    (work / "data" / "AGO" / "cholera_weekly_AGO.csv").write_text("w\n")
    result = publish.publish(["data/", ":(exclude,glob)data/*/cholera_weekly_*.csv"], "m")
    assert result == "pushed" and publish.succeeded(result)
    pushed = git("ls-tree", "-r", "--name-only", "origin/main").stdout.split()
    assert sorted(pushed) == [".gitignore", "data/AGO/cholera_data_ai.csv"]
    assert "?? data/AGO/cholera_weekly_AGO.csv" in git("status", "--porcelain").stdout


@needs_git
def test_publish_exit_status(repo, monkeypatch, capsys):
    work, git = repo
    git("checkout", "-q", "-b", "feature")
    (work / "data" / "AGO" / "cholera_data_ai.csv").write_text("c\n")
    monkeypatch.setattr(sys, "argv", ["publish.py", "-m", "m", "data/"])
    assert publish.main() == 1 and "not committed" in capsys.readouterr().out
    git("checkout", "-q", "main")
    assert publish.main() == 0 and capsys.readouterr().out.strip() == "pushed"


def test_stamping_help_writes_nothing():
    page = ROOT / "dashboard" / "dashboard.html"
    before = page.stat().st_mtime_ns if page.exists() else None
    r = subprocess.run([sys.executable, str(PY / "stamp_figure_versions.py"), "--help"],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "--check" in r.stdout
    assert (page.stat().st_mtime_ns if page.exists() else None) == before
