"""Keeping progress safe while saves move.

  * A save that arrives while its game is open: the game still has the older save loaded and its
    next save would replace the new one. The arrived copy is kept, and the user is told to
    restart the game (or restore the kept copy afterwards).
  * A folder that suddenly lost most of its saves (an emulator reinstalled, its data cleared):
    those deletions are held back instead of spreading to every device, until the user says
    whether to bring the saves back or delete them everywhere.
  * History: every older copy SaveFerry or Syncthing kept, on this device and on the hub, listed
    per game folder and put back in one click.
  * Archives are trimmed after a while, always keeping the latest few.
"""
import datetime as dt
import json
import os
import re
import shutil
import time

from . import conflicts, links, paths

TEMP = re.compile(r"(^\.syncthing\.|^~syncthing~|\.gamesync-tmp$|\.sync-conflict-)")
ARCHIVE_DAYS = 90
KEEP_LATEST = 3
STAMP = re.compile(r"\d{8}-\d{6}")


def file_map(path):
    """{relative path: (size, mtime_ns)} for the save files in a folder (sync metadata left out)."""
    out = {}
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if not d.startswith(".st")]
        for f in files:
            if TEMP.search(f) or links.TEMP_FILE.search(f):
                continue
            full = os.path.join(root, f)
            try:
                st = os.stat(full)
            except OSError:
                continue
            out[os.path.relpath(full, path).replace("\\", "/")] = (st.st_size, st.st_mtime_ns)
    return out


# --------------------------------------------------------------------------- saves arriving mid-game

def process_names(entry):
    """Program names of the apps that use an entry's saves, from its catalog rules (any OS), so
    a running copy can be spotted whatever it is called on this device."""
    names = set((entry.get("meta") or {}).get("processes") or [])
    for rules in (entry.get("platforms") or {}).values():
        for r in rules or []:
            for x in r.get("exe") or []:
                names.add(re.sub(r"\.(exe|appimage)$", "", x.lower()))
    if (entry.get("meta") or {}).get("game"):
        names.add(str(entry["meta"]["game"]).lower())
    # Linux shows at most 15 characters of a program's name.
    return {n[:15] for n in names if len(n) >= 3}


def game_open(entry, last_local_change, now=None):
    """True when the app is running here. Where that cannot be seen (Android hides other apps),
    a save made here in the last 30 minutes counts as playing."""
    names = process_names(entry)
    running = paths.app_running(tuple(names)) if names else None
    if running is None:
        return bool(last_local_change and (now or time.time()) - last_local_change < 1800)
    return running


def arrived_root():
    return os.path.join(paths.data_dir(), "arrived")


def keep_arrived(eid, root, rels):
    """Copy the saves that just arrived to the archive. Returns the archive folder."""
    dest = os.path.join(arrived_root(), eid, time.strftime("%Y%m%d-%H%M%S"))
    for rel in rels:
        src = os.path.join(root, *rel.split("/"))
        if os.path.isfile(src):
            os.makedirs(os.path.dirname(os.path.join(dest, *rel.split("/"))), exist_ok=True)
            shutil.copy2(src, os.path.join(dest, *rel.split("/")))
    return dest


def arrivals(before, after):
    return sorted(rel for rel, v in after.items() if before.get(rel) != v)


def check_arrivals(eid, entry, root, before, after, last_local_change, log):
    """After a sync window: if saves arrived while the game is open, keep them and return a
    notice for the user."""
    new = arrivals(before, after)
    if not new or not game_open(entry, last_local_change):
        return None
    arch = keep_arrived(eid, root, new)
    name = entry.get("name") or eid
    log(f"[{eid}] A newer save arrived while {name} is open. Close the game and start it again "
        f"before you play on, or the save it already loaded will replace the new one. The new save "
        f"is kept: History can put it back.")
    return {"id": f"open-{eid}-{int(time.time())}", "kind": "open", "time": time.time(), "entry": eid,
            "name": name, "files": len(new), "archive": arch}


# --------------------------------------------------------------------------- mass deletes

def _counts_path():
    return os.path.join(paths.data_dir(), "drive_counts.json")


def _load_counts():
    try:
        with open(_counts_path(), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def record_count(fid, path):
    c = _load_counts()
    c[fid] = len(file_map(path))
    tmp = _counts_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(c, fh)
    os.replace(tmp, _counts_path())


def mass_delete(fid, path, min_files=4, share=0.5):
    """{"before", "now"} when this folder lost at least half its saves (and at least min_files)
    since its last sync window; None otherwise."""
    before = _load_counts().get(fid)
    if not before or before < min_files:
        return None
    now = len(file_map(path))
    if before - now >= min_files and now <= before * share:
        return {"before": before, "now": now}
    return None


def bring_back(local, fid, log, timeout=240):
    """Fetch the deleted saves back from the other devices: Syncthing's revert, which needs the
    folder to be receive-only for a moment. The folder ends paused and send-receive again."""
    f = local.folder(fid)
    kind = f.get("type", "sendreceive")
    try:
        f.update(type="receiveonly", paused=False)
        local.put_folder(f)
        time.sleep(2)
        local.scan(fid)
        local.wait_idle(fid, timeout=timeout, need_zero=False)
        local.revert(fid)
        time.sleep(2)
        local.wait_idle(fid, timeout=timeout)
        log(f"[{fid}] The deleted saves were brought back from your other devices")
    finally:
        f = local.folder(fid)
        f.update(type=kind, paused=True)
        local.put_folder(f)


# --------------------------------------------------------------------------- history

VERSION_NAME = re.compile(r"^(?P<base>.*)~(?P<stamp>\d{8}-\d{6})(?P<ext>\.[^./\\]*)?$")


def _stamp_time(stamp):
    try:
        return time.mktime(dt.datetime.strptime(stamp, "%Y%m%d-%H%M%S").timetuple())
    except ValueError:
        return 0.0


def _file(full, rel):
    try:
        st = os.stat(full)
    except OSError:
        return None
    return {"rel": rel.replace("\\", "/"), "src": full, "size": st.st_size, "mtime": st.st_mtime}


def syncthing_versions(root, source="this device"):
    """Copies Syncthing kept when a newer save from another device replaced them
    (<folder>/.stversions/<name>~YYYYMMDD-HHMMSS.<ext>), grouped by the minute they were replaced."""
    vroot = os.path.join(root, ".stversions")
    groups = {}
    for d, _dirs, files in os.walk(vroot):
        for f in files:
            m = VERSION_NAME.match(f)
            if not m:
                continue
            rel = os.path.join(os.path.relpath(d, vroot), m.group("base") + (m.group("ext") or ""))
            item = _file(os.path.join(d, f), os.path.normpath(rel))
            if item:
                g = groups.setdefault(m.group("stamp")[:13], {"t": _stamp_time(m.group("stamp")), "files": {}})
                g["files"][item["rel"]] = item                # the latest of that minute
    return [{"id": f"st|{k}", "time": g["t"], "source": source, "what": "replaced by a newer save from another device",
             "files": list(g["files"].values())} for k, g in groups.items()]


def history(eid, root):
    """Every older copy of an entry's saves kept on this device, newest first."""
    out = syncthing_versions(root) if root and os.path.isdir(root) else []
    base = os.path.join(arrived_root(), eid)
    for stamp in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        d = os.path.join(base, stamp)
        files = [x for dd, _ds, fs in os.walk(d) for f in fs
                 if (x := _file(os.path.join(dd, f), os.path.relpath(os.path.join(dd, f), d)))]
        if files:
            out.append({"id": f"ar|{stamp}", "time": _stamp_time(stamp), "source": "this device",
                        "what": "arrived while the game was open", "files": files})
    for r in conflicts.load_history():
        if r.get("entry") == eid and r.get("archived") and os.path.isfile(r["archived"]) and r.get("id"):
            out.append({"id": f"cf|{r['id']}", "time": r["time"], "source": "this device",
                        "what": "the other copy in a conflict", "files": [dict(_file(r["archived"], r["file"]))]})
    rootc = paths.canonical(root) if root else ""
    for dst, o in links.load_origins().items():
        p = paths.canonical(o.get("path") or "")
        if not rootc or not (p == rootc or p.startswith(rootc + os.sep)) or not os.path.exists(dst):
            continue
        rel = os.path.relpath(o["path"], root)
        if os.path.isdir(dst):
            files = [x for dd, _ds, fs in os.walk(dst) for f in fs
                     if (x := _file(os.path.join(dd, f), os.path.join(rel, os.path.relpath(os.path.join(dd, f), dst))))]
        else:
            files = [x] if (x := _file(dst, rel)) else []
        if files:
            out.append({"id": f"lk|{dst}", "time": o.get("time") or 0, "source": "this device",
                        "what": f"replaced by a newer save from another app ({o.get('title') or ''})".replace(" ()", ""),
                        "files": files})
    rb = os.path.join(paths.data_dir(), "restored", eid)
    for stamp in sorted(os.listdir(rb)) if os.path.isdir(rb) else []:
        d = os.path.join(rb, stamp)
        files = [x for dd, _ds, fs in os.walk(d) for f in fs
                 if (x := _file(os.path.join(dd, f), os.path.relpath(os.path.join(dd, f), d)))]
        if files:
            out.append({"id": f"rb|{stamp}", "time": _stamp_time(stamp), "source": "this device",
                        "what": "what was there before a restore", "files": files})
    return sorted(out, key=lambda p: -p["time"])


def _write_now(src, dst):
    """Copy src over dst through a temporary name Syncthing never picks up, dated now so the
    restored save is the newest everywhere."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = os.path.join(os.path.dirname(dst), ".syncthing." + os.path.basename(dst) + ".tmp")
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)
    os.utime(dst, None)


def restore(eid, root, point):
    """Put a history point's files back into the save folder. What they replace is kept first
    (it shows up in History as 'before a restore'). Returns the number of files put back."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    back = os.path.join(paths.data_dir(), "restored", eid, stamp)
    n = 0
    for f in point["files"]:
        dst = os.path.normpath(os.path.join(root, *f["rel"].split("/")))
        if not paths.canonical(dst).startswith(paths.canonical(root) + os.sep):
            continue                                       # never outside the save folder
        if os.path.isfile(dst):
            os.makedirs(os.path.dirname(os.path.join(back, *f["rel"].split("/"))), exist_ok=True)
            shutil.copy2(dst, os.path.join(back, *f["rel"].split("/")))
        _write_now(f["src"], dst)
        n += 1
    return n


def public(points):
    """History for the app: no paths on disk."""
    return [{"id": p["id"], "time": p["time"], "source": p["source"], "what": p["what"],
             "files": [{"rel": f["rel"], "size": f["size"], "mtime": f["mtime"]} for f in p["files"]]}
            for p in points]


# --------------------------------------------------------------------------- trimming

def prune(days=ARCHIVE_DAYS, keep=KEEP_LATEST, now=None):
    """Remove archived copies older than `days`, keeping the newest `keep` of every archive
    folder however old. Returns how many dated folders were removed."""
    cut = (now or time.time()) - days * 86400
    removed = 0
    for top in ("linked", "conflicts", "arrived", "restored"):
        base = os.path.join(paths.data_dir(), top)
        for d, dirs, _files in os.walk(base):
            dated = sorted(x for x in dirs if STAMP.fullmatch(x[:15]))
            if not dated:
                continue
            for x in dated[:-keep] if keep else dated:
                if _stamp_time(x[:15]) < cut:
                    shutil.rmtree(os.path.join(d, x), ignore_errors=True)
                    removed += 1
            dirs[:] = [x for x in dirs if x not in dated]
    return removed
