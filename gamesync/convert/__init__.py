"""Save converters: one game's save stored in different formats by different apps.

Every format converts to and from a common "raw" form of the save. A link between two apps with
different formats copies the newest save across through it. Nothing is written unless:
  * the source passes its game's own checks (slot checksums, Jak bank checksum, card ECC),
  * converting the source back gives exactly the source (nothing would be lost on the way),
  * the new file passes the same checks and reads back as the same save.

Format names:
  n64:<chip>                       a plain save-chip file (eeprom, sram, flash)
  retroarch-n64:<chip>             that chip inside a RetroArch Mupen64Plus .srm
  <chip format>|oot.<region>:<n>   Ocarina of Time slot n inside an SRAM format
  <chip format>|mm:<n>             Majora's Mask file n inside a flash format
  soh:json / 2ship:json            one Ship of Harkinian / 2 Ship 2 Harkinian save file
  opengoal:<game> / ps2card:<game> one Jak save bank (OpenGOAL file / PCSX2 card file)
  <eeprom format>|sm64             Super Mario 64's four save files inside a cartridge EEPROM
  lus-sm64                         the same in Ghostship's default.sav (little-endian fields)
  <eeprom format>|sf64 / lus-sf64  Star Fox 64 in a cartridge EEPROM / in Starship's default.sav
  nds-raw / nds-dsv                a DS save as a raw .sav / as DraStic's and DeSmuME's .dsv (footer)
"""
from . import n64, nds, ps2, sf64, sm64, zelda


# Games with a slot converter: N64 game code (first three letters) or title -> (codec, save chip).
GAME_CODECS = {"CZL": ("oot", "sram"), "NZS": ("mm", "flash"), "NSM": ("sm64", "eeprom"),
               "NFX": ("sf64", "eeprom")}
SLOTS = {"oot": 3, "mm": 2}             # save files each game has (games not listed: whole save)

GAME_TITLES = {"thelegendofzeldaocarinaoftime": ("oot", "sram"), "legendofzeldaocarinaoftime": ("oot", "sram"),
               "thelegendofzeldamajorasmask": ("mm", "flash"), "legendofzeldamajorasmask": ("mm", "flash"),
               "supermario64": ("sm64", "eeprom"), "starfox64": ("sf64", "eeprom"),
               "lylatwars": ("sf64", "eeprom")}


class CannotConvert(Exception):
    """The save cannot be converted safely; the link leaves it alone."""


def _base(name):
    if name in nds.FORMATS:
        return nds.FORMATS[name]
    f = n64.FORMATS.get(name)
    if f:
        return f
    if name == "soh:json":
        return {"to_raw": zelda.soh_raw, "from_raw": zelda.soh_with, "equal": zelda.json_equal}
    if name == "lus-sf64":
        return {"to_raw": sf64.lus_raw, "from_raw": sf64.lus_with, "check": sf64.lus_check}
    if name == "lus-sm64":
        return {"to_raw": sm64.lus_raw, "from_raw": sm64.lus_with, "check": sm64.lus_check}
    if name == "2ship:json":
        return {"to_raw": zelda.ship_raw, "from_raw": zelda.ship_with, "equal": zelda.json_equal}
    kind, _, game = name.partition(":")
    if kind in ("opengoal", "ps2card") and game in ps2.BANK_SIZE:
        if kind == "opengoal":
            return {"to_raw": lambda d: ps2.bank_raw(d, game),
                    "from_raw": lambda raw, ex=None: raw,
                    "check": lambda d: ps2.bank_state(d, game)}
        return {"to_raw": lambda d: ps2.bank_raw(d, game),
                "from_raw": lambda raw, ex=None: ps2.bank_for_card(raw, game, ex),
                "check": lambda d: ps2.bank_state(d, game)}
    raise CannotConvert(f"no converter for the {name} format")


def _fmt(name):
    """{to_raw, from_raw, check, equal} for a format name, composing chip + game slot formats."""
    container, sep, codec = name.partition("|")
    outer = _base(container)
    if not sep:
        return outer
    game, _, slot = codec.partition(":")
    slot = int(slot) if slot else None
    game, _, region = game.partition(".")
    if game == "sm64":
        get, put, check = sm64.raw_from_chip, sm64.chip_with, sm64.chip_check
    elif game == "sf64":
        get, put, check = sf64.raw_from_chip, sf64.chip_with, sf64.chip_check
    elif game == "oot":
        get, put, check = (lambda chip: zelda.oot_raw_from_chip(chip, slot, region),
                           lambda chip, raw: zelda.oot_chip_with(chip, slot, raw, region), zelda.oot_check)
    elif game == "mm":
        get, put, check = (lambda chip: zelda.mm_raw_from_chip(chip, slot),
                           lambda chip, raw: zelda.mm_chip_with(chip, slot, raw), zelda.mm_check)
    else:
        raise CannotConvert(f"no converter for {game} saves")

    def to_raw(data):
        return get(outer["to_raw"](data))

    def from_raw(raw, existing=None):
        chip = outer["to_raw"](existing) if existing is not None else None
        return outer["from_raw"](put(chip, raw), existing)

    return {"to_raw": to_raw, "from_raw": from_raw, "check": lambda d: check(outer["to_raw"](d))}


def to_raw(fmt, data):
    try:
        return _fmt(fmt)["to_raw"](data)
    except (KeyError, IndexError, TypeError, AttributeError) as ex:
        raise CannotConvert(f"the {fmt} save could not be read ({ex})")


def from_raw(fmt, raw, existing=None):
    try:
        return _fmt(fmt)["from_raw"](raw, existing)
    except (KeyError, IndexError, TypeError, AttributeError) as ex:
        raise CannotConvert(f"a {fmt} save could not be made ({ex})")


def check(fmt, data):
    """Raise unless the save passes its game's own checks (checksums, ECC)."""
    f = _fmt(fmt)
    if f.get("check"):
        f["check"](data)
    else:
        f["to_raw"](data)                        # reading it is the check (sizes, slot checksums)


def equal(fmt, a, b):
    """Same save. For one slot inside a bigger file (an N64 save holding three Ocarina files and
    a controller pak), only that slot counts: the rest may differ between copies."""
    f = _fmt(fmt)
    if f.get("equal"):
        return f["equal"](a, b)
    if "|" in fmt:
        return f["to_raw"](a) == f["to_raw"](b)
    return a == b


def is_blank(fmt, data):
    """True when the save has no progress: an empty slot or bank, or erased save memory."""
    raw = to_raw(fmt, data)
    return not raw or len(set(raw)) <= 1


BLANKS = {"soh:json": zelda.soh_blank, "2ship:json": zelda.ship_blank}


def convert(src_fmt, src, dst_fmt, dst_existing=None, template=None):
    """`src` (in src_fmt) as a dst_fmt file. Raises CannotConvert unless every check passes.
    `template`: when the destination has no file yet, another file of the same app to copy the
    layout from (it is emptied first; nothing of its save is kept)."""
    try:
        if dst_existing is None and template is not None and dst_fmt in BLANKS:
            dst_existing = BLANKS[dst_fmt](template)
        check(src_fmt, src)
        raw = to_raw(src_fmt, src)
        if not equal(src_fmt, from_raw(src_fmt, raw, src), src):
            raise CannotConvert(f"the {src_fmt} save does not convert back to itself")
        out = from_raw(dst_fmt, raw, dst_existing)
        check(dst_fmt, out)
        if to_raw(dst_fmt, out) != raw:
            raise CannotConvert(f"the converted {dst_fmt} save does not read back the same")
        return out
    except ValueError as ex:
        raise CannotConvert(str(ex))


def same_save(a_fmt, a, b_fmt, b):
    """True when two files in (maybe different) formats hold the same save."""
    try:
        if a_fmt == b_fmt:
            return equal(a_fmt, a, b)
        return to_raw(a_fmt, a) == to_raw(b_fmt, b)
    except (CannotConvert, ValueError):
        return False
