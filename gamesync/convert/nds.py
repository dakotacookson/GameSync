"""Nintendo DS battery saves: a raw save and DeSmuME's .dsv, which DraStic uses.

  nds-raw   the save chip's contents, nothing else (.sav: melonDS, no$gba, most cores)
  nds-dsv   the raw save followed by DeSmuME's 122-byte footer (.dsv: DraStic, DeSmuME)

The footer is an 82-byte text marker ("|<--Snip above here to create a raw sav by excluding
this DeSmuME savedata footer:"), six little-endian u32s (size, padded size, type, address size,
memory size, version) and the 16-byte tag "|-DESMUME SAVE-|". DraStic also reads a .dsv with no
footer at all (a raw save renamed), and that is what it gets when there was no footer before.

DS saves have no checksum common to every game, so the checks are structural: a save is a whole
save chip (a power of two from 512 bytes to 16 MB), a footer must describe the data in front of
it, and a footer is never moved onto a save of a different size (it records the save chip).
"""
import struct

SNIP = b"|<--Snip above here to create a raw sav by excluding this DeSmuME savedata footer:"
COOKIE = b"|-DESMUME SAVE-|"
FIELDS = 24
FOOTER = len(SNIP) + FIELDS + len(COOKIE)          # 122
MIN_SIZE, MAX_SIZE = 512, 16 * 1024 * 1024


def check_raw(raw):
    n = len(raw)
    if n < MIN_SIZE or n > MAX_SIZE or n & (n - 1):
        raise ValueError(f"not a DS save ({n} bytes; a DS save chip is 512 bytes to 16 MB, a power of two)")
    return raw


def split(data):
    """(raw save, footer or None). Raises if a footer is there but does not describe the data."""
    if len(data) >= FOOTER and data.endswith(COOKIE) and data[-FOOTER:-FOOTER + len(SNIP)] == SNIP:
        raw, footer = data[:-FOOTER], data[-FOOTER:]
        size, padded = struct.unpack_from("<II", footer, len(SNIP))
        if padded != len(raw) or size > len(raw):
            raise ValueError(f"the DraStic/DeSmuME footer describes {padded} bytes, but {len(raw)} come before it")
        return check_raw(raw), footer
    return check_raw(data), None


def raw_to_raw(data):
    return check_raw(data)


def dsv_raw(data):
    return split(data)[0]


def dsv_with(raw, existing=None):
    """A .dsv holding `raw`: the existing footer is kept when it records this save size; a .dsv
    that had no footer (or no file yet) gets the raw save alone, which DraStic reads as it is."""
    check_raw(raw)
    footer = None
    if existing:
        try:
            old_raw, footer = split(existing)
        except ValueError:
            footer = None                              # an unreadable old file: replaced by a plain save
        else:
            if footer is not None and len(old_raw) != len(raw):
                raise ValueError(f"the DraStic save is for a {len(old_raw)}-byte save chip, this save is "
                                 f"{len(raw)} bytes: they are not the same game's save")
    return raw + footer if footer else raw


def dsv_equal(a, b):
    return dsv_raw(a) == dsv_raw(b)


FORMATS = {
    "nds-raw": {"to_raw": raw_to_raw, "from_raw": lambda raw, existing=None: check_raw(raw), "check": raw_to_raw},
    "nds-dsv": {"to_raw": dsv_raw, "from_raw": dsv_with, "check": dsv_raw, "equal": dsv_equal},
}
