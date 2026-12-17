"""The always-on SaveFerry agent: background scans, a local API, and the app window.

The API listens on 127.0.0.1 only. Every request must name this host (blocks DNS
rebinding) and every change must carry the X-GameSync header (a web page on
another site cannot send it), so other websites cannot drive the app.
"""
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

from . import autostart, bundled, catalog, cleanup, conflicts, core, detect, drive, engine, hub, links, meta, paths, safety, selfupdate, settings as st, suggest
from .syncthing import Syncthing, SyncthingError, Unreachable

UI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
try:
    from ._version import VERSION              # written by the release build
except ImportError:
    VERSION = "dev"
FROZEN = getattr(sys, "frozen", False)         # running as the packaged SaveFerry.exe


# --------------------------------------------------------------------------- state

class State:
    def __init__(self):
        self.lock = threading.RLock()
        self.job_lock = threading.Lock()
        self.summary = None
        self.error = None
        self.job = {"running": False, "kind": None, "lines": [], "started": None,
                    "finished": None, "result": None}
        self.suggestions = {"running": False, "items": None, "time": None}
        self.next_scan = 0.0
        self.dialog_lock = threading.Lock()
        self.library = {"running": False, "games": None, "time": None, "error": None}
        self.entry_paths = {}            # entry id -> save folder on this device
        self.alt_paths = {}              # "entry~hash" -> another install's save folder (same system)
        self.folder_entries = {}         # Syncthing folder id -> entry id
        self.window_open = False         # a sync window is open (no setup job may start)
        self.drive = {"folders": {}, "last_window": 0}   # shown in /api/state
        self.collect_now = set()         # folders the server holds new saves for
        self.hubs_found = []             # hubs seen on the home network (device side)
        self.entries = {}                # entry id -> catalog entry
        self.next_links = 0.0
        self.links_deferred = False               # a linked save was still being written
        self.notices = []                         # saves that arrived while their game was open
        self.held_deletes = {}                    # folder -> {before, now}: deletions held back
        self.allow_deletes = set()                # folders whose deletions the user confirmed
        self.local_change = {}                    # folder -> when a save was last made here
        self.next_prune = 0.0
        self.update = None                        # the newest SaveFerry release, when known
        self.bootstrap = None
        self.waiting = None              # "server" / "this device" while it is offline            # first-run: waiting for server details from another device


STATE = State()


def _entry_dict(e, d, status, actions, notes):
    acts = [a["text"] for a in actions if a["kind"] != "adopt"]
    adopt = next((a["text"] for a in actions if a["kind"] == "adopt"), None)
    return {
        "id": e["id"], "name": e["name"], "kind": e.get("kind", "game"), "status": status,
        "state": d["state"], "path": d.get("path"), "via": d.get("via"), "actions": acts,
        "adopt": adopt, "notes": notes, "folder_id": e.get("folder_id"),
        "server_dir": e.get("server_dir"), "source": e.get("source") or "",
        "origin": e.get("origin") or ("family" if e.get("family") else ""),
        "family": e.get("family"), "internal": e["id"] == "_catalog",
        "rules": e.get("platforms"), "ignore": e.get("ignore", []), "notes_text": e.get("notes", ""),
        "custom": e.get("origin") == "custom", "newest": d.get("newest") or 0,
    }


def _summarize(p):
    ents = [dict(_entry_dict(r["entry"], r["detect"], r["status"], r["actions"], r["notes"]),
                 health=r.get("health")) for r in p["results"]]
    return {"time": time.time(), "entries": ents, "connected": True,
            "global": [a["text"] for a in p["global"] if a["kind"] not in ("note", "error")],
            "global_notes": [a["text"] for a in p["global"] if a["kind"] == "note"],
            "local_url": p["ctx"].local.url, "storage_root": p["ctx"].storage_root}


def _detect_only():
    """When Syncthing or the server is not reachable: show what this device has."""
    entries, families = catalog.load()
    s = st.load()
    roots = detect.default_library_roots() + [(r, 4) for r in s.get("library_roots", []) if os.path.isdir(r)]
    idx = detect.ExeIndex(roots, wanted=detect.wanted_names(entries, families))
    det = [(e, detect.detect_entry(e, idx)) for e in entries]
    claimed = [d["path"] for _, d in det if d["path"]]
    det += [(e, detect.detect_entry(e, idx))
            for e in detect.expand_families(families, entries, idx, claimed_paths=claimed)]
    site, skip, out = catalog.load_site(), set(s.get("skip", [])), []
    for e, d in det:
        e2 = (catalog.apply_site([e], site) or [e])[0]
        status = ("skipped on this device" if e2["id"] in skip else
                  "locked by Android" if d.get("locked") else
                  "not on this device" if d["state"] == "absent" else "not connected")
        out.append(_entry_dict(e2, d, status, [], []))
    return {"time": time.time(), "entries": out, "connected": False, "global": [], "global_notes": [],
            "local_url": None, "storage_root": None}


# --------------------------------------------------------------------------- jobs

def _start_job(kind, fn):
    if not STATE.job_lock.acquire(blocking=False):
        return False

    def runner():
        lines = []

        def listen(line):
            lines.append(line)
            del lines[:-400]

        core.listeners.append(listen)
        with STATE.lock:
            STATE.job = {"running": True, "kind": kind, "lines": lines, "started": time.time(),
                         "finished": None, "result": None}
        try:
            result = fn()
            STATE.job["result"] = result or "done"
        except Exception as ex:  # report, never kill the agent
            core.log(f"Error: {ex}")
            STATE.job["result"] = f"error: {ex}"
            traceback.print_exc()
        finally:
            core.listeners.remove(listen)
            STATE.job["running"] = False
            STATE.job["finished"] = time.time()
            STATE.job_lock.release()

    threading.Thread(target=runner, daemon=True).start()
    return True


def _scan(auto_apply=False):
    s = st.load()
    if not (s["server"].get("url") and s["server"].get("api_key")):
        try:
            STATE.bootstrap = core.bootstrap_server(s)
        except (SyncthingError, OSError) as ex:
            STATE.bootstrap = f"error: {ex}"
        s = st.load()
    try:
        p = core.build_plan(s)
    except Unreachable as ex:
        # Offline is normal (asleep, another network): keep what we knew and try again soon.
        if STATE.waiting != ex.who:
            core.log(f"Waiting for {_who(ex.who)} to come back online; trying again every minute.")
        STATE.waiting, STATE.error = ex.who, None
        STATE.next_scan = time.time() + 60
        if not STATE.summary:
            STATE.summary = _detect_only()
        return "waiting"
    except SyncthingError as ex:
        STATE.error, STATE.waiting = str(ex), None
        STATE.summary = _detect_only()
        return "not connected"
    if STATE.waiting:
        core.log(f"{_who(STATE.waiting).capitalize()} is back online.")
    STATE.error = STATE.waiting = None
    pending = [r for r in p["results"] if r["status"] == "needs changes"] or \
              [a for a in p["global"] if a["kind"] not in ("note", "error")]
    if auto_apply and pending:
        core.log(f"Auto mode: applying {len(pending)} change(s)")
        core.apply_plan(p)
        p = core.build_plan(s)
    elif _catalog_only(p):
        # Joining SaveFerry's own catalog touches no saves, so it never waits for the user.
        core.log("Joining the SaveFerry catalog from the server")
        core.apply_plan(p, only={"_catalog"})
        p = core.build_plan(s)
    if _repair(p):
        p = core.build_plan(s)
    STATE.summary = _summarize(p)
    try:
        core.share_server_connection(p, s)
    except (SyncthingError, OSError) as ex:
        core.log(f"Could not share the server connection: {ex}")
    # SaveFerry owns Syncthing: report the folders this device uses, then remove the ones no
    # SaveFerry device uses (files are never touched).
    try:
        cleanup.publish(p, s.get("device_name") or "this device")
        if s.get("remove_unused_folders", True):
            if cleanup.run(p, core.log):
                p = core.build_plan(s)
                STATE.summary = _summarize(p)
            # On SaveFerry's own Syncthing every folder is shared with the server only: anything
            # else is left over from before (an old server, a device's old Syncthing).
            ctx = p["ctx"]
            if (ctx.server_id and STATE.summary.get("connected")
                    and s.get("syncthing_resolved", s.get("syncthing_mode")) == "builtin"):
                cleanup.prune_devices(ctx.local, {ctx.local_id, ctx.server_id}, core.log)
            if ctx.server_id and STATE.summary.get("connected"):
                engine.ensure_junk_ignores(ctx, p["results"], core.log)
    except (SyncthingError, OSError) as ex:
        core.log(f"Could not tidy Syncthing folders: {ex}")
    # Apps that are installed but have not saved yet are included: they get the user's saves
    # ahead of time, so the progress is there the first time they start.
    found = [r for r in p["results"] if r["id"] != "_catalog" and r["detect"].get("path")
             and r["detect"].get("state") in ("found", "installed")]
    STATE.entry_paths = {r["id"]: r["detect"]["path"] for r in found}
    STATE.alt_paths = links.alternate_paths(found)
    STATE.folder_entries = {r["folder_id"]: r["id"] for r in found if r.get("folder_id")}
    STATE.entries = {r["id"]: r["entry"] for r in found}
    _run_links()
    _build_library()
    if s.get("auto_resolve_conflicts", True):
        for r in p["results"]:
            if r["status"] == "ready" and r["detect"].get("path"):
                conflicts.resolve(r["id"], r["name"], r["detect"]["path"], core.log)
    return "scanned"


def _repair(p):
    """Fix folder problems that have one safe answer. Returns True if anything was repaired."""
    ctx, fixed = p["ctx"], False
    for r in p["results"]:
        h, path, fid = r.get("health") or {}, r["detect"].get("path"), r["folder_id"]
        detail = (h.get("detail") or "").lower()
        if not detail or not path:
            continue
        try:
            if "marker missing" in detail and os.path.isdir(path) and any(
                    not n.startswith(".st") for n in os.listdir(path)):
                # The files are all there, only Syncthing's marker went missing: put it back.
                os.makedirs(os.path.join(path, ".stfolder"), exist_ok=True)
            elif "path missing" in detail and r["id"] == "_catalog":
                os.makedirs(os.path.join(path, ".stfolder"), exist_ok=True)
            elif "marker missing" in detail and r["id"] == "_catalog":
                os.makedirs(os.path.join(path, ".stfolder"), exist_ok=True)
            else:
                continue
            ctx.local.scan(fid)
            core.log(f"[{r['id']}] Repaired: {h.get('detail')}")
            fixed = True
        except (OSError, SyncthingError) as ex:
            core.log(f"[{r['id']}] Could not repair ({h.get('detail')}): {ex}")
    return fixed


def _who(name):
    return "the sync server" if name == "server" else "this device's Syncthing"


def _catalog_only(p):
    """True when the plan is only 'get the catalog' (a new device's first step)."""
    rs = [r for r in p["results"] if r["status"] == "needs changes"]
    return len(rs) == 1 and rs[0]["id"] == "_catalog" and len(p["results"]) == 1


def _hold_mass_deletes(todo, folders):
    """Leave out folders that just lost most of their saves on this device, until the user
    decides (see safety.mass_delete)."""
    keep = []
    for fid in todo:
        if fid in STATE.allow_deletes or fid in STATE.held_deletes:
            keep += [fid] if fid in STATE.allow_deletes else []
            continue
        md = safety.mass_delete(fid, folders[fid])
        if md:
            eid = STATE.folder_entries.get(fid)
            name = (STATE.entries.get(eid) or {}).get("name", eid)
            STATE.held_deletes[fid] = dict(md, entry=eid, name=name, time=time.time())
            core.log(f"[{eid}] {md['before'] - md['now']} of {md['before']} saves are gone from {name} "
                     f"on this device (an emulator reinstalled or its data cleared?). Syncing it is held so "
                     f"they are not deleted on your other devices too: choose in SaveFerry whether to bring "
                     f"them back or delete them everywhere.")
            continue
        keep.append(fid)
    return keep


def _after_window(snaps, folders, before):
    """After a sync window: record each folder's file count (for the delete check) and warn when
    saves arrived while their game is open."""
    for fid in snaps:
        path = folders[fid]
        STATE.allow_deletes.discard(fid)
        try:
            safety.record_count(fid, path)
            eid = STATE.folder_entries.get(fid)
            n = safety.check_arrivals(eid, STATE.entries.get(eid) or {"name": eid}, path, before.get(fid) or {},
                                      safety.file_map(path), STATE.local_change.get(fid), core.log)
            if n:
                STATE.notices = [x for x in STATE.notices if x["entry"] != eid][-9:] + [n]
        except OSError as ex:
            core.log(f"[{fid}] could not check what arrived: {ex}")


def _save_units(eid, root):
    """Folders that each hold one game's save made of several files (from the library), so a
    conflict inside one is settled for the whole save."""
    out = set()
    for g in STATE.library.get("games") or []:
        for c in g.get("copies") or []:
            if c.get("entry") != eid:
                continue
            for rel in c.get("files") or []:
                if os.path.isdir(os.path.join(root, rel)):
                    out.add(rel.replace("\\", "/"))
    return out


def _run_links():
    STATE.next_links = time.time() + 60
    if time.time() >= STATE.next_prune:
        STATE.next_prune = time.time() + 86400
        try:
            n = safety.prune(int(st.load().get("archive_days") or safety.ARCHIVE_DAYS))
            if n:
                core.log(f"Removed {n} archived copies older than "
                         f"{st.load().get('archive_days') or safety.ARCHIVE_DAYS} days (the latest few are always kept)")
        except OSError:
            pass
    try:
        links.ensure_auto(STATE.entries, STATE.entry_paths, core.log)
        links.ensure_alternates(STATE.entries, STATE.entry_paths, STATE.alt_paths, core.log)
        links.ensure_accounts(STATE.entries, STATE.entry_paths, st.load().get("device_name") or "this device",
                              core.log)
        STATE.links_deferred = links.run({**STATE.entry_paths, **STATE.alt_paths}, core.log)
        # Conflicts are settled within a minute (newest wins, the other copy archived), so a
        # conflict copy never lingers, and the catalog's shared lists are merged.
        if st.load().get("auto_resolve_conflicts", True):
            conflicts.resolve("_catalog", "SaveFerry catalog", catalog.catalog_dir(), core.log)
            for eid, path in STATE.entry_paths.items():
                conflicts.resolve(eid, (STATE.entries.get(eid) or {}).get("name", eid), path, core.log,
                                  units=_save_units(eid, path))
    except OSError as ex:
        core.log(f"[link] could not update linked saves: {ex}")


def _build_library():
    """Rebuild the game library in the background (reads ROM folders, may download
    title lists and covers)."""
    if STATE.library["running"]:
        return
    STATE.library["running"] = True

    def work():
        try:
            s = st.load()
            meta.STEAMGRIDDB_KEY = s.get("steamgriddb_key") or ""
            ewp = [(STATE.entries[i], p) for i, p in STATE.entry_paths.items() if i in STATE.entries]
            device = s.get("device_name") or "this device"
            games = meta.build(ewp, s.get("rom_folders") or [], device)
            links.from_library(games, device, STATE.entries, STATE.entry_paths, core.log)
            lk = links.load()
            for g in games:
                g["linked"] = [x for x in lk if x.get("game") == g["key"] or
                               {(m["entry"], m["rel"]) for m in x["members"]} &
                               {(c.get("entry"), f.replace("\\", "/")) for c in g["copies"]
                                for f in (c.get("files") or [])}]
            STATE.library.update(games=games, time=time.time(), error=None)
        except Exception as ex:                      # never let metadata break syncing
            traceback.print_exc()
            STATE.library["error"] = str(ex)
        finally:
            STATE.library["running"] = False

    threading.Thread(target=work, daemon=True).start()


def _apply(ids):
    s = st.load()
    p = core.build_plan(s)
    out = core.apply_plan(p, set(ids) if ids else None)
    failed = {k: v for k, v in out.items() if v != "done"}
    core.log(f"Finished: {len(out) - len(failed)} done" + (f", {len(failed)} failed" if failed else ""))
    STATE.summary = _summarize(core.build_plan(s))
    return out


def _listen_server():
    """Instant collecting: the server's folders are never paused, so the server hears the moment
    any device uploads a save. When the server has something this device lacks, the folder goes
    on the collect list and the drive thread opens a window for it straight away."""
    since, my_id, started = 0, None, None
    while True:
        try:
            local, server, _s = core.connect()
            if not server:
                time.sleep(60)
                continue
            my_id = my_id or local.my_id()
            st_ = server._req("GET", "/rest/system/status").get("startTime")
            if st_ != started:                    # the server restarted: its events count from 1 again
                started, since = st_, 0
            drive.make_safe(server, set(STATE.folder_entries) | {cleanup.CATALOG_ID})
            drive.make_safe(local, {cleanup.CATALOG_ID})
            for ev in server.events(since, ("LocalIndexUpdated", "RemoteIndexUpdated"), timeout=60):
                since = max(since, ev.get("id", 0))
                fid = (ev.get("data") or {}).get("folder")
                if not fid or fid not in STATE.folder_entries or fid == cleanup.CATALOG_ID:
                    continue
                c = server.completion(fid, my_id) or {}
                # The server holds a save we lack - or cannot tell, because our folder is paused
                # between windows (then it reports 100%): collect either way.
                if c.get("completion", 100) < 100 or c.get("remoteState", "valid") != "valid":
                    STATE.collect_now.add(fid)
        except Exception:                                    # server offline: the timer covers it
            since = 0
            time.sleep(30)


def _server_has_given_us_all(fid):
    """The server's view: this device holds every save the server has for the folder (and the
    server sees the folder open). True when there is no server to ask."""
    local, server, _s = core.connect()
    if not server:
        return True
    c = server.completion(fid, local.my_id()) or {}
    return c.get("remoteState", "valid") == "valid" and c.get("completion", 100) >= 100


def _drive():
    """SaveFerry decides when saves move (see drive.py). It opens a sync window when a save here
    has finished changing, the moment the server holds a save from another device, and every
    15 minutes as a safety check. Conversions run while the folders are paused."""
    last = {}                                     # folder -> its files when its last window closed
    next_check = 0.0
    while True:
        time.sleep(3)
        try:
            s = st.load()
            folders = {fid: STATE.entry_paths[eid] for fid, eid in STATE.folder_entries.items()
                       if eid in STATE.entry_paths and fid != cleanup.CATALOG_ID}
            if not folders or STATE.job["running"]:
                continue
            local = core.connect()[0]
            if not s.get("gamesync_drives_sync", True):
                for fid in folders:
                    drive.release(local, fid)
                continue
            held = {fid: drive.take_control(local, fid) for fid in folders}
            driven = [fid for fid, f in held.items() if f]
            STATE.drive["folders"] = {fid: {"driven": bool(f), "paused": bool(f and f.get("paused")),
                                            "watcher": bool(f and f.get("fsWatcherEnabled")),
                                            "rescan_s": f.get("rescanIntervalS") if f else None}
                                      for fid, f in held.items()}
            cur = {fid: drive.signature(folders[fid]) for fid in driven}
            changed = [fid for fid in driven if cur[fid] != last.get(fid)]
            waiting = [fid for fid in driven if fid in STATE.collect_now]
            check = time.time() >= next_check
            if not changed and not waiting and not check:
                if STATE.links_deferred:          # folders are paused now: finish that copy
                    _run_links()
                continue
            if changed:
                time.sleep(drive.QUIET_S)
                if any(drive.signature(folders[fid]) != cur[fid] for fid in changed):
                    continue                      # a game is still writing: wait for it
                for fid in changed:
                    if fid in last:               # not the first look after starting
                        STATE.local_change[fid] = time.time()
            STATE.collect_now.difference_update(waiting)
            STATE.window_open = True
            try:
                _run_links()                      # convert first, while nothing can move
                first = driven if check else sorted(set(changed) | set(waiting))
                for todo in (first, None):
                    if todo is None:              # what the converters wrote after collecting
                        todo = [fid for fid in driven if drive.signature(folders[fid]) != last.get(fid)]
                    todo = _hold_mass_deletes(todo, folders)
                    if not todo:
                        break
                    before = {fid: safety.file_map(folders[fid]) for fid in todo}
                    snaps = drive.window(local, todo, core.log,
                                         sig=lambda fid: drive.signature(folders[fid]),
                                         server_done=_server_has_given_us_all)
                    _after_window(snaps, folders, before)
                    STATE.drive["last_window"] = time.time()
                    # A folder whose devices were not all reachable keeps its old snapshot,
                    # so it is tried again.
                    last.update(snaps)
                    _run_links()                  # convert what just arrived, still paused
                if check:
                    next_check = time.time() + max(60, int(s.get("sync_check_s", 900)))
            finally:
                STATE.window_open = False
        except Exception:                         # Syncthing restarting or offline: try again
            traceback.print_exc()
            time.sleep(15)


def _hub_loop():
    """This machine is the hub: keep its Syncthing running with safe settings for every save
    folder, and answer devices on the home network (hub.py). It has no games of its own."""
    plays = bundled.plays_here(st.load())
    while True:
        try:
            s = st.load()
            hst = core.connect_hub(s)
            hub.serve(core.log)
            drive.make_safe(hst, {f["id"] for f in hst.folders()})
            hub.prune(hst, core.log)
            if plays:
                _join_own_hub(s)              # this computer's games: a device of its own hub
            else:
                STATE.error = None
                STATE.summary = {"connected": True, "entries": [], "global": [], "hub": True,
                                 "local_url": hst.url, "storage_root": s["hub"].get("storage_root")}
        except Exception as ex:
            if not plays:
                STATE.error = str(ex)
            traceback.print_exc()
        time.sleep(30)


def _join_own_hub(s):
    """On a hub that also plays games: this computer's own Syncthing joins its hub as an
    approved device straight away (no queue: it is the same computer)."""
    srv = s.get("server") or {}
    hid = hub.load()["hub_id"]
    if srv.get("hub") == hid and srv.get("url", "").startswith("https://127.0.0.1:"):
        return
    my_id = core.connect(s)[0].my_id()
    key = hub.add_member(s.get("device_name") or "this computer", my_id, "127.0.0.1", by="the hub itself")
    srv.update(url=f"https://127.0.0.1:{hub.JOIN_PORT}", api_key=key, hub=hid,
               hub_name=hub.info(s)["name"], storage_root=s["hub"].get("storage_root", ""))
    st.update(server=srv)
    STATE.next_scan = 0
    core.log("[hub] This computer's games now sync through its own hub")


def _find_hub():
    """A device with no server: look for a hub on the home network and ask to join it (it then
    waits for approval). Checks a waiting request instead, when there is one."""
    last_look = 0.0
    while True:
        time.sleep(10)
        try:
            s = st.load()
            if s.get("hub", {}).get("enabled"):
                return
            if hub.join_state():
                if hub.poll_join(core.log) == "approved":
                    STATE.next_scan = 0
                continue
            if (s["server"].get("url") and s["server"].get("api_key")) or not s.get("hub_auto_join", True):
                continue
            if time.time() - last_look < 60:
                continue
            last_look = time.time()
            hubs = hub.find_hubs()
            STATE.hubs_found = hubs
            if len(hubs) == 1:                    # one hub at home: ask it (the user approves)
                try:
                    my_id = core.connect(s)[0].my_id()
                except Exception:
                    my_id = ""
                h = hubs[0]
                hub.start_join(h["host"], h["port"], s.get("device_name"), my_id)
                core.log(f"[hub] Found the hub {h['name']} ({h['host']}) and asked to join; "
                         "approve this device on the hub or in SaveFerry on a device that already joined")
        except Exception as ex:
            core.log(f"[hub] {ex}")
            time.sleep(50)


def _loop():
    s = st.load()
    if s.get("hub", {}).get("enabled"):
        if not bundled.plays_here(s):
            return _hub_loop()
        threading.Thread(target=_hub_loop, daemon=True).start()   # and this computer's games below
    threading.Thread(target=_find_hub, daemon=True).start()
    threading.Thread(target=_drive, daemon=True).start()
    threading.Thread(target=_listen_server, daemon=True).start()
    while True:
        try:
            s = st.load()
            driving = s.get("gamesync_drives_sync", True)
            if not driving and time.time() >= STATE.next_links and STATE.entry_paths and                     not STATE.job["running"]:
                _run_links()                      # (when SaveFerry drives, the drive thread does this)
            if time.time() >= STATE.next_scan and not STATE.job["running"] and not STATE.window_open:
                STATE.next_scan = time.time() + max(60, int(s.get("interval_s", 300)))
                _start_job("scan", lambda: _scan(auto_apply=bool(s.get("auto_apply"))))
        except Exception:
            traceback.print_exc()
        time.sleep(3)


def _run_suggestions():
    if STATE.suggestions["running"]:
        return

    def work():
        STATE.suggestions["running"] = True
        try:
            managed = [e["path"] for e in (STATE.summary or {}).get("entries", []) if e.get("path")]
            items = suggest.suggestions(managed, st.load().get("dismissed", []))
            STATE.suggestions.update(items=items, time=time.time())
        finally:
            STATE.suggestions["running"] = False

    threading.Thread(target=work, daemon=True).start()


# --------------------------------------------------------------------------- windows helpers

def _launcher(args):
    """(target, arguments) for a shortcut that starts this copy of SaveFerry."""
    if FROZEN:
        return sys.executable, args
    return _pythonw(), f"-m gamesync {args}"


def _pythonw():
    d = os.path.dirname(sys.executable)
    w = os.path.join(d, "pythonw.exe")
    return w if os.path.exists(w) else sys.executable


def _shortcut(lnk, args, desc):
    q = lambda v: str(v).replace("'", "''")
    target, arguments = _launcher(args)
    workdir = os.path.dirname(sys.executable) if FROZEN else PROJECT_DIR
    ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{q(lnk)}');"
          f"$s.TargetPath='{q(target)}';$s.Arguments='{q(arguments)}';"
          f"$s.WorkingDirectory='{q(workdir)}';$s.Description='{q(desc)}';$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, timeout=30,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _autostart_on():
    if paths.os_name() == "linux":
        try:
            return autostart.linux_enabled()
        except Exception:                             # noqa: BLE001
            return False
    return os.path.exists(_startup_lnk())


def _update_info():
    """The update notice's data; the release check runs in the background, a few times a day."""
    if STATE.update is None or time.time() - STATE.update.get("t", 0) > 6 * 3600:
        STATE.update = dict(STATE.update or {}, t=time.time())

        def work():
            try:
                STATE.update = dict(selfupdate.check(VERSION), t=time.time())
            except Exception:                         # noqa: BLE001 - offline: no notice
                pass
        threading.Thread(target=work, daemon=True).start()
    return {k: v for k, v in (STATE.update or {}).items() if k != "t"}


def _startup_lnk():
    return os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu",
                        "Programs", "Startup", "SaveFerry.lnk")


def _startmenu_lnk():
    return os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu",
                        "Programs", "SaveFerry.lnk")


def _rename_shortcuts():
    """Shortcuts made under the app's earlier name start this copy under the new one instead."""
    for new, args, desc in ((_startup_lnk(), "run --no-window", "SaveFerry background sync"),
                            (_startmenu_lnk(), "run", "SaveFerry")):
        old = os.path.join(os.path.dirname(new), paths.OLD_APP_NAME + ".lnk")
        if os.path.exists(old):
            try:
                _shortcut(new, args, desc)
                os.remove(old)
            except (OSError, subprocess.SubprocessError) as ex:
                core.log(f"Could not rename the shortcut {old}: {ex}")


def _pick_folder(initial=None):
    if paths.os_name() == "android":
        raise ValueError("Type or paste the folder path on Android.")
    with STATE.dialog_lock:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        p = filedialog.askdirectory(parent=root, mustexist=True,
                                    initialdir=initial if initial and os.path.isdir(initial)
                                    else os.path.expanduser("~"),
                                    title="Choose the folder where the game keeps its saves")
        root.destroy()
        return os.path.normpath(p) if p else None


def open_window(port):
    url = f"http://127.0.0.1:{port}/"
    if paths.os_name() == "android":
        return                                  # the Android app shows its own window
    if paths.os_name() == "windows":
        cands = [os.path.join(os.environ.get(v, ""), "Microsoft", "Edge", "Application", "msedge.exe")
                 for v in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
        cands += [os.path.join(os.environ.get(v, ""), "Google", "Chrome", "Application", "chrome.exe")
                  for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
        for exe in cands:
            if os.path.isfile(exe):
                profile = os.path.join(paths.data_dir(), "window")
                subprocess.Popen([exe, f"--app={url}", "--window-size=1280,860",
                                  f"--user-data-dir={profile}", "--no-first-run",
                                  "--disable-features=Translate"])
                return
    webbrowser.open(url)


# --------------------------------------------------------------------------- http

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "SaveFerry"

    def log_message(self, *a):
        pass

    # helpers
    def _host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _json(self, obj, code=200):
        body = json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        if not self._host_ok():
            return self._json({"error": "forbidden"}, 403)
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            with open(os.path.join(UI_DIR, "index.html"), "rb") as fh:
                body = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/cover":
            return self._cover()
        if path == "/api/hub-export":
            return self._hub_export()
        routes = {"/api/ping": lambda: {"app": "gamesync", "version": VERSION},
                  "/api/library": lambda: STATE.library,
                  "/api/state": self.api_state,
                  "/api/suggestions": lambda: STATE.suggestions,
                  "/api/log": self.api_log}
        fn = routes.get(path)
        if not fn:
            return self._json({"error": "not found"}, 404)
        try:
            self._json(fn())
        except Exception as ex:
            traceback.print_exc()
            self._json({"error": str(ex)}, 500)

    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-GameSync") != "1":
            return self._json({"error": "forbidden"}, 403)
        path = self.path.split("?")[0]
        routes = {
            "/api/scan": self.api_scan, "/api/apply": self.api_apply, "/api/skip": self.api_skip,
            "/api/settings": self.api_settings, "/api/test-server": self.api_test_server,
            "/api/pick-folder": self.api_pick_folder, "/api/rule": self.api_rule,
            "/api/entry": self.api_entry, "/api/entry/delete": self.api_entry_delete,
            "/api/suggestions": self.api_suggestions, "/api/dismiss": self.api_dismiss,
            "/api/open": self.api_open, "/api/conflicts/restore": self.api_restore,
                  "/api/conflicts/clear": self.api_conflicts_clear,
            "/api/autostart": self.api_autostart, "/api/startmenu": self.api_startmenu,
            "/api/library/refresh": self.api_library_refresh, "/api/meta/search": self.api_meta_search,
            "/api/meta/fix": self.api_meta_fix, "/api/meta/reset": self.api_meta_reset,
            "/api/link": self.api_link, "/api/unlink": self.api_unlink,
            "/api/hub": self.api_hub,
            "/api/update": self.api_update, "/api/restart": self.api_restart,
            "/api/notice/dismiss": self.api_notice_dismiss, "/api/deletes": self.api_deletes,
            "/api/history": self.api_history, "/api/history/restore": self.api_history_restore,
        }
        fn = routes.get(path)
        if not fn:
            return self._json({"error": "not found"}, 404)
        try:
            self._json(fn(self._body()))
        except (ValueError, SyncthingError, OSError) as ex:
            self._json({"error": str(ex)}, 400)
        except Exception as ex:
            traceback.print_exc()
            self._json({"error": str(ex)}, 500)

    # --- GET
    def api_state(self):
        s = st.load()
        hist = conflicts.load_history()
        return {
            "version": VERSION, "os": paths.os_name(), "device": s.get("device_name"),
            "server_configured": bool(s["server"].get("url") and s["server"].get("api_key")),
            "error": STATE.error, "summary": STATE.summary,
            "job": {k: (v[-200:] if k == "lines" else v) for k, v in STATE.job.items()},
            "settings": st.public(s),
            "autostart": _autostart_on(),
            "autostart_supported": autostart.supported(),
            "notices": STATE.notices, "held_deletes": STATE.held_deletes, "update": _update_info(),
            "startmenu": os.path.exists(_startmenu_lnk()),
            "conflicts": [dict(r, index=i) for i, r in enumerate(hist)][-60:][::-1],
            "next_scan": STATE.next_scan, "data_dir": paths.data_dir(), "drive": STATE.drive,
            "syncthing": {"mode": s.get("syncthing_mode", "auto"),
                          "uses": s.get("syncthing_mode") if s.get("syncthing_mode") in ("builtin", "existing")
                          else s.get("syncthing_resolved"),
                          "builtin_running": bundled.is_up(), "builtin_version": bundled.VERSION,
                          "builtin_available": bool(bundled.binary())},
            "hub": self._hub_state(s),
            "bootstrap": STATE.bootstrap, "waiting": STATE.waiting,
            "local_missing": bool(STATE.error and "No running Syncthing" in STATE.error),
        }

    def _hub_state(self, s):
        if s.get("hub", {}).get("enabled"):
            return dict(hub.public_state(), role="hub", storage_root=s["hub"].get("storage_root"))
        srv = s.get("server") or {}
        return {"role": "device", "joined": srv.get("hub_name") if srv.get("hub") else None,
                "join": hub.join_state(), "found": STATE.hubs_found}

    def api_hub(self, b):
        """Hub actions. On the hub they act directly; on an approved device they go to the hub."""
        s = st.load()
        act = b.get("action")
        if act == "find":
            STATE.hubs_found = hub.find_hubs()
            return {"found": STATE.hubs_found}
        if act == "join":
            my_id = ""
            try:
                my_id = core.connect(s)[0].my_id()
            except Exception:
                pass
            return {"join": hub.start_join(b["host"].strip(), b.get("port"), s.get("device_name"), my_id)}
        if act == "cancel":
            hub.cancel_join()
            return {"ok": True}
        if act == "setup":                        # become the hub (Windows/Linux)
            if paths.os_name() == "android":
                raise ValueError("an Android device cannot be the hub")
            root = (b.get("storage_root") or "").strip()
            if b.get("enabled", True) and not (root and os.path.isdir(root)):
                raise ValueError("choose an existing folder for the hub to keep saves in")
            st.update(hub=dict(s.get("hub") or {}, enabled=bool(b.get("enabled", True)), storage_root=root,
                               play_here=bool(b.get("play_here", True))),
                      syncthing_mode="builtin")
            return {"ok": True, "restart": True}
        if act == "stats":                        # the Hub view: live numbers and activity
            if s.get("hub", {}).get("enabled"):
                from . import hubstats
                return dict(hubstats.snapshot(), queue=hub.public_state()["queue"])
            r = hub.member_call(s, "/hub/stats")
            srv = s.get("server") or {}
            if r.get("name") and r["name"] != srv.get("hub_name"):
                st.update(server=dict(srv, hub_name=r["name"]))     # the hub was renamed
            return r
        names = {"approve": "/hub/approve", "deny": "/hub/deny", "open": "/hub/open",
                 "remove": "/hub/remove", "queue": None}
        if act not in names:
            raise ValueError("unknown hub action")
        if s.get("hub", {}).get("enabled"):
            if act == "approve":
                core.log(f"[hub] Approved {hub.approve(b['id'], by=s.get('device_name') or 'the hub')}")
            elif act == "deny":
                core.log(f"[hub] Turned down {hub.deny(b['id'])}")
            elif act == "open":
                hub.open_for(b.get("minutes", 10))
                core.log(f"[hub] Joining open for {b.get('minutes', 10)} minutes")
            elif act == "remove":
                hub.remove_member(b["id"])
            return hub.public_state()
        if act == "queue":
            return hub.member_call(s, "/hub/queue")
        return hub.member_call(s, names[act], {k: v for k, v in b.items() if k != "action"})

    def _hub_export(self):
        """A zip of every save the hub keeps: made here on the hub, fetched from the hub elsewhere."""
        s = st.load()
        srv = s.get("server") or {}
        upstream = None
        if not s.get("hub", {}).get("enabled"):
            if not srv.get("hub"):
                return self._json({"error": "this device is not connected to a hub"}, 400)
            import urllib.parse as up
            u = up.urlsplit(srv["url"])
            req = urllib.request.Request(f"https://{u.hostname}:{u.port or hub.JOIN_PORT}/hub/export",
                                         headers={"X-API-Key": srv["api_key"]})
            try:
                upstream = urllib.request.urlopen(req, timeout=60, context=hub._client_ctx())
            except (urllib.error.URLError, OSError) as ex:
                return self._json({"error": f"can't reach the hub: {ex}"}, 502)
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f'attachment; filename="{hub.export_name()}"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            if upstream is None:
                core.log(f"[hub] Exported {hub.export_zip(self.wfile)} save files")
            else:
                with upstream:
                    while True:
                        chunk = upstream.read(1 << 16)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
        except OSError:
            pass                                       # cancelled, or the hub went away mid-way
        self.close_connection = True

    def _cover(self):
        import urllib.parse as up
        url = up.parse_qs(up.urlparse(self.path).query).get("u", [""])[0]
        data, ctype = meta.cover_bytes(url)
        if not data:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "max-age=604800")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def api_log(self):
        try:
            with open(core.LOG_FILE, encoding="utf-8", errors="replace") as fh:
                return {"lines": fh.read().splitlines()[-400:]}
        except OSError:
            return {"lines": []}

    # --- POST
    def api_library_refresh(self, b):
        _build_library()
        return {"started": True}

    def api_meta_search(self, b):
        return {"results": meta.search(b.get("q"), b.get("system") or None, STATE.library.get("games") or [])}

    def api_meta_fix(self, b):
        keys = [k for k in b.get("keys") or [] if k]
        if not keys:
            raise ValueError("Nothing to fix.")
        fix = {k: b[k] for k in ("title", "system", "cover", "hidden") if b.get(k) not in (None, "")}
        if b.get("id"):
            fix["ids"] = meta.ids_for(b.get("system"), b["id"].strip())
        meta.save_override(keys, fix)
        core.log(f"Library: fixed the match for {fix.get('title') or 'a game'}; it syncs to your other devices")
        _build_library()
        return {"ok": True}

    def api_meta_reset(self, b):
        meta.save_override([k for k in b.get("keys") or [] if k], None)
        _build_library()
        return {"ok": True}

    def api_link(self, b):
        lk = links.add(b.get("title") or "Linked save", b["members"], b.get("game"))
        core.log(f"[link] Linked {lk['title']}: " + ", ".join(m["entry"] for m in lk["members"]))
        _run_links()
        _build_library()
        return {"ok": True, "link": lk}

    def api_unlink(self, b):
        links.remove(b["id"])
        core.log("[link] Link removed; each app keeps its own copy from now on")
        _build_library()
        return {"ok": True}

    def api_scan(self, b):
        ok = _start_job("scan", lambda: _scan(auto_apply=False))
        return {"started": ok}

    def api_apply(self, b):
        ids = b.get("ids") or None
        ok = _start_job("apply", lambda: _apply(ids))
        return {"started": ok}

    def api_skip(self, b):
        s = st.load()
        skip = set(s.get("skip", []))
        (skip.add if b.get("skip") else skip.discard)(b["id"])
        s["skip"] = sorted(skip)
        st.save(s)
        _start_job("scan", lambda: _scan(False))
        return {"ok": True}

    def api_settings(self, b):
        s = st.load()
        for k in ("device_name", "auto_apply", "auto_resolve_conflicts", "share_server"):
            if k in b:
                s[k] = b[k]
        if "local_url" in b:
            s.setdefault("local", {})["url"] = b["local_url"].strip().rstrip("/")
        if b.get("local_key"):
            s.setdefault("local", {})["api_key"] = b["local_key"].strip()
        if b.get("syncthing_mode") in ("auto", "builtin", "existing") and                 b["syncthing_mode"] != s.get("syncthing_mode", "auto"):
            s["syncthing_mode"] = b["syncthing_mode"]
            s.pop("syncthing_resolved", None)        # choose again with the new setting
            if b["syncthing_mode"] == "existing":
                bundled.stop()                       # never two Syncthings managing one device
        if "interval_min" in b:
            s["interval_s"] = max(1, int(b["interval_min"])) * 60
        if "library_roots" in b:
            s["library_roots"] = [r for r in b["library_roots"] if r]
        if b.get("steamgriddb_key") is not None and "steamgriddb_key" in b:
            s["steamgriddb_key"] = b["steamgriddb_key"].strip()
            meta.STEAMGRIDDB_KEY = s["steamgriddb_key"]
            _build_library()
        if "rom_folders" in b:
            s["rom_folders"] = [r for r in b["rom_folders"] if r]
            _build_library()
        if "server_url" in b:
            s["server"]["url"] = b["server_url"].strip().rstrip("/")
        if b.get("server_key"):
            s["server"]["api_key"] = b["server_key"].strip()
        st.save(s)
        STATE.next_scan = 0
        return {"ok": True}

    def api_test_server(self, b):
        s = st.load()
        saved = s.get("local", {}) if b.get("which") == "local" else s["server"]
        url = (b.get("url") or saved.get("url") or "").strip().rstrip("/")
        key = (b.get("key") or saved.get("api_key") or "").strip()
        if not url or not key:
            return {"ok": False, "error": "Enter the address and the API key."}
        tried = [url] if url.startswith("http") else [f"https://{url}", f"http://{url}"]
        last = None
        for u in tried:
            if ":" not in u.split("//", 1)[1]:
                u = u + ":8384"
            try:
                srv = Syncthing(u, key, name="server")
                v = srv.version()
                n = len(srv.folders())
                return {"ok": True, "url": u, "version": v, "folders": n}
            except SyncthingError as ex:
                last = str(ex)
        return {"ok": False, "error": last}

    def api_pick_folder(self, b):
        return {"path": _pick_folder(b.get("initial"))}

    def api_rule(self, b):
        p = os.path.normpath(b["path"])
        if not os.path.isdir(p):
            raise ValueError("That folder does not exist on this device.")
        r = suggest.rule_for(p)
        r["id"] = suggest.unique_id(r["name"])
        try:
            files = os.listdir(p)
        except OSError:
            files = []
        r["files"] = len(files)
        r["sample"] = files[:8]
        return r

    def api_entry(self, b):
        e = b["entry"]
        if not e.get("id"):
            e["id"] = suggest.unique_id(e.get("name", ""))
        saved = catalog.save_entry(e)
        core.log(f"Catalog: saved '{saved['name']}' ({saved['id']}); it will sync to your other devices")
        STATE.next_scan = 0
        return {"ok": True, "entry": saved}

    def api_entry_delete(self, b):
        eid = catalog.slug(b["id"])
        f = os.path.join(catalog.catalog_dir(), eid + ".json")
        builtin_ids = {e["id"] for e in catalog.load_builtin()[0]}
        if eid in builtin_ids:
            catalog._write_json(f, {"id": eid, "deleted": True})
        elif os.path.exists(f):
            os.remove(f)
        core.log(f"Catalog: removed {eid} (its saves and NAS folder are not touched)")
        STATE.next_scan = 0
        return {"ok": True}

    def api_suggestions(self, b):
        _run_suggestions()
        return {"started": True}

    def api_dismiss(self, b):
        s = st.load()
        s.setdefault("dismissed", [])
        if b.get("path") and b["path"] not in s["dismissed"]:
            s["dismissed"].append(b["path"])
        st.save(s)
        items = STATE.suggestions.get("items") or []
        STATE.suggestions["items"] = [i for i in items if i["path"] != b.get("path")]
        return {"ok": True}

    def api_open(self, b):
        p = b.get("path")
        if not p or not os.path.exists(p):
            raise ValueError("That folder does not exist on this device.")
        if paths.os_name() == "windows":
            os.startfile(p)
        elif paths.os_name() == "android":
            raise ValueError(f"Open it in a file manager: {p}")
        else:
            subprocess.Popen(["xdg-open", p])
        return {"ok": True}

    def api_conflicts_clear(self, b):
        n, deleted = conflicts.clear()
        core.log(f"Cleared {n} conflicts from the list ({deleted} merged settings copies deleted; "
                 "archived game saves are kept)")
        return {"ok": True, "cleared": n, "deleted": deleted}

    def api_restore(self, b):
        target = conflicts.restore(b.get("id") if b.get("id") is not None else int(b["index"]))
        core.log(f"Restored an archived copy to {target}")
        return {"ok": True, "path": target}

    def api_autostart(self, b):
        if paths.os_name() == "linux":
            return {"ok": True, "enabled": autostart.linux_set(bool(b.get("enabled")))}
        if paths.os_name() != "windows":
            raise ValueError("starting automatically is set by the Android app itself")
        lnk = _startup_lnk()
        if b.get("enabled"):
            _shortcut(lnk, "run --no-window", "SaveFerry background sync")
        elif os.path.exists(lnk):
            os.remove(lnk)
        return {"ok": True, "enabled": os.path.exists(lnk)}

    def api_update(self, b):
        """{"version": "0.3.64"}: download that SaveFerry and restart into it (Windows app)."""
        selfupdate.update(str(b.get("version") or "").strip(), core.log)
        return {"started": True}

    def api_notice_dismiss(self, b):
        STATE.notices = [n for n in STATE.notices if n["id"] != b.get("id")]
        return {"ok": True}

    def api_deletes(self, b):
        """A folder lost most of its saves here: "restore" fetches them back from the other
        devices, "allow" lets the deletions sync everywhere (they stay in the hub's history)."""
        fid, action = b.get("folder"), b.get("action")
        held = STATE.held_deletes.get(fid)
        if not held:
            raise ValueError("nothing is held for that folder")
        if action == "allow":
            STATE.allow_deletes.add(fid)
            STATE.held_deletes.pop(fid, None)
            STATE.collect_now.add(fid)
            core.log(f"[{held['entry']}] Deleting those saves on every device, as asked (the hub keeps "
                     f"older copies in History)")
            return {"ok": True}
        if action != "restore":
            raise ValueError("choose restore or allow")
        held["restoring"] = True

        def work():
            try:
                safety.bring_back(core.connect()[0], fid, core.log)
                STATE.held_deletes.pop(fid, None)
                safety.record_count(fid, STATE.entry_paths.get(held["entry"]) or "")
            except Exception as ex:                   # noqa: BLE001 - shown in the app
                held["restoring"] = False
                held["error"] = str(ex)
                core.log(f"[{held['entry']}] Could not bring the saves back: {ex}")
        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    def _fid_for(self, eid):
        return next((f for f, e in STATE.folder_entries.items() if e == eid), None)

    def api_history(self, b):
        """Every older copy of a game folder's saves: on this device and, through the hub, kept
        by the hub."""
        eid = b.get("entry")
        root = STATE.entry_paths.get(eid)
        if not root:
            raise ValueError("that game or system has no save folder on this device")
        points = safety.public(safety.history(eid, root))
        hub_error = None
        s = st.load()
        fid = self._fid_for(eid)
        if fid and (s.get("server") or {}).get("hub"):
            try:
                r = hub.member_call(s, f"/hub/versions?folder={urllib.parse.quote(fid)}", timeout=20)
                points += [dict(p, id="hub|" + p["id"]) for p in r.get("points") or []]
            except Exception as ex:                   # noqa: BLE001 - the local list still shows
                hub_error = str(ex)
        return {"points": sorted(points, key=lambda p: -p["time"]), "hub_error": hub_error}

    def api_history_restore(self, b):
        eid, pid = b.get("entry"), str(b.get("id") or "")
        root = STATE.entry_paths.get(eid)
        fid = self._fid_for(eid)
        if not root:
            raise ValueError("that game or system has no save folder on this device")
        if pid.startswith("hub|"):
            r = hub.member_call(st.load(), "/hub/restore", {"folder": fid, "id": pid[4:]}, timeout=60)
            if fid:
                STATE.collect_now.add(fid)            # fetch it straight away
            core.log(f"[{eid}] The hub put back {r.get('restored', 0)} older file(s); they arrive here next")
            return {"ok": True, "restored": r.get("restored", 0), "from": "hub"}
        point = next((p for p in safety.history(eid, root) if p["id"] == pid), None)
        if not point:
            raise ValueError("that copy is no longer kept")
        for _ in range(60):                           # never while a sync window is open
            if not STATE.window_open:
                break
            time.sleep(1)
        n = safety.restore(eid, root, point)
        core.log(f"[{eid}] Put back {n} older file(s) ({point['what']}); they now sync to your other devices")
        return {"ok": True, "restored": n}

    def api_restart(self, b):
        selfupdate.restart(core.log)
        return {"started": True}

    def api_startmenu(self, b):
        _shortcut(_startmenu_lnk(), "run", "SaveFerry")
        return {"ok": True}


def _already_running(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=2) as r:
            return json.loads(r.read()).get("app") == "gamesync"
    except (OSError, ValueError):
        return False


class _Server(http.server.ThreadingHTTPServer):
    """One SaveFerry per device: the port is held exclusively. (Python turns on SO_REUSEADDR,
    which on Windows lets a second copy bind the same port; two copies started a second apart
    then both ran.)"""
    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def main(open_window_now=True):
    s = st.load()
    port = int(s.get("ui_port", 8765))
    if _already_running(port):
        if open_window_now:
            open_window(port)
        return
    try:
        srv = _Server(("127.0.0.1", port), Handler)  # taken first: a copy started alongside stops here
    except OSError:
        if open_window_now:
            open_window(port)
        return
    import atexit
    atexit.register(bundled.stop_all)                # the built-in Syncthing(s) end with us
    threading.Thread(target=_loop, daemon=True).start()
    core.log(f"SaveFerry {VERSION} started on this device ({s.get('device_name')})")
    if paths.os_name() == "windows":
        threading.Thread(target=_rename_shortcuts, daemon=True).start()
    if open_window_now:
        threading.Timer(0.5, open_window, args=(port,)).start()
    srv.serve_forever()
