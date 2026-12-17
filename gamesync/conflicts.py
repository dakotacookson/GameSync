"""Resolve Syncthing conflict copies without ever deleting anything.

When two devices change the same save before syncing, Syncthing keeps both:
  file.sav  and  file.sync-conflict-20261214-101500-ABCDEFG.sav
The newer one stays in place (dates in the future count as oldest, since they come
from a bad clock). The other is moved into SaveFerry's conflict archive, from
where it can be restored.
"""
import datetime as dt
import json
import os
import re
import shutil
import time

from . import paths

PAT = re.compile(r"^(?P<base>.*)\.sync-conflict-\d{8}-\d{6}-[A-Z0-9]{7}(?P<ext>\.[^.]*)?$")


def archive_root():
    d = os.path.join(paths.data_dir(), "conflicts")
    os.makedirs(d, exist_ok=True)
    return d


def history_file():
    return os.path.join(archive_root(), "history.json")


def load_history():
    try:
        with open(history_file(), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return []


def _save_history(h):
    with open(history_file(), "w", encoding="utf-8") as fh:
        json.dump(h[-300:], fh, indent=1)


def original_name(name):
    m = PAT.match(name)
    return (m.group("base") + (m.group("ext") or "")) if m else None


def find(folder):
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".st")]
        for f in files:
            if ".sync-conflict-" in f and original_name(f):
                yield os.path.join(root, f)


def _mtime(p, cutoff):
    try:
        m = os.stat(p).st_mtime
    except OSError:
        return 0.0
    return 0.0 if m > cutoff else m


# SaveFerry's own shared lists in the catalog: a conflict merges them instead of picking one.
MERGED_FILES = {"site.json", "links.json", "meta_overrides.json", "accounts.json"}


def merge(newer, older):
    """Merge two versions of a shared list: everything from both, the newer one wins where the
    same item differs. Dicts merge by key; lists of {"id": ...} items merge by id."""
    if isinstance(newer, dict) and isinstance(older, dict):
        out = dict(older)
        for k, v in newer.items():
            out[k] = merge(v, older[k]) if k in older else v
        return out
    if (isinstance(newer, list) and isinstance(older, list)
            and all(isinstance(x, dict) and "id" in x for x in newer + older)):
        by_id = {x["id"]: x for x in older}
        by_id.update({x["id"]: x for x in newer})
        order = [x["id"] for x in older] + [x["id"] for x in newer if x["id"] not in {y["id"] for y in older}]
        return [by_id[i] for i in order]
    return newer


def _unit(rel, units):
    """The save a file belongs to: the longest known save folder holding it (a Switch game's
    folder, a PS3 save folder...), or None for a save that is one file."""
    rel = rel.replace("\\", "/")
    best = None
    for u in units or ():
        u = u.replace("\\", "/").strip("/")
        if u and rel.startswith(u + "/") and (best is None or len(u) > len(best)):
            best = u
    return best


def _decide(copies, folder, units, cutoff):
    """{conflict copy: True when the other device's copy wins}. The files of one save are
    decided together, by the newest file on each side, so a save is never left half from one
    device and half from the other."""
    groups = {}
    for c in copies:
        orig = os.path.join(os.path.dirname(c), original_name(os.path.basename(c)))
        groups.setdefault(_unit(os.path.relpath(orig, folder), units) or c, []).append((c, orig))
    out = {}
    for members in groups.values():
        theirs = max(_mtime(c, cutoff) for c, _o in members)
        ours = max(_mtime(o, cutoff) for _c, o in members)
        for c, _o in members:
            out[c] = theirs > ours
    return out


def resolve(entry_id, entry_name, folder, log=print, units=None):
    """Resolve every conflict copy under folder. Returns the new history records.
    units: folders (relative to `folder`) that each hold one save made of several files."""
    if not folder or not os.path.isdir(folder):
        return []
    cutoff = time.time() + 86400
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    records = []
    copies = list(find(folder))
    theirs_wins = _decide(copies, folder, units, cutoff)
    for c in copies:
        d, name = os.path.split(c)
        orig = os.path.join(d, original_name(name))
        rel = os.path.relpath(orig, folder)
        arch_dir = os.path.join(archive_root(), entry_id, stamp)
        try:
            if entry_id == "_catalog" and os.path.basename(orig) in MERGED_FILES and os.path.exists(orig):
                # Shared lists edited by several devices: keep everyone's additions.
                newer, older = (c, orig) if _mtime(c, cutoff) > _mtime(orig, cutoff) else (orig, c)
                with open(newer, encoding="utf-8") as fh:
                    a = json.load(fh)
                with open(older, encoding="utf-8") as fh:
                    b = json.load(fh)
                archived = os.path.join(arch_dir, rel + "." + name.split(".sync-conflict-")[1].split(".")[0])
                os.makedirs(os.path.dirname(archived), exist_ok=True)
                shutil.copy2(c, archived)
                tmp = orig + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(merge(a, b), fh, indent=2, ensure_ascii=False)
                os.replace(tmp, orig)
                os.remove(c)
                kept = "both copies, merged"
            elif not os.path.exists(orig):
                os.replace(c, orig)
                kept, archived = "the only copy", None
            elif theirs_wins[c]:
                archived = os.path.join(arch_dir, rel)
                os.makedirs(os.path.dirname(archived), exist_ok=True)
                shutil.move(orig, archived)
                os.replace(c, orig)
                kept = "the other device's newer copy"
            else:
                archived = os.path.join(arch_dir, rel + "." + name.split(".sync-conflict-")[1].split(".")[0])
                os.makedirs(os.path.dirname(archived), exist_ok=True)
                shutil.move(c, archived)
                kept = "this device's newer copy"
        except OSError as ex:
            log(f"[{entry_id}] Could not resolve conflict on {rel} (is the game running?): {ex}")
            continue
        rec = {"id": f"{int(time.time() * 1000)}-{len(records)}", "time": time.time(), "entry": entry_id, "name": entry_name, "file": rel,
               "kept": kept, "archived": archived, "folder": folder}
        records.append(rec)
        log(f"[{entry_id}] Conflict on {rel}: kept {kept}"
            + (f"; the other copy is archived at {archived}" if archived else ""))
    if records:
        _save_history(load_history() + records)
    return records


def restore(key):
    """Swap an archived copy back in (the current file is archived in its place). key: the
    record's id (an index, from older apps, still works)."""
    h = load_history()
    rec = next((r for r in h if r.get("id") == key), None)
    if rec is None and str(key).isdigit() and int(key) < len(h):
        rec = h[int(key)]
    if rec is None:
        raise FileNotFoundError("That conflict is no longer in the list.")
    if not rec.get("archived") or not os.path.exists(rec["archived"]):
        raise FileNotFoundError("The archived copy is no longer there.")
    target = os.path.join(rec["folder"], rec["file"])
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    if os.path.exists(target):
        back = os.path.join(archive_root(), rec["entry"], stamp + "-before-restore", rec["file"])
        os.makedirs(os.path.dirname(back), exist_ok=True)
        shutil.move(target, back)
    shutil.copy2(rec["archived"], target)
    os.utime(target, None)          # make it the newest copy so it syncs out
    rec["restored"] = time.time()
    _save_history(h)
    return target


def is_settings_merge(rec):
    """SaveFerry's own shared settings, merged from both copies: nothing was lost."""
    return rec.get("entry") == "_catalog" and rec.get("file") in MERGED_FILES and "merged" in (rec.get("kept") or "")


def clear():
    """Empty the conflict list. Archived copies of merged settings are deleted (both copies were
    merged into the current file); archived copies of game saves stay in the archive folder, so
    they can still be restored by hand. Returns (removed from the list, archived copies deleted)."""
    h = load_history()
    root = os.path.realpath(archive_root())
    deleted = 0
    for rec in h:
        a = rec.get("archived")
        if not (a and is_settings_merge(rec)):
            continue
        real = os.path.realpath(a)
        if not real.startswith(root + os.sep) or not os.path.isfile(real):
            continue
        try:
            os.remove(real)
            deleted += 1
        except OSError:
            continue
        d = os.path.dirname(real)                      # drop the emptied dated folders too
        while d != root and d.startswith(root + os.sep):
            try:
                os.rmdir(d)
            except OSError:
                break
            d = os.path.dirname(d)
    _save_history([])
    return len(h), deleted
