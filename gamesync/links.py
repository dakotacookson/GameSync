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
import json
import os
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


def run(entry_paths, log):
    """Bring every link's copies on this device in line. entry_paths: {entry_id: save folder}."""
    state = _load_state()
    changed_any = False
    for lk in load():
        present = []
        for m in lk["members"]:
            root = entry_paths.get(m["entry"])
            if root and os.path.isdir(root):
                present.append((m, os.path.join(root, *m["rel"].split("/"))))
        if len(present) < 2:
            continue
        cut = time.time() + 86400
        stats = {}
        for m, p in present:
            try:
                st = os.stat(p)
                stats[p] = (st.st_mtime, st.st_size)
            except OSError:
                stats[p] = None
        candidates = [(s[0], p, m) for (m, p) in present if (s := stats[p]) and s[0] < cut]
        if not candidates:
            continue
        newest_t, src, src_m = max(candidates, key=lambda c: c[0])
        old = state.get(lk["id"], {})
        changed = [m["entry"] for m, p in present
                   if stats[p] and old.get(p) and list(stats[p]) != old.get(p)]
        updated = []
        for m, p in present:
            if p == src or (stats[p] and _same(p, src)):
                continue
            if stats[p]:
                arch = os.path.join(paths.data_dir(), "linked", lk["id"], time.strftime("%Y%m%d-%H%M%S"),
                                    m["entry"])
                os.makedirs(arch, exist_ok=True)
                shutil.copy2(p, os.path.join(arch, os.path.basename(p)))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + ".gamesync-tmp"
            shutil.copy2(src, tmp)
            os.replace(tmp, p)
            updated.append(m["entry"])
        if updated:
            changed_any = True
            when = paths.utc_iso(newest_t)
            note = (" Both copies had changed; the newer one was kept and the other archived."
                    if len(changed) > 1 else "")
            log(f"[link] {lk['title']}: copied the newest save (from {src_m['entry']}, {when}) "
                f"to {', '.join(updated)}.{note}")
        state[lk["id"]] = {p: list(s) for (m, p) in present if (s := _stat(p))}
    if changed_any or state:
        tmp = _state_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.replace(tmp, _state_path())


def _stat(p):
    try:
        st = os.stat(p)
        return (st.st_mtime, st.st_size)
    except OSError:
        return None
