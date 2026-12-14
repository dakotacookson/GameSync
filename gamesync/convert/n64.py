"""N64 cartridge saves.

A plain save-chip file (Zelda64Recompiled's mm.n64.us.1.0.bin, SpaghettiKart's default.sav)
holds the chip's bytes as the console sees them. RetroArch's Mupen64Plus-Next and ParaLLEl cores
keep all of a game's save memory in one 296,960-byte .srm (mupen64plus-libretro-nx,
libretro_memory.h):

    0x00000  EEPROM            0x800
    0x00800  4 controller paks 4 x 0x8000
    0x20800  SRAM              0x8000
    0x28800  FlashRAM          0x20000

SRAM and FlashRAM are stored with each 4-byte word reversed (the core keeps them in host order:
mem[addr ^ S8]); EEPROM is stored as-is. All three checked on real saves: Majora's Mask (flash,
Zelda64Recompiled vs RetroArch), Ocarina of Time (SRAM: valid slot checksums once swapped) and
Mario Kart 64 (EEPROM: SpaghettiKart vs RetroArch, same layout byte for byte).
"""
import os
import struct

SRM_SIZE = 0x48800
PARTS = {"eeprom": (0x0, 0x800), "sram": (0x20800, 0x8000), "flash": (0x28800, 0x20000)}
CHIP_SIZES = {"eeprom": (0x200, 0x800), "sram": (0x8000,), "flash": (0x20000,)}
SWAPPED = {"eeprom": False, "sram": True, "flash": True}
MEMPAK = (0x800, 0x8000)


def _swap32(b):
    b = bytes(b)
    return b"".join(b[i:i + 4][::-1] for i in range(0, len(b), 4))


def _pad_eeprom(b):
    """EEPROM saves are 512 bytes (4 Kbit) or 2 KB (16 Kbit): compared as 2 KB, unused = 0xFF."""
    return bytes(b) + b"\xff" * (0x800 - len(b))


def _plain(part):
    def to_raw(data):
        if len(data) not in CHIP_SIZES[part]:
            raise ValueError(f"not an N64 {part} save ({len(data)} bytes)")
        return _pad_eeprom(data) if part == "eeprom" else bytes(data)

    def from_raw(raw, existing=None):
        if part == "eeprom":
            size = len(existing) if existing is not None and len(existing) in CHIP_SIZES[part] else 0x200
            if raw[size:].strip(b"\xff"):
                raise ValueError("this EEPROM save needs a larger chip than the app's save file")
            return bytes(raw[:size])
        return bytes(raw)
    return {"to_raw": to_raw, "from_raw": from_raw}


def _srm(part):
    off, size = PARTS[part]
    swap = SWAPPED[part]

    def to_raw(data):
        if len(data) != SRM_SIZE:
            raise ValueError(f"not a RetroArch N64 .srm ({len(data)} bytes)")
        chunk = data[off:off + size]
        return _swap32(chunk) if swap else bytes(chunk)

    def from_raw(raw, existing=None):
        if existing is None or len(existing) != SRM_SIZE:
            existing = fresh_srm()
        if len(raw) > size:
            raise ValueError(f"{part} save too large for a RetroArch .srm")
        body = _swap32(raw) if swap else bytes(raw)
        body += bytes(existing[off + len(body):off + size])
        return bytes(existing[:off]) + body + bytes(existing[off + size:])
    return {"to_raw": to_raw, "from_raw": from_raw}


def fresh_srm():
    """A .srm exactly as Mupen64Plus-Next makes one before a game saves: EEPROM, SRAM and flash
    erased (0xFF) and four formatted controller paks (format_saved_memory / format_mempak)."""
    srm = bytearray(b"\xff" * SRM_SIZE)
    for i in range(4):
        srm[MEMPAK[0] + i * MEMPAK[1]:MEMPAK[0] + (i + 1) * MEMPAK[1]] = _format_mempak()
    return bytes(srm)


def _format_mempak():
    pak = bytearray(0x8000)
    ident = bytearray(32)
    serial = struct.unpack(">6I", os.urandom(24))
    struct.pack_into(">6IHBB", ident, 0, *serial, 0x0001, 0x01, 0x00)   # device id, banks, version
    accu = sum(struct.unpack_from(">%dH" % 12, ident, 0)) & 0xFFFF
    struct.pack_into(">HH", ident, 28, accu, (0xFFF2 - accu) & 0xFFFF)
    for block in (1, 3, 4, 6):
        pak[block * 32:(block + 1) * 32] = ident
    page1 = bytearray(256)
    for i in range(5, 128):
        struct.pack_into(">H", page1, 2 * i, 0x0003)
    page1[1] = sum(page1[10:256]) & 0xFF
    pak[256:512] = page1
    pak[512:768] = page1
    return bytes(pak)


FORMATS = {}
for _p in PARTS:
    FORMATS["n64:" + _p] = dict(_plain(_p), verified=True)
    FORMATS["retroarch-n64:" + _p] = dict(_srm(_p), verified=True)
