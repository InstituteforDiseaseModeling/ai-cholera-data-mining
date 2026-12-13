#!/usr/bin/env python3
"""Shared by the dashboard's coverage figures: which rows a country's figures
draw, how a figure is written, and the time window it records.

A country's figures draw only rows whose Location is in that country
(belongs()). data/ZAF/cholera_data_jhu.csv holds one AFR::ZWE row, 35,931
Zimbabwe cases from 2008-09, which the figures used to draw as South Africa's
national series.

Every coverage figure records the last date its time window reaches in a PNG
text chunk (WindowEnd, YYYY-MM-DD). py/validate_dashboard.py reads it and fails
a build whose figures stop short of the latest observation: the heatmaps and
the per-country timelines once ended at a hard-coded 2025-12-31 while the data
ran through November 2026, and nothing noticed.

Windows end at a month or a year boundary, never at today's date, so an
unchanged figure stays byte-identical across rebuilds and its cache-busting
stamp does not change.
"""
import calendar
import os
import re
import struct
from datetime import date
from pathlib import Path

import scope

KEY = "WindowEnd"


def belongs(iso):
    """Regex for the Locations in country iso: PREFIX::ISO and anything below it,
    for the prefixes py/scope.py accepts for iso (AFR, and EMR for Somalia's
    JHU rows; SEAR for the pilots), the same rule as scope.location_belongs()."""
    alts = "|".join(re.escape(p) for p in scope.accept_prefixes(iso))
    return re.compile(rf"^(?:{alts})::{re.escape(iso)}(?:::|$)")


def month_end(d=None):
    d = d or date.today()
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def save_png(fig, path, window_end, dpi):
    """Save `fig` as PNG through a temp file and rename (a reader never sees a
    half-written figure), recording `window_end` (a date)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.stem}.{os.getpid()}.tmp.png")
    fig.savefig(tmp, dpi=dpi, format="png", bbox_inches="tight",
                metadata={KEY: window_end.isoformat()})
    tmp.replace(path)


def png_text(path):
    """The PNG's tEXt chunks before the image data, as {key: value}."""
    out = {}
    with open(path, "rb") as fh:
        if fh.read(8) != b"\x89PNG\r\n\x1a\n":
            raise ValueError(f"{path}: not a PNG")
        while True:
            head = fh.read(8)
            if len(head) < 8:
                break
            length, kind = struct.unpack(">I4s", head)
            if kind in (b"IDAT", b"IEND"):
                break
            body = fh.read(length)
            fh.seek(4, 1)                                  # CRC
            if kind == b"tEXt" and b"\0" in body:
                k, v = body.split(b"\0", 1)
                out[k.decode("latin-1")] = v.decode("latin-1")
    return out


def window_end(path):
    """The figure's recorded window end (YYYY-MM-DD), or None."""
    return png_text(path).get(KEY)
