"""Super Mario 64 EEPROM saves: a cartridge (big-endian) and a libultraship PC port (Ghostship).

Ghostship writes the game's save buffer to default.sav exactly as it sits in a little-endian
PC's memory, so every 2- and 4-byte field is reversed compared with a cartridge. Plain chip
files and RetroArch keep cartridge order. Layout (src/game/save_file.h in the decomp and
Ghostship):

  0x000  4 save files x 2 copies, 0x38 bytes each:
         capLevel u8, capArea u8, capPos 3 x s16, flags u32, courseStars[25], coinScores[15],
         magic u16 (0x4441 "DA"), checksum u16 (sum of the block's bytes before it)
  0x1C0  main-menu data (coin score ages, sound mode), cartridge: 2 copies of 0x20 bytes

The raw form is the four save files (both copies) in cartridge order. The menu block is not
carried across: Ghostship keeps its own data after its first menu copy, so each app keeps
its own menu block (sound mode and high-score ages only).
"""

FILES_END = 0x1C0
BLOCK = 0x38
MAGIC = 0x4441
FIELDS = ((2, 2), (4, 2), (6, 2), (8, 4), (0x34, 2), (0x36, 2))   # (offset, size) of multi-byte fields
MENU_MAGIC = 0x4849
SIZE = 0x200


def _flip(data):
    """Save files from one byte order to the other (the same operation both ways)."""
    out = bytearray(data[:FILES_END])
    for b in range(0, FILES_END, BLOCK):
        for off, n in FIELDS:
            out[b + off:b + off + n] = out[b + off:b + off + n][::-1]
    return bytes(out)


def check_files(files):
    """files: the save-file area in cartridge order. Raise unless every written copy has the
    "DA" marker and a correct checksum. Unwritten copies (all one byte value) are fine."""
    if len(files) != FILES_END:
        raise ValueError("not a Super Mario 64 save")
    for b in range(0, FILES_END, BLOCK):
        blk = files[b:b + BLOCK]
        if len(set(blk)) <= 1:
            continue
        magic = int.from_bytes(blk[0x34:0x36], "big")
        chk = int.from_bytes(blk[0x36:0x38], "big")
        if magic != MAGIC:
            raise ValueError(f"Super Mario 64 save block at 0x{b:03x} has no save marker "
                             "(wrong byte order or not a Mario 64 save)")
        if chk != sum(blk[:0x36]) & 0xFFFF:
            raise ValueError(f"Super Mario 64 save block at 0x{b:03x} fails its checksum")


def _fresh_menu(big):
    """A main-menu copy as the game writes it with default settings."""
    m = bytearray(0x20)
    order = "big" if big else "little"
    m[0x1C:0x1E] = MENU_MAGIC.to_bytes(2, order)
    m[0x1E:0x20] = (sum(m[:0x1E]) & 0xFFFF).to_bytes(2, order)
    return bytes(m)


# Cartridge order, inside an N64 EEPROM chip image (composed as "<chip format>|sm64").
def raw_from_chip(chip):
    return bytes(chip[:FILES_END])


def chip_with(chip, raw):
    base = bytes(chip[:SIZE]) if chip and len(chip) >= SIZE else b"\0" * FILES_END + _fresh_menu(True) * 2
    out = bytes(raw) + base[FILES_END:SIZE]
    return out + (bytes(chip[SIZE:]) if chip and len(chip) > SIZE else b"\xff" * (0x800 - SIZE))


def chip_check(chip):
    check_files(raw_from_chip(chip))


# Ghostship's default.sav (little-endian fields): format "lus-sm64".
def lus_raw(data):
    if len(data) != SIZE:
        raise ValueError(f"not a Ghostship save ({len(data)} bytes)")
    return _flip(data)


def lus_with(raw, existing=None):
    tail = bytes(existing[FILES_END:SIZE]) if existing is not None and len(existing) == SIZE \
        else _fresh_menu(False) + b"\0" * 0x20
    return _flip(raw) + tail


def lus_check(data):
    check_files(lus_raw(data))


def byte_order(data):
    """'big' (cartridge), 'little' (Ghostship) or None when the file cannot tell (blank, or
    not a Mario 64 save)."""
    if len(data) < FILES_END or all(len(set(data[b:b + BLOCK])) <= 1 for b in range(0, FILES_END, BLOCK)):
        return None
    for order, files in (("big", bytes(data[:FILES_END])), ("little", _flip(data))):
        try:
            check_files(files)
            return order
        except ValueError:
            pass
    return None
