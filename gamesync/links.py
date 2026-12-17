"""Linked saves: one game's save shared by several apps (e.g. Dusk and Dolphin both
reading 01-GZ2E-gczelda2.gci).

Syncthing cannot sync one folder to two places on the same device, and hard links break
because games replace their save files. So SaveFerry copies: when one app's copy changes,
the newest copy (UTC timestamps; future-dated files never win) is copied to the other apps
on this device, after archiving what it replaces. Each app's folder is synced to the NAS
as usual, so the other devices get the same save.

Links are stored in the synced catalog (links.json), so a link made on one device
applies on every device that has those apps.
"""
import glob
import hashlib
import json
import os
import re
import shutil
import time

from . import catalog, convert, paths
from .convert import ps2, sf64, sm64

LINKS_FILE = "links.json"


# Links the user makes are shared through the catalog (links.json). Links SaveFerry works out
# itself depend on this device's own paths, so they stay on this device (links_auto.json);
# every device works out its own.
def _auto_path():
    return os.path.join(paths.data_dir(), "links_auto.json")


def _read_links(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh).get("links", [])
    except (OSError, ValueError):
        return []


def load():
    shared = [lk for lk in _read_links(os.path.join(catalog.catalog_dir(), LINKS_FILE)) if not lk.get("auto")]
    return shared + _read_links(_auto_path())


def _save(links):
    shared_file = os.path.join(catalog.catalog_dir(), LINKS_FILE)
    shared = [lk for lk in links if not lk.get("auto")]
    old = _read_links(shared_file)
    if shared != old:                            # only rewrite the shared file when it changed
        catalog._write_json(shared_file, {"links": shared})
    os.makedirs(paths.data_dir(), exist_ok=True)
    tmp = _auto_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"links": [lk for lk in links if lk.get("auto")]}, fh)
    os.replace(tmp, _auto_path())


def add(title, members, game_key=None):
    """members: [{'entry': id, 'rel': path inside that entry's save folder}, ...]"""
    if len({m["entry"] for m in members}) < 2:
        raise ValueError("A link needs save files from at least two different apps.")
    links = [lk for lk in load() if {(m["entry"], m["rel"]) for m in lk["members"]}
             != {(m["entry"], m["rel"]) for m in members}]
    link = {"id": f"link-{int(time.time() * 1000)}", "title": title, "game": game_key,
            "members": [{"entry": m["entry"], "rel": m["rel"].replace("\\", "/")} for m in members],
            "created": int(time.time())}
    links.append(link)
    _save(links)
    return link


def remove(link_id):
    _save([lk for lk in load() if lk["id"] != link_id])


def _state_path():
    return os.path.join(paths.data_dir(), "links_state.json")


def _load_state():
    try:
        with open(_state_path(), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _same(a, b):
    try:
        if os.path.getsize(a) != os.path.getsize(b):
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            while True:
                x, y = fa.read(1 << 16), fb.read(1 << 16)
                if x != y:
                    return False
                if not x:
                    return True
    except OSError:
        return False


# Working copies apps keep beside a save (Peanuts: .lock .work .new .old .pend*): never shared.
TEMP_FILE = re.compile(r"\.(lock|work|new|old|pend[^./]*)$", re.I)


def _files(d):
    """Relative paths of the files under a save folder (sync metadata left out)."""
    out = []
    for root, dirs, files in os.walk(d):
        dirs[:] = [x for x in dirs if not x.startswith(".st")]
        for f in files:
            if not (f.endswith(".gamesync-tmp") or TEMP_FILE.search(f)):
                out.append(os.path.relpath(os.path.join(root, f), d))
    return out


def _snap(p, cut):
    """(newest change, size) of a save file or a save folder (its newest file), or None."""
    try:
        if os.path.isdir(p):
            times = [t for f in _files(p) if (t := os.path.getmtime(os.path.join(p, f))) < cut]
            return (max(times), len(times)) if times else None
        st = os.stat(p)
        return (st.st_mtime, st.st_size) if st.st_mtime < cut else None
    except OSError:
        return None


def _same_copy(dst, src):
    if os.path.isdir(src):
        return os.path.isdir(dst) and all(_same(os.path.join(dst, f), os.path.join(src, f)) for f in _files(src))
    return _same(dst, src)


def _put_folder_back(arch, dst, src):
    """Undo a folder copy that stopped part-way: every file is put back as it was, and files the
    copy added are removed, so a save is never left half one copy and half the other."""
    before = set(_files(arch))
    for f in _files(src) if os.path.isdir(src) else []:
        if f not in before:
            try:
                os.remove(os.path.join(dst, f))
            except OSError:
                pass
    for f in before:
        a, b = os.path.join(arch, f), os.path.join(dst, f)
        if not _same(a, b):
            _write_verified(b, _read(a), os.path.getmtime(a))


def _copy_over(src, dst):
    """Copy a save file, or every file of a save folder, over the other app's copy. Files only
    the other app uses (e.g. an emulator's own metadata) are kept."""
    pairs = ([(os.path.join(src, f), os.path.join(dst, f)) for f in _files(src)]
             if os.path.isdir(src) else [(src, dst)])
    for a, b in pairs:
        if os.path.exists(b) and _same(a, b):
            continue
        os.makedirs(os.path.dirname(b), exist_ok=True)
        tmp = b + ".gamesync-tmp"
        shutil.copy2(a, tmp)
        os.replace(tmp, b)
        if not _same(a, b):                      # read back: the copy must match byte for byte
            raise OSError(f"{os.path.basename(b)} did not read back as copied")


QUIET_S = 4                                      # a save unchanged this long is finished


def _last_write(p, m):
    """When a member's file (or any file in its folder) was last written on disk."""
    try:
        if os.path.isdir(p):
            return max((os.path.getmtime(os.path.join(p, f)) for f in _files(p)), default=0.0)
        return os.path.getmtime(p)
    except OSError:
        return 0.0


SKIP_COPY = re.compile(r"[\\/]\.st(versions|folder)[\\/]|\.sync-conflict-|~syncthing~|\.gamesync-tmp$")


def _members(lk, entry_paths):
    """(member, path) for each copy on this device, and members with no copy yet that may get one."""
    present, missing = [], []
    for m in lk["members"]:
        root = entry_paths.get(m["entry"])
        if not root:
            continue
        p = os.path.join(root, *m["rel"].split("/"))
        if "*" not in m["rel"]:
            if os.path.isdir(root) or m.get("seed"):
                present.append((m, p))           # a seed is made even if the app has not saved yet
            continue
        if not os.path.isdir(root):
            continue
        hits = sorted(h for h in glob.glob(p, recursive=True) if not SKIP_COPY.search(h))
        if m.get("format") or m.get("file"):
            files = [h for h in hits if os.path.isfile(h)]
            present += [(m, h) for h in files]  # every copy (RetroArch can hold two) is kept equal
            if not files and m.get("create"):
                missing.append((m, root))
        elif dirs := [h for h in hits if os.path.isdir(h)]:
            present.append((m, max(dirs, key=os.path.getmtime)))
    return present, missing


def _read(p):
    with open(p, "rb") as fh:
        return fh.read()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


# A member with "inner" lives inside a container file (a save inside a PS2 memory card image).
def _get(p, m):
    data = _read(p)
    if m.get("inner"):
        folder, name = m["inner"].split("/", 1)
        return ps2.Card(data).read(folder, name)
    return data


def _exists(p, m):
    if not os.path.exists(p):
        return False
    if m.get("inner"):
        try:
            folder, name = m["inner"].split("/", 1)
            return ps2.Card(_read(p)).find(folder, name) is not None
        except (OSError, ValueError):
            return False
    return True


def _member_snap(p, m, cut):
    if not m.get("inner"):
        return _snap(p, cut)
    try:
        folder, name = m["inner"].split("/", 1)
        f = ps2.Card(_read(p)).find(folder, name)
    except (OSError, ValueError):
        return None
    return (f["modified"], f["length"]) if f and 0 < f["modified"] < cut else None


def _write_verified(p, data, t):
    """Write a file atomically, set its time, read it back: the bytes on disk must hash the same."""
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".gamesync-tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, p)
    os.utime(p, (t, t))                          # same time as the save it came from
    if _sha(_read(p)) != _sha(data):
        raise OSError(f"{os.path.basename(p)} did not read back as written")


def _put(p, m, data, t):
    """Write one member's save, verified. A memory card is never touched while PCSX2 runs."""
    if m.get("inner"):
        if paths.app_running(("pcsx2",)) is not False:
            raise OSError("PCSX2 is running (or that cannot be checked); the memory card is updated "
                          "after it closes")
        folder, name = m["inner"].split("/", 1)
        card = ps2.Card(_read(p))
        _write_verified(p, card.write(folder, name, data), time.time())
        if _sha(_get(p, m)) != _sha(data):
            raise OSError("the memory card did not read back the save as written")
        return
    _write_verified(p, data, t)


def origins_file():
    return os.path.join(paths.data_dir(), "linked_origins.json")


def load_origins():
    """{archived copy: {"path": where it came from, "title", "time"}} for the History list."""
    try:
        with open(origins_file(), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _note_origin(dst, p, lk):
    """Remember where an archived copy came from, so it can be put back from the History list."""
    d = {k: v for k, v in load_origins().items() if os.path.exists(k)}
    d[dst] = {"path": p, "title": lk.get("title"), "time": time.time()}
    tmp = origins_file() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(d, fh)
    os.replace(tmp, origins_file())


def _archive(p, lk, m):
    arch = os.path.join(paths.data_dir(), "linked", lk["id"], time.strftime("%Y%m%d-%H%M%S"), m["entry"])
    os.makedirs(arch, exist_ok=True)
    dst = _archive_into(arch, p)
    _note_origin(dst, p, lk)
    return dst


def _archive_into(arch, p):
    n = 1
    while True:
        dst = os.path.join(arch, os.path.basename(p) if n == 1 else f"{n}-{os.path.basename(p)}")
        n += 1
        if os.path.exists(dst):                  # two copies with one name (RetroArch core folders)
            continue
        if not os.path.isdir(p):
            break
        try:
            shutil.copytree(p, dst)              # a name taken meanwhile (same second) -> the next one
            return dst
        except FileExistsError:
            continue
    shutil.copy2(p, dst)
    if _sha(_read(dst)) != _sha(_read(p)):
        raise OSError("the archive copy did not read back the same; nothing was replaced")
    return dst


def _blank(p, m):
    """True for a save with no progress in it (an empty slot or bank, erased save memory)."""
    if not m.get("format"):
        return False
    try:
        return convert.is_blank(m["format"], _get(p, m))
    except (convert.CannotConvert, ValueError, OSError):
        return False


def _damaged(p, m):
    """A save that fails its own checks never wins and is never used as a source."""
    if not m.get("format"):
        return False
    try:
        convert.check(m["format"], _get(p, m))
        return False
    except (convert.CannotConvert, ValueError, OSError):
        return True


def _is_same(p, m, src, src_m):
    if m.get("format") or src_m.get("format"):
        try:
            if m.get("format") == src_m.get("format"):
                return convert.equal(m["format"], _get(src, src_m), _get(p, m))
            return convert.same_save(src_m["format"], _get(src, src_m), m["format"], _get(p, m))
        except (OSError, ValueError, convert.CannotConvert):
            return False
    return _same_copy(p, src)


def run(entry_paths, log):
    """Bring every link's copies on this device in line. entry_paths: {entry_id: save folder}."""
    state = _load_state()
    changed_any = deferred = False
    cut = time.time() + 86400                    # files dated in the future never count as newest
    for lk in load():
        present, missing = _members(lk, entry_paths)
        if len(present) + (len(missing) if present else 0) < 2:
            continue
        stats = {p + "|" + m.get("inner", ""): _member_snap(p, m, cut) if _exists(p, m) else None
                 for m, p in present}
        key = lambda m, p: p + "|" + m.get("inner", "")  # noqa: E731
        # Blank saves (an app's first start) and damaged ones never win over real progress.
        candidates = [(s[0], p, m) for (m, p) in present
                      if (s := stats[key(m, p)]) and not _blank(p, m) and not _damaged(p, m)]
        if not candidates:
            continue
        # A save still being written is left for the next round: copying it half-way through
        # would hand the other app a save made of two different moments.
        now = time.time()
        if any(now - QUIET_S < _last_write(p, m) < cut for m, p in present if _exists(p, m)):
            deferred = True
            continue
        newest_t, src, src_m = max(candidates, key=lambda c: c[0])
        old = state.get(lk["id"], {})
        changed = [m["entry"] for m, p in present
                   if stats[key(m, p)] and old.get(key(m, p)) and list(stats[key(m, p)]) != old.get(key(m, p))]
        updated = []
        targets = list(present) + [(m, os.path.join(root, *m["create"].format(
            name=os.path.basename(src)).split("/"))) for m, root in missing]
        blocked = state.setdefault("_blocked", {})
        src_saved_since = bool(old.get(key(src_m, src))) and list(stats[key(src_m, src)]) != old.get(key(src_m, src))
        for m, p in targets:
            if (p, m.get("inner")) == (src, src_m.get("inner")) or m.get("source_only"):
                continue
            exists = _exists(p, m)
            if exists and _is_same(p, m, src, src_m):
                continue
            if (lk.get("hold_future") and exists and not src_saved_since and not m.get("inner")
                    and os.path.getmtime(p) >= cut):
                # A copy dated in the future (a wrong clock) can't be compared: it may hold newer
                # progress. It is left alone until a save is made in either app.
                k = f"{lk['id']}:{key(m, p)}"
                msg = "dated in the future"
                if blocked.get(k) != msg:
                    blocked[k] = msg
                    log(f"[link] {lk['title']}: {os.path.basename(p)} is dated {paths.utc_iso(os.path.getmtime(p))}"
                        f" (a wrong clock), so SaveFerry can't tell which copy is newer and changed neither. "
                        f"Save once in the app whose progress you want to keep; that copy then wins.")
                continue
            if os.path.isdir(src) != os.path.isdir(p) and os.path.exists(p):
                continue                         # a file on one side, a folder on the other
            fmt_src, fmt_dst = src_m.get("format"), m.get("format")
            if (fmt_src or fmt_dst) and os.path.isdir(src):
                continue
            arch = None
            try:
                if fmt_src or fmt_dst:
                    # Every check runs before anything is touched: source checksums, round trip,
                    # the new file's checksums.
                    existing = _get(p, m) if exists else None
                    if fmt_src == fmt_dst and not m.get("inner") and not src_m.get("inner"):
                        out = _get(src, src_m)
                        convert.check(fmt_dst, out)
                    else:
                        tpl = None
                        if existing is None and m.get("template"):
                            tpl = _read(os.path.join(os.path.dirname(p), m["template"]))
                        out = convert.convert(fmt_src, _get(src, src_m), fmt_dst, existing, tpl)
                    if os.path.exists(p):
                        arch = _archive(p, lk, m)    # always kept, even with a bad date
                    _put(p, m, out, newest_t)
                    convert.check(fmt_dst, _get(p, m))
                else:
                    if os.path.exists(p):
                        arch = _archive(p, lk, m)
                    _copy_over(src, p)
            except (convert.CannotConvert, ValueError, OSError) as ex:
                try:                                 # put the archived copy back exactly
                    if arch and os.path.isfile(arch):
                        _write_verified(p, _read(arch), os.path.getmtime(arch))
                    elif arch and os.path.isdir(arch):
                        _put_folder_back(arch, p, src)
                except OSError:
                    pass
                k = f"{lk['id']}:{key(m, p)}"
                if blocked.get(k) != str(ex):
                    blocked[k] = str(ex)
                    log(f"[link] {lk['title']}: left {m['entry']}'s copy alone ({ex}).")
                continue
            blocked.pop(f"{lk['id']}:{key(m, p)}", None)
            updated.append(os.path.basename(p) if m["entry"] == src_m["entry"] else m["entry"])
        if updated:
            changed_any = True
            note = (" Both copies had changed; the newer one was kept and the other archived."
                    if len(changed) > 1 else "")
            frm = os.path.basename(src) if all(m["entry"] == src_m["entry"] for m, _p in present) else src_m["entry"]
            log(f"[link] {lk['title']}: copied the newest save (from {frm}, "
                f"{paths.utc_iso(newest_t)}) to {', '.join(updated)}.{note}")
        present, _missing = _members(lk, entry_paths)
        state[lk["id"]] = {key(m, p): list(s) for (m, p) in present
                           if _exists(p, m) and (s := _member_snap(p, m, cut))}
    if changed_any or state:
        tmp = _state_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.replace(tmp, _state_path())
    return deferred


TITLE_ID = re.compile(r"0[0-9A-Fa-f]{15}")


def ensure_auto(entries, entry_paths, log):
    """Create links the catalog asks for: an entry with meta.link_titles_to (Peanuts) shares
    each game's save folder (by title ID) with the same game in those entries (the Switch
    emulators), so every app on every device plays from one save, newest wins."""
    links = load()
    have = {(lk.get("game"), frozenset(m["entry"] for m in lk["members"])) for lk in links}
    added = []
    for eid, e in entries.items():
        targets = [t for t in (e.get("meta") or {}).get("link_titles_to", []) if t in entry_paths]
        root = entry_paths.get(eid)
        if not targets or not root or not os.path.isdir(root):
            continue
        if meta_tid := (e.get("meta") or {}).get("switch_title"):
            key = ("switch:" + meta_tid.upper(), frozenset([eid] + targets))
            if key not in have:
                links.append({"id": f"auto-{eid}-{meta_tid.upper()}", "title": f"{e['name']}",
                              "game": key[0], "auto": True, "created": int(time.time()),
                              "members": [{"entry": eid, "rel": "*"}] +
                                         [{"entry": t, "rel": meta_tid.upper()} for t in targets]})
                have.add(key)
                added.append(meta_tid.upper())
            continue
        for tid in sorted(os.listdir(root)):
            if not (TITLE_ID.fullmatch(tid) and os.path.isdir(os.path.join(root, tid))):
                continue
            key = ("switch:" + tid.upper(), frozenset([eid] + targets))
            if key in have:
                continue
            links.append({"id": f"auto-{eid}-{tid.upper()}", "title": f"Switch game {tid.upper()}",
                          "game": key[0], "auto": True, "created": int(time.time()),
                          "members": [{"entry": eid, "rel": tid}] + [{"entry": t, "rel": tid} for t in targets]})
            have.add(key)
            added.append(tid.upper())
    if added:
        _save(links)
        log(f"[link] Sharing saves for: {', '.join(added)}")
    return added


def _stat(p):
    try:
        st = os.stat(p)
        return (st.st_mtime, st.st_size)
    except OSError:
        return None


# --------------------------------------------------------------------------- from the library
# The library already knows which saves are the same game (system + game ID or official title,
# plus the user's Fix match). Every game kept by two or more apps on this device is linked,
# one link per region, with each app's save format. The catalog only says how each app stores
# saves (entry meta), never which games to link.

REGIONS = [("us", r"\((USA?|U|NTSC-U)[,)]|\.us\.|\bUSA\b"), ("eu", r"\((E|Europe|PAL)[,)]|\.eu\.|\bEUR\b"),
           ("jp", r"\((J|Japan|NTSC-J)[,)]|\.jp\.|\bJAP\b")]
GCI_REGION = {"E": "us", "P": "eu", "J": "jp"}
N64_CHIP = {0x20000: "flash", 0x8000: "sram", 0x200: "eeprom", 0x800: "eeprom"}


def _region(text):
    for code, pat in REGIONS:
        if re.search(pat, text or "", re.I):
            return code
    return None


SAVE_EXT = (".sav", ".bin", ".eep", ".fla", ".sra", ".srm")
BATTERY_EXT = (".srm", ".sav", ".dsv", ".eep", ".sra", ".fla")
ROM_EXT = (".z64", ".n64", ".v64")


def _card_dir(root):
    """The memory-card folder an app reads: the folder holding its .gci files (Dolphin keeps
    them in Card A, Dusk in its own folder). Found, not configured. With no .gci yet (the app
    has not saved), GameCube's usual layout: the region folder holds Card A."""
    if not any(f.lower().endswith(".gci") for _r, _d, fs in os.walk(root) for f in fs):
        return "" if os.path.basename(root).lower().startswith("card ") else "Card A"
    best, most = "", -1
    for rel in ["", *sorted(d for d in _listdir(root) if os.path.isdir(os.path.join(root, d)))]:
        n = sum(1 for f in _listdir(os.path.join(root, rel)) if f.lower().endswith(".gci"))
        if n > most or (n == most and rel.lower() == "card a"):
            best, most = rel, n
    return best


def _listdir(d):
    try:
        return os.listdir(d)
    except OSError:
        return []


def _port_n64_saves(root):
    """A port's N64 save: a file the exact size of an N64 save chip. Its region comes from its
    name (mm.n64.us.1.0.bin) or from the ROM the port was set up with, next to it."""
    out = []
    rom_region = next((r for f in _listdir(root) + _listdir(os.path.dirname(root))
                       if f.lower().endswith(ROM_EXT) and (r := _region(f))), None)
    for n in _listdir(root):
        full = os.path.join(root, n)
        if not n.lower().endswith(SAVE_EXT) or n.lower().endswith(".srm") or not os.path.isfile(full):
            continue
        chip = N64_CHIP.get(os.path.getsize(full))
        if chip:
            out.append((n, "n64:" + chip, _region(n) or rom_region))
    return out


JSON_SLOT = re.compile(r"file(\d)\.(sav|json)$", re.I)


def _port_json_saves(root):
    """Ports that keep one JSON file per slot, recognised by what is inside, not by the app."""
    out = []
    for n in sorted(_listdir(root)):
        mt = JSON_SLOT.fullmatch(n)
        if not mt:
            continue
        try:
            with open(os.path.join(root, n), "rb") as fh:
                head = fh.read(4096)
        except OSError:
            continue
        if b'"2S2H_SAVE"' in head or (b'"newCycleSave"' in head):
            out.append((n, "2ship:json", None, int(mt.group(1))))
        elif b'"sections"' in head:
            out.append((n, "soh:json", None, int(mt.group(1))))
    return out


def _specs(copy, entry, root, system=None):
    """[(rel, format, region, slot)] for one app's copy of a game on this device."""
    system = copy.get("system") or system
    if system == "gc":
        card = _card_dir(root)
        gid = (copy.get("ids") or {}).get("gci") or ""
        return [((card + "/" if card else "") + os.path.basename(rel), None, GCI_REGION.get(gid[3:4]), None)
                for rel in copy.get("files") or []]
    if system != "n64":
        # Other systems: battery saves in the same format (RetroArch, Snes9x, melonDS…) are
        # shared as plain copies; from_library only links copies with the same extension and size.
        if copy.get("port") or (entry.get("meta") or {}).get("reader") != "files":
            return []
        return [(rel.replace("\\", "/"), None, _region(os.path.basename(rel)), None)
                for rel in copy.get("files") or [] if rel.lower().endswith(BATTERY_EXT)]
    if copy.get("port"):
        fixed = (entry.get("meta") or {}).get("region")     # a port that only accepts one region's ROM
        return [(r, f, g or fixed, None) for r, f, g in _port_n64_saves(root)] + _port_json_saves(root)
    return [(rel.replace("\\", "/"), "retroarch-n64:*", _region(os.path.basename(rel)), None)
            for rel in copy.get("files") or [] if rel.lower().endswith(".srm")]


def _codec(g):
    """The slot converter for a game, from its N64 game code (or title)."""
    for code in (g.get("ids") or {}).get("code") or []:
        if code[:3] in convert.GAME_CODECS:
            return convert.GAME_CODECS[code[:3]]
    return convert.GAME_TITLES.get(re.sub(r"[^a-z0-9]", "", (g.get("title") or "").lower()))


LUS_ARCHIVES = (".o2r", ".otr")     # libultraship ports keep these beside the program
# Games whose libultraship port writes the save in PC byte order: (converter, end of the save
# data, the port's format). The byte order of each file is read from its own checks.
PC_ORDER_PORTS = {"sm64": (sm64, sm64.FILES_END, "lus-sm64"), "sf64": (sf64, sf64.SIZE, "lus-sf64")}


def _whole_format(m, game, entry_paths):
    """The format of one copy of a game whose whole save is converted (Super Mario 64), or None
    to leave that copy out. A file says its own byte order through its save markers; a blank or
    missing one goes by the app: default.sav beside a libultraship archive is a PC-order port."""
    fmt = m.get("format")
    if not fmt or game not in PC_ORDER_PORTS:
        return f"{fmt}|{game}" if fmt else None
    mod, data_end, lus = PC_ORDER_PORTS[game]
    if fmt.startswith("retroarch-n64:"):
        return f"{fmt}|{game}"
    full = os.path.join(entry_paths[m["entry"]], m["rel"])
    try:
        with open(full, "rb") as fh:
            data = fh.read()
    except OSError:
        data = b""
    order = mod.byte_order(data)
    if order is None:
        if data and len(set(data[:data_end])) > 1:
            return None                          # has data but passes in neither order: never touched
        is_lus = os.path.basename(full).lower() == "default.sav" and any(
            f.lower().endswith(LUS_ARCHIVES) for f in _listdir(os.path.dirname(full)))
        order = "little" if is_lus else "big"
    return lus if order == "little" else f"{fmt}|{game}"


def _same_shape(members, entry_paths):
    """Plain copies are only made between saves with the same extension and the same size (the
    same save chip): two cores that store a system's saves differently are never linked."""
    exts = {os.path.splitext(m["rel"])[1].lower() for m in members}
    sizes = set()
    for m in members:
        try:
            sizes.add(os.path.getsize(os.path.join(entry_paths[m["entry"]], m["rel"])))
        except OSError:
            return False
    return len(exts) == 1 and len(sizes) == 1


def _put_link(links, by_id, changed, lid, title, game, members):
    lk = {"id": lid, "title": title, "game": game, "auto": True, "created": int(time.time()),
          "members": members}
    cur = by_id.get(lid)
    if cur is None:
        links.append(lk)
        by_id[lid] = lk
        changed.append(title)
    elif cur["members"] != members:
        cur["members"] = members
        changed.append(title)


def from_library(games, device, entries, entry_paths, log):
    """Create or update a link for every game whose save two or more apps on this device keep."""
    links = load()
    by_id = {lk["id"]: lk for lk in links}
    changed = []
    for g in games:
        mine = [c for c in g.get("copies", []) if c.get("kind") == "save" and c.get("device") == device
                and c.get("entry") in entry_paths and c.get("entry") in entries]
        if not mine:
            continue
        systems = {c.get("system") for c in g.get("copies", []) if c.get("system")}
        system = next(iter(systems)) if len(systems) == 1 else None
        if system == "gc":
            # Every GameCube memory-card app here can hold the game, even if it never saved it.
            names = {os.path.basename(f) for c in mine for f in c.get("files") or []}
            gid = next(((c.get("ids") or {}).get("gci") for c in mine if (c.get("ids") or {}).get("gci")), None)
            for eid, e in entries.items():
                if ((e.get("meta") or {}).get("reader") == "gci" and eid in entry_paths and gid
                        and _region(entry_paths[eid]) == GCI_REGION.get(gid[3:4])
                        and not any(c["entry"] == eid for c in mine)):
                    mine.append({"entry": eid, "system": "gc", "ids": {"gci": gid}, "files": sorted(names)})
        if len({c["entry"] for c in mine}) < 2 and sum(len(c.get("files") or []) for c in mine) < 2:
            continue                               # one save in one app: nothing to share
        by_region = {}
        for c in mine:
            for rel, fmt, region, slot in _specs(c, entries[c["entry"]], entry_paths[c["entry"]], system):
                m = {"entry": c["entry"], "rel": rel, "format": fmt, "slot": slot,
                     "seed": True if system == "gc" else None}
                if m not in by_region.setdefault(region, []):
                    by_region[region].append(m)
        # Ports' JSON saves carry no region: they join the game's only region (never a guess).
        slotted = by_region.pop(None, [])
        slotted = [m for m in slotted if m["slot"]]
        if slotted and len(by_region) == 1:
            next(iter(by_region.values())).extend(slotted)
        codec = _codec(g)
        for region, members in by_region.items():
            if region is None or len({(m["entry"], m["rel"]) for m in members}) < 2:
                continue                           # unknown region: never mixed with anything
            chips = {m["format"].split(":")[1] for m in members
                     if m["format"] and m["format"].startswith(("n64:", "retroarch-n64:"))
                     and not m["format"].endswith(":*")}
            if codec:
                chips = {codec[1]}
            whole, slots = [], {}
            for m in members:
                fmt = m["format"]
                if fmt and fmt.endswith(":*"):
                    fmt = fmt[:-1] + next(iter(chips)) if len(chips) == 1 else None
                base = {k: v for k, v in dict(m, format=fmt, slot=None).items() if v is not None}
                if m["slot"]:
                    slots.setdefault(m["slot"], []).append(base)
                else:
                    whole.append(base)
            title = f"{g['title']} ({region.upper()})"
            if slots and codec:
                # One link per save slot: a port's fileN <-> slot N inside every N64 save.
                tag = codec[0] + ("." + region if codec[0] == "oot" else "")
                # A port gets every slot the game has, even ones it has no file for yet: its file
                # is made (from its own file for another slot) when the N64 save has progress there.
                have = {}
                for n, ports in slots.items():
                    for x in ports:
                        have.setdefault(x["entry"], {})[n] = x
                for eid, by_n in have.items():
                    first = by_n[min(by_n)]
                    for n in range(1, convert.SLOTS.get(codec[0], 0) + 1):
                        if n not in by_n:
                            rel = JSON_SLOT.sub(lambda mt: f"file{n}.{mt.group(2)}", first["rel"])
                            slots.setdefault(n, []).append(dict(first, rel=rel, template=first["rel"]))
                for n, ports in sorted(slots.items()):
                    mem = ports + [dict(w, format=f"{w['format']}|{tag}:{n}") for w in whole if w.get("format")]
                    if len({x["entry"] for x in mem}) >= 2:
                        _put_link(links, by_id, changed, f"auto-{g['key'][2:]}-{region}-slot{n}",
                                  f"{title}, file {n}", g["key"], mem)
                continue
            if codec and codec[0] not in convert.SLOTS:
                whole = [dict(w, format=f) for w in whole if (f := _whole_format(w, codec[0], entry_paths))]
            if len({m.get("format") for m in whole}) > 1 and any("format" not in m for m in whole):
                continue                           # a converted format against an unclear one
            if system not in ("gc", "n64") and not _same_shape(whole, entry_paths):
                continue                           # plain copies only between identical formats
            if len({(m["entry"], m["rel"]) for m in whole}) >= 2:
                _put_link(links, by_id, changed, f"auto-{g['key'][2:]}-{region}", title, g["key"], whole)
    _ps2_banks(entries, entry_paths, links, by_id, changed)
    _x360_saves(entries, entry_paths, links, by_id, changed)
    _ds_pairs(entries, entry_paths, links, by_id, changed)
    if changed:
        _save(links)
        log(f"[link] Sharing saves between apps for: {', '.join(changed)}")
    return changed


DS_PAIR = {".sav": "nds-raw", ".dsv": "nds-dsv"}


def _ds_pairs(entries, entry_paths, links, by_id, changed):
    """DS save folders used by both a raw-save emulator (melonDS: .sav) and DraStic (.dsv): each
    game's .sav and .dsv, named after the same ROM, are kept as one save, newest first. Only in a
    folder that already holds both kinds, so nobody gets .dsv files they never asked for; there,
    a game saved by only one of the two apps gets the other's file too."""
    for eid, e in entries.items():
        root = entry_paths.get(eid)
        if (e.get("meta") or {}).get("system") != "nds" or not root or not os.path.isdir(root):
            continue
        bases = {}
        for f in _listdir(root):
            stem, ext = os.path.splitext(f)
            if ext.lower() in DS_PAIR and os.path.isfile(os.path.join(root, f)) and not SKIP_COPY.search(f):
                bases.setdefault(stem, {})[ext.lower()] = f
        kinds = {ext for exts in bases.values() for ext in exts}
        if kinds != set(DS_PAIR):
            continue
        for stem, have in sorted(bases.items()):
            members = [{"entry": eid, "rel": have.get(ext, stem + ext), "format": fmt}
                       for ext, fmt in DS_PAIR.items()]
            lid = "auto-nds-" + hashlib.sha1(f"{eid}/{stem}".encode()).hexdigest()[:12]
            _put_link(links, by_id, changed, lid, f"{stem} (DS .sav/.dsv)", None, members)
            by_id[lid]["hold_future"] = True


SERIAL_DIR = re.compile(r"(B[AEI][A-Z]{4}-\d{5}).*")


def _ps2_banks(entries, entry_paths, links, by_id, changed):
    """Jak saves: OpenGOAL's save folder is named after the PS2 game's serial and holds the same
    bank files the game writes on a memory card. Each bank is linked with that save on any PCSX2
    card on this device, matched by the serial."""
    cards = []
    for eid, e in entries.items():
        root = entry_paths.get(eid)
        if (e.get("meta") or {}).get("reader") == "card" and root and os.path.isdir(root):
            for n in _listdir(root):
                if n.lower().endswith(".ps2"):
                    try:
                        with open(os.path.join(root, n), "rb") as fh:
                            saves = ps2.Card(fh.read()).saves()
                    except (OSError, ValueError):
                        continue
                    cards.append((eid, n, saves))
    if not cards:
        return
    for eid, root in entry_paths.items():
        if not root or not os.path.isdir(root) or (entries.get(eid, {}).get("meta") or {}).get("reader") == "card":
            continue
        for d in _listdir(root):
            mt = SERIAL_DIR.fullmatch(d)
            game = mt and ps2.SERIAL_GAME.get(mt.group(1))
            if not game or not os.path.isdir(os.path.join(root, d)):
                continue
            mine = {n for n in _listdir(os.path.join(root, d)) if re.fullmatch(r"bank\d\.bin", n)}
            for cid, card_name, saves in cards:
                folder = saves.get(d)
                if folder is None:
                    continue                       # this card has no save of the game yet
                for bank in sorted(mine | {n for n in folder if re.fullmatch(r"bank\d\.bin", n)}):
                    mem = [{"entry": eid, "rel": f"{d}/{bank}", "format": f"opengoal:{game}"},
                           {"entry": cid, "rel": card_name, "inner": f"{d}/{bank}", "format": f"ps2card:{game}"}]
                    _put_link(links, by_id, changed, f"auto-ps2-{mt.group(1)}-{bank[:-4]}",
                              f"{d[:12]} {bank} (PCSX2 {card_name})", "ps2:" + mt.group(1), mem)


def _x360_saves(entries, entry_paths, links, by_id, changed):
    """Xbox 360 recompilations (Unleashed Recompiled) run the game's own save code, so their save
    file is byte for byte the file the game keeps inside its save container on Xenia:
    content/<profile>/<title id>/00000001/<container>/<file>. Linked as plain copies, and only
    with containers Xenia already made (their names come from the game, never guessed)."""
    xenia = [(eid, entry_paths[eid]) for eid, e in entries.items()
             if (e.get("meta") or {}).get("reader") == "xenia" and entry_paths.get(eid)
             and os.path.isdir(entry_paths[eid])]
    if not xenia:
        return
    for eid, e in entries.items():
        x = (e.get("meta") or {}).get("x360") or {}
        root = entry_paths.get(eid)
        if not (x.get("file") and root):
            continue
        # Without a title ID the file name alone identifies the game (it must be the game's own,
        # e.g. SonicNextSaveData.bin), so a container is only linked when it holds that exact file.
        tid, name = (x.get("title") or "*").upper(), x["file"]
        members = [{"entry": eid, "rel": name}]
        for xid, xroot in xenia:
            for pat in (os.path.join(xroot, "*", tid, "00000001", "*", name),
                        os.path.join(xroot, tid, "00000001", "*", name)):
                for f in sorted(glob.glob(pat)):
                    if os.path.isfile(f):
                        members.append({"entry": xid, "rel": os.path.relpath(f, xroot).replace("\\", "/")})
        if len(members) >= 2:
            _put_link(links, by_id, changed, f"auto-x360-{tid.lower().replace('*', 'any')}-{eid}",
                      f"{(e.get('meta') or {}).get('game') or e.get('name')} (Xbox 360)", None, members)



# --------------------------------------------------------------------------- other installs
# Every emulator for one system on a device is one save pool: Citron, yuzu and Eden are all
# "Switch". The scan syncs one of their save folders with the hub; the others are merged with it
# game by game: a game saved in only one emulator is copied to the rest, and where several have
# the same game the newest save wins (the others archived first). The merged pool is what syncs.
# How one game's save is found (entry "alt_units"):
#   "children"                       each item right inside the save folder (Switch, PS3)
#   "files"                          each save file (GameCube, DS, PS2, RetroArch)
#   {"glob": [...], "skip": n}       folders matching the patterns; the first n path parts belong
#                                    to the install (3DS console IDs) and are not part of the game


def alternate_paths(results):
    """{alt id: folder} for every other install of a system the scan found (with saves). Folders
    inside a cloud folder are left out."""
    out = {}
    for r in results:
        e, det = r.get("entry") or {}, r.get("detect") or {}
        main = det.get("path")
        if not main or not e.get("alt_units"):
            continue
        mn = os.path.normcase(os.path.abspath(main))
        installs = {}
        for a in det.get("alternates") or []:
            ap = a.get("path")
            if not (ap and a.get("exists") and a.get("newest") and os.path.isdir(ap)) or paths.cloud_folder(ap):
                continue
            an = os.path.normcase(os.path.abspath(ap))
            if an == mn or an.startswith(mn + os.sep) or mn.startswith(an + os.sep):
                continue
            # Folders side by side with the synced one are other user profiles of the same install
            # (a Switch emulator's profile folders), not another emulator: never merged.
            if e.get("alt_units") == "children" and os.path.dirname(an) == os.path.dirname(mn):
                continue
            installs.setdefault(os.path.dirname(an) if e.get("alt_units") == "children" else an, []).append((an, a))
        for group in installs.values():
            # One profile per other install: the one with this device's profile name, else its newest.
            same = [g for g in group if os.path.basename(g[0]) == os.path.basename(mn)]
            an, a = (same or sorted(group, key=lambda g: g[1].get("newest") or 0))[-1]
            out[f"{r['id']}~{hashlib.sha1(an.encode()).hexdigest()[:8]}"] = a["path"]
    return out


def _clean(name):
    return not (name.startswith(".") or name.endswith(".gamesync-tmp") or TEMP_FILE.search(name)
                or SKIP_COPY.search(os.sep + name))


def _games(root, mode):
    """{game key: (install prefix, rel)} for one install's save folder."""
    if mode == "children":
        return {n: ("", n) for n in _listdir(root) if _clean(n)}
    if mode == "files":
        return {f: ("", f) for f in (x.replace("\\", "/") for x in _files(root)) if _clean(os.path.basename(f))
                and not SKIP_COPY.search(os.sep + f)}
    out, skip = {}, int(mode.get("skip") or 0)
    for pat in mode.get("glob") or []:
        for hit in glob.glob(os.path.join(root, *pat.split("/"))):
            if not os.path.isdir(hit) or SKIP_COPY.search(hit):
                continue
            parts = os.path.relpath(hit, root).replace("\\", "/").split("/")
            out.setdefault("/".join(parts[skip:]), ("/".join(parts[:skip]), "/".join(parts)))
    return out


def _prefix(root, mode):
    """An install's own leading folders (3DS console IDs), from its newest game; "" if none."""
    if not isinstance(mode, dict) or not mode.get("skip"):
        return ""
    games = _games(root, mode)
    if not games:
        return None
    newest = max(games.values(), key=lambda g: _snap(os.path.join(root, *g[1].split("/")), float("inf")) or (0,))
    return newest[0]


def ensure_alternates(entries, entry_paths, alt_paths, log):
    """One link per game between a system's synced folder and its other installs here."""
    by_entry = {}
    for aid, ap in alt_paths.items():
        by_entry.setdefault(aid.split("~")[0], []).append((aid, ap))
    links = load()
    # Merge links for an install that is no longer part of a pool (removed, or not an emulator
    # install after all) are dropped; their files are not touched.
    kept = [lk for lk in links if not (lk["id"].startswith("alt-") and any(
        "~" in m["entry"] and m["entry"] not in alt_paths for m in lk["members"]))]
    dropped = len(links) - len(kept)
    if dropped:
        links = kept
        _save(links)
        log(f"[link] Stopped merging {dropped} game save(s) with folders that are not another emulator install")
    if not by_entry:
        return []
    by_id = {lk["id"]: lk for lk in links}
    changed = []
    for eid, alts in sorted(by_entry.items()):
        e, main = entries.get(eid) or {}, entry_paths.get(eid)
        mode = e.get("alt_units")
        if not main or not (mode in ("children", "files") or isinstance(mode, dict)):
            continue
        roots = [(eid, main)] + sorted(alts)
        found = {rid: _games(root, mode) if os.path.isdir(root) else {} for rid, root in roots}
        prefixes = {rid: _prefix(root, mode) for rid, root in roots}
        for key in sorted({k for g in found.values() for k in g}):
            members = []
            for rid, _root in roots:
                if key in found[rid]:
                    rel = found[rid][key][1]
                else:
                    pre = prefixes[rid]
                    if pre is None:                      # no console folder yet: nowhere to put it
                        continue
                    rel = (pre + "/" if pre else "") + key
                members.append({"entry": rid, "rel": rel})
            if len(members) < 2:
                continue
            lid = "alt-" + hashlib.sha1(f"{eid}/{key}".encode()).hexdigest()[:12]
            _put_link(links, by_id, changed, lid, f"{e.get('name', eid)}: {key} (every emulator here)", None, members)
    if changed:
        _save(links)
        log(f"[link] Merging {len(changed)} game save(s) across every emulator of the same system on "
            f"this device (newest save of each game wins)")
    return changed


# --------------------------------------------------------------------------- per-device accounts
# Some emulators keep each game's save under an account ID inside the game's own folder (Cemu:
# <title>/user/80000001), and each install can use a different ID. Every device records the
# account it plays on in the catalog (accounts.json). On each device, the newest save among the
# accounts other devices play on is copied into this device's own account; those other accounts
# are only ever read. An account no device reports (another person on the same computer) is
# never touched.

ACCOUNTS_FILE = "accounts.json"
CEMU_ACCOUNT = re.compile(r"<PersistentId>\s*(\w+)\s*</PersistentId>", re.I)
WIIU_ACCOUNT_DIR = re.compile(r"8[0-9a-fA-F]{7}")


def _cemu_settings(root):
    """Cemu's settings.xml for the save folder <cemu>/mlc01/usr/save, wherever this Cemu keeps it."""
    cemu = os.path.dirname(os.path.dirname(os.path.dirname(os.path.normpath(root))))
    out = [os.path.join(cemu, "settings.xml")]
    for p in ("%APPDATA%/Cemu/settings.xml", "%XDG_CONFIG%/Cemu/settings.xml",
              "%FLATPAK%/info.cemu.Cemu/config/Cemu/settings.xml"):
        if (x := paths.expand(p)):
            out.append(x)
    return [p for p in out if os.path.isfile(p)]


def cemu_account(root):
    """The account (e.g. 80000001) this Cemu plays on, or None when it cannot be read."""
    for f in _cemu_settings(root):
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                m = CEMU_ACCOUNT.search(fh.read())
        except OSError:
            continue
        if not m:
            continue
        v = m.group(1)
        if WIIU_ACCOUNT_DIR.fullmatch(v):
            return v.lower()
        if v.isdigit() and 0x80000000 <= int(v) <= 0xFFFFFFFF:
            return f"{int(v):08x}"
    return None


def _accounts_path():
    return os.path.join(catalog.catalog_dir(), ACCOUNTS_FILE)


def load_accounts():
    try:
        with open(_accounts_path(), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def ensure_accounts(entries, entry_paths, device, log):
    """Record this device's account per app, and link each game's save in this device's
    account with the same game in the accounts other devices play on (read-only)."""
    reported = load_accounts()
    mine_all = {}
    for eid, e in entries.items():
        if (e.get("meta") or {}).get("accounts") != "cemu" or not entry_paths.get(eid):
            continue
        acct = cemu_account(entry_paths[eid])
        if acct:
            mine_all[eid] = acct
    changed_report = False
    for eid, acct in mine_all.items():
        if (reported.get(eid) or {}).get(device) != acct:
            reported.setdefault(eid, {})[device] = acct
            changed_report = True
    if changed_report:
        catalog._write_json(_accounts_path(), reported)
    links = load()
    by_id = {lk["id"]: lk for lk in links}
    changed = False
    for eid, mine in mine_all.items():
        theirs = {a.lower() for d, a in (reported.get(eid) or {}).items() if d != device} - {mine}
        if not theirs:
            continue
        root = entry_paths[eid]
        for user in glob.glob(os.path.join(glob.escape(root), "*", "*", "user")):
            title = os.path.relpath(os.path.dirname(user), root).replace("\\", "/")
            present = {d.lower() for d in _listdir(user) if WIIU_ACCOUNT_DIR.fullmatch(d)}
            sources = sorted(present & theirs)
            if not sources:
                continue
            lid = f"auto-acct-{eid}-{title.replace('/', '')}"
            members = ([{"entry": eid, "rel": f"{title}/user/{mine}"}] +
                       [{"entry": eid, "rel": f"{title}/user/{a}", "source_only": True} for a in sources])
            if (by_id.get(lid) or {}).get("members") != members:
                lk = {"id": lid, "title": f"{entries[eid]['name']} {title}", "game": f"{eid}:{title}",
                      "auto": True, "created": int(time.time()), "members": members}
                links = [x for x in links if x["id"] != lid] + [lk]
                by_id[lid] = lk
                changed = True
    if changed:
        _save(links)
        log("[link] Saves from your other devices' accounts are copied into this device's account")
    return mine_all
