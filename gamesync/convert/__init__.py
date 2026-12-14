"""Save converters: one game's save stored in different formats by different apps.

Every format converts to and from the game's raw save (for N64 games, the contents of the
cartridge's save chip). A link between two apps with different formats copies the newest
save across through the raw save. GameSync only writes a converted save when converting it
back gives exactly what it started from, so a converter can never quietly lose progress.

Formats are named "<kind>" or "<kind>:<part>", e.g. "n64:flash" (a plain flash-chip file, as
Zelda64Recompiled keeps) or "retroarch-n64:flash" (the flash part of a RetroArch .srm).
"""
from . import n64

FORMATS = {}
FORMATS.update(n64.FORMATS)


class CannotConvert(Exception):
    """The save cannot be converted safely; the link leaves it alone."""


def _fmt(name):
    f = FORMATS.get(name)
    if not f:
        raise CannotConvert(f"no converter for the {name} format")
    if not f.get("verified"):
        raise CannotConvert(f"the {name} converter has not been checked against real saves yet")
    return f


def to_raw(fmt, data):
    return _fmt(fmt)["to_raw"](data)


def from_raw(fmt, raw, existing=None):
    """The file for `fmt` holding `raw`; `existing` is the app's current file, whose other
    parts (e.g. a RetroArch .srm's controller pak) are kept."""
    return _fmt(fmt)["from_raw"](raw, existing)


def convert(src_fmt, src, dst_fmt, dst_existing=None):
    """`src` (in src_fmt) as a dst_fmt file. Raises CannotConvert unless both directions are exact."""
    raw = to_raw(src_fmt, src)
    if from_raw(src_fmt, raw, src) != src:
        raise CannotConvert(f"the {src_fmt} save does not convert back to itself")
    out = from_raw(dst_fmt, raw, dst_existing)
    if to_raw(dst_fmt, out) != raw:
        raise CannotConvert(f"the converted {dst_fmt} save does not read back the same")
    return out


def same_save(a_fmt, a, b_fmt, b):
    """True when two files in (maybe different) formats hold the same save."""
    if a_fmt == b_fmt:
        return a == b
    try:
        return to_raw(a_fmt, a) == to_raw(b_fmt, b)
    except (CannotConvert, ValueError):
        return False
