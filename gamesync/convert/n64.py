"""N64 cartridge saves.

A plain save-chip file (Zelda64Recompiled's mm.n64.us.1.0.bin, a Project64-style .fla) holds the
chip's bytes as the console sees them. RetroArch's Mupen64Plus-Next and ParaLLEl cores keep all
of a game's save memory in one 296,960-byte .srm:

    0x00000  EEPROM           0x800
    0x00800  4 controller paks 4 x 0x8000
    0x20800  SRAM             0x8000
    0x28800  FlashRAM         0x20000

Checked on real saves (Majora's Mask, Zelda64Recompiled vs RetroArch): the flash part stores each
4-byte word reversed. The EEPROM and SRAM parts are not checked yet, so they stay switched off.
"""

SRM_SIZE = 0x48800
PARTS = {"eeprom": (0x0, 0x800), "sram": (0x20800, 0x8000), "flash": (0x28800, 0x20000)}
CHIP_SIZES = {"eeprom": (0x200, 0x800), "sram": (0x8000,), "flash": (0x20000,)}


def _swap32(b):
    b = bytes(b)
    return b"".join(b[i:i + 4][::-1] for i in range(0, len(b), 4))


def _plain(part):
    def to_raw(data):
        if len(data) not in CHIP_SIZES[part]:
            raise ValueError(f"not an N64 {part} save ({len(data)} bytes)")
        return bytes(data)

    def from_raw(raw, existing=None):
        return bytes(raw)
    return {"to_raw": to_raw, "from_raw": from_raw}


def _srm(part, swap):
    off, size = PARTS[part]

    def to_raw(data):
        if len(data) != SRM_SIZE:
            raise ValueError(f"not a RetroArch N64 .srm ({len(data)} bytes)")
        chunk = data[off:off + size]
        return _swap32(chunk) if swap else bytes(chunk)

    def from_raw(raw, existing=None):
        if existing is None or len(existing) != SRM_SIZE:
            # A fresh .srm: every part blank, as the core makes it.
            existing = b"\xff" * SRM_SIZE
        if len(raw) > size:
            raise ValueError(f"{part} save too large for a RetroArch .srm")
        body = _swap32(raw) if swap else bytes(raw)
        body += bytes(existing[off + len(body):off + size])
        return bytes(existing[:off]) + body + bytes(existing[off + size:])
    return {"to_raw": to_raw, "from_raw": from_raw}


FORMATS = {
    "n64:flash": dict(_plain("flash"), verified=True),
    "n64:eeprom": dict(_plain("eeprom"), verified=False),
    "n64:sram": dict(_plain("sram"), verified=False),
    "retroarch-n64:flash": dict(_srm("flash", swap=True), verified=True),
    "retroarch-n64:eeprom": dict(_srm("eeprom", swap=False), verified=False),
    "retroarch-n64:sram": dict(_srm("sram", swap=True), verified=False),
}
