#!/usr/bin/env python3
"""
Protect the read-only JHU/WHO baseline files during an unattended run.

CLAUDE.md declares cholera_data_jhu.csv and cholera_data_who.csv read-only to
agents, and .claude/settings.json carries deny rules saying so. Those rules stop
being enforced under --permission-mode bypassPermissions, which is exactly the
mode an unattended run uses. This provides protection that does not depend on
the permission layer at all:

  lock    record every baseline's SHA-256 (accepting the files as they are now)
          and clear the write bit (chmod a-w) so a stray write fails at the OS level
  arm     what run_all_countries.sh calls at start: verify against the recorded
          checksums and refuse on drift, then chmod a-w. It records checksums only
          for files that have none, so it never accepts a changed baseline
  verify  compare every baseline against a recorded SHA-256 and report drift
  unlock  restore write permission (needed to refresh baselines deliberately)

The checksum manifest is the part that matters most. chmod stops an accidental
write; the manifest tells you whether one happened anyway, which is the question
you actually want answered after a 40-country run. The runner used to call
`lock` at every start, which re-recorded the checksums, so a baseline changed
between two launches was silently accepted and the end-of-run verify passed.

Refreshing the baselines deliberately (e.g. a new WHO feed):
    python3 py/protect_baselines.py unlock
    ... run the converters ...
    python3 py/protect_baselines.py lock     # accept the new files as the reference
    git commit reference/baseline_checksums.json data/*/cholera_data_*.csv

Usage:
    python3 py/protect_baselines.py lock      # record checksums + make read-only
    python3 py/protect_baselines.py arm       # verify (refuse on drift) + make read-only
    python3 py/protect_baselines.py verify    # non-zero exit if anything drifted
    python3 py/protect_baselines.py unlock    # restore write permission
"""

import hashlib
import json
import os
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
MANIFEST = ROOT / "reference" / "baseline_checksums.json"
BASELINES = ("cholera_data_jhu.csv", "cholera_data_who.csv")


def baseline_files():
    return sorted(p for iso in sorted(os.listdir(DATA))
                  if (DATA / iso).is_dir() and len(iso) == 3 and iso.isupper()
                  for p in ((DATA / iso / b) for b in BASELINES) if p.exists())


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def make_read_only(files):
    for p in files:
        mode = p.stat().st_mode
        p.chmod(mode & ~stat.S_IWUSR & ~stat.S_IWGRP & ~stat.S_IWOTH)


def write_manifest(entries, generated_at=None):
    MANIFEST.write_text(json.dumps({
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
        "note": ("Baselines are chmod a-w and checksummed. Run "
                 "`python3 py/protect_baselines.py verify` after any unattended "
                 "run to confirm nothing modified them."),
        "files": entries,
    }, indent=2) + "\n")


def entry(p):
    return {"sha256": sha(p), "bytes": p.stat().st_size}


def cmd_lock():
    files = baseline_files()
    write_manifest({str(p.relative_to(ROOT)): entry(p) for p in files})
    make_read_only(files)
    print(f"LOCKED {len(files)} baseline files (chmod a-w)")
    print(f"  checksums -> {MANIFEST.relative_to(ROOT)}")
    return 0


def compare(recorded):
    """(drift, missing, added): baseline paths changed, gone, or never recorded."""
    drift, added, seen = [], [], set()
    for p in baseline_files():
        rel = str(p.relative_to(ROOT))
        seen.add(rel)
        if rel not in recorded:
            added.append(rel)
        elif sha(p) != recorded[rel]["sha256"]:
            drift.append(rel)
    missing = [r for r in recorded if r not in seen]
    return drift, missing, added


def report(drift, missing, added):
    for rel in drift:
        print(f"  MODIFIED  {rel}")
    for rel in missing:
        print(f"  MISSING   {rel}")
    for rel in added:
        print(f"  NEW       {rel}")


def cmd_verify():
    if not MANIFEST.exists():
        print("no checksum manifest; run `lock` first", file=sys.stderr)
        return 2
    recorded = json.loads(MANIFEST.read_text())["files"]
    drift, missing, added = compare(recorded)
    report(drift, missing, added)

    total = len(recorded)
    if not (drift or missing):
        print(f"OK: all {total} baseline files unchanged"
              + (f" ({len(added)} new file(s) added)" if added else ""))
        return 0
    print(f"\nFAIL: {len(drift)} modified, {len(missing)} missing, out of {total}")
    return 1


def cmd_arm():
    if not MANIFEST.exists():
        return cmd_lock()
    data = json.loads(MANIFEST.read_text())
    recorded = data["files"]
    drift, missing, added = compare(recorded)
    if drift or missing:
        report(drift, missing, [])
        print(f"\nREFUSED: {len(drift)} modified, {len(missing)} missing since the checksums "
              f"were recorded ({data.get('generated_at', '?')}).\n"
              "If the change was deliberate (a baseline refresh), accept it with\n"
              "  python3 py/protect_baselines.py lock\n"
              "and commit reference/baseline_checksums.json; otherwise restore the files "
              "from git.")
        return 1
    if added:
        # A baseline that has no checksum yet (a new country's file) is recorded
        # as it is now; recorded files keep their original checksums.
        report([], [], added)
        recorded.update({rel: entry(ROOT / rel) for rel in added})
        write_manifest(recorded, data.get("generated_at"))
    files = baseline_files()
    make_read_only(files)
    print(f"ARMED {len(files)} baseline files (chmod a-w; checksums as recorded "
          f"{data.get('generated_at', '?')}" + (f", {len(added)} added" if added else "") + ")")
    return 0


def cmd_unlock():
    files = baseline_files()
    for p in files:
        p.chmod(p.stat().st_mode | stat.S_IWUSR)
    print(f"UNLOCKED {len(files)} baseline files (owner write restored)")
    return 0


def main():
    cmds = {"lock": cmd_lock, "arm": cmd_arm, "verify": cmd_verify, "unlock": cmd_unlock}
    if len(sys.argv) != 2 or sys.argv[1] not in cmds:
        print(__doc__)
        return 2
    return cmds[sys.argv[1]]()


if __name__ == "__main__":
    sys.exit(main())
