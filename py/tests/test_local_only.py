"""Local-only data (Kenya's line-list district series): the rules in
py/local_only.py, and every guard agreeing with them - the .gitignore block,
the git hooks (with and without python3), py/publish.py, the validator's check
and the command line.

The git tests run in throwaway repositories under pytest's tmp_path, with
synthetic files only, and with git's global and system configuration shut out.
"""
import os
import shutil
import subprocess
import sys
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
    "reference/subnational/local/adm2_aliases_KEN.csv",
    "reference/subnational/local/notes.txt",                     # anything in the local folder
    "scratch/adm2_aliases_KEN.csv",
    "kenya_subcounty.csv",
    "Kenya/sub-county weekly.csv",
    "x/ken_line_list.csv",
    "data/KEN/linelist_summary.csv",
    "tmp/data-kenya-cholera-weekly-subcounties.csv",             # the line list's own names
    "MOSAIC-Kenya/weekly.csv",
]
SHARED = [
    "data/KEN/cholera_weekly_KEN.csv",
    "data/KEN/cholera_adm1_weekly_KEN.csv",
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


def sample_paths():
    """A broad set of names around the rules' edges, matched and not."""
    countries = ["KEN", "ken", "Kenya", "KENYA", "kenyan", "bken", "token", "2ken", "Ken2"]
    markers = ["adm2", "ADM-3", "admin_2", "Admin 4", "adm 9", "adm1", "admin1", "adm10",
               "District", "districts", "sub-county", "SubCounty", "Sub_Counties", "sub county",
               "subcount", "line list", "Line-List", "linelist", "lines", "province"]
    layouts = ["{c}_{m}.csv", "x_{c}_{m}.csv", "x{c}_{m}.csv", "{m}_{c}.csv", "{m}-{c}.png",
               "{m}{c}.csv", "{c}/{m}.csv", "{c}x/{m}.csv", "a/{m}/b/{c}.png", "a/{m}/b/x{c}.png",
               "{m}/x_{c}", "a/{c}/b/{m}/c.txt", "{c}.{m}", "{m}.{c}", "{c}_{m}/f.csv", "{m}_{c}/f.csv"]
    out = {lay.format(c=c, m=m) for c in countries for m in markers for lay in layouts}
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


@needs_git
@pytest.mark.parametrize("ignorecase", ["false", "true"])
def test_gitignore_globs_match_the_rule_exactly(tmp_path, isolated_git, ignorecase):
    git("init", "-q", str(tmp_path / "g"), cwd=tmp_path)
    (tmp_path / "g" / ".gitignore").write_text(lo.gitignore_block())
    paths = sample_paths()
    r = git("-c", f"core.ignorecase={ignorecase}", "check-ignore", "--no-index", "--stdin", "-z",
            cwd=tmp_path / "g", input="\0".join(paths) + "\0", ok=(0, 1))
    ignored = {p for p in r.stdout.split("\0") if p}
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
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(k, raising=False)
    for k in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{k}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{k}_EMAIL", "test@example.invalid")


SECRET = "data/KEN/cholera_adm2_weekly_KEN.csv"


def plant(work, rel=SECRET, rows=200):
    """A synthetic stand-in for a local-only file (made-up units and counts)."""
    body = "iso_code,adm2_name,week_start,sCh\n" + "".join(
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
def test_fingerprints_follow_changes_on_disk(repo):
    assert lo.fingerprints() == frozenset()
    body = plant(repo)
    first = lo.fingerprints()
    assert len(first) == 1
    (repo / SECRET).write_text(body + "KEN,Unit z,2024-03-01,2\n")
    assert lo.fingerprints() != first and len(lo.fingerprints()) == 1
    (repo / SECRET).unlink()
    assert lo.fingerprints() == frozenset()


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
def test_cli_fails_closed_when_git_cannot_run(tmp_path):
    env = dict(os.environ, GIT_DIR=str(tmp_path / "no-such-repo"))
    for flag in ("--staged", "--tracked", "--unpushed"):
        r = cli(flag, env=env)
        assert r.returncode == 2 and "local_only:" in r.stderr, flag
    r = cli("--pre-push", env=env, stdin=f"refs/heads/main {'a' * 40} refs/heads/main {'b' * 40}\n")
    assert r.returncode == 2
