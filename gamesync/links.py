"""Linked saves: one game's save shared by several apps (e.g. Dusk and Dolphin both
reading 01-GZ2E-gczelda2.gci).

Syncthing cannot sync one folder to two places on the same device, and hard links break
because games replace their save files. So GameSync copies: when one app's copy changes,
the newest copy (UTC timestamps; future-dated files never win) is copied to the other apps
on this device, after archiving what it replaces. Each app's folder is synced to the NAS
as usual, so the other devices get the same save.

Links are stored in the synced catalog (links.json), so a link made on one device
applies on every device that has those apps.
"""
import glob
import json
import os
import re
import shutil
import time

from . import catalog, convert, paths

LINKS_FILE = "links.json"


def load():
    try:
        with open(os.path.join(catalog.catalog_dir(), LINKS_FILE), encoding="utf-8") as fh:
            return json.load(fh).get("links", [])
    except (OSError, ValueError):
        return []


def _save(links):
    catalog._write_json(os.path.join(catalog.catalog_dir(), LINKS_FILE), {"links": links})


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


def _archive(p, lk, m):
    arch = os.path.join(paths.data_dir(), "linked", lk["id"], time.strftime("%Y%m%d-%H%M%S"), m["entry"])
    os.makedirs(arch, exist_ok=True)
    dst, n = os.path.join(arch, os.path.basename(p)), 1
    while os.path.exists(dst):                   # two copies with one name (RetroArch core folders)
        n += 1
        dst = os.path.join(arch, f"{n}-{os.path.basename(p)}")
    if os.path.isdir(p):
        shutil.copytree(p, dst)
    else:
        shutil.copy2(p, dst)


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


def _write_converted(src, src_m, p, m, t):
    """Write src's save into p in m's format. Returns False when it is already the same."""
    existing = _read(p) if os.path.exists(p) else None
    out = convert.convert(src_m["format"], _read(src), m["format"], existing)
    if existing == out:
        return False
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".gamesync-tmp", "wb") as fh:
        fh.write(out)
    os.replace(p + ".gamesync-tmp", p)
    os.utime(p, (t, t))                          # same time as the save it came from
    return True


def _blank(p, m):
    """True for a save with no progress in it: every byte of the save the same (0x00 or 0xFF)."""
    if not m.get("format") or not os.path.isfile(p):
        return False
    try:
        raw = convert.to_raw(m["format"], _read(p))
    except (convert.CannotConvert, ValueError, OSError):
        return False
    return len(set(raw)) <= 1


def _is_same(p, m, src, src_m):
    if m.get("format") != src_m.get("format"):
        try:
            return convert.same_save(src_m["format"], _read(src), m["format"], _read(p))
        except OSError:
            return False
    return _same_copy(p, src)


def run(entry_paths, log):
    """Bring every link's copies on this device in line. entry_paths: {entry_id: save folder}."""
    state = _load_state()
    changed_any = False
    cut = time.time() + 86400                    # files dated in the future never count as newest
    for lk in load():
        present, missing = _members(lk, entry_paths)
        if len(present) + (len(missing) if present else 0) < 2:
            continue
        stats = {p: _snap(p, cut) for _m, p in present}
        # A blank save (what an app makes the first time it starts) never wins over real progress.
        candidates = [(s[0], p, m) for (m, p) in present if (s := stats[p]) and not _blank(p, m)]
        if not candidates:
            continue
        newest_t, src, src_m = max(candidates, key=lambda c: c[0])
        old = state.get(lk["id"], {})
        changed = [m["entry"] for m, p in present
                   if stats[p] and old.get(p) and list(stats[p]) != old.get(p)]
        updated = []
        targets = list(present) + [(m, os.path.join(root, *m["create"].format(
            name=os.path.basename(src)).split("/"))) for m, root in missing]
        blocked = state.setdefault("_blocked", {})
        for m, p in targets:
            if p == src or (os.path.exists(p) and _is_same(p, m, src, src_m)):
                continue
            if os.path.isdir(src) != os.path.isdir(p) and os.path.exists(p):
                continue                         # a file on one side, a folder on the other
            converting = m.get("format") != src_m.get("format")
            if converting and os.path.isdir(src):
                continue
            try:
                if converting:                   # checked before anything is touched
                    convert.convert(src_m["format"], _read(src), m["format"],
                                    _read(p) if os.path.exists(p) else None)
                if os.path.exists(p):
                    _archive(p, lk, m)           # always kept, even with a bad date
                if converting:
                    _write_converted(src, src_m, p, m, newest_t)
                else:
                    _copy_over(src, p)
            except (convert.CannotConvert, ValueError, OSError) as ex:
                key = f"{lk['id']}:{p}"
                if blocked.get(key) != str(ex):
                    blocked[key] = str(ex)
                    log(f"[link] {lk['title']}: left {m['entry']}'s copy alone ({ex}).")
                continue
            blocked.pop(f"{lk['id']}:{p}", None)
            updated.append(m["entry"])
        if updated:
            changed_any = True
            note = (" Both copies had changed; the newer one was kept and the other archived."
                    if len(changed) > 1 else "")
            log(f"[link] {lk['title']}: copied the newest save (from {src_m['entry']}, "
                f"{paths.utc_iso(newest_t)}) to {', '.join(updated)}.{note}")
        present, _missing = _members(lk, entry_paths)
        state[lk["id"]] = {p: list(s) for (m, p) in present if (s := _snap(p, cut))}
    if changed_any or state:
        tmp = _state_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.replace(tmp, _state_path())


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


def _specs(copy, entry, root, system=None):
    """[(rel, format, region)] for one app's copy of a game on this device."""
    system = copy.get("system") or system
    if system == "gc":
        card = _card_dir(root)
        gid = (copy.get("ids") or {}).get("gci") or ""
        return [((card + "/" if card else "") + os.path.basename(rel), None, GCI_REGION.get(gid[3:4]))
                for rel in copy.get("files") or []]
    if system != "n64":
        return []
    if copy.get("port"):
        return _port_n64_saves(root)
    return [(rel.replace("\\", "/"), "retroarch-n64:*", _region(os.path.basename(rel)))
            for rel in copy.get("files") or [] if rel.lower().endswith(".srm")]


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
        if len({c["entry"] for c in mine}) < 2:
            continue
        by_region = {}
        for c in mine:
            for rel, fmt, region in _specs(c, entries[c["entry"]], entry_paths[c["entry"]], system):
                m = {"entry": c["entry"], "rel": rel, "format": fmt,
                     "seed": True if system == "gc" else None}
                if m not in by_region.setdefault(region, []):
                    by_region[region].append(m)
        for region, members in by_region.items():
            if region is None or len({m["entry"] for m in members}) < 2:
                continue                           # unknown region: never mixed with anything
            # A RetroArch .srm holds every N64 save chip: use the chip the other apps' files are.
            chips = {m["format"].split(":")[1] for m in members
                     if m["format"] and not m["format"].endswith(":*")}
            uniq = []
            for m in members:
                fmt = m["format"]
                if fmt and fmt.endswith(":*"):
                    fmt = fmt[:-1] + next(iter(chips)) if len(chips) == 1 else None
                uniq.append({k: v for k, v in dict(m, format=fmt).items() if v is not None})
            if len({m.get("format") for m in uniq}) > 1 and any("format" not in m for m in uniq):
                continue                           # a converted format against an unclear one
            lid = f"auto-{g['key'][2:]}-{region}"
            lk = {"id": lid, "title": f"{g['title']} ({region.upper()})", "game": g["key"], "auto": True,
                  "created": int(time.time()), "members": uniq}
            cur = by_id.get(lid)
            if cur is None:
                links.append(lk)
                by_id[lid] = lk
                changed.append(lk["title"])
            elif cur["members"] != uniq:
                cur["members"] = uniq
                changed.append(lk["title"])
    if changed:
        _save(links)
        log(f"[link] Sharing saves between apps for: {', '.join(changed)}")
    return changed
