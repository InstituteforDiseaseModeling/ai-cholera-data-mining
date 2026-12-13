"""py/analyze_effective_gaps.py command-line guards (no file is written)."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "py" / "analyze_effective_gaps.py"


def run(*args):
    return subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *args],
                          cwd=ROOT, capture_output=True, text=True)


def test_partial_layers_cannot_overwrite_shared_effective_files():
    shared = ROOT / "reference" / "effective_surveillance_gaps_coverage.csv"
    before = shared.stat().st_mtime_ns if shared.exists() else None
    r = run("--layers", "JHU", "WHO")
    assert r.returncode == 2
    assert "--prefix" in r.stderr
    after = shared.stat().st_mtime_ns if shared.exists() else None
    assert before == after


def test_partial_layers_allowed_with_private_out_dir(tmp_path):
    r = run("--layers", "JHU", "WHO", "--no-pilots", "--out-dir", str(tmp_path))
    assert r.returncode == 0, r.stderr
    names = sorted(os.listdir(tmp_path))
    assert "effective_surveillance_gaps_coverage.csv" in names
    assert "pilot" not in names
