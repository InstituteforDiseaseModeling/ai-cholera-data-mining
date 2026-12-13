"""Local-only data (Kenya's line-list district series): the rules in
py/local_only.py, and every guard agreeing with them - the .gitignore block,
the git hooks (with and without python3), py/publish.py, the validator's check
and the command line - and the content checks: re-encoded, partial and
compressed copies, the persistent fingerprint store, and failing closed.

The git tests run in throwaway repositories under pytest's tmp_path, with
synthetic files only, and with git's global and system configuration shut out.
"""
import bz2
import gzip
import io
import lzma
import os
import random
import shutil
import stat
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

PY = Path(__file__).resolve().parent.parent
ROOT = PY.parent
sys.path.insert(0, str(PY))

import local_only as lo  # noqa: E402

GIT = shutil.which("git")
GREP = shutil.which("grep")          # what the hooks use: the system grep, not a shell function
needs_git = pytest.mark.skipif(GIT is None, reason="git not installed")

BLOCKED = [
    "data/KEN/cholera_adm2_weekly_KEN.csv",
    "data/KEN/cholera_adm2_reconciliation_KEN.csv",
    "data/KEN/cholera_adm2_summary_KEN.csv",
    "data/KEN/cholera_adm2_unallocated_KEN.csv",
    "data/KEN/prior_run_x/cholera_adm2_weekly_KEN.csv",          # any depth
    "data/KEN/old_cholera_adm2_weekly_KEN.csv",                  # renamed copies
    "backup/cholera_adm2_weekly_KEN.csv",
    "backup/cholera_adm2_weekly_KEN_20261211.csv",
    "figures/district/countries/district_series_KEN.png",
    "figures/district/countries/old/district_series_KEN.png",
    "figures/district/countries/old_district_series_KEN.png",
    "figures/district/countries/KEN.png",                        # marker in a folder
    "exports/KEN/District Totals.xlsx",                          # country in a folder
    "dashboard/subnational/KEN_adm2.json",
    "dashboard/subnational/KEN_adm2.json.tmp",
    "dashboard/subnational/ken-admin-2.json",
    "dashboard/subnational/KEN_adm3.json",
    "reference/subnational/local/adm2_aliases_KEN.csv",
    "reference/subnational/local/notes.txt",                     # anything in the local folder
    "scratch/adm2_aliases_KEN.csv",
    "kenya_subcounty.csv",
    "Kenya/sub-county weekly.csv",
    "data/KEN/sub_county_weekly.csv",
    "x/ken_line_list.csv",
    "data/KEN/linelist_summary.csv",
    "tmp/data-kenya-cholera-weekly-subcounties.csv",             # the line list's own names
    "MOSAIC-Kenya/weekly.csv",
    # lower levels and other sub-national units
    "data/KEN/cholera_ward_weekly.csv",
    "data/KEN/KEN_wards.csv",
    "data/KEN/ward/weekly.csv",
    "figures/KEN_ward_map.png",
    "figures/maps/ward_2024_KEN.png",
    "dashboard/subnational/KEN_ward.json",
    "reference/subnational/KEN_health_facilities.csv",
    "data/KEN/cholera_health_facility_weekly.csv",
    "data/KEN/cholera_constituency_weekly.csv",
    "data/KEN/ken_sublocation_cases.csv",
    "reference/subnational/kenya_sub-locations.csv",
    "data/KEN/village_cases.csv",
]
SHARED = [
    "data/KEN/cholera_weekly_KEN.csv",
    "data/KEN/cholera_adm1_weekly_KEN.csv",
    "data/KEN/cholera_adm1_unallocated_KEN.csv",
    "data/KEN/cholera_data_ai.csv",
    "data/KEN/metadata_ai.csv",
    "dashboard/subnational/KEN_adm1.json",
    "dashboard/subnational/index.json",
    "figures/province/countries/province_series_KEN.png",
    "data/MOZ/cholera_adm2_weekly_MOZ.csv",
    "dashboard/subnational/MOZ_adm2.json",
    "figures/district/countries/district_series_MOZ.png",
    "figures/district/district_coverage_overview.png",
    "reference/subnational/adm2_units.csv",
    "reference/subnational/localities.csv",                      # not the local folder
    "dashboard/subnational/BKEN_adm2.json",                      # "ken" inside a word
    "docs/token_district_notes.md",
    "py/broken_adm2.py",
    "py/build_district_weekly.py",
    "docs/technical/district-weekly-series-scope.md",
    # "ward" inside another word is not a marker
    "data/KEN/cholera_forward_fill_KEN.csv",
    "data/KEN/rewards_summary.csv",
    "figures/KEN_towards_2030.png",
    "data/KEN/wardrobe.csv",
    "data/KEN/county_weekly_KEN.csv",                            # county = adm1: public
    "data/MOZ/cholera_ward_weekly_MOZ.csv",                      # another country's wards
]


# ------------------------------------------------------------------ name rules --
def test_rules_block_local_only_paths_and_nothing_shared():
    assert lo.local_only(BLOCKED) == BLOCKED
    assert lo.local_only(SHARED) == []


@pytest.mark.parametrize("case", [str.upper, str.lower, str.swapcase])
def test_rules_ignore_case(case):
    assert lo.local_only([case(p) for p in BLOCKED]) == [case(p) for p in BLOCKED]
    assert lo.local_only([case(p) for p in SHARED]) == []


def test_rules_take_windows_separators():
    win = [p.replace("/", "\\") for p in BLOCKED]
    assert lo.local_only(win) == win


def test_rules_err_on_the_side_of_blocking():
    # A word that starts with the code is read as the country: kept local, not shared.
    assert lo.local_only(["kennel_district.csv"]) == ["kennel_district.csv"]


def test_country_tokens():
    assert lo.tokens() == ["ken"]                       # "kenya" starts with "ken"
    with pytest.raises(ValueError):
        lo.tokens({"KEN", "C-I"})


def test_builders_use_the_same_set():
    import build_district_weekly as bdw
    import export_subnational_dashboard as esd
    assert bdw.LOCAL_ONLY is lo.LOCAL_ONLY and esd.LOCAL_ONLY is lo.LOCAL_ONLY
    assert lo.isos() == ["KEN"]


COUNTRIES = ["KEN", "ken", "Kenya", "KENYA", "kenyan", "bken", "token", "2ken", "Ken2"]
MARKER_SAMPLES = [
    "adm2", "ADM-3", "admin_2", "Admin 4", "adm 9", "adm1", "admin1", "adm10",
    "District", "districts", "sub-county", "SubCounty", "Sub_Counties", "sub county",
    "subcount", "line list", "Line-List", "linelist", "lines", "province", "county",
    "ward", "Wards", "WARD2", "forward", "awarded", "wardrobe", "wardship", "toward",
    "Health_Facility", "facilities", "facilitate", "constituency", "Constituencies",
    "sub-location", "SubLocations", "location", "village", "villagers", "vill",
]
LAYOUTS = ["{c}_{m}.csv", "x_{c}_{m}.csv", "x{c}_{m}.csv", "{m}_{c}.csv", "{m}-{c}.png",
           "{m}{c}.csv", "{c}/{m}.csv", "{c}x/{m}.csv", "a/{m}/b/{c}.png", "a/{m}/b/x{c}.png",
           "{m}/x_{c}", "a/{c}/b/{m}/c.txt", "{c}.{m}", "{m}.{c}", "{c}_{m}/f.csv", "{m}_{c}/f.csv",
           "{c}{m}.csv", "{c}_x{m}.csv", "x{m}_{c}.csv", "{m}x_{c}.csv", "{m}s-{c}", "{m}2{c}",
           "_{m}_/{c}", "{c}/_{m}", "{c}/x{m}/y"]


def sample_paths(countries=COUNTRIES):
    """A broad set of names around the rules' edges, matched and not."""
    out = {lay.format(c=c, m=m) for c in countries for m in MARKER_SAMPLES for lay in LAYOUTS}
    out |= {
        "reference/subnational/local", "reference/subnational/local/notes.txt",
        "Reference/Subnational/Local/x.csv", "x/reference/subnational/local/y.csv",
        "reference/subnational/localities.csv", "reference/subnational/locals/y.csv",
        "MOSAIC-Kenya/weekly.csv", "mosaic_kenya.csv", "mosaickenya.csv", "Data Kenya Cholera.xlsx",
        "data-kenya-cholera-weekly-subcounties.csv", "datakenyacholera.csv",
        *BLOCKED, *SHARED,
    }
    return sorted(out)


def test_sample_exercises_both_outcomes():
    hits = lo.local_only(sample_paths())
    assert 0.2 < len(hits) / len(sample_paths()) < 0.8


def _check_ignored(tmp_path, block, paths, ignorecase):
    g = tmp_path / f"g-{ignorecase}"
    git("init", "-q", str(g), cwd=tmp_path)
    (g / ".gitignore").write_text(block)
    r = git("-c", f"core.ignorecase={ignorecase}", "check-ignore", "--no-index", "--stdin", "-z",
            cwd=g, input="\0".join(paths) + "\0", ok=(0, 1))
    return {p for p in r.stdout.split("\0") if p}


@needs_git
@pytest.mark.parametrize("ignorecase", ["false", "true"])
def test_gitignore_globs_match_the_rule_exactly(tmp_path, isolated_git, ignorecase):
    paths = sample_paths()
    ignored = _check_ignored(tmp_path, lo.gitignore_block(), paths, ignorecase)
    want = set(lo.local_only(paths))
    assert sorted(want - ignored) == [], "matched by the rule but not ignored"
    assert sorted(ignored - want) == [], "ignored but not matched by the rule"


@pytest.mark.skipif(GREP is None, reason="grep not installed")
def test_hooks_fallback_pattern_matches_the_rule_exactly():
    paths = sample_paths()
    r = subprocess.run([GREP, "-iE", "--", lo.ere()], input="\n".join(paths) + "\n",
                       capture_output=True, text=True)
    assert r.returncode in (0, 1), r.stderr
    got = set(r.stdout.splitlines())
    want = set(lo.local_only(paths))
    assert sorted(got ^ want) == []


@needs_git
@pytest.mark.skipif(GREP is None, reason="grep not installed")
def test_three_forms_agree_for_other_country_tokens(tmp_path, isolated_git):
    # A token that ends in a digit takes a different branch for word markers.
    countries = {"KEN", "XY2"}
    paths = sample_paths(COUNTRIES + ["XY2", "xy2", "axy2", "xy2a", "xy22"])
    want = set(lo.local_only(paths, countries))
    assert any("xy2ward" in p.lower() for p in want)
    ignored = _check_ignored(tmp_path, lo.gitignore_block(countries), paths, "false")
    assert sorted(want ^ ignored) == []
    r = subprocess.run([GREP, "-iE", "--", lo.ere(countries)], input="\n".join(paths) + "\n",
                       capture_output=True, text=True)
    assert sorted(set(r.stdout.splitlines()) ^ want) == []


@pytest.mark.parametrize("hook", lo.HOOKS)
def test_hooks_carry_the_generated_pattern(hook):
    src = lo.HOOK_SRC / hook
    text = src.read_text()
    assert f"rules='{lo.ere()}'" in text
    assert "'" not in lo.ere()                          # safe inside the single quotes
    assert os.access(src, os.X_OK)


# ------------------------------------------------------------- this checkout --
def _git_checkout():
    return GIT is not None and subprocess.run(
        [GIT, "rev-parse"], cwd=ROOT, capture_output=True).returncode == 0


@pytest.mark.skipif(not _git_checkout(), reason="not a git checkout")
def test_gitignore_block_is_current():
    assert lo.gitignore_current() == lo.gitignore_block()


@pytest.mark.skipif(not _git_checkout(), reason="not a git checkout")
def test_this_checkout_ignores_every_blocked_path():
    r = subprocess.run([GIT, "check-ignore", "--no-index", "--stdin", "-z"], cwd=ROOT,
                       input="\0".join(BLOCKED) + "\0", capture_output=True, text=True)
    assert r.returncode in (0, 1), r.stderr
    assert sorted(set(BLOCKED) - set(r.stdout.split("\0"))) == []


@pytest.mark.skipif(not _git_checkout(), reason="not a git checkout")
def test_no_local_only_file_is_tracked():
    assert lo.tracked() == []
    names = subprocess.run([GIT, "ls-files", "-z"], cwd=ROOT, capture_output=True,
                           text=True, check=True).stdout.split("\0")
    assert lo.local_only([n for n in names if n]) == []


# ------------------------------------------------------- throwaway repositories --
def git(*args, cwd, input=None, ok=(0,), env=None):
    r = subprocess.run([GIT, *args], cwd=cwd, input=input, capture_output=True, text=True, env=env)
    if r.returncode not in ok:
        raise AssertionError(f"git {' '.join(args)} exited {r.returncode}: {r.stderr.strip()}")
    return r


@pytest.fixture
def isolated_git(tmp_path, monkeypatch):
    """git without the user's global or system configuration (no global hooks
    folder, no signing), and a fixed test identity."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "XDG_CONFIG_HOME",
              "GIT_COMMON_DIR"):
        monkeypatch.delenv(k, raising=False)
    for k in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{k}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{k}_EMAIL", "test@example.invalid")


SECRET = "data/KEN/cholera_adm2_weekly_KEN.csv"
HEADER = "iso_code,adm2_name,week_start,sCh"


def plant(work, rel=SECRET, rows=200):
    """A synthetic stand-in for a local-only file (made-up units and counts)."""
    body = HEADER + "\n" + "".join(
        f"KEN,Unit {i},2024-01-{1 + i % 28:02d},{i % 7}\n" for i in range(rows))
    p = work / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body)
    return body


@pytest.fixture
def repo(tmp_path, isolated_git, monkeypatch):
    """A checkout with the guards' files, a bare remote and one shared commit
    pushed; py/local_only.py (the module under test) pointed at it."""
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    git("init", "-q", "--bare", "-b", "main", str(remote), cwd=tmp_path)
    git("init", "-q", "-b", "main", str(work), cwd=tmp_path)
    git("remote", "add", "origin", str(remote), cwd=work)
    (work / "py" / "hooks").mkdir(parents=True)
    for f in ("local_only.py", "publish.py"):
        shutil.copy2(PY / f, work / "py" / f)
    for h in lo.HOOKS:
        shutil.copy2(lo.HOOK_SRC / h, work / "py" / "hooks" / h)
    (work / "reference").mkdir()
    monkeypatch.setattr(lo, "ROOT", work)
    monkeypatch.setattr(lo, "GITIGNORE", work / ".gitignore")
    monkeypatch.setattr(lo, "HOOK_SRC", work / "py" / "hooks")
    lo.REASONS.clear()
    assert lo.write_gitignore() is True and lo.write_gitignore() is False
    (work / ".gitignore").write_text((work / ".gitignore").read_text() + "reference/.git_publish.lock\n")
    shared = work / "data" / "MOZ" / "cholera_adm2_weekly_MOZ.csv"
    shared.parent.mkdir(parents=True)
    shared.write_text("iso_code,adm2_name,sCh\nMOZ,Unit,1\n")
    git("add", "-A", cwd=work)
    git("commit", "-q", "-m", "shared", cwd=work)
    git("push", "-q", "origin", "main", cwd=work)
    return work


def head(work, ref="HEAD"):
    return git("rev-parse", ref, cwd=work).stdout.strip()


def remote_tip(work):
    return git("ls-remote", "origin", "refs/heads/main", cwd=work).stdout.split()[0]


@needs_git
def test_gitignore_keeps_local_only_files_out_of_git_add(repo):
    plant(repo)
    git("add", "-A", cwd=repo)
    assert lo.on_disk() == [SECRET]
    assert lo.staged() == []


@needs_git
def test_staged_catches_forced_adds_copies_and_renames(repo, monkeypatch):
    body = plant(repo)
    git("add", "-f", SECRET, cwd=repo)
    assert lo.staged() == [SECRET]
    git("reset", "-q", cwd=repo)
    (repo / "notes").mkdir()
    (repo / "notes" / "plot.csv").write_text(body)           # same bytes, innocent name
    git("add", "notes/plot.csv", cwd=repo)
    assert lo.staged() == ["notes/plot.csv"]
    git("reset", "-q", cwd=repo)
    (repo / "notes" / "plot.csv").unlink()
    # a tracked local-only file renamed to an innocent name: caught by its old
    # name, even with rename detection turned off in the configuration
    git("add", "-f", SECRET, cwd=repo)
    git("commit", "-q", "--no-verify", "-m", "sneaky", cwd=repo)
    git("mv", SECRET, "notes/moved.csv", cwd=repo)
    (repo / "notes" / "moved.csv").write_text(body + "KEN,Unit x,2024-02-01,1\n")   # no longer a copy
    git("add", "notes/moved.csv", cwd=repo)
    git("config", "diff.renames", "false", cwd=repo)
    assert lo.on_disk() == []
    assert lo.staged() == ["notes/moved.csv"]


@needs_git
def test_small_files_are_not_fingerprinted(repo):
    body = plant(repo, rows=3)                               # a near-empty file, under 1 KB
    assert len(body.encode()) < lo.MIN_FINGERPRINT_BYTES
    (repo / "notes").mkdir()
    (repo / "notes" / "x.csv").write_text(body)
    git("add", "notes/x.csv", cwd=repo)
    assert lo.staged() == []


@needs_git
def test_fingerprints_accumulate_and_are_never_dropped(repo):
    assert lo.fingerprints() == frozenset()
    assert not lo.store_path().exists()                      # nothing to keep: nothing written
    body = plant(repo)
    first = lo.fingerprints()
    assert len(first) == 1
    (repo / SECRET).write_text(body + "KEN,Unit z,2024-03-01,2\n")
    second = lo.fingerprints()
    assert first < second and len(second) == 2               # the new version is added, the old kept
    (repo / SECRET).unlink()
    assert lo.fingerprints() == second                       # gone from disk, still known


@needs_git
def test_tracked_unpushed_and_pre_push(repo):
    plant(repo)
    base = head(repo)
    git("add", "-f", SECRET, cwd=repo)
    git("commit", "-q", "--no-verify", "-m", "sneaky", cwd=repo)
    tip = head(repo)
    assert lo.tracked() == [SECRET]
    assert lo.unpushed() == [SECRET]
    z = "0" * 40
    assert lo.pre_push([f"refs/heads/main {tip} refs/heads/main {base}"]) == [SECRET]
    assert lo.pre_push([f"refs/heads/new {tip} refs/heads/new {z}"]) == [SECRET]       # new branch
    assert lo.pre_push([f"refs/heads/main {tip} refs/heads/main {'1' * 40}"]) == [SECRET]  # unknown tip
    assert lo.pre_push([f"(delete) {z} refs/heads/old {base}"]) == []                  # a deletion
    assert lo.pre_push(["garbage", ""]) == []
    git("reset", "-q", "--hard", base, cwd=repo)
    assert lo.tracked() == [] and lo.unpushed() == []


@needs_git
def test_hooks_status_and_install(repo):
    assert sorted(lo.hooks_status()) == ["pre-commit hook not installed", "pre-push hook not installed"]
    lo.install_hooks()
    assert lo.hooks_status() == []
    hd = lo.hooks_dir()
    (hd / "pre-commit").write_text("#!/bin/sh\nexit 0\n")
    assert lo.hooks_status() == ["pre-commit hook differs from py/hooks/pre-commit"]
    lo.install_hooks()
    backups = list(hd.glob("pre-commit.bak-*"))
    assert len(backups) == 1 and backups[0].read_text() == "#!/bin/sh\nexit 0\n"
    assert lo.hooks_status() == []
    (hd / "pre-push").chmod(0o644)
    assert lo.hooks_status() == ["pre-push hook is not executable"]


@needs_git
def test_hooks_older_than_py_hooks_are_reported(repo):
    lo.install_hooks()
    assert lo.hooks_status() == []
    for name in lo.HOOKS:                                    # py/hooks/ moves on (a merge, a pull)
        src = repo / "py" / "hooks" / name
        src.write_text(src.read_text() + "# a newer version\n")
    assert sorted(lo.hooks_status()) == ["pre-commit hook differs from py/hooks/pre-commit",
                                         "pre-push hook differs from py/hooks/pre-push"]
    r = subprocess.run([sys.executable, str(repo / "py" / "local_only.py"), "--hooks-status"],
                       cwd=repo, capture_output=True, text=True)
    assert r.returncode == 1 and "pre-commit hook differs" in r.stdout
    # the stale hook still guards, and says it is stale
    (repo / "data" / "MOZ" / "cholera_adm2_weekly_MOZ.csv").write_text("iso_code,adm2_name,sCh\nMOZ,Unit,9\n")
    r = git("commit", "-q", "-am", "shared change", cwd=repo)
    assert "this hook differs from py/hooks/pre-commit" in r.stderr


@needs_git
def test_hooks_refuse_local_only_commits_and_pushes(repo):
    lo.install_hooks()
    body = plant(repo)
    git("add", "-f", SECRET, cwd=repo)
    r = git("commit", "-m", "x", cwd=repo, ok=(1,))
    assert "refusing to commit local-only files" in r.stderr and SECRET in r.stderr
    git("reset", "-q", cwd=repo)
    (repo / "notes").mkdir()
    (repo / "notes" / "plot.csv").write_text(body)
    git("add", "notes/plot.csv", cwd=repo)
    r = git("commit", "-m", "x", cwd=repo, ok=(1,))
    assert "notes/plot.csv" in r.stderr                        # caught by content
    git("reset", "-q", cwd=repo)
    (repo / "notes" / "plot.csv").unlink()
    # past the pre-commit hook with --no-verify: the pre-push hook stops it
    base = remote_tip(repo)
    git("add", "-f", SECRET, cwd=repo)
    git("commit", "-q", "--no-verify", "-m", "sneaky", cwd=repo)
    r = git("push", "origin", "main", cwd=repo, ok=(1,))
    assert "refusing to push" in r.stderr and SECRET in r.stderr
    r = git("push", "origin", "main:refs/heads/other", cwd=repo, ok=(1,))     # nor to a new branch
    assert SECRET in r.stderr
    assert remote_tip(repo) == base
    # without it, a shared change goes through both hooks
    git("reset", "-q", "--hard", "HEAD~1", cwd=repo)
    (repo / "data" / "MOZ" / "cholera_adm2_weekly_MOZ.csv").write_text("iso_code,adm2_name,sCh\nMOZ,Unit,2\n")
    git("commit", "-q", "-am", "shared change", cwd=repo)
    git("push", "-q", "origin", "main", cwd=repo)
    assert remote_tip(repo) == head(repo)


def _bin_without(tmp_path, missing):
    """A PATH folder with the tools the hooks call, less `missing`."""
    b = tmp_path / f"bin-no-{'-'.join(missing)}"
    b.mkdir()
    for tool in ("git", "grep", "sed", "sort", "tr", "cat", "python3"):
        if tool not in missing and shutil.which(tool):
            os.symlink(shutil.which(tool), b / tool)
    return str(b)


@needs_git
def test_hook_fallbacks_without_python(repo, tmp_path):
    lo.install_hooks()
    hd = lo.hooks_dir()
    env = dict(os.environ, PATH=_bin_without(tmp_path, ["python3"]))
    body = plant(repo)

    def hook(name, stdin=""):
        return subprocess.run(["/bin/sh", str(hd / name)], cwd=repo, input=stdin, env=env,
                              capture_output=True, text=True)

    git("add", "-f", SECRET, cwd=repo)
    r = hook("pre-commit")
    assert r.returncode == 1 and SECRET in r.stderr
    git("reset", "-q", cwd=repo)
    (repo / "notes").mkdir()
    (repo / "notes" / "plot.csv").write_text(body)
    git("add", "notes/plot.csv", cwd=repo)
    # Without python3 the hooks go by name only, so a copy under another name
    # passes here; py/publish.py and the hooks with python3 catch it by content.
    assert hook("pre-commit").returncode == 0
    git("reset", "-q", cwd=repo)
    (repo / "notes" / "plot.csv").unlink()
    (repo / "data" / "KEN" / "x").mkdir()
    (repo / "data" / "KEN" / "x" / "cholera_ward_weekly.csv").write_text("a\n")   # the new markers too
    git("add", "-f", "data/KEN/x/cholera_ward_weekly.csv", cwd=repo)
    r = hook("pre-commit")
    assert r.returncode == 1 and "data/KEN/x/cholera_ward_weekly.csv" in r.stderr
    git("reset", "-q", cwd=repo)

    base = head(repo)
    git("add", "-f", SECRET, cwd=repo)
    git("commit", "-q", "--no-verify", "-m", "sneaky", cwd=repo)
    git("mv", SECRET, "notes/moved.csv", cwd=repo)
    r = hook("pre-commit")                          # a rename shows its old name
    assert r.returncode == 1 and SECRET in r.stderr
    git("commit", "-q", "--no-verify", "-m", "renamed", cwd=repo)
    tip, z = head(repo), "0" * 40
    for line in (f"refs/heads/main {tip} refs/heads/main {base}",
                 f"refs/heads/new {tip} refs/heads/new {z}",
                 f"refs/heads/main {tip} refs/heads/main {'1' * 40}"):
        r = hook("pre-push", line + "\n")
        assert r.returncode == 1 and SECRET in r.stderr, line
    assert hook("pre-push", f"(delete) {z} refs/heads/old {base}\n").returncode == 0
    git("reset", "-q", "--hard", base, cwd=repo)
    (repo / "data" / "MOZ" / "x.csv").write_text("a\n")
    git("add", "data/MOZ/x.csv", cwd=repo)
    git("commit", "-q", "--no-verify", "-m", "shared", cwd=repo)
    assert hook("pre-push", f"refs/heads/main {head(repo)} refs/heads/main {base}\n").returncode == 0


@needs_git
def test_hooks_refuse_when_a_tool_is_missing(repo, tmp_path):
    lo.install_hooks()
    hd = lo.hooks_dir()
    env = dict(os.environ, PATH=_bin_without(tmp_path, ["python3", "grep"]))
    for name in lo.HOOKS:
        r = subprocess.run(["/bin/sh", str(hd / name)], cwd=repo, input="", env=env,
                           capture_output=True, text=True)
        assert r.returncode == 1 and "grep not found" in r.stderr, name


@needs_git
def test_hooks_refuse_when_the_check_cannot_run(repo):
    lo.install_hooks()
    (repo / "py" / "local_only.py").write_text("import sys\nsys.exit(3)\n")
    plant(repo, "data/MOZ/big.csv")
    git("add", "data/MOZ/big.csv", cwd=repo)
    r = git("commit", "-m", "x", cwd=repo, ok=(1,))
    assert "could not check" in r.stderr
    git("commit", "-q", "--no-verify", "-m", "x", cwd=repo)
    r = git("push", "origin", "main", cwd=repo, ok=(1,))
    assert "could not check" in r.stderr


# -------------------------------------------------------------- content checks --
def staged_with(repo, rel, data):
    """lo.staged() with data (bytes or text) staged at rel; unstaged and removed after."""
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode()
    p.write_bytes(data)
    git("add", "--", rel, cwd=repo)
    try:
        return lo.staged()
    finally:
        git("reset", "-q", cwd=repo)
        p.unlink()


def reason(rel):
    return lo.REASONS.get(rel, "")


@needs_git
@pytest.mark.parametrize("variant", ["crlf", "cr", "bom", "utf16", "trailing_space", "no_final_newline"])
def test_reencoded_copies_are_refused(repo, variant):
    body = plant(repo)
    data = {
        "crlf": body.replace("\n", "\r\n").encode(),
        "cr": body.replace("\n", "\r").encode(),
        "bom": b"\xef\xbb\xbf" + body.encode(),
        "utf16": body.encode("utf-16"),
        "trailing_space": "".join(ln + " \t\n" for ln in body.splitlines()).encode() + b"\n\n \n",
        "no_final_newline": body.rstrip("\n").encode(),
    }[variant]
    assert data != body.encode()
    rel = f"notes/{variant}.csv"
    assert staged_with(repo, rel, data) == [rel]
    assert "same text as a local-only file" in reason(rel)


@needs_git
def test_partial_copies_are_refused(repo):
    body = plant(repo)
    lines = body.splitlines()
    rows = lines[1:]
    cases = {
        "notes/one_row_dropped.csv": lines[:-1],
        "notes/first_row_dropped.csv": [lines[0]] + rows[1:],
        "notes/no_header.csv": rows,
        "notes/filtered.csv": [lines[0]] + [r for r in rows if ",Unit 1" in r],        # 111 rows
        "notes/reordered_half.csv": [lines[0]] + rows[::-2],
        "notes/crlf_subset.csv": [ln + "\r" for ln in [lines[0]] + rows[:40]],
        "notes/with_extra_rows.csv": [lines[0]] + rows[:120] + [f"KEN,Other {i},2024-05-01,1" for i in range(25)],
    }
    for rel, ls in cases.items():
        assert staged_with(repo, rel, "\n".join(ls) + "\n") == [rel], rel
        assert "partial copy" in reason(rel), rel


@needs_git
def test_partial_copy_thresholds(repo):
    body = plant(repo, rows=400)
    rows = body.splitlines()[1:]
    other = [f"MOZ,Distrito {i},2024-01-{1 + i % 28:02d},{i % 5}" for i in range(5000)]
    # too few local-only lines to tell
    assert staged_with(repo, "notes/few.csv", "\n".join([HEADER] + rows[:lo.PARTIAL_MIN_LINES - 1]) + "\n") == []
    # 30 local-only lines among 100 others: under the share, under the count
    assert staged_with(repo, "notes/mixed.csv", "\n".join([HEADER] + rows[:30] + other[:100]) + "\n") == []
    # a large multi-country file carrying 250 local-only rows: refused by their number
    big = "\n".join([HEADER] + other[:2500] + rows[:250] + other[2500:]) + "\n"
    assert staged_with(repo, "notes/all_countries.csv", big) == ["notes/all_countries.csv"]
    assert "250 of its" in reason("notes/all_countries.csv")
    # short lines are never counted
    short = "\n".join(["a,b"] + [f"K{i},{i % 3}" for i in range(300)]) + "\n"
    plant(repo, "data/KEN/short_adm2.csv", rows=0)
    (repo / "data" / "KEN" / "short_adm2.csv").write_text(short)
    assert staged_with(repo, "notes/short.csv", "\n".join(short.splitlines()[:-1]) + "\n") == []


def _sub_county_series():
    """A synthetic sub-county weekly series (as build_district_weekly writes it)
    and the county series built from the same counts (as build_province_weekly
    writes it): same weeks and totals, different rows."""
    adm2_head = ("iso_code,adm1_name,adm2_name,adm2_code,year,iso_week,week_start,week_end,sCh,deaths,"
                 "source,confidence_weight,disaggregation_method,evidence,template,source_span_days")
    adm1_head = ("iso_code,adm1_name,adm1_code,year,iso_week,week_start,week_end,sCh,deaths,source,"
                 "confidence_weight,disaggregation_method,evidence,template,source_span_days")
    adm2, adm1 = [adm2_head], [adm1_head]
    for c in range(8):
        for w in range(1, 41):
            tot = 0
            for s in range(5):
                n = (c * 7 + s * 3 + w) % 9
                tot += n
                adm2.append(f"KEN,County {c},Sub-County {c}-{s},KE{c:02d}{s:02d},2024,{w},2024-W{w},2024-W{w},"
                            f"{n},0,linelist,0.9,observed,direct,own,7")
            adm1.append(f"KEN,County {c},KE{c:02d},2024,{w},2024-W{w},2024-W{w},{tot},0,linelist,0.9,"
                        f"observed,direct,own,7")
    return "\n".join(adm2) + "\n", "\n".join(adm1) + "\n"


@needs_git
def test_public_county_level_and_ordinary_files_pass(repo):
    adm2, adm1 = _sub_county_series()
    plant(repo)
    (repo / SECRET).write_text(adm2)
    random.seed(7)
    ordinary = {
        "data/KEN/cholera_adm1_weekly_KEN.csv": adm1,                       # county level: public
        "data/MOZ/cholera_adm2_weekly_MOZ.csv": adm2.replace("KEN,", "MOZ,").replace("County", "Provincia"),
        "data/KEN/cholera_weekly_KEN.csv": "iso,week,sCh\n" + "".join(
            f"KEN,2024-W{w},{w % 11}\n" for w in range(1, 53)),
        "docs/notes.md": "# Notes\n" + "This is ordinary prose about sub-county reporting.\n" * 50,
        "figures/x.png": b"\x89PNG\r\n\x1a\n" + os.urandom(4000),
        "data/blob.bin": os.urandom(30000),
    }
    for rel, data in ordinary.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
    git("add", "--", *ordinary, cwd=repo)
    assert lo.staged() == []


@needs_git
def test_lines_already_public_do_not_count(repo):
    # A local-only file shares rows with a committed public file (say, national
    # totals in both). Those rows are public: files built from them pass.
    shared_rows = [f"KEN,national,2024-01-{1 + i % 28:02d},week {i},{i % 13}" for i in range(60)]
    own_rows = [f"KEN,Ward {i},2024-02-{1 + i % 28:02d},week {i},{i % 5}" for i in range(140)]
    (repo / "data" / "KEN").mkdir(parents=True)
    public = repo / "data" / "KEN" / "cholera_weekly_KEN.csv"
    public.write_text("\n".join(["iso,level,week_start,label,sCh"] + shared_rows) + "\n")
    git("add", "data/KEN/cholera_weekly_KEN.csv", cwd=repo)
    assert lo.staged() == []
    git("commit", "-q", "-m", "national series", cwd=repo)
    (repo / SECRET).write_text("\n".join([HEADER] + shared_rows + own_rows) + "\n")
    # a new file of public rows (and a few new ones)
    new = "\n".join(["h"] + shared_rows[5:] + [f"KEN,national,2024-03-0{i},new,{i}" for i in range(1, 4)]) + "\n"
    assert staged_with(repo, "notes/national_copy.csv", new) == []
    # the public file itself, updated with new weeks
    public.write_text(public.read_text() + "KEN,national,2024-03-01,week 61,4\n")
    git("add", "data/KEN/cholera_weekly_KEN.csv", cwd=repo)
    assert lo.staged() == []
    # ...but local-only rows pasted into it are refused: what is new in it is theirs
    public.write_text(public.read_text() + "\n".join(own_rows[:30]) + "\n")
    git("add", "data/KEN/cholera_weekly_KEN.csv", cwd=repo)
    assert lo.staged() == ["data/KEN/cholera_weekly_KEN.csv"]
    assert "30 of its 31 distinct data lines" in reason("data/KEN/cholera_weekly_KEN.csv")


@needs_git
def test_public_lines_are_read_once_per_file(repo, monkeypatch):
    # Finding which local-only lines are public reads every committed file, but
    # each only once: what it holds is kept by blob id beside the store.
    shared_rows = [f"KEN,national,2024-01-{1 + i % 28:02d},week {i},{i % 13}" for i in range(60)]
    (repo / "data" / "KEN").mkdir(parents=True)
    (repo / "data" / "KEN" / "cholera_weekly_KEN.csv").write_text(
        "\n".join(["iso,level,week_start,label,sCh"] + shared_rows) + "\n")
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "national series", cwd=repo)
    plant(repo)
    (repo / SECRET).write_text((repo / SECRET).read_text() + "\n".join(shared_rows) + "\n")
    read, real = [], lo._lines_in
    monkeypatch.setattr(lo, "_lines_in", lambda data, fp: read.append(len(data)) or real(data, fp))
    copy = "\n".join(["h"] + shared_rows) + "\n"                  # public rows only: passes
    files = len(git("ls-tree", "-r", "HEAD", cwd=repo).stdout.splitlines())
    assert staged_with(repo, "notes/national_copy.csv", copy) == []
    assert len(read) == files
    cache = lo._public_path()
    assert stat.S_IMODE(cache.stat().st_mode) == 0o600
    read.clear()
    assert staged_with(repo, "notes/national_copy.csv", copy) == [] and read == []
    # a new commit: only its new file is read
    (repo / "notes").mkdir(exist_ok=True)
    (repo / "notes" / "readme.txt").write_text("nothing from the line list here, just notes\n")
    git("add", "notes/readme.txt", cwd=repo)
    git("commit", "-q", "-m", "notes", cwd=repo)
    assert staged_with(repo, "notes/national_copy.csv", copy) == [] and len(read) == 1
    # a damaged cache is rebuilt, not trusted and not an error
    read.clear()
    cache.write_text(lo._cache_key(lo.refresh()) + "\nnot a blob line\n")
    assert staged_with(repo, "notes/national_copy.csv", copy) == [] and len(read) == files + 1
    # and a partial copy is still refused through it
    own = (repo / SECRET).read_text().splitlines()[1:150]
    assert staged_with(repo, "notes/part.csv", "\n".join(["h"] + own) + "\n") == ["notes/part.csv"]


def _zip(members, compression=zipfile.ZIP_DEFLATED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _tar(members, mode="w"):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@needs_git
def test_compressed_copies_are_refused(repo):
    body = plant(repo).encode()
    lines = body.decode().splitlines()
    partial = ("\n".join(lines[:-3]) + "\n").encode()
    cases = {
        "notes/k.csv.gz": gzip.compress(body),
        "notes/k.csv.bz2": bz2.compress(body),
        "notes/k.csv.xz": lzma.compress(body),
        "notes/k.zip": _zip({"plot.csv": body}),
        "notes/stored.zip": _zip({"a/b.csv": body}, zipfile.ZIP_STORED),
        "notes/k.tar": _tar({"x.csv": body}),
        "notes/k.tar.gz": _tar({"readme.txt": b"hello\n", "x.csv": partial}, "w:gz"),
        "notes/k.tar.bz2": _tar({"x.csv": body.replace(b"\n", b"\r\n")}, "w:bz2"),
        "notes/nested.zip": _zip({"inner/k.csv.gz": gzip.compress(partial)}),
        "notes/renamed.dat": gzip.compress(body),                       # found by its bytes, not its name
        "notes/two_streams.gz": gzip.compress(body[:2000]) + gzip.compress(body[2000:]),
    }
    for rel, data in cases.items():
        assert staged_with(repo, rel, data) == [rel], rel
        assert any(w in reason(rel) for w in ("exact copy", "same text", "partial copy")), (rel, reason(rel))


@needs_git
def test_archive_member_names_are_checked_without_fingerprints(repo):
    # no local-only file on this machine: an archive still may not carry one by name
    data = _zip({"data/KEN/cholera_adm2_weekly_KEN.csv": b"made up\n", "ok.txt": b"x\n"})
    assert staged_with(repo, "notes/bundle.zip", data) == ["notes/bundle.zip"]
    assert "local-only name" in reason("notes/bundle.zip")
    data = _tar({"logs/run.txt": b"x\n", "kenya_ward_cases.csv": b"made up\n"}, "w:gz")
    assert staged_with(repo, "notes/bundle.tgz", data) == ["notes/bundle.tgz"]
    assert staged_with(repo, "notes/fine.tar.gz", _tar({"a.txt": b"x\n"}, "w:gz")) == []


@needs_git
def test_archives_that_cannot_be_checked_are_refused(repo, monkeypatch):
    plant(repo)
    monkeypatch.setattr(lo, "MAX_UNPACKED_BYTES", 1 << 20)
    monkeypatch.setattr(lo, "MAX_MEMBERS", 50)
    deep = b"x" * 2000
    for _ in range(lo.MAX_DEPTH + 2):
        deep = gzip.compress(deep)
    encrypted = bytearray(_zip({"x.csv": b"a,b\n" * 400}))
    encrypted[6] |= 1                                        # the "encrypted" flag, local header
    encrypted[encrypted.find(b"PK\x01\x02") + 8] |= 1        # and central directory
    cases = {
        "notes/bomb.gz": (gzip.compress(b"0" * (3 << 20)), "more than 1 MiB"),
        "notes/many.zip": (_zip({f"m{i}.txt": b"x" for i in range(60)}), "more than 50 files"),
        "notes/deep.gz": (deep, "nested more than"),
        "notes/corrupt.gz": (b"\x1f\x8b\x08\x00" + os.urandom(3000), "cannot be unpacked"),
        "notes/truncated.zip": (_zip({"x.csv": os.urandom(5000)})[:-30], "cannot be unpacked"),
        "notes/locked.zip": (bytes(encrypted), "encrypted"),
    }
    for rel, (data, why) in cases.items():
        assert staged_with(repo, rel, data) == [rel], rel
        assert reason(rel).startswith("cannot be checked") and why in reason(rel), (rel, reason(rel))


@needs_git
def test_unreadable_staged_files_are_refused(repo):
    plant(repo)
    ghost = "0123456789abcdef0123456789abcdef01234567"          # no such blob
    git("update-index", "--add", "--cacheinfo", f"100644,{ghost},notes/ghost.csv", cwd=repo)
    assert lo.staged() == ["notes/ghost.csv"]
    assert reason("notes/ghost.csv") == "cannot be checked: git cannot read its content"
    r = subprocess.run([sys.executable, str(repo / "py" / "local_only.py"), "--staged"], cwd=repo,
                       capture_output=True, text=True)
    assert r.returncode == 1 and r.stdout == "notes/ghost.csv\n" and "cannot be checked" in r.stderr


@needs_git
def test_binary_and_odd_files_pass(repo):
    plant(repo)
    random.seed(3)
    odd = {
        "figures/plot.png": b"\x89PNG\r\n\x1a\n" + os.urandom(20000),
        "data/random.bin": os.urandom(50000),
        "data/not_gzip.bin": b"\x1f\x8b\x07" + os.urandom(1000),           # gzip magic, not deflate
        "data/nul_text.csv": b"a,b\n" + b"1,2\x00\n" * 100,
        "data/empty.csv": b"",
        "data/latin1.csv": "nom,cas\n".encode() + "Nyéri,1\n".encode("latin-1") * 50,
        "data/utf16_no_bom.txt": "plain text\n".encode("utf-16-le") * 100,
        "data/book.xlsx": _zip({"[Content_Types].xml": b"<Types/>", "xl/sharedStrings.xml": b"<sst/>" * 50}),
        "data/logs.tar.gz": _tar({"log1.txt": b"line\n" * 300, "log2.txt": b"other\n"}, "w:gz"),
        "data/big_text.csv": "".join(f"MOZ,Distrito {i},{i}\n" for i in range(30000)).encode(),
    }
    for rel, data in odd.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    os.symlink("../" + SECRET, repo / "data" / "link.csv")             # a link to it carries no data
    git("add", "--", *odd, "data/link.csv", cwd=repo)
    assert lo.staged() == []


def _repo_fresh_worktree(repo, monkeypatch):
    wt = repo.parent / "wt2"
    git("worktree", "add", "-q", "-b", "wt2", str(wt), cwd=repo)
    monkeypatch.setattr(lo, "ROOT", wt)
    return wt


@needs_git
def test_store_is_private_shared_and_never_shrinks(repo, monkeypatch):
    body = plant(repo)
    fp = lo.refresh()
    store = lo.store_path()
    assert store.resolve() == (repo / ".git" / "local_only" / "fingerprints.json").resolve()
    assert stat.S_IMODE(store.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.parent.stat().st_mode) == 0o700
    counts = (len(fp.blobs), len(fp.raw), len(fp.norm), len(fp.lines))
    assert counts[0] == 1 and counts[3] == 200
    saved = store.read_bytes()
    # the original moves away and is deleted: nothing is lost, nothing rewritten
    (repo / "backup").mkdir()
    shutil.move(str(repo / SECRET), repo / "backup" / "kept.csv")
    (repo / "backup" / "kept.csv").unlink()
    again = lo.refresh()
    assert (len(again.blobs), len(again.raw), len(again.norm), len(again.lines)) == counts
    assert store.read_bytes() == saved
    # a fresh worktree has no originals: it uses, and keeps, the same store
    wt = _repo_fresh_worktree(repo, monkeypatch)
    assert lo.store_path().resolve() == store.resolve() and lo.on_disk() == []
    assert len(lo.refresh().lines) == 200 and store.read_bytes() == saved
    lines = body.splitlines()
    assert staged_with(wt, "notes/copy.csv", body) == ["notes/copy.csv"]               # deleted original
    assert staged_with(wt, "notes/crlf.csv", body.replace("\n", "\r\n")) == ["notes/crlf.csv"]
    assert staged_with(wt, "notes/part.csv", "\n".join(lines[:-1]) + "\n") == ["notes/part.csv"]
    assert store.read_bytes() == saved
    # no temporary files left beside it
    assert {p.name for p in store.parent.iterdir()} <= {".lock", "clean", "public", "fingerprints.json"}


@needs_git
def test_store_written_by_one_worktree_is_used_by_another(repo, monkeypatch):
    wt = _repo_fresh_worktree(repo, monkeypatch)
    body = plant(wt)                                         # the original is in the worktree only
    assert lo.on_disk() == [SECRET]
    lo.refresh()
    monkeypatch.setattr(lo, "ROOT", repo)                    # back in the main checkout
    assert lo.on_disk() == []
    assert staged_with(repo, "notes/copy.csv", body) == ["notes/copy.csv"]


@needs_git
def test_moved_and_renamed_originals(repo):
    body = plant(repo)
    # D's cases: a copy of a file now kept in backup/, and of a file since deleted
    (repo / "backup").mkdir()
    shutil.copy(repo / SECRET, repo / "backup" / "cholera_adm2_weekly_KEN_1211.csv")
    (repo / SECRET).unlink()
    assert lo.on_disk() == ["backup/cholera_adm2_weekly_KEN_1211.csv"]     # found outside data/ too
    assert staged_with(repo, "notes/exact.csv", body) == ["notes/exact.csv"]
    (repo / "backup" / "cholera_adm2_weekly_KEN_1211.csv").unlink()
    assert lo.on_disk() == []
    assert staged_with(repo, "notes/exact2.csv", body) == ["notes/exact2.csv"]
    # an original kept under a ward-level name, never seen under another
    (repo / "data" / "KEN" / "cholera_ward_weekly.csv").write_text(body.replace("Unit", "Ward"))
    assert staged_with(repo, "notes/w.csv", body.replace("Unit", "Ward")) == ["notes/w.csv"]


@needs_git
def test_corrupt_store_stops_every_check(repo):
    plant(repo)
    lo.refresh()
    store = lo.store_path()
    store.write_text("{not json")
    (repo / "data" / "MOZ" / "x.csv").write_text("a\n")
    git("add", "data/MOZ/x.csv", cwd=repo)
    with pytest.raises(lo.GuardError):
        lo.staged()
    r = subprocess.run([sys.executable, str(repo / "py" / "local_only.py"), "--staged"], cwd=repo,
                       capture_output=True, text=True)
    assert r.returncode == 2 and "cannot be read" in r.stderr
    lo.install_hooks()
    r = git("commit", "-m", "x", cwd=repo, ok=(1,))
    assert "could not check" in r.stderr
    assert store.read_text() == "{not json"                 # never replaced


@needs_git
def test_pre_push_refuses_partial_copies_committed_around_the_hook(repo):
    lo.install_hooks()
    body = plant(repo)
    (repo / "notes").mkdir()
    (repo / "notes" / "subset.csv").write_text("\n".join(body.splitlines()[:150]) + "\n")
    git("add", "notes/subset.csv", cwd=repo)
    git("commit", "-q", "--no-verify", "-m", "sneaky", cwd=repo)
    r = git("push", "origin", "main", cwd=repo, ok=(1,))
    assert "notes/subset.csv" in r.stderr and "partial copy" in r.stderr
    assert lo.unpushed() == ["notes/subset.csv"] and lo.tracked() == ["notes/subset.csv"]


@needs_git
def test_hooks_refuse_every_reported_leak(repo):
    """Reviewer D's synthetic leaks (2026-12-12), through the installed hook."""
    lo.install_hooks()
    body = plant(repo)

    def commit_refused(rel, data):
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
        git("add", "-f", "--", rel, cwd=repo)
        r = git("commit", "-q", "-m", rel, cwd=repo, ok=(0, 1))
        if r.returncode == 0:
            git("reset", "-q", "--soft", "HEAD~1", cwd=repo)
        git("reset", "-q", cwd=repo)
        p.unlink()
        return r.returncode == 1 and rel in r.stderr

    assert commit_refused("notes/crlf.csv", body.replace("\n", "\r\n"))
    assert commit_refused("notes/trim.csv", "\n".join(body.splitlines()[:-1]) + "\n")
    assert commit_refused("notes/k.csv.gz", gzip.compress(body.encode()))
    (repo / "backup").mkdir()
    shutil.move(str(repo / SECRET), repo / "backup" / "cholera_adm2_weekly_KEN_1211.csv")
    assert commit_refused("notes/exact.csv", body)
    (repo / "backup" / "cholera_adm2_weekly_KEN_1211.csv").unlink()
    assert commit_refused("notes/exact2.csv", body)
    assert commit_refused("data/KEN/cholera_ward_weekly.csv", body)
    assert commit_refused("data/KEN/KEN_ward.csv", "made up\n")
    # and ordinary work still goes through
    (repo / "data" / "MOZ" / "cholera_adm2_weekly_MOZ.csv").write_text("iso_code,adm2_name,sCh\nMOZ,Unit,7\n")
    git("commit", "-q", "-am", "shared change", cwd=repo)


def run_publish(work, *args):
    return subprocess.run([sys.executable, str(work / "py" / "publish.py"), *args], cwd=work,
                          capture_output=True, text=True)


@needs_git
def test_publish_withholds_local_only_files_and_refuses_to_push_them(repo):
    lo.install_hooks()
    body = plant(repo)
    (repo / "data" / "KEN" / "plot_copy.csv").write_text(body)       # a copy under an innocent name
    moz = repo / "data" / "MOZ" / "cholera_adm2_weekly_MOZ.csv"
    moz.write_text("iso_code,adm2_name,sCh\nMOZ,Unit,3\n")
    r = run_publish(repo, "-m", "publish", "data/")
    assert r.stdout.strip() == "pushed (withheld 1 local-only file(s): data/KEN/plot_copy.csv)", r
    pushed = git("ls-tree", "-r", "--name-only", "origin/main", cwd=repo).stdout.split()
    assert "data/MOZ/cholera_adm2_weekly_MOZ.csv" in pushed
    assert lo.local_only(pushed) == [] and "data/KEN/plot_copy.csv" not in pushed
    assert remote_tip(repo) == head(repo)

    # a commit carrying a local-only file, made around the hooks: nothing is pushed
    (repo / "data" / "KEN" / "plot_copy.csv").unlink()
    before = remote_tip(repo)
    git("add", "-f", SECRET, cwd=repo)
    git("commit", "-q", "--no-verify", "-m", "sneaky", cwd=repo)
    moz.write_text("iso_code,adm2_name,sCh\nMOZ,Unit,4\n")
    r = run_publish(repo, "-m", "publish again", "data/MOZ/")
    assert r.stdout.startswith("committed, NOT pushed: unpushed commits carry local-only files"), r
    assert SECRET in r.stdout
    assert remote_tip(repo) == before


@needs_git
def test_publish_fails_closed(repo, monkeypatch):
    import publish
    monkeypatch.setattr(publish, "ROOT", repo)
    monkeypatch.setattr(publish, "LOCK", repo / "reference" / ".git_publish.lock")
    assert publish.local_only is lo
    (repo / "data" / "MOZ" / "cholera_adm2_weekly_MOZ.csv").write_text("iso_code,adm2_name,sCh\nMOZ,Unit,5\n")
    before = head(repo)

    def broken():
        raise RuntimeError("no git")
    monkeypatch.setattr(lo, "staged", broken)
    assert publish.publish(["data/"], "m").startswith("not committed: the local-only check failed")
    assert head(repo) == before


@needs_git
def test_validator_check(repo):
    import validate_dashboard as vd
    results = {}
    vd.check_local_only(lambda name, cond, detail="": results.__setitem__(name, bool(cond)))
    assert results and all(results.values())               # nothing on disk: no hooks needed
    plant(repo)
    results.clear()
    vd.check_local_only(lambda name, cond, detail="": results.__setitem__(name, bool(cond)))
    assert [n for n, ok in results.items() if not ok] == [
        "local-only git hooks installed and current while local-only files exist "
        "(install: python3 py/local_only.py --install-hooks)"]
    lo.install_hooks()
    results.clear()
    vd.check_local_only(lambda name, cond, detail="": results.__setitem__(name, bool(cond)))
    assert all(results.values())
    git("add", "-f", SECRET, cwd=repo)
    results.clear()
    vd.check_local_only(lambda name, cond, detail="": results.__setitem__(name, bool(cond)))
    assert [n for n, ok in results.items() if not ok] == ["no local-only file tracked by git (py/local_only.py)"]


# ---------------------------------------------------------------- command line --
def cli(*args, cwd=ROOT, env=None, stdin=None):
    return subprocess.run([sys.executable, str(PY / "local_only.py"), *args], cwd=cwd, env=env,
                          input=stdin, capture_output=True, text=True)


def test_cli_exit_codes():
    r = cli(SECRET, "data/KEN/cholera_adm1_weekly_KEN.csv")
    assert (r.returncode, r.stdout) == (1, SECRET + "\n")
    r = cli("data/KEN/cholera_adm1_weekly_KEN.csv")
    assert (r.returncode, r.stdout) == (0, "")
    r = cli("--stdin", stdin="\n".join(SHARED + BLOCKED[:2]) + "\n")
    assert (r.returncode, r.stdout.splitlines()) == (1, BLOCKED[:2])
    r = cli("--ere")
    assert (r.returncode, r.stdout) == (0, lo.ere() + "\n")
    r = cli("--gitignore")
    assert (r.returncode, r.stdout) == (0, lo.gitignore_block())


@needs_git
def test_cli_refresh(repo):
    plant(repo)
    r = subprocess.run([sys.executable, str(repo / "py" / "local_only.py"), "--refresh"], cwd=repo,
                       capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.startswith("1 local-only file(s) on disk;"), r
    assert "1 file(s) and 200 distinct data line(s)" in r.stdout


@needs_git
def test_cli_fails_closed_when_git_cannot_run(tmp_path):
    env = dict(os.environ, GIT_DIR=str(tmp_path / "no-such-repo"))
    for flag in ("--staged", "--tracked", "--unpushed", "--refresh"):
        r = cli(flag, env=env)
        assert r.returncode == 2 and "local_only:" in r.stderr, flag
    r = cli("--pre-push", env=env, stdin=f"refs/heads/main {'a' * 40} refs/heads/main {'b' * 40}\n")
    assert r.returncode == 2
