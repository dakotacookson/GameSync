"""PS2 memory card images (.ps2, as PCSX2 keeps them) and OpenGOAL's Jak save banks.

Card layout and error-correcting codes follow mymc by Ross Ridge (public domain). A file is
only changed in place (same length: a save the game already made on the card), every page read
must pass its ECC, and every page written gets fresh ECC.

OpenGOAL writes each Jak save bank exactly as the PS2 game does: a 0x400-byte header (save
count, checksum, 0x12345678), the game data, the header again. The PS2 card file is the same
bytes padded to the card's block size. So the two share a save with no data conversion; both
the header checksum and the footer are checked before anything is copied.
"""
import datetime as dt
import struct

MAGIC = b"Sony PS2 Memory Card Format "
MC_MAGIC = 0x12345678
HEADER = 0x400
# Bank data size per game, from OpenGOAL's kmemcard (jak1, jak2, jak3, jakx).
BANK_SIZE = {"jak1": 0x10000, "jak2": 0x20000, "jak3": 0x1E000, "jakx": 0x6400}
SERIAL_GAME = {"BASCUS-97124": "jak1", "BASCUS-97265": "jak2", "BASCUS-97330": "jak3", "BASCUS-97429": "jakx"}


# --------------------------------------------------------------------------- ECC (mymc)

def _parity(b):
    b ^= b >> 1
    b ^= b >> 2
    b ^= b >> 4
    return b & 1


_PARITY = [_parity(b) for b in range(256)]
_CPMASKS = [0x55, 0x33, 0x0F, 0x00, 0xAA, 0xCC, 0xF0]
_COLUMN = [sum(_PARITY[b & m] << i for i, m in enumerate(_CPMASKS)) for b in range(256)]


def _ecc128(chunk):
    cp, lp0, lp1 = 0x77, 0x7F, 0x7F
    for i, b in enumerate(chunk):
        cp ^= _COLUMN[b]
        if _PARITY[b]:
            lp0 ^= ~i
            lp1 ^= i
    return bytes([cp & 0xFF, lp0 & 0x7F, lp1 & 0xFF])


def page_ecc(page):
    return b"".join(_ecc128(page[i:i + 128]) for i in range(0, len(page), 128))


# --------------------------------------------------------------------------- card

class Card:
    def __init__(self, data):
        self.raw = bytearray(data)
        if not self.raw.startswith(MAGIC):
            raise ValueError("not a formatted PS2 memory card")
        self.page, self.ppc = struct.unpack_from("<HH", self.raw, 0x28)
        self.alloc_off, = struct.unpack_from("<I", self.raw, 0x34)
        self.root, = struct.unpack_from("<I", self.raw, 0x3C)
        self.ifc = [x for x in struct.unpack_from("<32I", self.raw, 0x50) if x]
        self.spare = (self.page // 128) * 4 if len(self.raw) % (self.page + (self.page // 128) * 4) == 0 \
            and len(self.raw) % self.page != 0 else 0
        if len(self.raw) == 0x840000:            # 8 MB card with spare areas (PCSX2 default)
            self.spare = 16
        self.raw_page = self.page + self.spare
        self.csize = self.page * self.ppc

    # pages and clusters ------------------------------------------------------
    def _page(self, n, check=True):
        off = n * self.raw_page
        data = bytes(self.raw[off:off + self.page])
        if check and self.spare:
            spare = self.raw[off + self.page:off + self.page + self.spare]
            want = page_ecc(data)
            erased = not data.strip(b"\xff") and not bytes(spare).strip(b"\xff")
            if bytes(spare[:len(want)]) != want and any(spare) and not erased:
                raise ValueError(f"memory card page {n} fails its error check (damaged card)")
        return data

    def _write_page(self, n, data):
        off = n * self.raw_page
        self.raw[off:off + self.page] = data
        if self.spare:
            ecc = page_ecc(data)
            self.raw[off + self.page:off + self.raw_page] = ecc + bytes(self.spare - len(ecc))

    def cluster(self, n):
        return b"".join(self._page(n * self.ppc + i) for i in range(self.ppc))

    def _fat(self, n):
        per = self.csize // 4
        ind = struct.unpack("<%dI" % per, self.cluster(self.ifc[n // (per * per)]))
        return struct.unpack_from("<I", self.cluster(ind[(n // per) % per]), (n % per) * 4)[0]

    def _chain(self, first):
        out, c = [], first
        while c != 0xFFFFFFFF and len(out) < 1 << 16:
            out.append(c)
            nxt = self._fat(c)
            c = nxt & 0x7FFFFFFF if nxt != 0xFFFFFFFF else 0xFFFFFFFF
        return out

    def _read_chain(self, first, length):
        return b"".join(self.cluster(c + self.alloc_off) for c in self._chain(first))[:length]

    # directories -------------------------------------------------------------
    def _entries(self, first, count):
        data = self._read_chain(first, count * 512)
        for i in range(count):
            e = data[i * 512:(i + 1) * 512]
            mode, length = struct.unpack_from("<HxxI", e, 0)
            if mode & 0x8000:
                yield {"name": e[0x40:0x60].split(b"\0")[0].decode("ascii", "replace"), "mode": mode,
                       "length": length, "cluster": struct.unpack_from("<I", e, 0x10)[0],
                       "modified": _ps2_time(e[0x18:0x20])}

    def saves(self):
        """{save folder name: {file name: entry}}"""
        rootlen = next(self._entries(self.root, 1))["length"]
        out = {}
        for d in self._entries(self.root, rootlen):
            if d["mode"] & 0x20 and d["name"] not in (".", ".."):
                out[d["name"]] = {f["name"]: f for f in self._entries(d["cluster"], d["length"]) if f["mode"] & 0x10}
        return out

    def find(self, folder, name):
        return (self.saves().get(folder) or {}).get(name)

    def read(self, folder, name):
        f = self.find(folder, name)
        if not f:
            raise FileNotFoundError(f"{folder}/{name} is not on the card")
        return self._read_chain(f["cluster"], f["length"])

    def write(self, folder, name, data):
        """Replace a file's contents in place (same length), with fresh ECC."""
        f = self.find(folder, name)
        if not f:
            raise FileNotFoundError(f"{folder}/{name} is not on the card yet; play and save once in "
                                    "PCSX2 so the game makes it")
        if len(data) != f["length"]:
            raise ValueError("the save is a different size than the one on the card")
        pos = 0
        for c in self._chain(f["cluster"]):
            for i in range(self.ppc):
                if pos >= len(data):
                    break
                page = data[pos:pos + self.page]
                if len(page) < self.page:          # keep the rest of the last page as it was
                    page += self._page((c + self.alloc_off) * self.ppc + i)[len(page):]
                self._write_page((c + self.alloc_off) * self.ppc + i, page)
                pos += self.page
        if self.read(folder, name) != data:
            raise ValueError("the memory card did not read back what was written")
        return bytes(self.raw)


def _ps2_time(b):
    """Card timestamps are Japan time (UTC+9)."""
    _z, sec, mins, hour, day, month, year = struct.unpack("<BBBBBBH", b)
    try:
        t = dt.datetime(year, month, day, hour, mins, sec, tzinfo=dt.timezone(dt.timedelta(hours=9)))
        return t.timestamp()
    except ValueError:
        return 0


# --------------------------------------------------------------------------- Jak banks

def mc_checksum(data):
    r = 0
    for (w,) in struct.iter_unpack("<I", data):
        r = ((r << 1) ^ (0xFFFFFFFF if r & 0x80000000 else 0) ^ w ^ MC_MAGIC) & 0xFFFFFFFF
    return r ^ 0xEDD1E666


def bank_state(data, game):
    """'blank' (no save), 'ok' or raises for a damaged bank. Checks magic, checksum and footer."""
    size = BANK_SIZE[game]
    if len(data) < size + 2 * HEADER:
        raise ValueError("Jak save bank is too short")
    count, chk, magic = struct.unpack_from("<III", data, 0)
    if magic != MC_MAGIC:
        if not any(data[:HEADER]):
            return "blank"
        raise ValueError("Jak save bank header is damaged")
    if mc_checksum(data[HEADER:HEADER + size]) != chk:
        raise ValueError("Jak save bank fails its checksum (damaged save)")
    if data[HEADER + size:HEADER + size + HEADER] != data[:HEADER]:
        raise ValueError("Jak save bank footer does not match its header")
    return "ok"


def bank_raw(data, game):
    """The bank as OpenGOAL writes it (header + data + footer); b'' for an empty bank."""
    if bank_state(data, game) == "blank":
        return b""
    return bytes(data[:BANK_SIZE[game] + 2 * HEADER])


def bank_for_card(raw, game, existing):
    if existing is None:
        raise ValueError("the card has no such bank yet")
    if not raw:
        return existing
    return raw + bytes(existing[len(raw):])
