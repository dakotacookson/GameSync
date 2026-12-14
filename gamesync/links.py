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

from . import catalog, paths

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
    if os.path.isdir(p):
        shutil.copytree(p, os.path.join(arch, os.path.basename(p)), dirs_exist_ok=True)
    else:
        shutil.copy2(p, os.path.join(arch, os.path.basename(p)))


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


def run(entry_paths, log):
    """Bring every link's copies on this device in line. entry_paths: {entry_id: save folder}."""
    state = _load_state()
    changed_any = False
    cut = time.time() + 86400                    # files dated in the future never count as newest
    for lk in load():
        present = []
        for m in lk["members"]:
            root = entry_paths.get(m["entry"])
            if root and os.path.isdir(root):
                p = os.path.join(root, *m["rel"].split("/"))
                if "*" in m["rel"]:
                    hits = sorted(h for h in glob.glob(p) if os.path.isdir(h))
                    if not hits:
                        continue                 # that app has no save yet; its name is unknown
                    p = max(hits, key=os.path.getmtime)
                present.append((m, p))
        if len(present) < 2:
            continue
        stats = {p: _snap(p, cut) for _m, p in present}
        candidates = [(s[0], p, m) for (m, p) in present if (s := stats[p])]
        if not candidates:
            continue
        newest_t, src, src_m = max(candidates, key=lambda c: c[0])
        old = state.get(lk["id"], {})
        changed = [m["entry"] for m, p in present
                   if stats[p] and old.get(p) and list(stats[p]) != old.get(p)]
        updated = []
        for m, p in present:
            if p == src or (os.path.exists(p) and _same_copy(p, src)):
                continue
            if os.path.isdir(src) != os.path.isdir(p) and os.path.exists(p):
                continue                         # a file on one side, a folder on the other
            if os.path.exists(p):
                _archive(p, lk, m)               # always kept, even with a bad date
            _copy_over(src, p)
            updated.append(m["entry"])
        if updated:
            changed_any = True
            note = (" Both copies had changed; the newer one was kept and the other archived."
                    if len(changed) > 1 else "")
            log(f"[link] {lk['title']}: copied the newest save (from {src_m['entry']}, "
                f"{paths.utc_iso(newest_t)}) to {', '.join(updated)}.{note}")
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
        log(f"[link] Sharing saves between {', '.join(sorted(entries[e]['name'] for e in entries if e in entry_paths and (entries[e].get('meta') or {}).get('link_titles_to')))} and the Switch emulator for: {', '.join(added)}")
    return added


def _stat(p):
    try:
        st = os.stat(p)
        return (st.st_mtime, st.st_size)
    except OSError:
        return None
