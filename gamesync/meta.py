"""Game metadata: every game on this device (ROMs, saves, native ports) with titles,
IDs and covers, merged so one game owned on several systems or apps is one entry.

Sources, all optional and cached:
  * IDs read from the files themselves: GameCube/Wii disc and .gci headers, N64/DS/GBA
    ROM headers, Switch/3DS title IDs (save folders and file names), PARAM.SFO for
    PS3/PSP saves, PlayStation serials in names.
  * GameTDB title lists and cover art (Wii, GameCube, Wii U, DS, 3DS, PS3).
  * gamesync/data/switch_titles.json.gz, built from blawar/titledb (MIT).
  * The user's fixes (meta_overrides.json in the synced catalog folder), which always win.
"""
import gzip
import hashlib
import html
import json
import os
import re
import struct
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from . import catalog, paths

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
OVERRIDES_FILE = "meta_overrides.json"
LIBRARY_DIR = "library"                  # per-device snapshots inside the synced catalog folder
UA = {"User-Agent": "SaveFerry (game save sync; https://github.com)"}

# system id: (label, folder-name aliases, ROM extensions)
SYSTEMS = {
    "nes": ("NES", ("nes", "famicom", "fc", "nintendo entertainment system"), (".nes", ".fds", ".unf", ".unif")),
    "snes": ("SNES", ("snes", "sfc", "super nintendo", "super famicom"), (".smc", ".sfc", ".bs")),
    "n64": ("Nintendo 64", ("n64", "nintendo 64", "nintendo64"), (".z64", ".n64", ".v64")),
    "gb": ("Game Boy", ("gb", "gameboy", "game boy"), (".gb",)),
    "gbc": ("Game Boy Color", ("gbc", "gameboy color", "game boy color"), (".gbc",)),
    "gba": ("Game Boy Advance", ("gba", "gameboy advance", "game boy advance"), (".gba",)),
    "nds": ("Nintendo DS", ("nds", "ds", "nintendo ds"), (".nds", ".dsi")),
    "3ds": ("Nintendo 3DS", ("3ds", "n3ds", "nintendo 3ds"), (".3ds", ".cia", ".cci", ".cxi", ".3dsx")),
    "gc": ("GameCube", ("gc", "gamecube", "ngc", "nintendo gamecube"), (".iso", ".gcm", ".rvz", ".ciso", ".gcz", ".nkit.iso")),
    "wii": ("Wii", ("wii", "nintendo wii"), (".wbfs", ".rvz", ".iso", ".wia")),
    "wiiu": ("Wii U", ("wiiu", "wii u"), (".wua", ".wux", ".wud", ".rpx")),
    "switch": ("Switch", ("switch", "nx", "nsw", "nintendo switch"), (".nsp", ".xci", ".nsz", ".xcz")),
    "switch2": ("Switch 2", ("nx2", "switch2", "switch 2", "nintendo switch 2"), (".nsp", ".xci", ".nup", ".nsz")),
    "psx": ("PlayStation", ("psx", "ps1", "playstation", "sony playstation"), (".chd", ".cue", ".pbp", ".iso", ".bin", ".m3u")),
    "ps2": ("PlayStation 2", ("ps2", "playstation 2", "playstation2"), (".iso", ".chd", ".cso", ".gz")),
    "ps3": ("PlayStation 3", ("ps3", "playstation 3", "playstation3"), (".iso", ".pkg")),
    "ps4": ("PlayStation 4", ("ps4",), (".pkg",)),
    "psp": ("PSP", ("psp", "playstation portable"), (".iso", ".cso", ".pbp", ".chd")),
    "vita": ("PS Vita", ("vita", "psvita", "ps vita"), (".vpk",)),
    "xbox360": ("Xbox 360", ("360", "xbox360", "xbox 360", "x360"), (".iso", ".xex", ".zar")),
    "pc": ("PC", (), ()),
    "scummvm": ("ScummVM", ("scummvm",), ()),
}
ARCHIVE_EXTS = (".zip", ".7z")
SAVE_EXTS = {".srm", ".sav", ".eep", ".sra", ".fla", ".mpk", ".dsv", ".mcr", ".mcd", ".mc", ".dsx",
             ".gci", ".sa1", ".brm", ".bcr"}
EXT_SYSTEM = {".eep": "n64", ".sra": "n64", ".fla": "n64", ".mpk": "n64", ".dsv": "nds", ".mcr": "psx",
              ".mcd": "psx", ".gci": "gc"}
SKIP_FILE_EXTS = {".exe", ".bat", ".cmd", ".sh", ".txt", ".nfo", ".ips", ".bps", ".ups", ".xdelta",
                  ".dll", ".ini", ".log", ".jpg", ".png", ".db", ".rtc", ".url", ".md"}
GAMETDB = {"gc": "wii", "wii": "wii", "wiiu": "wiiu", "nds": "ds", "3ds": "3ds", "ps3": "ps3"}


# --------------------------------------------------------------------------- names

SYMBOLS = {0x2122: None, 0xAE: None, 0xA9: None}         # ™ ® ©


def clean_title(stem):
    """'3541 - Legend of Zelda, The - Twilight Princess (USA) [!]' -> 'The Legend of Zelda - Twilight Princess'"""
    s = stem.replace("_", " ")
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}", " ", s)
    s = re.sub(r"\b[0-9A-Fa-f]{16}\b", " ", s)
    s = re.sub(r"^\s*\d{1,5}\s*-\s+", "", s)               # "3541 - Name"
    s = re.sub(r"^\s*\d{3}\s+(?=\D)", "", s)                # "001 Name"
    s = s.translate(SYMBOLS)
    s = re.sub(r"\s+", " ", s).strip(" -+_")
    s = re.sub(r"\s*\.(?:[A-Za-z]{3,12}|\d)$", "", s).strip(" -+_")   # ".piratelegit", ".bin", ".1"
    m = re.match(r"^(.*?),\s*(The|A|An)\b\s*(.*)$", s)      # "Legend of Zelda, The - X"
    if m:
        rest = m.group(3).strip()
        s = f"{m.group(2)} {m.group(1)}" + (f" {rest}" if rest else "")
    return s.strip() or stem


ROMAN = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"}


def title_key(title):
    """Loose key so 'Jak II (USA)', 'Jak 2' and 'JAK II' match."""
    t = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", title or "")     # region / version tags
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    t = t.replace("&", " and ")
    words = re.findall(r"[a-z0-9]+", t)
    # "The" anywhere is dropped: No-Intro writes "Legend of Zelda, The - ...".
    words = [ROMAN.get(w, w) for w in words if w != "the"]
    while words and words[0] in ("a", "an"):
        words = words[1:]
    if words and words[-1] == "version":
        words = words[:-1]
    return "".join(words)


def system_for_folder(name):
    n = re.sub(r"[_\-.]+", " ", name.lower()).strip()
    for sid, (label, aliases, _exts) in SYSTEMS.items():
        if n == sid or n in aliases or n == label.lower():
            return sid
    m = re.search(r"\(([^)]+)\)$", n)                     # "Nintendo 64 (n64)" style names
    return system_for_folder(m.group(1)) if m else None


# --------------------------------------------------------------------------- IDs

def _ascii(b):
    s = b.decode("ascii", "ignore")
    return s if re.fullmatch(r"[A-Z0-9]+", s or "-") else None


def ids_from_name(name):
    ids = {}
    for tid in re.findall(r"(?<![0-9A-Fa-f])([0-9A-Fa-f]{16})(?![0-9A-Fa-f])", name):
        tid = tid.upper()
        ids.setdefault("3ds" if tid.startswith("0004") else "switch", tid)
    m = re.search(r"CTR-[A-Z]-([A-Z0-9]{4})", name)
    if m:
        ids["code"] = m.group(1)
    m = re.search(r"\b([A-Z]{4})[-_ ]?(\d{5})\b", name)
    if m:
        ids["serial"] = m.group(1) + m.group(2)
    return ids


def ids_from_rom(path, system):
    """Game codes stored in disc/ROM headers."""
    try:
        with open(path, "rb") as fh:
            b = fh.read(0x200)
    except OSError:
        return {}
    ids = {}
    if system in ("gc", "wii") and path.lower().endswith((".iso", ".gcm")):
        gid = _ascii(b[0:6])
        if gid:
            ids["disc"] = gid
    elif system == "n64" and len(b) >= 0x40:
        if b[:4] == b"\x37\x80\x40\x12":                    # .v64 byte-swapped
            b = bytes(x for pair in zip(b[1::2], b[0::2]) for x in pair)
        if b[:4] == b"\x80\x37\x12\x40":
            code = _ascii(b[0x3B:0x3F])
            if code:
                ids["code"] = code
    elif system == "nds" and len(b) >= 0x10:
        code = _ascii(b[0x0C:0x10])
        if code:
            ids["code"] = code
    elif system == "ps2" and path.lower().endswith(".iso"):
        m = re.search(rb"([A-Z]{4})[_-](\d{3})\.(\d{2})", iso_file(path, "SYSTEM.CNF") or b"")
        if m:
            ids["serial"] = (m.group(1) + m.group(2) + m.group(3)).decode()
    elif system == "psp" and path.lower().endswith(".iso"):
        m = re.match(rb"([A-Z]{4})-(\d{5})", iso_file(path, "UMD_DATA.BIN") or b"")
        if m:
            ids["serial"] = (m.group(1) + m.group(2)).decode()
    elif system == "gba" and len(b) >= 0xB0:
        code = _ascii(b[0xAC:0xB0])
        if code:
            ids["code"] = code
    return ids


def iso_file(path, wanted, limit=65536):
    """Read a small file from the root folder of an ISO 9660 disc image (or None)."""
    try:
        with open(path, "rb") as fh:
            fh.seek(16 * 2048)
            pvd = fh.read(2048)
            if pvd[1:6] != b"CD001":
                return None
            lba = struct.unpack_from("<I", pvd, 156 + 2)[0]
            size = struct.unpack_from("<I", pvd, 156 + 10)[0]
            fh.seek(lba * 2048)
            d = fh.read(min(size, 64 * 2048))
            i = 0
            while i < len(d):
                ln = d[i]
                if ln == 0:                              # records never cross a sector
                    i = (i // 2048 + 1) * 2048
                    continue
                name = d[i + 33:i + 33 + d[i + 32]].decode("ascii", "ignore").split(";")[0].upper()
                if name == wanted:
                    flba = struct.unpack_from("<I", d, i + 2)[0]
                    fsize = struct.unpack_from("<I", d, i + 10)[0]
                    fh.seek(flba * 2048)
                    return fh.read(min(fsize, limit))
                i += ln
    except (OSError, struct.error, IndexError):
        return None
    return None


def read_sfo(path):
    """PARAM.SFO (PS3/PSP/Vita saves and games) -> {'TITLE': ..., 'TITLE_ID': ...}."""
    try:
        with open(path, "rb") as fh:
            b = fh.read(65536)
        if b[:4] != b"\x00PSF":
            return {}
        key_off, data_off, n = struct.unpack_from("<III", b, 8)
        out = {}
        for i in range(n):
            ko, fmt, ln, _mx, do = struct.unpack_from("<HHIII", b, 20 + 16 * i)
            end = b.index(b"\0", key_off + ko)
            key = b[key_off + ko:end].decode("ascii", "ignore")
            raw = b[data_off + do:data_off + do + ln]
            out[key] = (html.unescape(raw.rstrip(b"\0").decode("utf-8", "replace")).translate(SYMBOLS).strip()
                        if fmt in (0x0204, 0x0004)
                        else struct.unpack("<I", raw[:4])[0] if len(raw) >= 4 else None)
        return out
    except (OSError, struct.error, ValueError):
        return {}


def _id_tokens(system, ids):
    """Comparable tokens: the same game seen through a ROM and a save shares one."""
    out = set()
    for kind, v in (ids or {}).items():
        if not v:
            continue
        if kind in ("disc", "gci"):
            out.add(f"gc-disc:{v[:4]}")                    # GZ2E01 and GZ2E match
        elif kind == "code":
            # Cartridge header codes are shared by ROM hacks (every Emerald hack says BPEE),
            # so they are used to look titles up, never to merge games.
            continue
        else:
            out.add(f"{kind}:{v}")
    return out


# --------------------------------------------------------------------------- title databases

def _cache_dir():
    d = os.path.join(paths.data_dir(), "meta")
    os.makedirs(os.path.join(d, "covers"), exist_ok=True)
    return d


def _download(url, dest, max_age_days=14, timeout=60):
    """Fetch url into dest unless a fresh copy exists. A stale copy is used if offline."""
    fresh = os.path.exists(dest) and time.time() - os.path.getmtime(dest) < max_age_days * 86400
    if fresh:
        return True
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
            data = r.read()
        tmp = dest + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, dest)
        return True
    except (urllib.error.URLError, OSError, ValueError):
        return os.path.exists(dest)


_TDB = {}


def tdb(name):
    """GameTDB list ('wii', 'ds', '3ds', 'ps3', 'wiiu'): {ID: title}."""
    if name in _TDB:
        return _TDB[name]
    dest = os.path.join(_cache_dir(), f"{name}tdb.txt")
    titles = {}
    if _download(f"https://www.gametdb.com/{name}tdb.txt?LANG=EN", dest):
        with open(dest, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                k, sep, v = line.partition(" = ")
                if sep and k != "TITLES":
                    titles[k.strip()] = html.unescape(v.strip()).translate(SYMBOLS)
    _TDB[name] = titles
    return titles


_SWITCH = None


def switch_titles():
    global _SWITCH
    if _SWITCH is None:
        try:
            with gzip.open(os.path.join(DATA_DIR, "switch_titles.json.gz"), "rt", encoding="utf-8") as fh:
                _SWITCH = json.load(fh)["titles"]
        except (OSError, ValueError, KeyError):
            _SWITCH = {}
    return _SWITCH


def lookup(system, ids):
    """(official title, cover url) from the ID databases, or (None, None)."""
    ids = ids or {}
    if ids.get("switch"):
        hit = switch_titles().get(ids["switch"])
        if hit:
            return hit[0], hit[1] or None
    db = GAMETDB.get(system)
    if not db:
        return None, None
    titles = tdb(db)
    for key in (ids.get("disc"), ids.get("gci"), ids.get("serial"), ids.get("code")):
        if not key:
            continue
        hit = titles.get(key) or next((t for k, t in titles.items() if len(key) == 4 and k[:4] == key), None)
        if hit:
            gid = key if key in titles else next(k for k in titles if k[:4] == key)
            return hit, cover_url(system, gid)
    return None, None


LIBRETRO = {"nes": "Nintendo - Nintendo Entertainment System", "snes": "Nintendo - Super Nintendo Entertainment System",
            "n64": "Nintendo - Nintendo 64", "gb": "Nintendo - Game Boy", "gbc": "Nintendo - Game Boy Color",
            "gba": "Nintendo - Game Boy Advance", "nds": "Nintendo - Nintendo DS", "3ds": "Nintendo - Nintendo 3DS",
            "gc": "Nintendo - GameCube", "wii": "Nintendo - Wii", "psx": "Sony - PlayStation",
            "ps2": "Sony - PlayStation 2", "psp": "Sony - PlayStation Portable", "ps3": "Sony - PlayStation 3",
            "xbox360": "Microsoft - Xbox 360", "scummvm": "ScummVM"}
_LR = {}


def _libretro_names(system):
    """{title key: box-art file name} for one system, from the libretro-thumbnails repo
    (two GitHub API calls, cached for 30 days)."""
    if system in _LR:
        return _LR[system]
    repo = LIBRETRO[system].replace(" ", "_")
    dest = os.path.join(_cache_dir(), f"libretro-{system}.json")
    names = None
    if os.path.exists(dest) and time.time() - os.path.getmtime(dest) < 30 * 86400:
        try:
            with open(dest, encoding="utf-8") as fh:
                names = json.load(fh)
        except (OSError, ValueError):
            names = None
    if names is None:
        try:
            def get(url):
                with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                    return json.load(r)
            root = get(f"https://api.github.com/repos/libretro-thumbnails/{repo}/git/trees/master")
            sha = next(t["sha"] for t in root["tree"] if t["path"] == "Named_Boxarts")
            tree = get(f"https://api.github.com/repos/libretro-thumbnails/{repo}/git/trees/{sha}")
            # mode 120000 = a git symlink: raw.githubusercontent serves its target path as text
            names = [t["path"] for t in tree["tree"] if t["path"].endswith(".png") and t.get("mode") != "120000"]
            with open(dest, "w", encoding="utf-8") as fh:
                json.dump(names, fh)
        except (urllib.error.URLError, OSError, ValueError, StopIteration, KeyError):
            try:                                        # offline or rate-limited: use a stale list
                with open(dest, encoding="utf-8") as fh:
                    names = json.load(fh)
            except (OSError, ValueError):
                names = []
    index = {}
    for n in names:
        # libretro writes &*/:`<>?\| as "_" in file names: "Ratchet _ Clank", "Zelda_ Ocarina"
        k = title_key(clean_title(n[:-4].replace(" _ ", " & ").replace("_ ", ": ")))
        # Prefer full releases, then USA, then Europe/World, then the plainest name.
        odd = bool(re.search(r"\((Demo|Kiosk|Beta|Proto|Sample|Rev [^)]*|Virtual Console|Unl)\)", n))
        rank = (odd, 0 if "(USA" in n else 1 if ("(Europe" in n or "(World" in n) else 2, len(n))
        if k and (k not in index or rank < index[k][0]):
            index[k] = (rank, n)
    _LR[system] = {k: v[1] for k, v in index.items()}
    return _LR[system]


def libretro_cover(system, title, exact=False):
    if system not in LIBRETRO or not title:
        return None
    names, k = _libretro_names(system), title_key(title)
    name = names.get(k)
    if not name and not exact and len(k) >= 8:
        # Subtitles: "Super Mario Land 2" -> "Super Mario Land 2 - 6 Golden Coins"
        longer = sorted((x for x in names if x.startswith(k) and not x[len(k)].isdigit()), key=len)
        name = names[longer[0]] if longer else None
    if not name:
        return None
    repo = LIBRETRO[system].replace(" ", "_")
    return (f"https://raw.githubusercontent.com/libretro-thumbnails/{repo}/master/Named_Boxarts/"
            + urllib.parse.quote(name))


# --------------------------------------------------------------------------- online providers
# Asked by title when the ID databases have no art. Results are cached for 30 days in
# meta/lookups.json, so each game is looked up once per month at most.

_LOOKUPS = None
STEAMGRIDDB_KEY = ""                        # set from settings by the agent (optional)
ONLINE = True                               # tests turn this off


def _lookups():
    global _LOOKUPS
    if _LOOKUPS is None:
        try:
            with open(os.path.join(_cache_dir(), "lookups.json"), encoding="utf-8") as fh:
                _LOOKUPS = json.load(fh)
        except (OSError, ValueError):
            _LOOKUPS = {}
    return _LOOKUPS


def save_lookups():
    if _LOOKUPS is not None:
        tmp = os.path.join(_cache_dir(), "lookups.json.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(_LOOKUPS, fh)
        os.replace(tmp, os.path.join(_cache_dir(), "lookups.json"))


def _cached(key, fn):
    c = _lookups()
    hit = c.get(key)
    if hit and time.time() - hit.get("t", 0) < 30 * 86400:
        return hit.get("v")
    try:
        v = fn()
    except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError):
        return hit.get("v") if hit else None         # offline: keep what we had
    c[key] = {"v": v, "t": int(time.time())}
    return v


def _get_json(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers=dict(UA, **(headers or {})))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _close(a, b):
    """Titles that are the same game, allowing subtitles: 'Jak II' ~ 'Jak II: Renegade'."""
    ka, kb = title_key(a), title_key(b)
    return bool(ka and kb) and (ka == kb or (min(len(ka), len(kb)) >= 5 and (ka.startswith(kb) or kb.startswith(ka))))


def steam_search(title, limit=5):
    """[(name, appid)] from the Steam store search (no account needed)."""
    def fn():
        q = urllib.parse.quote(title)
        data = _get_json(f"https://store.steampowered.com/api/storesearch/?term={q}&l=english&cc=US")
        return [[it["name"], it["id"]] for it in data.get("items", [])[:limit]]
    return _cached(f"steam|{title_key(title)}", fn) or []


def steam_cover(appid):
    return f"https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/{appid}/library_600x900_2x.jpg"


WIKI = "https://en.wikipedia.org/w/api.php?format=json&formatversion=2&"


def wikipedia_pages(title, system=None, limit=6):
    """Article titles for a game, best first (no account needed)."""
    label = SYSTEMS.get(system, ("",))[0] if system else ""
    query = f"{title} {label} video game".strip()

    def fn():
        data = _get_json(WIKI + "action=query&list=search&srlimit=%d&srsearch=%s" % (limit, urllib.parse.quote(query)))
        return [p["title"] for p in data["query"]["search"]]
    return _cached(f"wikis|{system}|{title_key(title)}", fn) or []


def wikipedia_cover(page):
    """The cover art shown in an article's infobox. Box art is non-free, so it is not in
    the page-image API; the infobox names the file, and imageinfo gives its address."""
    def fn():
        data = _get_json(WIKI + "action=parse&prop=wikitext&section=0&redirects=1&page=" + urllib.parse.quote(page))
        text = data["parse"]["wikitext"]
        m = re.search(r"\|\s*(?:image|cover)\s*=\s*(?:\[\[)?(?:File:|Image:)?\s*([^|\]\n<{}]+?\.(?:png|jpe?g|gif|webp))",
                      text, re.I)
        if not m:
            return None
        info = _get_json(WIKI + "action=query&prop=imageinfo&iiprop=url&titles=" + urllib.parse.quote("File:" + m.group(1).strip()))
        pages = info["query"]["pages"]
        return (pages[0].get("imageinfo") or [{}])[0].get("url")
    return _cached(f"wikic|{page}", fn)


def wikipedia_search(title, system=None, limit=6):
    """[(article title, cover url)] for the articles whose title matches the game."""
    out = []
    for page in wikipedia_pages(title, system, limit):
        name = re.sub(r"\s*\((?:[^)]*video game|[^)]*game)\)$", "", page)
        if _close(name, title):
            out.append([name, wikipedia_cover(page)])
            if len(out) >= 2:
                break
    return out


def steamgriddb_search(title, limit=5):
    """[(name, cover url)] from SteamGridDB (needs a free API key in Settings)."""
    if not STEAMGRIDDB_KEY:
        return []
    auth = {"Authorization": f"Bearer {STEAMGRIDDB_KEY}"}

    def fn():
        q = urllib.parse.quote(title)
        found = _get_json(f"https://www.steamgriddb.com/api/v2/search/autocomplete/{q}", auth).get("data", [])
        out = []
        for g in found[:limit]:
            grids = _get_json(f"https://www.steamgriddb.com/api/v2/grids/game/{g['id']}?dimensions=600x900",
                              auth).get("data", [])
            out.append([g["name"], grids[0]["url"] if grids else None])
            if len(out) >= 2:                           # keep the API calls few
                break
        return out
    return _cached(f"sgdb|{title_key(title)}", fn) or []


def online_covers(system, title, port=False):
    """Covers from the online providers for one game, best first."""
    out = []
    if not ONLINE:
        return out
    for name, url in steamgriddb_search(title):
        if url and _close(name, title):
            out.append(url)
    if system in ("pc", None) or port:
        for name, appid in steam_search(title):
            if _close(name, title):
                out.append(steam_cover(appid))
                break
    for page, img in wikipedia_search(title, system):
        if img and not img.lower().endswith(".svg"):
            out.append(img)
            break
    return out


REGION = {"E": "US", "P": "EN", "J": "JA", "K": "KO", "D": "DE", "F": "FR", "S": "ES", "I": "IT",
          "U": "AU", "X": "EN", "Y": "EN", "Z": "EN", "A": "US"}
PS_REGION = {"BLUS": "US", "BCUS": "US", "NPUB": "US", "NPUA": "US", "BLES": "EN", "BCES": "EN",
             "NPEB": "EN", "BLJM": "JA", "BCJS": "JA", "BLJS": "JA"}


def cover_url(system, gid):
    if system in ("gc", "wii"):
        return f"https://art.gametdb.com/wii/cover/{REGION.get(gid[3:4], 'US')}/{gid}.png"
    if system in ("nds", "3ds", "wiiu"):
        plat = {"nds": "ds"}.get(system, system)
        return f"https://art.gametdb.com/{plat}/cover/{REGION.get(gid[3:4], 'US')}/{gid}.jpg"
    if system == "ps3":
        return f"https://art.gametdb.com/ps3/cover/{PS_REGION.get(gid[:4], 'US')}/{gid}.jpg"
    return None


COVER_HOSTS = ("art.gametdb.com", "img-eshop.cdn.nintendo.net", "thumbnails.libretro.com",
               "raw.githubusercontent.com", "cdn.cloudflare.steamstatic.com",
               "shared.cloudflare.steamstatic.com", "images.igdb.com", "upload.wikimedia.org",
               "cdn2.steamgriddb.com", "cdn.steamgriddb.com")


def cover_bytes(url):
    """Cached cover image: (bytes, content type) or (None, None). Only known image hosts,
    or a local image file the user chose."""
    if url and os.path.isfile(url) and url.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
        with open(url, "rb") as fh:
            return fh.read(), _ctype(url)
    host = urllib.parse.urlparse(url or "").hostname or ""
    if not any(host == h or host.endswith("." + h) for h in COVER_HOSTS):
        return None, None
    ext = os.path.splitext(urllib.parse.urlparse(url).path)[1].lower() or ".img"
    dest = os.path.join(_cache_dir(), "covers", hashlib.sha1(url.encode()).hexdigest() + ext)
    tries = [url]
    m = re.search(r"/cover/([A-Z]{2})/", url)
    if m:                                       # region guess wrong: try the common ones
        tries += [url.replace(f"/cover/{m.group(1)}/", f"/cover/{r}/") for r in ("US", "EN", "JA")
                  if r != m.group(1)]
    if not os.path.exists(dest) and os.path.exists(dest + ".missing"):
        if time.time() - os.path.getmtime(dest + ".missing") < 7 * 86400:
            return None, None
    for u in tries:
        if _download(u, dest, max_age_days=180, timeout=20):
            with open(dest, "rb") as fh:
                data = fh.read()
            if data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"\xff\xd8\xff" or data[:4] in (b"RIFF", b"GIF8"):
                return data, _ctype(dest)
            os.remove(dest)                         # not an image (error page, link text)
    open(dest + ".missing", "w").close()
    return None, None


def _ctype(p):
    p = p.lower()
    return ("image/png" if p.endswith(".png") else "image/webp" if p.endswith(".webp")
            else "image/gif" if p.endswith(".gif") else "image/jpeg")


# --------------------------------------------------------------------------- scanning: ROM library

def scan_roms(folders, log=None):
    """Games in ROM / game library folders (one sub-folder per system, any common naming)."""
    items = []
    for root in folders or []:
        if not root or not os.path.isdir(root):
            continue
        cands = [(root, system_for_folder(os.path.basename(root.rstrip("\\/"))))]
        try:
            cands += [(os.path.join(root, d), system_for_folder(d)) for d in os.listdir(root)
                      if os.path.isdir(os.path.join(root, d))]
        except OSError:
            continue
        for folder, system in cands:
            if not system:
                continue
            exts = SYSTEMS[system][2] + ARCHIVE_EXTS
            try:
                names = os.listdir(folder)
            except OSError:
                continue
            for name in names:
                full = os.path.join(folder, name)
                low = name.lower()
                if os.path.isdir(full):
                    sfo = next((p for p in (os.path.join(full, "PS3_GAME", "PARAM.SFO"),
                                            os.path.join(full, "PARAM.SFO")) if os.path.isfile(p)), None)
                    if system == "ps3" and (sfo or re.search(r"\(|[A-Z]{4}\d{5}", name)):
                        info = read_sfo(sfo) if sfo else {}
                        ids = ids_from_name(name)
                        if info.get("TITLE_ID"):
                            ids["serial"] = info["TITLE_ID"]
                        items.append(_rom_item(system, info.get("TITLE") or clean_title(name), ids, full))
                    continue
                ext = os.path.splitext(low)[1]
                if ext in SKIP_FILE_EXTS or not (low.endswith(exts) or system == "switch2"):
                    continue
                ids = ids_from_name(name)
                ids.update(ids_from_rom(full, system))
                stem = name[:-len(".nkit.iso")] if low.endswith(".nkit.iso") else os.path.splitext(name)[0]
                item = _rom_item(system, clean_title(stem), ids, full)
                item["stem"] = stem
                items.append(item)
    return items


def _rom_item(system, title, ids, full):
    try:
        st = os.stat(full)
        size, mtime = st.st_size, st.st_mtime
    except OSError:
        size, mtime = None, None
    return {"kind": "rom", "system": system, "title": title, "ids": ids, "path": full,
            "size": size, "added": mtime, "key": f"rom:{system}:{os.path.basename(full)}"}


# --------------------------------------------------------------------------- scanning: saves

def _walk(root, depth):
    root = os.path.normpath(root)
    base = root.count(os.sep)
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if not x.startswith((".st", ".sync"))]
        if d.count(os.sep) - base >= depth:
            dirs[:] = []
        yield d, dirs, files


def _mtime(p):
    try:
        return os.path.getmtime(p)
    except OSError:
        return None


def _newest_in(folder, limit=2000):
    newest, n, cut = None, 0, time.time() + 86400
    for d, _dirs, files in _walk(folder, 6):
        for f in files:
            m = _mtime(os.path.join(d, f))
            if m and m < cut and (newest is None or m > newest):
                newest = m
            n += 1
            if n > limit:
                return newest
    return newest


def scan_saves(entry, path):
    """Games whose saves are in one catalog entry's folder."""
    meta = entry.get("meta") or {}
    reader, system = meta.get("reader", "files"), meta.get("system")
    if not path or not os.path.isdir(path):
        return []
    base = {"kind": "save", "entry": entry["id"], "app": entry["name"]}
    out = []

    def add(title, ids, files, sysid=None, key=None):
        files = [f for f in files if f]
        mt = [m for m in (_mtime(os.path.join(path, f)) for f in files) if m and m < time.time() + 86400]
        out.append(dict(base, system=sysid or system, title=title, ids=ids, files=files,
                        newest=max(mt) if mt else None,
                        key=f"save:{entry['id']}:{key or (files[0] if files else title)}"))

    if reader == "port":
        out.append(dict(base, system=system, title=meta.get("game") or entry["name"],
                        ids=dict(meta.get("ids") or {}),
                        files=[], newest=_newest_in(path), key=f"save:{entry['id']}:*", port=True))
    elif reader == "gci":
        best = {}
        for d, _dirs, files in _walk(path, 3):
            for f in files:
                if not f.lower().endswith(".gci"):
                    continue
                full = os.path.join(d, f)
                try:
                    with open(full, "rb") as fh:
                        gid = _ascii(fh.read(6))
                except OSError:
                    gid = None
                rel = os.path.relpath(full, path)
                k = (gid, f.lower())
                # Same file at several depths (bad sync layout): the shallowest is the real one.
                if k not in best or rel.count(os.sep) < best[k].count(os.sep):
                    best[k] = rel
        for (gid, _f), rel in best.items():
            add(clean_title(os.path.basename(rel)[3:-4].split("-", 1)[-1]), {"gci": gid} if gid else {},
                [rel], "gc")
    elif reader == "wii":
        for d, dirs, _files in _walk(path, 2):
            for x in dirs:
                if re.fullmatch(r"[0-9a-fA-F]{8}", x) and os.path.basename(d) in ("00010000", "00010001", "00010004"):
                    gid = _ascii(bytes.fromhex(x))
                    if gid:
                        add(gid, {"disc": gid}, [os.path.relpath(os.path.join(d, x), path)], "wii")
    elif reader == "switch":
        for d, dirs, _files in _walk(path, 2):
            for x in dirs:
                if re.fullmatch(r"0[0-9a-fA-F]{15}", x):
                    add(x.upper(), {"switch": x.upper()}, [os.path.relpath(os.path.join(d, x), path)], "switch")
            if any(re.fullmatch(r"0[0-9a-fA-F]{15}", x) for x in dirs):
                break
    elif reader == "3ds":
        for d, dirs, _files in _walk(path, 7):
            if os.path.basename(d).lower() == "00040000" and os.path.basename(os.path.dirname(d)).lower() == "title":
                for x in dirs:
                    if re.fullmatch(r"[0-9a-fA-F]{8}", x):
                        tid = ("00040000" + x).upper()
                        add(tid, {"3ds": tid}, [os.path.relpath(os.path.join(d, x), path)], "3ds")
    elif reader == "sfo":
        for d, dirs, files in _walk(path, 3):
            if "PARAM.SFO" in files:
                info = read_sfo(os.path.join(d, "PARAM.SFO"))
                name = os.path.basename(d)
                serial = (info.get("TITLE_ID") or ids_from_name(name).get("serial") or name[:9])
                title = info.get("TITLE") or name
                add(title, {"serial": serial}, [os.path.relpath(d, path)], key=name)
                dirs[:] = []
    elif reader == "xenia":
        # content/[<profile XUID>/]<title ID>/00000001/... holds saved games. A title folder
        # with only profile/ (settings, achievements) or 000xxxxx content types is not a save.
        for d, dirs, _files in _walk(path, 2):
            for x in dirs:
                saves = os.path.join(d, x, "00000001")
                if (re.fullmatch(r"[0-9A-Fa-f]{8}", x) and not x.startswith("000")
                        and os.path.isdir(saves) and any(os.scandir(saves))):
                    add(f"Xbox 360 game {x.upper()}", {"xbox": x.upper()},
                        [os.path.relpath(saves, path)], "xbox360")
    elif reader in ("card", "dirs"):
        label = SYSTEMS.get(system, ("",))[0]
        for f in sorted(os.listdir(path)):
            full = os.path.join(path, f)
            if reader == "card" and f.lower().endswith((".ps2", ".mcd", ".mcr")):
                out.append(dict(base, system=system, title=f"{label} memory card {os.path.splitext(f)[0]}",
                                ids={}, files=[f], newest=_mtime(full), key=f"save:{entry['id']}:{f}",
                                container=True))
            elif reader == "dirs" and os.path.isdir(full) and not f.startswith("."):
                add(f, ids_from_name(f) or {"dir": f}, [f], key=f)
    else:                                                    # "files": one save file per game
        groups = {}
        for d, _dirs, files in _walk(path, 2):
            for f in files:
                stem, ext = os.path.splitext(f)
                if ext.lower() in SAVE_EXTS:
                    groups.setdefault(stem, []).append(os.path.relpath(os.path.join(d, f), path))
        for stem, files in groups.items():
            exts = {os.path.splitext(f)[1].lower() for f in files}
            sysid = system or next((EXT_SYSTEM[e] for e in exts if e in EXT_SYSTEM), None)
            item_ids = ids_from_name(stem)
            add(clean_title(stem), item_ids, sorted(files), sysid, key=stem)
            out[-1]["stem"] = stem
    return out


# --------------------------------------------------------------------------- overrides

def load_overrides():
    try:
        with open(os.path.join(catalog.catalog_dir(), OVERRIDES_FILE), encoding="utf-8") as fh:
            return json.load(fh).get("items", {})
    except (OSError, ValueError):
        return {}


def save_override(keys, fix):
    data = {"items": load_overrides()}
    for k in keys:
        if fix is None:
            data["items"].pop(k, None)
        else:
            data["items"][k] = dict(fix, time=int(time.time()))
    catalog._write_json(os.path.join(catalog.catalog_dir(), OVERRIDES_FILE), data)


# --------------------------------------------------------------------------- the library

def build(entries_with_paths, rom_folders, device, log=None):
    """All games on this device, written to the synced catalog so every device sees the
    whole household library. Returns the merged library (this device + the others)."""
    items = scan_roms(rom_folders, log)
    for entry, path in entries_with_paths:
        try:
            items += scan_saves(entry, path)
        except OSError:
            continue
    for it in items:
        it["device"] = device
    snap_dir = os.path.join(catalog.catalog_dir(), LIBRARY_DIR)
    os.makedirs(snap_dir, exist_ok=True)
    catalog._write_json(os.path.join(snap_dir, catalog.slug(device or "device") + ".json"),
                        {"device": device, "time": int(time.time()), "items": items})
    games = merge(load_snapshots(), load_overrides())
    save_lookups()
    return games


def load_snapshots():
    items = []
    snap_dir = os.path.join(catalog.catalog_dir(), LIBRARY_DIR)
    try:
        names = [n for n in os.listdir(snap_dir) if n.endswith(".json")]
    except OSError:
        return items
    for n in names:
        try:
            with open(os.path.join(snap_dir, n), encoding="utf-8") as fh:
                items += json.load(fh).get("items", [])
        except (OSError, ValueError):
            continue
    return items


def merge(items, overrides):
    """Group items that are the same game: shared ID, or the same title, or a save whose
    name matches a ROM's file name."""
    items = [dict(it) for it in items]
    for it in items:
        fix = overrides.get(it["key"])
        if fix:
            if fix.get("hidden"):
                it["hidden"] = True
            for k in ("title", "system", "cover"):
                if fix.get(k):
                    it[k] = fix[k]
            if fix.get("ids"):
                it["ids"] = dict(it.get("ids") or {}, **fix["ids"])
            it["fixed"] = True
        if not it.get("fixed") or not fix.get("title"):
            official, cover = lookup(it.get("system"), it.get("ids"))
            if official:
                it["official"] = official
                it["title"] = official
            if cover and not it.get("cover"):
                it["cover"] = cover
    items = [it for it in items if not it.get("hidden") and not it.get("container")]

    # Saves named after ROMs inherit the ROM's system and IDs.
    by_stem = {}
    for it in items:
        if it["kind"] == "rom" and it.get("stem"):
            by_stem.setdefault(it["stem"].lower(), it)
    for it in items:
        rom = by_stem.get((it.get("stem") or "").lower()) if it["kind"] == "save" else None
        if rom:
            it["system"] = it.get("system") or rom["system"]
            it["ids"] = dict(rom.get("ids") or {}, **(it.get("ids") or {}))
            it["rom_key"] = rom["key"]

    parent = list(range(len(items)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    seen = {}
    for i, it in enumerate(items):
        toks = {"t:" + title_key(it.get("title"))} if title_key(it.get("title")) else set()
        toks |= _id_tokens(it.get("system"), it.get("ids"))
        if it.get("rom_key"):
            toks.add("k:" + it["rom_key"])
        if it["kind"] == "rom":
            toks.add("k:" + it["key"])
        for t in toks:
            if t in seen:
                parent[find(i)] = find(seen[t])
            else:
                seen[t] = i
    groups = {}
    for i, it in enumerate(items):
        groups.setdefault(find(i), []).append(it)
    games = [_game(g) for g in groups.values()]
    _borrow_covers(games)
    return games


def _borrow_covers(games):
    """Last fallback: a game with no art anywhere (typically a ROM hack) borrows the cover of
    the original game whose header code it carries (every Emerald hack says BPEE)."""
    by_code = {}
    for g in games:
        if not g["covers"]:
            continue
        for c in g["copies"]:
            code = (c.get("ids") or {}).get("code")
            if code and c.get("system"):
                # Prefer the official release over another hack with the same code.
                cur = by_code.get((c["system"], code))
                if cur is None or (g["matched"] and len(g["title"]) < len(cur["title"])):
                    by_code[(c["system"], code)] = g
    for g in games:
        if g["covers"]:
            continue
        for c in g["copies"]:
            code = (c.get("ids") or {}).get("code")
            src = by_code.get((c.get("system"), code)) if code else None
            if src and src is not g:
                g["covers"] = list(src["covers"])
                g["cover"] = g["covers"][0]
                g["cover_from"] = src["title"]
                break


def _game(group):
    def rank(it):
        return (0 if it.get("fixed") and it.get("title") else 1 if it.get("official") else
                2 if it.get("port") else 3 if it["kind"] == "rom" else 4, len(it.get("title") or ""))
    best = min(group, key=rank)
    title = best.get("title")
    ids, systems = {}, []
    for it in group:
        for k, v in (it.get("ids") or {}).items():
            if v and v not in ids.setdefault(k, []):
                ids[k].append(v)
        if it.get("system") and it["system"] not in systems:
            systems.append(it["system"])
    # Every cover that could fit, best first; the UI moves down the list if one fails to load
    # (e.g. GameTDB has no art for a PSN-only ID, or a file was renamed upstream).
    covers = [it["cover"] for it in sorted(group, key=rank) if it.get("cover")]
    systems_seen = dict.fromkeys([best.get("system")] + [it.get("system") for it in group])
    titles = dict.fromkeys([title] + [it.get("title") for it in group])
    covers += [c for s in systems_seen if s for t in titles if t for c in [libretro_cover(s, t)] if c]
    if not covers and not any(systems_seen):        # system unknown: exact name on any system
        covers += [c for s in LIBRETRO for c in [libretro_cover(s, title, exact=True)] if c][:1]
    if len(covers) < 2:                             # few or no local candidates: ask online too
        covers += online_covers(best.get("system"), title, port=bool(best.get("port")))
    covers = list(dict.fromkeys(covers))
    cover = covers[0] if covers else None
    saves = [it for it in group if it["kind"] == "save"]
    newest = max([it["newest"] for it in saves if it.get("newest")] or [0]) or None
    key = "g:" + (title_key(title) or best["key"])
    return {
        "key": key, "title": title, "cover": cover, "covers": covers, "systems": systems,
        "system_labels": [SYSTEMS.get(s, (s,))[0] for s in systems], "ids": ids,
        "last_played": newest, "copies": sorted(group, key=lambda it: (it["kind"] != "save", it.get("app") or "")),
        "devices": sorted({it.get("device") for it in group if it.get("device")}),
        "links": link_candidates(group), "fixed": any(it.get("fixed") for it in group),
        # Identified: an official title, a known port, the user's fix, or a game file it came from.
        "matched": bool(best.get("official") or best.get("fixed") or best.get("port")
                        or any(it["kind"] == "rom" for it in group) or cover),
    }


def link_candidates(group):
    """Save files that can be shared: the same file name, in the same format, in two or
    more different apps (e.g. Dusk and Dolphin both writing 01-GZ2E-gczelda2.gci)."""
    by_name = {}
    for it in group:
        if it["kind"] != "save" or it.get("port"):
            continue
        for rel in it.get("files") or []:
            name = os.path.basename(rel).lower()
            if os.path.splitext(name)[1] in (".gci", ".srm", ".sav", ".eep", ".sra", ".fla", ".dsv", ".mcr"):
                by_name.setdefault(name, {}).setdefault(it["entry"], rel)
    return [{"file": n, "members": [{"entry": e, "rel": r} for e, r in m.items()]}
            for n, m in by_name.items() if len(m) >= 2]


# --------------------------------------------------------------------------- search (Fix match)

def search(query, system=None, library=(), limit=30):
    """Find games by name or ID for the 'Fix match' dialog."""
    q = (query or "").strip()
    if not q:
        return []
    words = re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKD", q).encode("ascii", "ignore").decode().lower())
    qk = title_key(q)
    out, seen = [], set()

    def consider(sysid, gid, title, cover):
        t = title_key(title)
        hit = (gid and q.upper() == gid.upper()) or (words and all(w in title.lower() or w in t for w in words))
        if not hit or (sysid, title) in seen:
            return
        seen.add((sysid, title))
        score = (0 if t == qk else 1 if t.startswith(qk) else 2, len(title))
        out.append((score, {"title": title, "system": sysid, "system_label": SYSTEMS.get(sysid, (sysid,))[0],
                            "id": gid, "cover": cover}))

    for g in library:
        consider((g.get("systems") or [None])[0], None, g["title"], g.get("cover"))
    systems = [system] if system else ["switch", "gc", "wii", "nds", "3ds", "ps3", "wiiu"]
    for sysid in systems:
        if sysid in ("switch", "switch2"):
            for tid, (title, icon) in switch_titles().items():
                consider("switch", tid, title, icon or None)
        elif sysid in GAMETDB:
            for gid, title in tdb(GAMETDB[sysid]).items():
                if sysid in ("gc", "wii") and (gid[:1] in "GD") != (sysid == "gc"):
                    continue                    # one list holds both GameCube and Wii
                consider(sysid, gid, title, cover_url(sysid, gid))
    # Online providers: games the ID databases do not know (PC, Xbox, cartridge systems).
    sysid = system or None
    for name, url in steamgriddb_search(q):
        consider(sysid, None, name, url)
    if system in (None, "", "pc"):
        for name, appid in steam_search(q):
            consider("pc", None, name, steam_cover(appid))
    for page, img in wikipedia_search(q, system):
        if img and not img.lower().endswith(".svg"):
            consider(sysid, None, page, img)
    save_lookups()
    out.sort(key=lambda x: x[0])
    return [r for _s, r in out[:limit]]


def ids_for(system, gid):
    """The id dict a search result's ID means for that system."""
    if not gid:
        return {}
    if system in ("switch", "switch2"):
        return {"switch": gid}
    if system in ("gc", "wii", "wiiu"):
        return {"disc": gid}
    if system == "ps3":
        return {"serial": gid}
    return {"code": gid}
