"""Star Fox 64 EEPROM saves: a cartridge (big-endian) and Starship's default.sav (little-endian).

Layout (include/sf64save.h in the decomp and Starship): two copies, 0x100 bytes each (save, backup).
Each copy is SaveData (0xFE bytes) followed by a u16 checksum. Starship declares its bit-packed
fields so that every byte matches the cartridge; the only multi-byte values are the ten u16
rankingMedal entries at 0x4A and the checksum at 0xFE, which a little-endian PC writes reversed.

The checksum (Save_Checksum in fox_save.c) runs over the raw SaveData bytes and always has 0x95 as
its high byte, so it also says which byte order a file is in.
"""

SIZE = 0x200
COPY = 0x100
DATA = 0xFE
MEDALS = (0x4A, 10)            # offset, count of u16


def checksum(data):
    v = 0
    for b in data[:DATA]:
        v ^= b
        v = (v << 1) & 0xFFFF
        v = (v & 0xFE) | ((v >> 8) & 1)
    return (v & 0xFF) | 0x9500


def _blank(copy):
    return len(set(copy)) <= 1


def _swap_copy(copy):
    out = bytearray(copy)
    off, n = MEDALS
    for i in range(n):
        p = off + 2 * i
        out[p:p + 2] = out[p:p + 2][::-1]
    return out


def _check(data, order):
    if len(data) < SIZE:
        raise ValueError("not a Star Fox 64 save")
    for c in range(0, SIZE, COPY):
        copy = bytes(data[c:c + COPY])
        if _blank(copy):
            continue
        # Each game sums the bytes it holds in memory: cartridge order on a cartridge, PC order
        # in Starship. So a copy is checked against its own bytes, in its own byte order.
        if int.from_bytes(copy[DATA:COPY], order) != checksum(copy):
            raise ValueError(f"Star Fox 64 save copy at 0x{c:03x} fails its checksum "
                             "(wrong byte order or not a Star Fox 64 save)")


def _to_other(data, order):
    """Both copies from `order` to the other byte order, checksums recomputed for the result."""
    other = "little" if order == "big" else "big"
    out = bytearray()
    for c in range(0, SIZE, COPY):
        copy = bytes(data[c:c + COPY])
        if _blank(copy):
            out += copy
            continue
        body = bytes(_swap_copy(copy)[:DATA])
        out += body + checksum(body).to_bytes(2, other)
    return bytes(out)


# Cartridge order inside an N64 EEPROM chip image ("<chip format>|sf64").
def raw_from_chip(chip):
    return bytes(chip[:SIZE])


def chip_with(chip, raw):
    return bytes(raw) + (bytes(chip[SIZE:]) if chip and len(chip) > SIZE else b"\xff" * (0x800 - SIZE))


def chip_check(chip):
    _check(raw_from_chip(chip), "big")


# Starship's default.sav ("lus-sf64").
def lus_raw(data):
    if len(data) != SIZE:
        raise ValueError(f"not a Starship save ({len(data)} bytes)")
    _check(data, "little")
    return _to_other(data, "little")


def lus_with(raw, existing=None):
    return _to_other(raw, "big")


def lus_check(data):
    _check(data, "little")


def byte_order(data):
    """'big', 'little', or None when the file cannot tell (blank, or not a Star Fox 64 save)."""
    if len(data) < SIZE or all(_blank(data[c:c + COPY]) for c in range(0, SIZE, COPY)):
        return None
    passes = []
    for order in ("big", "little"):
        try:
            _check(data, order)
            passes.append(order)
        except ValueError:
            pass
    return passes[0] if len(passes) == 1 else None       # a 0x9595 checksum reads both ways
