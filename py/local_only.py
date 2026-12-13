#!/usr/bin/env python3
"""
Local-only data: files that must never be committed, pushed or published.

LOCAL ONLY. Kenya's sub-county (district) series is built from the MOSAIC-Kenya
line-list weekly aggregates (Kenya MoH / KEMRI record-level data in a private
repository). Everything derived from it stays on this machine: the district
weekly files and their by-products, the district figure, the dashboard's
district export and the alias tables. Decision 2026-11-25.

LOCAL_ONLY is the set of countries this applies to (re-exported as
build_district_weekly.LOCAL_ONLY).

BY NAME. Ignoring case, a path is local-only when
  - some folder or file name in it carries the country - its ISO code or its
    name at the start of a name or after a character that is not a letter or
    digit ("KEN_", "/Kenya", "-ken"; not "token" or "broken") - and some folder
    or file name in it, the same one or another, carries a sub-national marker:
    adm2 to adm9 or admin2 to admin9 (a space, _ or - may come before the
    number); "district", "subcounty", "sublocation" or "line list" (a space, _
    or - may come between the words); "facility" or "facilities" (health
    facility); "constituency" or "constituencies"; "village"; or "ward" or
    "wards" as a word of its own ("cholera_ward_weekly", not "forward" or
    "wardrobe"). So data/KEN/cholera_adm2_weekly_KEN.csv,
    data/KEN/cholera_ward_weekly.csv, backup/old_cholera_adm2_weekly_KEN_1211.csv,
    figures/district/countries/KEN.png and kenya_subcounty.csv are local-only;
    data/KEN/cholera_adm1_weekly_KEN.csv and figures/district/MOZ.png are not;
  - it contains the name of the line list's repository or files
    (LINE_LIST_NAMES: "mosaic kenya", "data kenya cholera", with a space, _ or
    - between the words); or
  - it is in reference/subnational/local/.

BY CONTENT. Whatever its name, a file that is staged, committed or pushed is
also local-only when its content
  - is byte-identical to a local-only file;
  - is the same text as one once a byte-order mark (UTF-8, or UTF-16 read as
    UTF-8), CR or CRLF line endings, trailing whitespace and trailing blank
    lines are set aside;
  - is a partial copy of local-only files. Its data lines are its distinct
    lines of at least MIN_LINE_CHARS characters (after the same clean-up),
    leaving out the first line (a header) and any line already public: in the
    file's previous version or anywhere in the files of the reference commit
    (HEAD for a commit, the remote's tip for a push). The file is local-only
    when at least PARTIAL_MIN_LINES of its data lines are lines of local-only
    files and they make up at least PARTIAL_MIN_SHARE of its data lines, or
    number PARTIAL_ANY_SHARE_LINES or more (local-only rows inside a large
    multi-country file). So a one-row-dropped or filtered copy is caught, and
    a county-level (adm1) file, which shares no rows with the sub-county
    files, is not; or
  - is a gzip, bz2, xz, zip or tar file (or one inside another, up to MAX_DEPTH
    deep) holding any of these, or holding a member with a local-only name.
Fail closed: a staged or pushed file is also refused when it cannot be checked
- git cannot read it, it is an archive that cannot be unpacked or has
encrypted members, or it is over the unpacking limits (MAX_UNPACKED_BYTES
unpacked, MAX_MEMBERS members, MAX_SECONDS). Other binary files are compared
byte for byte only.

FINGERPRINTS. The content checks compare against fingerprints of every
local-only file (by name) of at least MIN_FINGERPRINT_BYTES found on disk
anywhere in the work tree (but SCAN_SKIP_DIRS): its git blob id, SHA-256 of its
bytes and of its normalised text, and 64-bit hashes of its data lines (also of
the files inside it, if it is an archive). They are kept in the git common
directory, $(git rev-parse --git-common-dir)/local_only/fingerprints.json:
never tracked, shared by every worktree, written atomically with mode 0600.
Every check (and --refresh) first adds the local-only files on disk to it, and
nothing is ever removed: a run where the files are absent (a fresh worktree, or
after they were moved or deleted) keeps every fingerprint, so copies of moved
or deleted files are still recognised. A fingerprint store that cannot be read
stops every check (exit 2) rather than being replaced. Beside it are two caches
that may be deleted at any time (see "caches" below): "clean" and "public"
(which local-only lines each committed file holds).

The name rules are also in .gitignore, as globs this script writes between the
"local-only" marker lines (--gitignore --write), and in the git hooks in
py/hooks/ (--install-hooks puts them in .git/hooks/). The hooks refuse a commit
or a push that carries a local-only file; py/publish.py, which every publish
goes through (update_dashboard.sh --publish included), withholds them and will
not push a commit that carries one; py/validate_dashboard.py fails if git tracks one or, while local-only files are
on disk, if the hooks are missing or out of date. py/tests/test_local_only.py
checks that all of these agree.

Usage:
  python py/local_only.py PATH...           list the local-only paths among PATHs (by name)
  python py/local_only.py --stdin           the same, for paths read from stdin
  python py/local_only.py --staged          check what git has staged
  python py/local_only.py --tracked         check every file git tracks or has staged
  python py/local_only.py --unpushed        check the commits on HEAD that no remote has
  python py/local_only.py --pre-push        check the pushes a pre-push hook reads on stdin
  python py/local_only.py --refresh         add the local-only files on disk to the fingerprints
  python py/local_only.py --gitignore [--write]   print (or write) the .gitignore block
  python py/local_only.py --ere             print the hooks' fallback rule (for grep -iE)
  python py/local_only.py --install-hooks   copy py/hooks/* into the repository's hooks folder
  python py/local_only.py --hooks-status    say whether the installed hooks are current
Exit status: 0 nothing local-only, 1 something is (or could not be checked),
2 the check could not run. Why a file was refused by content is said on stderr.
"""

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from base64 import b64decode, b64encode
from pathlib import Path

try:
    import fcntl
except ImportError:                 # Windows: the store is then written without a lock
    fcntl = None

ROOT = Path(__file__).resolve().parent.parent

LOCAL_ONLY = {"KEN"}
NAMES = {"KEN": ("Kenya",)}                       # country names that mark a path, besides the ISO code
LINE_LIST_NAMES = ("mosaic kenya", "data kenya cholera")   # words of the line list's repo and file names
HOOKS = ("pre-commit", "pre-push")
HOOK_SRC = ROOT / "py" / "hooks"
GITIGNORE = ROOT / ".gitignore"
GITIGNORE_BEGIN = ("# >>> local-only: generated by `python3 py/local_only.py --gitignore --write`"
                   " from py/local_only.py; do not edit >>>")
GITIGNORE_END = "# <<< local-only <<<"

SEP = "[ _-]"
# Sub-national markers that may sit anywhere in a name: the regex (also a valid
# POSIX ERE, for the hooks) and the globs that together match exactly what it
# matches. A glob part that starts with "[" is used as it is; other parts are
# matched in either case.
MARKERS = (
    (r"adm(in)?[ _-]?[2-9]", (("adm", "[2-9]"), ("adm", SEP, "[2-9]"),
                              ("admin", "[2-9]"), ("admin", SEP, "[2-9]"))),
    (r"district", (("district",),)),
    (r"sub[ _-]?count", (("subcount",), ("sub", SEP, "count"))),
    (r"sub[ _-]?location", (("sublocation",), ("sub", SEP, "location"))),
    (r"line[ _-]?list", (("linelist",), ("line", SEP, "list"))),
    (r"facilit[iy]", (("facilit", "[iIyY]"),)),
    (r"constituenc[iy]", (("constituenc", "[iIyY]"),)),
    (r"village", (("village",),)),
)
# Markers that count only as words of their own: no letter just before, and no
# letter just after but a plural "s" ("ward", "wards", "KEN_ward2"; not
# "forward", "awarded" or "wardrobe").
WORDS = ("ward",)
LOCAL_DIR = "reference/subnational/local"

# ---- content checks (see BY CONTENT and FINGERPRINTS above)
MIN_FINGERPRINT_BYTES = 1024    # smaller files (a header-only CSV) carry nothing of the line list
MIN_NORMALISED_BYTES = 512      # no text fingerprint for files whose cleaned text is shorter
MIN_LINE_CHARS = 20             # shorter lines are too common to tell files apart
PARTIAL_MIN_LINES = 20          # a partial copy needs at least this many local-only data lines...
PARTIAL_MIN_SHARE = 0.8         # ...making up at least this share of the file's data lines...
PARTIAL_ANY_SHARE_LINES = 200   # ...or this many, whatever their share
MAX_UNPACKED_BYTES = 256 << 20  # archive limits, per checked file: beyond them it is refused
MAX_MEMBERS = 5000
MAX_DEPTH = 4
MAX_SECONDS = 60
SCAN_SKIP_DIRS = ("cache", ".cache", "node_modules", ".venv", "venv", ".tox",
                  ".mypy_cache", ".pytest_cache")   # top-level tool folders the disk scan skips
ARCHIVE_SUFFIXES = (".gz", ".tgz", ".bz2", ".tbz", ".tbz2", ".xz", ".txz", ".zip", ".tar",
                    ".xlsx", ".xlsm", ".docx", ".pptx", ".odt", ".ods", ".jar")
STORE_DIR = "local_only"        # in the git common directory
STORE_FORMAT = 1
CHECK_VERSION = 1               # bump when a change could turn a clean verdict into a hit


class GuardError(Exception):
    """The guard cannot run safely (its fingerprint store cannot be read)."""


class _Unreadable(Exception):
    """A file's content cannot be checked; the file is refused."""


# ---------------------------------------------------------------- name rules --
def isos():
    return sorted(LOCAL_ONLY)


def tokens(countries=None):
    """Lower-case prefixes that mark a country in a name: its ISO code and names.
    A token that starts with another is dropped ("kenya" starts with "ken")."""
    toks = set()
    for iso in (LOCAL_ONLY if countries is None else countries):
        toks.add(iso.lower())
        toks.update(n.lower() for n in NAMES.get(iso.upper(), ()))
    for t in toks:
        if not re.fullmatch(r"[a-z0-9]+", t):
            raise ValueError(f"local_only: country token {t!r} must be letters and digits only")
    return sorted(t for t in toks if not any(t != u and t.startswith(u) for u in toks))


def _line_list_rx():
    return "|".join(SEP.join(n.split()) for n in LINE_LIST_NAMES)


def _marks_rx():
    """All markers as one Python regex alternation."""
    return "|".join([m for m, _ in MARKERS] + [rf"(?<![a-z]){w}(?![a-rt-z])" for w in WORDS])


def pattern(countries=None):
    """Regex matching a local-only path (forward slashes, relative to the repo)."""
    toks = "|".join(tokens(countries))
    parts = [rf"(^|/){LOCAL_DIR}(/|$)", _line_list_rx()]
    if toks:
        parts.append(rf"^(?=.*(?<![a-z0-9])({toks}))(?=.*({_marks_rx()}))")
    return re.compile("|".join(parts), re.IGNORECASE)


def ere(countries=None):
    """The same rule as a POSIX extended regex, for `grep -iE` in the hooks."""
    toks = tokens(countries)
    marks = "|".join(m for m, _ in MARKERS)
    alts = [f"(^|/){LOCAL_DIR}(/|$)", _line_list_rx()]
    if toks:
        T = "|".join(toks)
        alts += [f"(^|[^a-zA-Z0-9])({T}).*({marks})", f"({marks}).*[^a-zA-Z0-9]({T})"]
        # A word marker after the country needs a non-letter just before it; a
        # country token that ends in a digit already is one.
        ends_letter = "|".join(t for t in toks if t[-1].isalpha())
        ends_digit = "|".join(t for t in toks if not t[-1].isalpha())
        for w in WORDS:
            if ends_letter:
                alts.append(f"(^|[^a-zA-Z0-9])({ends_letter}).*[^a-zA-Z]{w}(s|[^a-zA-Z]|$)")
            if ends_digit:
                alts.append(f"(^|[^a-zA-Z0-9])({ends_digit})(.*[^a-zA-Z])?{w}(s|[^a-zA-Z]|$)")
            alts.append(f"(^|[^a-zA-Z]){w}((s|[^a-zA-Z]).*)?[^a-zA-Z0-9]({T})")
    return "|".join(alts)


def _ci(s):
    """A glob literal with its letters in both cases: ken -> [kK][eE][nN]."""
    return "".join(f"[{c.lower()}{c.upper()}]" if c.isalpha() else c for c in s)


def _glob(parts):
    return "".join(p if p.startswith("[") else _ci(p) for p in parts)


def gitignore_lines(countries=None):
    """Globs that ignore exactly what the name rules match."""
    lines = ["**/" + _ci(LOCAL_DIR)]
    lines += ["**/*" + SEP.join(_ci(w) for w in n.split()) + "*" for n in LINE_LIST_NAMES]
    edge = "[!a-zA-Z0-9]"          # what may come before a country token
    nl = "[!a-zA-Z]"               # what may come before a word marker
    rb = "[!a-rt-zA-RT-Z]"         # what may come after one (a non-letter, or a plural s)
    for t in tokens(countries):
        T = _ci(t)
        for _, globs in MARKERS:
            for g in globs:
                M = _glob(g)
                lines += [
                    f"**/{T}*{M}*",                    # one name: the country first
                    f"**/*{edge}{T}*{M}*",
                    f"**/*{M}*{edge}{T}*",             # one name: the marker first
                    f"**/*{M}*/**/{T}*",               # a marker folder above the country's name
                    f"**/*{M}*/**/*{edge}{T}*",
                    f"**/{T}*/**/*{M}*",               # a country folder above the marker's name
                    f"**/*{edge}{T}*/**/*{M}*",
                ]
        for w in WORDS:
            W = _ci(w)
            mids = [f"*{nl}"] + ([] if t[-1].isalpha() else [""])
            for lead in ("", f"*{edge}"):              # one name: the country first
                for mid in mids:
                    for tail in ("", f"{rb}*"):
                        lines.append(f"**/{lead}{T}{mid}{W}{tail}")
            for lead in ("", f"*{nl}"):                # one name: the word first
                lines += [f"**/{lead}{W}{edge}{T}*", f"**/{lead}{W}{rb}*{edge}{T}*"]
            for alone in (W, f"{W}{rb}*", f"*{nl}{W}", f"*{nl}{W}{rb}*"):   # the word in a name of its own
                lines += [f"**/{alone}/**/{T}*", f"**/{alone}/**/*{edge}{T}*",
                          f"**/{T}*/**/{alone}", f"**/*{edge}{T}*/**/{alone}"]
    return lines


def gitignore_block(countries=None):
    head = [
        GITIGNORE_BEGIN,
        "# LOCAL ONLY - never commit or push. Kenya's district (sub-county) series is built",
        "# from the MOSAIC-Kenya line-list aggregates (Kenya MoH / KEMRI record-level data,",
        "# private repository); everything derived from it stays on this machine. These",
        "# globs are py/local_only.py's name rules (a name with the country - KEN, Kenya -",
        "# and a sub-national marker - adm2, admin2, district, subcounty, sublocation,",
        "# ward, facility, constituency, village, line list - in any folder; the line",
        "# list's own names; reference/subnational/local/), with each letter in both cases",
        "# so they also hold where git matches case. The git hooks in py/hooks/ and the",
        "# publish steps also catch copies under other names by content.",
    ]
    return "\n".join(head + gitignore_lines(countries) + [GITIGNORE_END]) + "\n"


def gitignore_current(text=None):
    """The local-only block .gitignore holds now, or None."""
    text = GITIGNORE.read_text(encoding="utf-8") if text is None else text
    if GITIGNORE_BEGIN not in text or GITIGNORE_END not in text:
        return None
    start = text.index(GITIGNORE_BEGIN)
    end = text.index(GITIGNORE_END, start) + len(GITIGNORE_END)
    return text[start:end] + "\n"


def write_gitignore():
    """Put the generated block in .gitignore, in place of the old one if there is one."""
    text = GITIGNORE.read_text(encoding="utf-8") if GITIGNORE.exists() else ""
    block = gitignore_block()
    old = gitignore_current(text)
    if old is not None:
        start = text.index(GITIGNORE_BEGIN)
        new = text[:start] + block + text[start + len(old):]
    else:
        new = text.rstrip("\n") + ("\n\n" if text.strip() else "") + block
    if new != text:
        _write_atomic(GITIGNORE, new)
        return True
    return False


def local_only(paths, countries=None):
    """The local-only paths among paths, by name, in the order given."""
    rx = pattern(countries)
    return [p for p in paths if rx.search(str(p).replace("\\", "/"))]


# ------------------------------------------------------------------ git side --
def _run(args, input=None):
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                       errors="surrogateescape", input=input)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def _git(*args):
    return [p for p in _run(args).split("\0") if p]


def _ok(*args):
    """git's output, or None if it fails (for questions such as "is there a HEAD?")."""
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def on_disk():
    """Local-only files (by name) on disk that git does not track: anywhere in
    the work tree but the top-level tool folders in SCAN_SKIP_DIRS."""
    spec = ["--", "."] + [f":(exclude){d}" for d in SCAN_SKIP_DIRS]
    return [p for p in local_only(_git("ls-files", "-o", "-z", *spec)) if (ROOT / p).is_file()]


# -------------------------------------------------------------- normalising --
_PERSON = b"local-only/1"           # domain separation for the line hashes


def _lh(line, _b=hashlib.blake2b, _p=_PERSON):
    """The 64-bit fingerprint of one (normalised) line."""
    return _b(line, digest_size=8, person=_p).digest()


def _normalise(data):
    """The lines of data as text with a byte-order mark dropped (UTF-16 read as
    UTF-8), CRLF and CR turned into LF, trailing whitespace cut from each line
    and trailing blank lines dropped; None if data is not text (git's test: a
    NUL in the first 8000 bytes)."""
    if data[:3] == b"\xef\xbb\xbf":
        data = data[3:]
    elif data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            data = data.decode("utf-16").encode("utf-8")
        except UnicodeError:
            return None
    if b"\0" in data[:8000]:
        return None
    if b"\r" in data:
        data = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    lines = [ln.rstrip() for ln in data.split(b"\n")]
    while lines and not lines[-1]:
        lines.pop()
    return lines


def _data_lines(lines):
    """The lines that tell a file apart: all but the first non-blank one (a
    header), at least MIN_LINE_CHARS long."""
    i = 0
    while i < len(lines) and not lines[i]:
        i += 1
    return [ln for ln in lines[i + 1:] if len(ln) >= MIN_LINE_CHARS]


def _sha(data):
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- archives --
def _archive_kind(data):
    if data[:3] == b"\x1f\x8b\x08":
        return "gzip"
    if data[:3] == b"BZh" and data[3:4].isdigit() and data[4:10] in (b"1AY&SY", b"\x17rE8P\x90"):
        return "bz2"
    if data[:6] == b"\xfd7zXZ\x00":
        return "xz"
    if data[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        return "zip"
    if data[257:262] == b"ustar":
        return "tar"
    return None


class _Budget:
    """What unpacking one checked file may still use."""

    def __init__(self):
        self.bytes = MAX_UNPACKED_BYTES
        self.members = MAX_MEMBERS
        self.deadline = time.monotonic() + MAX_SECONDS

    def take(self, n):
        self.bytes -= n
        if self.bytes < 0:
            raise _Unreadable(f"it unpacks to more than {MAX_UNPACKED_BYTES >> 20} MiB")
        if time.monotonic() > self.deadline:
            raise _Unreadable(f"unpacking it takes more than {MAX_SECONDS} s")

    def member(self):
        self.members -= 1
        if self.members < 0:
            raise _Unreadable(f"it holds more than {MAX_MEMBERS} files")


def _read_capped(f, budget):
    out = []
    while True:
        chunk = f.read(1 << 22)
        if not chunk:
            return b"".join(out)
        budget.take(len(chunk))
        out.append(chunk)


def _members(data, kind, budget):
    """(name, content) of what an archive holds; name is None for a compressed
    stream. Raises _Unreadable when it cannot be unpacked within budget."""
    try:
        if kind in ("gzip", "bz2", "xz"):
            if kind == "gzip":
                import gzip
                f = gzip.GzipFile(fileobj=io.BytesIO(data))
            elif kind == "bz2":
                import bz2
                f = bz2.BZ2File(io.BytesIO(data))
            else:
                import lzma
                f = lzma.LZMAFile(io.BytesIO(data))
            with f:
                content = _read_capped(f, budget)
            yield None, content
        elif kind == "zip":
            import zipfile
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                for info in zf.infolist():
                    budget.member()
                    if info.is_dir():
                        continue
                    if info.flag_bits & 0x1:
                        raise _Unreadable(f"its member {info.filename!r} is encrypted")
                    with zf.open(info) as f:
                        content = _read_capped(f, budget)
                    yield info.filename, content
        elif kind == "tar":
            import tarfile
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tf:
                for m in tf:
                    budget.member()
                    if not m.isfile():
                        continue
                    f = tf.extractfile(m)
                    if f is None:
                        continue
                    with f:
                        content = _read_capped(f, budget)
                    yield m.name, content
    except _Unreadable:
        raise
    except Exception as e:          # a corrupt or unsupported archive cannot be checked
        raise _Unreadable(f"it cannot be unpacked as {kind} ({type(e).__name__}: {e})") from None


# ------------------------------------------------------------- fingerprints --
class Fingerprints:
    """What the content checks compare against (see FINGERPRINTS above)."""

    KINDS = ("blobs", "raw", "norm", "lines")

    def __init__(self):
        self.blobs = set()      # git blob ids of the local-only files
        self.raw = set()        # SHA-256 of their bytes (and of what their archives hold)
        self.norm = set()       # SHA-256 of their normalised text
        self.lines = set()      # 8-byte hashes of their data lines
        self.seen = {}          # absolute path -> [size, mtime_ns, inode] when last hashed
        self.generation = None

    def __len__(self):
        return len(self.blobs)

    def add_file(self, data):
        self.blobs.add(_blob_id(data))
        self._add(data, 0, _Budget())

    def _add(self, data, depth, budget):
        self.raw.add(_sha(data))
        kind = _archive_kind(data)
        if kind:
            if depth < MAX_DEPTH:
                try:
                    for _, member in _members(data, kind, budget):
                        if len(member) >= MIN_FINGERPRINT_BYTES:
                            self._add(member, depth + 1, budget)
                except _Unreadable:
                    pass                # keep what was read; the raw bytes are fingerprinted
            return
        lines = _normalise(data)
        if lines is None:
            return
        text = b"\n".join(lines)
        if len(text) >= MIN_NORMALISED_BYTES:
            self.norm.add(_sha(text))
        self.lines.update(map(_lh, _data_lines(lines)))

    def union(self, other):
        new = Fingerprints()
        for k in self.KINDS:
            setattr(new, k, getattr(self, k) | getattr(other, k))
        new.seen = {**self.seen, **other.seen}
        return new

    def covers(self, other):
        return (all(getattr(other, k) <= getattr(self, k) for k in self.KINDS)
                and all(self.seen.get(p) == s for p, s in other.seen.items()))

    def to_json(self):
        lines = b"".join(sorted(self.lines))
        h = hashlib.sha256()
        for k in ("blobs", "raw", "norm"):
            h.update("\n".join(sorted(getattr(self, k))).encode() + b"\0")
        h.update(lines)
        self.generation = h.hexdigest()[:32]
        return json.dumps({
            "format": STORE_FORMAT,
            "about": "py/local_only.py: fingerprints of local-only (Kenya line-list) files. "
                     "Local to this machine; never commit. Entries are only ever added.",
            "updated": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "generation": self.generation,
            "blobs": sorted(self.blobs), "raw": sorted(self.raw), "norm": sorted(self.norm),
            "lines": b64encode(lines).decode("ascii"),
            "seen": self.seen,
        }, sort_keys=True, indent=0)

    @classmethod
    def from_json(cls, text):
        obj = json.loads(text)
        if not isinstance(obj, dict) or obj.get("format") != STORE_FORMAT:
            raise ValueError(f"unknown format {obj.get('format') if isinstance(obj, dict) else type(obj)}")
        fp = cls()
        for k in ("blobs", "raw", "norm"):
            v = obj[k]
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise ValueError(f"{k} is not a list of strings")
            setattr(fp, k, set(v))
        lines = b64decode(obj["lines"].encode("ascii"), validate=True)
        if len(lines) % 8:
            raise ValueError("lines is not a whole number of 8-byte hashes")
        fp.lines = {lines[i:i + 8] for i in range(0, len(lines), 8)}
        if not isinstance(obj["seen"], dict):
            raise ValueError("seen is not an object")
        fp.seen = obj["seen"]
        fp.generation = obj.get("generation") or None
        return fp


_OBJECT_FORMAT = {}


def _blob_id(data):
    """The id git gives a blob of these bytes (no filters)."""
    key = str(ROOT)
    if key not in _OBJECT_FORMAT:
        _OBJECT_FORMAT[key] = _ok("rev-parse", "--show-object-format") or "sha1"
    h = hashlib.new(_OBJECT_FORMAT[key])
    h.update(b"blob %d\0" % len(data))
    h.update(data)
    return h.hexdigest()


_STORE_DIRS = {}


def _store_dir():
    key = str(ROOT)
    if key not in _STORE_DIRS:
        d = Path(_run(["rev-parse", "--git-common-dir"]).strip())
        _STORE_DIRS[key] = (d if d.is_absolute() else ROOT / d) / STORE_DIR
    return _STORE_DIRS[key]


def store_path():
    """Where the fingerprints are kept: <git common dir>/local_only/fingerprints.json."""
    return _store_dir() / "fingerprints.json"


_STORE_CACHE = {}


def _load_store(path):
    """The stored fingerprints (none if there is no store yet). A store that
    exists but cannot be read stops the check: GuardError."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return Fingerprints()
    except OSError as e:
        raise GuardError(f"cannot read the fingerprint store {path}: {e}") from None
    sig = (st.st_size, st.st_mtime_ns, st.st_ino)
    hit = _STORE_CACHE.get(str(path))
    if hit and hit[0] == sig:
        return hit[1]
    try:
        fp = Fingerprints.from_json(path.read_text(encoding="utf-8"))
    except Exception as e:
        raise GuardError(
            f"the local-only fingerprint store {path} cannot be read ({type(e).__name__}: {e}). "
            "It remembers local-only files that were moved or deleted, so it is never replaced "
            "automatically: restore it, or move it aside and run "
            "`python3 py/local_only.py --refresh` where the local-only files are") from None
    _STORE_CACHE[str(path)] = (sig, fp)
    return fp


@contextlib.contextmanager
def _locked(d):
    """An exclusive lock on the store folder, for reading, merging and writing."""
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    if fcntl is None:
        yield
        return
    fd = os.open(d / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise OSError(f"{d / '.lock'} is held by another process") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def _write_private(path, text):
    """Write text to path atomically, readable by its owner only (0600)."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def refresh():
    """The fingerprints: the store, with the local-only files now on disk added
    and the result written back. Only ever adds: files that are gone leave
    their fingerprints in place."""
    path = store_path()
    fp = _load_store(path)
    fresh = Fingerprints()
    for rel in on_disk():
        f = ROOT / rel
        try:
            st = f.stat()
            if st.st_size < MIN_FINGERPRINT_BYTES:
                continue
            key, sig = str(f), [st.st_size, st.st_mtime_ns, st.st_ino]
            if fp.seen.get(key) == sig:
                continue
            data = f.read_bytes()
        except OSError as e:
            print(f"local_only: warning: cannot read {rel} to fingerprint it ({e})", file=sys.stderr)
            continue
        fresh.add_file(data)
        fresh.seen[key] = sig
    if not fresh.seen:
        return fp
    merged = fp.union(fresh)
    try:
        with _locked(path.parent):
            current = _load_store(path)          # another process may have added some
            if current.covers(fresh):
                return current
            merged = current.union(fresh)
            text = merged.to_json()
            if path.parent.exists():
                os.chmod(path.parent, 0o700)
            _write_private(path, text)
    except OSError as e:
        print(f"local_only: warning: could not save the fingerprints to {path} ({e}); "
              "this check uses them, later ones may not", file=sys.stderr)
    return merged


def fingerprints():
    """Git blob ids of the local-only files, now on disk or fingerprinted before."""
    return frozenset(refresh().blobs)


# ------------------------------------------------------------------ caches --
# Two caches beside the store, valid while the fingerprints (their generation)
# and these settings stay the same; deleting them only costs time.
#   clean:  blobs whose content matched nothing, with too few local-only lines
#           for the partial rule to apply whatever is public, so the four checks
#           of one dashboard update (and the validator's) read each file once;
#   public: for each committed file read as public (by blob id), the hashes of
#           the local-only data lines it holds.
def _cache_key(fp):
    if fp.generation is None:
        fp.to_json()
    return (f"v{CHECK_VERSION} {fp.generation} {MIN_LINE_CHARS} {PARTIAL_MIN_LINES} "
            f"{MIN_NORMALISED_BYTES} {MAX_DEPTH}")


def _clean_path():
    return _store_dir() / "clean"


def _clean_load(fp):
    try:
        first, _, rest = _clean_path().read_text(encoding="utf-8").partition("\n")
    except OSError:
        return set()
    return set(rest.split()) if first == _cache_key(fp) else set()


def _clean_add(fp, blobs):
    path = _clean_path()
    if not store_path().exists():        # nothing fingerprinted: nothing worth caching
        return
    with contextlib.suppress(OSError):
        with _locked(path.parent):
            ids = _clean_load(fp) | blobs
            if len(ids) > 200_000:
                ids = set(blobs)
            _write_private(path, _cache_key(fp) + "\n" + "\n".join(sorted(ids)) + "\n")


def _lines_in(data, fp):
    """Hashes of fp's data lines that are lines of this (public) file."""
    lines = _normalise(data)
    if not lines:
        return frozenset()
    have = fp.lines
    return frozenset(h for h in map(_lh, (ln for ln in lines if len(ln) >= MIN_LINE_CHARS)) if h in have)


def _public_path():
    return _store_dir() / "public"


def _public_load(fp):
    """{blob id: hashes of the local-only lines it holds} for the files read before."""
    try:
        first, _, rest = _public_path().read_text(encoding="utf-8").partition("\n")
    except OSError:
        return {}
    if first != _cache_key(fp):
        return {}
    known = {}
    try:
        for row in rest.splitlines():
            oid, _, enc = row.partition(" ")
            raw = b"" if enc == "-" else b64decode(enc.encode("ascii"), validate=True)
            if not oid or len(raw) % 8:
                return {}
            known[oid] = frozenset(raw[i:i + 8] for i in range(0, len(raw), 8))
    except ValueError:
        return {}
    return known


def _public_add(fp, new):
    path = _public_path()
    if not store_path().exists():
        return
    with contextlib.suppress(OSError):
        with _locked(path.parent):
            known = _public_load(fp)
            if len(known) > 200_000:
                known = {}
            known.update(new)
            rows = [f"{oid} {b64encode(b''.join(sorted(h))).decode('ascii') if h else '-'}"
                    for oid, h in sorted(known.items())]
            _write_private(path, _cache_key(fp) + "\n" + "\n".join(rows) + "\n")


# ------------------------------------------------------------ content check --
class _Blobs:
    """Blob contents through one `git cat-file --batch`."""

    def __init__(self):
        self.proc = None

    def get(self, name):
        """The content of a blob (an id, or <commit>:<path>); None if git has no
        such blob."""
        if "\n" in name:
            return None
        if self.proc is None:
            self.proc = subprocess.Popen(["git", "cat-file", "--batch"], cwd=ROOT, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            self.proc.stdin.write(name.encode("utf-8", "surrogateescape") + b"\n")
            self.proc.stdin.flush()
            head = self.proc.stdout.readline().split()
        except OSError as e:
            raise RuntimeError(f"git cat-file: {e}") from None
        if len(head) == 2 and head[1] in (b"missing", b"ambiguous"):
            return None
        if len(head) != 3:
            raise RuntimeError(f"git cat-file: unexpected output {b' '.join(head)[:80]!r}")
        size = int(head[2])
        data = self.proc.stdout.read(size)
        if len(data) != size or self.proc.stdout.read(1) != b"\n":
            raise RuntimeError("git cat-file: output ends in the middle of an object")
        return data if head[1] == b"blob" else None

    def close(self):
        if self.proc is not None:
            with contextlib.suppress(OSError):
                self.proc.stdin.close()
            self.proc.wait()
            self.proc = None


class _Public:
    """What is already public for one check: the files of a reference commit
    (HEAD for a commit, the remote's tip for a push)."""

    def __init__(self, refs, blobs, fp):
        self.refs = [r for r in refs if r]
        self.blobs = blobs
        self.fp = fp
        self._lines = None

    def previous(self, path):
        """Data-line hashes of path's version in the reference commit."""
        if not self.refs:
            return set()
        data = self.blobs.get(f"{self.refs[0]}:{path}")
        lines = _normalise(data) if data else None
        return set(map(_lh, _data_lines(lines))) if lines else set()

    def lines(self):
        """Hashes of the local-only data lines that are also lines of files in the
        reference commits. Every file there is read (not `git grep`, whose time
        grows with the number of lines sought), once: what each holds is kept by
        blob id in <store dir>/public until the fingerprints change."""
        if self._lines is None:
            oids = set()
            for ref in self.refs:
                for e in _git("ls-tree", "-r", "-z", "--full-tree", ref):
                    f = e.partition("\t")[0].split()
                    if len(f) == 3 and f[1] == "blob" and f[0] in ("100644", "100755"):
                        oids.add(f[2])
            known = _public_load(self.fp) if oids else {}
            new = {}
            for oid in sorted(oids - known.keys()):
                data = self.blobs.get(oid)
                if data is None:
                    raise _Unreadable("its lines could not be compared with the public files "
                                      f"(git cannot read blob {oid})")
                new[oid] = _lines_in(data, self.fp)
            if new:
                _public_add(self.fp, new)
                known.update(new)
            self._lines = frozenset().union(*(known[o] for o in oids))
        return self._lines


class _Ctx:
    def __init__(self, paths, public):
        self.paths = paths              # [path] or [old path, new path]
        self.public = public
        self.budget = _Budget()
        self.path_dependent = False     # the verdict used what is public: not cacheable


def _blocks(m, n):
    return m >= PARTIAL_MIN_LINES and (m >= PARTIAL_MIN_SHARE * n or m >= PARTIAL_ANY_SHARE_LINES)


def _partial(lines, fp, ctx, depth):
    data = _data_lines(lines)
    if len(data) < PARTIAL_MIN_LINES:
        return None
    every = set(map(_lh, data))
    hits = every & fp.lines
    if len(hits) < PARTIAL_MIN_LINES:
        return None
    ctx.path_dependent = True
    if depth == 0:                      # lines already in the file's previous version are public
        prev = ctx.public.previous(ctx.paths[0])
        every -= prev
        hits -= prev
    if not _blocks(len(hits), len(every)):
        return None
    public = hits & ctx.public.lines()  # local-only lines that public files hold too
    every -= public
    hits -= public
    if _blocks(len(hits), len(every)):
        return (f"{len(hits)} of its {len(every)} distinct data lines are lines of local-only files "
                "(a partial copy)")
    return None


def _scan(data, fp, ctx, depth=0):
    """Why this content is local-only, or None. Raises _Unreadable."""
    if fp.raw and _sha(data) in fp.raw:
        return "an exact copy of a local-only file"
    kind = _archive_kind(data)
    if kind:
        if depth >= MAX_DEPTH:
            raise _Unreadable(f"it holds archives nested more than {MAX_DEPTH} deep")
        rx = pattern()
        for name, content in _members(data, kind, ctx.budget):
            where = f"{kind} member {name!r}" if name else f"unpacked {kind}"
            if name and rx.search(name.replace("\\", "/")):
                return f"{where}: a local-only name"
            why = _scan(content, fp, ctx, depth + 1)
            if why:
                return f"{where}: {why}"
        return None
    if not fp.raw:
        return None
    lines = _normalise(data)
    if lines is None:
        return None
    if fp.norm and _sha(b"\n".join(lines)) in fp.norm:
        return "the same text as a local-only file (byte-order mark, line endings and trailing whitespace aside)"
    if fp.lines:
        return _partial(lines, fp, ctx, depth)
    return None


REASONS = {}        # path -> why the content checks refused it (the command line prints these)


def _check_contents(todo, fp, refs):
    """{path: reason} for the (paths, blob) in todo whose content is local-only
    or cannot be checked."""
    found = {}
    clean = _clean_load(fp) if fp.raw else set()
    verdicts, newly_clean = {}, set()
    blobs = _Blobs()
    public = _Public(refs, blobs, fp)
    try:
        for paths, blob in todo:
            path = paths[-1]
            if blob in clean:
                continue
            if blob in verdicts:                    # the same content under another name
                why = verdicts[blob]
                if why:
                    found[path] = why
                continue
            data = blobs.get(blob)
            if data is None:
                found[path] = "cannot be checked: git cannot read its content"
                continue
            ctx = _Ctx(paths, public)
            try:
                why = _scan(data, fp, ctx)
            except _Unreadable as e:
                found[path] = f"cannot be checked: {e}"
                continue
            if why:
                found[path] = why
            if not ctx.path_dependent:
                verdicts[blob] = why
                if not why:
                    newly_clean.add(blob)
    finally:
        blobs.close()
    if newly_clean and fp.raw:
        _clean_add(fp, newly_clean)
    return found


def _raw(*args):
    """(paths, blob, mode) for each file of `git <args>` run with --raw -z
    --no-abbrev: paths is [path], or [source, destination] for a rename or a copy."""
    toks = _git(*args)
    out, i = [], 0
    while i < len(toks):
        tok = toks[i].lstrip("\n")
        i += 1
        if not tok:
            continue
        meta = tok[1:].split()
        if not tok.startswith(":") or tok.startswith("::") or len(meta) != 5:
            raise RuntimeError(f"git {args[0]}: unexpected output {tok[:80]!r}")
        n = 2 if meta[4][:1] in ("R", "C") else 1
        paths = toks[i:i + n]
        i += n
        if len(paths) != n:
            raise RuntimeError(f"git {args[0]}: output ends in the middle of an entry")
        out.append((paths, meta[3], meta[1]))
    return out


def _flag(entries, refs=(), content=None):
    """Destination paths of entries that are local-only: by name (for a rename
    or a copy, also by its source name), or by content. content (default: the
    entries) are the entries whose content is read; refs are the commits whose
    files count as public for the partial-copy rule."""
    rx = pattern()
    fp = refresh()
    found = {}
    for paths, blob, _ in entries:
        if any(rx.search(p.replace("\\", "/")) for p in paths):
            found[paths[-1]] = None
        elif blob in fp.blobs:
            found[paths[-1]] = "an exact copy of a local-only file"
    todo = []
    for paths, blob, mode in (entries if content is None else content):
        if paths[-1] in found or mode == "160000" or not blob.strip("0"):
            continue                            # found already; a submodule; nothing
        if fp.raw or paths[-1].lower().endswith(ARCHIVE_SUFFIXES):
            todo.append((paths, blob))          # no fingerprints yet: archives' member names only
    if todo:
        found.update(_check_contents(todo, fp, refs))
    REASONS.update((p, why) for p, why in found.items() if why)
    return sorted(found)


def _head():
    return ["HEAD"] if _ok("rev-parse", "--verify", "-q", "HEAD") else []


def _public_base():
    """The remote commit that this checkout's files are measured against: the
    branch's upstream, else origin/HEAD, else the newest remote-tracking branch."""
    for ref in ("@{upstream}", "refs/remotes/origin/HEAD"):
        sha = _ok("rev-parse", "--verify", "-q", ref)
        if sha:
            return [sha]
    sha = _ok("for-each-ref", "--sort=-committerdate", "--count=1", "--format=%(objectname)", "refs/remotes")
    return [sha] if sha else []


def staged():
    """Local-only files staged for the next commit (added, copied, modified, renamed).
    -M: renames are found whatever diff.renames says, so a local-only file renamed
    to an innocent name is still caught by its old name."""
    return _flag(_raw("diff", "--cached", "--raw", "-z", "--no-abbrev", "-M", "--diff-filter=ACMRT"),
                 _head())


def tracked():
    """Local-only files git tracks or has staged: every one by name and blob id,
    and by content those that differ from the remote (all of them, without one)."""
    entries = []
    for e in _git("ls-files", "-s", "-z"):
        meta, _, path = e.partition("\t")
        f = meta.split()
        if len(f) != 3 or not path:
            raise RuntimeError(f"git ls-files: unexpected output {e[:80]!r}")
        entries.append(([path], f[1], f[0]))
    base = _public_base()
    against = base[0] if base else _run(["hash-object", "-t", "tree", "--stdin"], input="").strip()
    changed = _raw("diff-index", "--cached", "--raw", "-z", "--no-abbrev", "-M", "--diff-filter=ACMRT", against)
    return _flag(entries, base, content=changed)


def in_commits(*revs, refs=None):
    """Local-only files that the commits `git log revs` selects add or change."""
    return _flag(_raw("log", "--raw", "-z", "--no-abbrev", "-M", "--format=", "-m",
                      "--diff-filter=ACMRT", *revs),
                 _public_base() if refs is None else refs)


def unpushed(rev="HEAD"):
    """Local-only files in commits on rev that no remote-tracking branch has."""
    return in_commits(rev, "--not", "--remotes")


def pre_push(lines):
    """Local-only files in what a push sends. lines are what git gives a pre-push
    hook on stdin: <local ref> <local sha> <remote ref> <remote sha>."""
    found = set()
    for line in lines:
        f = line.split()
        if len(f) != 4:
            continue
        _, local_sha, _, remote_sha = f
        if not local_sha.strip("0"):
            continue                    # deleting a remote branch sends nothing
        if remote_sha.strip("0") and _ok("cat-file", "-e", f"{remote_sha}^{{commit}}") is not None:
            found.update(in_commits(f"{remote_sha}..{local_sha}", refs=[remote_sha]))
            continue
        found.update(in_commits(local_sha, "--not", "--remotes"))   # the remote tip is not here
    return sorted(found)


# --------------------------------------------------------------------- hooks --
def hooks_dir():
    d = Path(_run(["rev-parse", "--git-path", "hooks"]).strip())
    return d if d.is_absolute() else ROOT / d


def hooks_status():
    """Problems with the installed hooks: missing, or different from py/hooks/."""
    problems = []
    d = hooks_dir()
    for name in HOOKS:
        src, dst = HOOK_SRC / name, d / name
        if not dst.is_file():
            problems.append(f"{name} hook not installed")
        elif dst.read_bytes() != src.read_bytes():
            problems.append(f"{name} hook differs from py/hooks/{name}")
        elif not os.access(dst, os.X_OK):
            problems.append(f"{name} hook is not executable")
    return problems


def install_hooks():
    d = hooks_dir()
    d.mkdir(parents=True, exist_ok=True)
    for name in HOOKS:
        src, dst = HOOK_SRC / name, d / name
        if dst.is_file() and dst.read_bytes() != src.read_bytes():
            bak = d / f"{name}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
            dst.rename(bak)
            print(f"kept the previous {name} hook as {bak}")
        shutil.copyfile(src, dst)
        dst.chmod(0o755)
        print(f"installed {dst}")


def _write_atomic(path, text):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ---------------------------------------------------------------------- main --
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("paths", nargs="*")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--stdin", action="store_true", help="read paths from stdin, one per line")
    g.add_argument("--staged", action="store_true", help="check the paths git has staged")
    g.add_argument("--tracked", action="store_true", help="check every path git tracks")
    g.add_argument("--unpushed", action="store_true", help="check the commits no remote has")
    g.add_argument("--pre-push", action="store_true", help="check a pre-push hook's stdin")
    g.add_argument("--refresh", action="store_true", help="fingerprint the local-only files on disk")
    g.add_argument("--gitignore", action="store_true", help="print the .gitignore block")
    g.add_argument("--ere", action="store_true", help="print the hooks' fallback rule")
    g.add_argument("--install-hooks", action="store_true", help="install py/hooks/* in git")
    g.add_argument("--hooks-status", action="store_true", help="check the installed hooks")
    ap.add_argument("--write", action="store_true", help="with --gitignore: write it into .gitignore")
    args = ap.parse_args()
    try:
        if args.gitignore:
            if args.write:
                print(".gitignore updated" if write_gitignore() else ".gitignore already current")
            else:
                sys.stdout.write(gitignore_block())
            return 0
        if args.ere:
            print(ere())
            return 0
        if args.install_hooks:
            install_hooks()
            return 0
        if args.hooks_status:
            problems = hooks_status()
            for p in problems:
                print(p)
            return 1 if problems else 0
        if args.refresh:
            n, fp = len(on_disk()), refresh()
            print(f"{n} local-only file(s) on disk; {store_path()} holds {len(fp.blobs)} file(s) "
                  f"and {len(fp.lines)} distinct data line(s)")
            return 0
        if args.staged:
            found = staged()
        elif args.tracked:
            found = tracked()
        elif args.unpushed:
            found = unpushed()
        elif args.pre_push:
            found = pre_push(sys.stdin.read().splitlines())
        else:
            paths = list(args.paths)
            if args.stdin:
                paths += [line.rstrip("\n") for line in sys.stdin if line.strip()]
            found = local_only(paths)
    except Exception as e:          # fail closed: a crash must never read as "nothing found"
        print(f"local_only: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    for p in found:
        if REASONS.get(p):
            print(f"local_only: {p}: {REASONS[p]}", file=sys.stderr)
        print(p)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
