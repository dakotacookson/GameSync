"""Plan and apply: make this device's Syncthing (and the server's) match the catalog.

Plan  = read-only comparison of detection results against both Syncthing configs.
Apply = carry out the planned actions, with a backup before anything is touched.

Joining rule ("the NAS wins, unless this device has newer saves"):
  1. Back up the local save folder (zip).
  2. Add the folder as receive-only, so the NAS copy arrives first.
  3. For every file that differs from the NAS: keep the local file if it is newer
     than the NAS copy (and not future-dated) or does not exist on the NAS;
     otherwise the NAS version wins.
  4. Revert, put the kept local files back, switch to send-and-receive.
     The kept files then go out to the NAS and every other device.
"""
import datetime as dt
import os
import re
import shutil
import socket
import sys
import time
import zipfile

from . import catalog, detect, paths
from .syncthing import SyncthingError

VERSIONING_DAYS = 365


def _versioning(days=VERSIONING_DAYS):
    return {"type": "staggered",
            "params": {"cleanInterval": "3600", "maxAge": str(days * 86400)},
            "cleanupIntervalS": 3600, "fsPath": "", "fsType": "basic"}


# Files no save folder needs: folder clutter from Windows and macOS, and what other sync tools
# (Nextcloud/ownCloud, Dropbox) left behind. Every synced folder ignores them; (?d) lets Syncthing
# delete them when they are all that keeps a folder from being removed.
JUNK = ["(?d)(?i)desktop.ini", "(?d)(?i)thumbs.db", "(?d).DS_Store", "(?d)._*", "(?d).sync_*.db*",
        "(?d).nextcloudsync.log", "(?d).owncloudsync.log", "(?d).dropbox", "(?d).dropbox.attr"]


def _ignore_lines(entry):
    return list(entry.get("ignore") or [])


def _without_junk(lines):
    return [ln for ln in (lines or []) if ln not in JUNK]


def with_junk(lines):
    """`lines` with the junk rules in front (kept ahead of a catch-all '*'); None if all there."""
    lines = list(lines or [])
    missing = [ln for ln in JUNK if ln not in lines]
    return (missing + lines) if missing else None


def ensure_junk_ignores(ctx, results, log):
    """Upkeep after a scan: every synced folder, here and on the hub, ignores JUNK. Rules are
    only added, never removed."""
    done = 0
    for r in results:
        fid = r.get("folder_id")
        if not fid or r.get("status") != "ready":
            continue
        for st, who in ((ctx.local, "here"), (ctx.server, "hub")):
            try:
                lines = with_junk(st.get_ignores(fid))
                if lines:
                    st.set_ignores(fid, lines)
                    done += 1
            except (SyncthingError, OSError):
                pass
    if done:
        log(f"Ignoring folder clutter (desktop.ini, Thumbs.db, other sync tools' files) in {done} folder(s)")
    return done


def server_ignores(have, want):
    """The ignore rules a server folder needs: this device's rules added to whatever is there.
    Without them the server lists files no device takes (a game install or config that lives
    next to the saves on the NAS), so devices never count as in step. Rules are only added, never
    removed, since several apps (with their own rules) can share one server folder. Returns None
    when nothing is missing."""
    missing = [ln for ln in want if ln not in have]
    if not missing:
        return None
    # Keep a catch-all '*' last, so rules like '!/default.sav' before it still apply.
    rest = [ln for ln in list(have) + missing if ln != "*"]
    return rest + (["*"] if "*" in have or "*" in want else [])


def _ts():
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def _parse_time(s):
    """Syncthing RFC3339 timestamps (nanoseconds) -> epoch seconds."""
    if not s:
        return 0.0
    s = s.replace("Z", "+00:00")
    if "." in s:
        head, rest = s.split(".", 1)
        frac = "".join(ch for ch in rest if ch.isdigit())
        tz = rest[len(frac):]
        s = f"{head}.{frac[:6]}{tz}"
    try:
        return dt.datetime.fromisoformat(s).timestamp()
    except ValueError:
        return 0.0


class Context:
    """Everything a plan needs, fetched once."""

    def __init__(self, local, server, settings, entries=(), families=()):
        self.local, self.server, self.settings = local, server, settings
        self.local_id = local.my_id()
        self.server_id = server.my_id() if server else None
        self.local_folders = {f["id"]: f for f in local.folders()}
        self.server_folders = {f["id"]: f for f in server.folders()} if server else {}
        self.local_devices = {d["deviceID"]: d for d in local.devices()}
        self.server_devices = {d["deviceID"]: d for d in server.devices()} if server else {}
        roots = detect.default_library_roots() + [(r, 4) for r in settings.get("library_roots", [])
                                                  if os.path.isdir(r)]
        self.exe_index = detect.ExeIndex(roots, wanted=detect.wanted_names(entries, families))
        self.storage_root = _storage_root(settings.get("server", {}).get("storage_root"),
                                          self.server_folders, server,
                                          from_hub=bool(settings.get("server", {}).get("hub")))
        self.skip = set(settings.get("skip", []))
        skew = server.clock_skew() if server else None
        # Small differences are normal; only correct for a clock that is clearly wrong.
        self.clock_skew = skew if skew is not None and abs(skew) > 120 else 0


def _overlap(old, new):
    """Describe how an existing folder overlaps the new one, or None."""
    o = paths.canonical(old)
    n = paths.canonical(new)
    if o == n:
        return "points at the same saves"
    if n.startswith(o.rstrip("\\/") + os.sep):
        return "contains this save folder"
    if o.startswith(n.rstrip("\\/") + os.sep):
        return "sits inside this save folder"
    return None


def _server_addresses(ctx):
    """A hub is reached at its own address first (it is on the home network), then found by
    Syncthing's discovery like any device."""
    srv = ctx.settings.get("server", {})
    if srv.get("hub"):
        import urllib.parse
        host = urllib.parse.urlsplit(srv.get("url", "")).hostname
        if host:
            return [f"tcp://{host}:22000", "dynamic"]
    return ["dynamic"]


def _storage_root(configured, server_folders, server, from_hub=False):
    """Where new NAS folders go. Uses the setting if it is a real server path, otherwise
    the common parent of the server's existing folders, otherwise its default folder path.
    A SaveFerry hub states its own storage folder (from_hub): used as given, Windows paths too."""
    import posixpath
    if from_hub and configured:
        return configured.rstrip("/\\") or configured
    if configured and configured.startswith("/") and ":" not in configured:
        return configured.rstrip("/") or "/"
    ps = [f.get("path", "") for f in server_folders.values()
          if f.get("path", "").startswith("/") and f.get("id") != catalog.CATALOG_FOLDER_ID]
    if len(ps) >= 2:
        root = posixpath.commonpath(ps)
        if root not in ("", "/"):
            return root
    if server is not None:
        try:
            d = server.default_folder().get("path") or ""
            if d.startswith("/"):
                return d.rstrip("/") or "/"
        except SyncthingError:
            pass
    return "/storage"


def _mixed_layout(ctx, fid, local_path):
    """Detect devices syncing the same folder at different levels: the save folder is
    .../USA/Card A here, but the NAS copy has a USA/Card A/ inside it."""
    if not local_path:
        return None
    parts = [p for p in local_path.replace("\\", "/").rstrip("/").split("/") if p]
    try:
        dirs = ctx.server.browse(fid, levels=3)
    except SyncthingError:
        return None
    lowered = {d.lower() for d in dirs}
    for n in (3, 2, 1):
        if len(parts) > n:
            tail = "/".join(parts[-n:])
            if tail.lower() in lowered and len(parts[-1]) > 2:
                return tail
    return None


def _shared_with(folder, device_id):
    return any(d.get("deviceID") == device_id for d in folder.get("devices", []))


LOCKED_NOTE = ("This app is installed, but Android keeps its saves in its private folder "
               "(Android/data/{pkg}), which other apps cannot open on Android 11 and newer. If the app "
               "has a setting for its data or storage folder, choose one in your normal storage (for "
               "example a folder named after the app) and SaveFerry will find it there. Some handhelds "
               "allow this folder anyway; then it is found without changes.")


def resolve_entries(ctx, entries, families):
    """Detect explicit entries, add family-generated ones, apply household overrides.

    Returns a list of (entry, detection) pairs.
    """
    detected = [(e, detect.detect_entry(e, ctx.exe_index)) for e in entries]
    claimed = [d["path"] for _, d in detected if d["path"]]
    generated = detect.expand_families(families, entries, ctx.exe_index, claimed_paths=claimed)
    detected += [(e, detect.detect_entry(e, ctx.exe_index)) for e in generated]
    # A save folder inside another entry's folder is already synced with it (RetroArch's PSP
    # core keeps PSP/SAVEDATA inside RetroArch/saves): never sync it a second time.
    for i, (e, d) in enumerate(detected):
        outer = next((e2 for e2, d2 in detected if d2.get("path") and d.get("path")
                      and paths.inside(d["path"], d2["path"])), None)
        if outer:
            detected[i] = (e, {"state": "absent", "path": None, "via": None, "alternates": [],
                               "future": [], "inside": outer["name"]})
    # Two entries reaching the same real folder (a shortcut such as EmuDeck's Emulation/saves/*
    # and the real path): only the first syncs it.
    first = {}
    for i, (e, d) in enumerate(detected):
        if not d.get("path"):
            continue
        key = paths.canonical(d["path"])
        if key in first:
            detected[i] = (e, {"state": "absent", "path": None, "via": None, "alternates": [],
                               "future": [], "inside": first[key]})
        else:
            first[key] = e["name"]
    # Apps that store a system's saves in the same layout share one NAS folder (one set of saves).
    # When the main app (e.g. a Switch emulator) is on this device it syncs that folder and the
    # others share with it game by game (links); when it is not, the other app syncs it directly.
    by_id = {e["id"]: (e, d) for e, d in detected}
    for i, (e, d) in enumerate(detected):
        main = (e.get("meta") or {}).get("same_saves_as")
        if not main or main not in by_id or not d.get("path"):
            continue
        me, md = by_id[main]
        if md.get("path"):
            detected[i] = (dict(e, shared_via=me["name"]), d)
        else:
            detected[i] = (dict(e, folder_id=me["folder_id"], server_dir=me["server_dir"],
                                synced_as=main), d)
    site = catalog.load_site()
    overridden = set(site.get("overrides", {}))
    out, used = [], set()
    for e, d in detected:
        applied = catalog.apply_site([e], site)
        if not applied:
            continue                                   # disabled for this household
        e = applied[0]
        if e.get("synced_as"):                       # takes the main app's (overridden) folder
            main = catalog.apply_site([dict(e, id=e["synced_as"])], site)
            if main:
                e = dict(e, folder_id=main[0]["folder_id"], server_dir=main[0]["server_dir"])
        if e["id"] not in overridden and d["path"] and not e.get("synced_as"):
            adopted = _adopt(ctx, e, d, used)
            if adopted:
                e = dict(e, folder_id=adopted["id"], server_dir=adopted["server_dir"],
                         adopted_from=adopted["why"])
        used.add(e["folder_id"])
        out.append((e, d))
    return out


def _norm_label(s):
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _adopt(ctx, e, det, used):
    """Reuse a Syncthing folder that already holds this entry's saves.

    1. A local folder syncs exactly this save folder and the server has its ID.
    2. A server folder whose label or folder name matches the entry's id or name.
    Folders at a different level (one inside the other) are never adopted, so two
    layouts are never mixed on the NAS.
    """
    import posixpath
    for fid, f in ctx.local_folders.items():
        if fid in used or fid == catalog.CATALOG_FOLDER_ID:
            continue
        if paths.same_path(f.get("path"), det["path"]) and fid in ctx.server_folders:
            sp = ctx.server_folders[fid].get("path", "")
            return {"id": fid, "server_dir": _server_dir(ctx, sp),
                    "why": f"already synced here as '{f.get('label') or fid}'"}
    names = {_norm_label(e["id"]), _norm_label(e.get("name")), _norm_label(e.get("server_dir"))}
    names.discard("")
    matches = []
    for fid, f in ctx.server_folders.items():
        if fid in used or fid == catalog.CATALOG_FOLDER_ID:
            continue
        cand = {_norm_label(f.get("label")), _norm_label(posixpath.basename(f.get("path", "").rstrip("/")))}
        if names & cand:
            loc = ctx.local_folders.get(fid)
            if loc and loc.get("path") and _overlap(loc["path"], det["path"]) not in (None, "points at the same saves"):
                continue                               # different level on this device
            matches.append(f)
    if not matches:
        return None
    best = max(matches, key=lambda f: len(f.get("devices", [])))
    return {"id": best["id"], "server_dir": _server_dir(ctx, best.get("path", "")),
            "why": f"matches the existing NAS folder '{best.get('label') or best['id']}'"}


def _sep(root):
    return "\\" if "\\" in root else "/"          # a Windows hub's storage folder uses backslashes


def _server_path(ctx, server_dir):
    sep = _sep(ctx.storage_root)
    return ctx.storage_root.rstrip("/\\") + sep + server_dir.replace("/", sep)


def _server_dir(ctx, server_path):
    sep = _sep(ctx.storage_root)
    root = ctx.storage_root.rstrip("/\\") + sep
    if server_path.startswith(root):
        return server_path[len(root):].replace(sep, "/")
    return server_path.replace("\\", "/").rsplit("/", 1)[-1]


def plan(ctx, entries, families=()):
    """Return (global_actions, per_entry) where per_entry is a list of result dicts."""
    glob = []
    if ctx.server_id is None:
        glob.append({"kind": "error", "text": "The server is not configured or not reachable."})
        return glob, []

    if ctx.clock_skew:
        glob.append({"kind": "note", "text":
                     f"This device's clock is {abs(ctx.clock_skew) // 60} min "
                     f"{'ahead of' if ctx.clock_skew > 0 else 'behind'} the server. SaveFerry corrects "
                     f"for it when deciding which save is newest, but fix the clock (turn on automatic time)."})

    # Pairing.
    if ctx.server_id not in ctx.local_devices:
        glob.append({"kind": "local_add_server", "text": "Connect this device to the server"})
    if ctx.local_id not in ctx.server_devices:
        glob.append({"kind": "server_add_device",
                     "text": f"Let the server accept this device ({ctx.settings.get('device_name')})"})

    # The catalog itself is a synced folder.
    cat_entry = {"id": "_catalog", "name": "SaveFerry catalog", "folder_id": catalog.CATALOG_FOLDER_ID,
                 "server_dir": catalog.CATALOG_SERVER_DIR, "ignore": ["*.tmp"]}
    cat_det = {"state": "found", "path": catalog.catalog_dir(), "via": "SaveFerry data folder",
               "alternates": [], "future": []}
    results = [_plan_entry(ctx, cat_entry, cat_det)]

    # A new device first gets the household catalog: it says which existing NAS folder each
    # game or system uses here, so planning the saves before it arrives would guess.
    if catalog.CATALOG_FOLDER_ID in ctx.server_folders and catalog.CATALOG_FOLDER_ID not in ctx.local_folders:
        glob.append({"kind": "note", "text": "Getting your SaveFerry catalog from the server first. "
                     "Your games appear here once it has arrived (usually within a minute)."})
        return glob, results

    resolved = resolve_entries(ctx, entries, families)
    for e, det in resolved:
        results.append(_plan_entry(ctx, e, det))

    # Local folders the catalog does not know about.
    known_ids = {e["folder_id"] for e, _ in resolved} | {catalog.CATALOG_FOLDER_ID}
    for fid, f in ctx.local_folders.items():
        if fid in known_ids:
            continue
        if any(a.get("legacy_id") == fid for r in results for a in r["actions"]):
            continue
        glob.append({"kind": "note", "text": f"Unmanaged Syncthing folder '{f.get('label') or fid}' "
                                               f"({f.get('path')}) is not in the catalog; left alone."})
    return glob, results


def _has_saves(folder):
    """True when a save folder holds at least one real file (sync metadata ignored)."""
    try:
        for root, dirs, files in os.walk(folder):
            dirs[:] = [x for x in dirs if not x.startswith(".st")]
            if any(not f.startswith(".st") for f in files):
                return True
    except OSError:
        return True                                  # unreadable: never treat as empty
    return False


def _plan_entry(ctx, e, det):
    fid = e["folder_id"]
    actions, notes = [], []
    res = {"id": e["id"], "name": e["name"], "folder_id": fid, "detect": det,
           "actions": actions, "notes": notes, "status": "", "entry": e,
           "source": e.get("source") or e.get("origin") or "", "family": e.get("family")}

    if e.get("notes"):
        notes.append(e["notes"])
    if det.get("path") and paths.is_local_time_fs(det["path"]):
        notes.append("This save folder is on a FAT/exFAT drive, which stores local time without a "
                     "time zone. Keep this device's time zone the same as when you play, or timestamps "
                     "can shift by hours.")
    if det.get("future"):
        notes.append(f"{len(det['future'])} file(s) are dated in the future (bad clock?), "
                     f"e.g. {os.path.basename(det['future'][0])}. They are never treated as newest.")
    alts = [a for a in det.get("alternates", []) if a["exists"] and a.get("newest")]
    for a in alts[:2]:
        when = dt.datetime.fromtimestamp(a["newest"]).strftime("%Y-%m-%d")
        if e.get("alt_units") and not paths.cloud_folder(a["path"]):
            notes.append(f"Also found saves at {a['path']} (another install, last change {when}): kept in "
                         f"step with this folder game by game, newest save wins.")
        else:
            notes.append(f"Also found older saves at {a['path']} (last change {when}); not synced.")
    if len(alts) > 2:
        notes.append(f"...and {len(alts) - 2} more older save folder(s); not synced.")
    res_alts = alts

    res["alternates"] = res_alts
    if e["id"] in ctx.skip:
        res["status"] = "skipped on this device"
        return res

    if det["state"] == "absent" and det.get("locked"):
        res["status"] = "locked by Android"
        notes.append(LOCKED_NOTE.format(pkg=det["locked"]))
        return res

    if det["state"] == "absent":
        res["status"] = "not on this device"
        # Nothing is created locally. If an old local folder exists, report it only.
        if fid in ctx.local_folders:
            notes.append("Not detected here, but a Syncthing folder for it exists; left alone.")
        return res

    cloud = paths.cloud_folder(det.get("path"))
    if cloud:
        # Never synced from inside a cloud folder: the user moves the save location in the app.
        notes.append(CLOUD_NOTE.format(cloud=cloud, path=det["path"]) + (" " + e["move_hint"] if e.get("move_hint") else ""))
        res["status"] = "in a cloud folder"
        if fid in ctx.local_folders:
            actions.append({"kind": "local_remove_legacy", "legacy_id": fid,
                            "text": f"Stop syncing this folder here while it is inside {cloud}; "
                                    f"its files are not touched"})
            res["status"] = "needs changes"
        return res

    own = "gs-" + e["id"]
    if e.get("shared_via"):
        # Its saves reach the NAS through the main app's folder (shared game by game).
        notes.append(f"Shares each game's save with {e['shared_via']} on this device, which syncs them.")
        res["status"] = "ready"
        if own in ctx.local_folders:
            actions.append({"kind": "local_remove_legacy", "legacy_id": own,
                            "text": f"Stop syncing its separate folder (the saves go through "
                                    f"{e['shared_via']}); its files are not touched"})
            res["status"] = "needs changes"
        return res

    if (det["state"] == "found" and fid not in ctx.server_folders and fid not in ctx.local_folders
            and not _has_saves(det["path"])):
        res["status"] = "no saves yet"
        notes.append("No saves here yet. Its folder is set up automatically after the first save.")
        return res
    if (det["state"] == "found" and fid.startswith("gs-") and fid not in ctx.server_folders
            and fid in ctx.local_folders and not _has_saves(det["path"])):
        res["status"] = "needs changes"
        notes.append("No saves here yet. Its folder is set up automatically after the first save.")
        actions.append({"kind": "local_remove_legacy", "legacy_id": fid,
                        "text": "Stop syncing this empty folder until there is a save; nothing is deleted"})
        return res

    srv = ctx.server_folders.get(fid)
    loc = ctx.local_folders.get(fid)
    server_path = _server_path(ctx, e["server_dir"])

    if e.get("adopted_from"):
        actions.append({"kind": "adopt", "text": f"Use existing folder {fid}: {e['adopted_from']}"})

    # Server side.
    if srv is None:
        actions.append({"kind": "server_create", "text": f"Create {server_path} on the NAS server",
                        "server_path": server_path})
    else:
        if not _shared_with(srv, ctx.local_id):
            actions.append({"kind": "server_share", "text": "Share the server folder with this device"})
        mixed = _mixed_layout(ctx, fid, det.get("path"))
        if mixed:
            notes.append(f"The NAS copy also contains '{mixed}/', so another device syncs this folder "
                         f"from a higher level and its saves land in the wrong place. Install SaveFerry on "
                         f"that device (it moves its folder to the right level), or check its Syncthing "
                         f"folder path.")
            res["mixed_layout"] = mixed
        if (srv.get("versioning") or {}).get("type") in (None, "", "none"):
            actions.append({"kind": "server_versioning",
                            "text": f"Turn on file versioning on the server ({VERSIONING_DAYS} days)"})
        want = _ignore_lines(e)
        if want:
            try:
                lines = server_ignores(ctx.server.get_ignores(fid), want)
            except SyncthingError:
                lines = None
            if lines:
                actions.append({"kind": "server_ignores", "lines": lines,
                                "text": "Set the same ignore rules on the server: " + ", ".join(want)})

    # Old local folders that point at this save folder, or a folder inside or around it,
    # under another ID. Overlapping Syncthing folders fight over the same files.
    for ofid, of in ctx.local_folders.items():
        if ofid == fid or not of.get("path"):
            continue
        rel = _overlap(of["path"], det["path"])
        if rel:
            actions.append({"kind": "local_remove_legacy", "legacy_id": ofid,
                            "text": f"Stop syncing old folder '{of.get('label') or ofid}' (ID {ofid}), "
                                    f"which {rel}; its files are not touched"})

    # Local side.
    if loc is None:
        verb = "Create the save folder and join" if det["state"] == "installed" else "Join"
        mode = "seed the NAS from this device" if srv is None else "NAS wins, newer local saves kept"
        actions.append({"kind": "local_join", "path": det["path"],
                        "text": f"{verb} {det['path']} ({mode})"})
    else:
        if not paths.same_path(loc.get("path"), det["path"]):
            actions.append({"kind": "local_repoint", "path": det["path"], "old_path": loc.get("path"),
                            "text": f"Move the synced folder from {loc.get('path')} to {det['path']} "
                                    f"(NAS wins, newer local saves kept)"})
        else:
            if not _shared_with(loc, ctx.server_id):
                actions.append({"kind": "local_share", "text": "Share this folder with the server"})
            if loc.get("type") != "sendreceive":
                actions.append({"kind": "local_type", "text": f"Switch from {loc.get('type')} to send & receive"})
            if (loc.get("versioning") or {}).get("type") in (None, "", "none"):
                actions.append({"kind": "local_versioning", "text": "Turn on file versioning on this device"})
            want = _ignore_lines(e)
            try:
                have = ctx.local.get_ignores(fid)
            except SyncthingError:
                have = want
            if want and _without_junk(have) != want:
                actions.append({"kind": "local_ignores", "text": "Set ignore rules: " + ", ".join(want)})

    real = [a for a in actions if a["kind"] != "adopt"]
    res["status"] = "ready" if not real else "needs changes"
    res["health"] = folder_health(ctx.local, fid) if fid in ctx.local_folders else None
    if res["health"] and res["health"]["problem"] and res["status"] == "ready":
        res["status"] = "problem"
    return res


STUCK_S = 60                                   # a join stops when files keep failing this long
TRANSIENT = "changed during hashing"
CLOUD_NOTE = ("This save folder is inside {cloud} ({path}). SaveFerry does not sync saves in a cloud "
              "folder: two sync tools on the same files fight, and the cloud app can block or replace "
              "files. In the app's own settings, move its save (or content/data) folder somewhere outside "
              "{cloud}, or stop {cloud} from backing up this folder, then scan again.")
# Windows' Controlled folder access (ransomware protection) answers a blocked write with these.
BLOCKED_WRITE = ("cannot find the file specified", "access is denied", "operation did not complete "
                 "successfully because the file contains a virus")


def write_block_hint(errors):
    """A plain explanation when Windows blocked SaveFerry from writing into a protected folder."""
    if os.name != "nt" or not any(b in (x or "").lower() for x in errors for b in BLOCKED_WRITE):
        return ""
    from . import bundled
    apps = [sys.executable] + ([bundled.binary()] if bundled.binary() else [])
    return (" Windows may be blocking SaveFerry from writing here: if Controlled folder access is on "
            "(Windows Security > Virus & threat protection > Ransomware protection), choose 'Allow an app "
            "through Controlled folder access' and add " + " and ".join(apps) + ".")


def folder_health(st, fid):
    """What this Syncthing says about one folder: state, error text, items still to sync."""
    try:
        ds = st.db_status(fid)
    except SyncthingError as ex:
        return {"state": "unknown", "problem": None, "need": 0, "errors": [], "detail": str(ex)}
    try:
        errs = st._req("GET", "/rest/folder/errors", params={"folder": fid}).get("errors") or []
    except SyncthingError as ex:
        if "paused" not in str(ex):
            return {"state": "unknown", "problem": None, "need": 0, "errors": [], "detail": str(ex)}
        errs = []                                # paused between sync windows: nothing failing now
    detail = ds.get("error") or ds.get("invalid") or ""
    # A file written while Syncthing was reading it is read again on the next pass by itself
    # (SaveFerry's catalog merge at start-up can do this): not a problem to show anyone.
    errs = [e for e in errs if TRANSIENT not in (e.get("error") or "")]
    problem = detail or (f"{len(errs)} file(s) could not be synced" if errs else "")
    if problem:
        problem += write_block_hint([detail] + [e.get("error") for e in errs])
    return {"state": ds.get("state"), "problem": problem or None, "need": ds.get("needTotalItems") or 0,
            "errors": [f"{e.get('path')}: {e.get('error')}" for e in errs[:5]], "detail": detail}


# --------------------------------------------------------------------------- apply

class Applier:
    def __init__(self, ctx, log):
        self.ctx, self.log = ctx, log
        self.backup_root = os.path.join(paths.data_dir(), "backups")
        self.stage_root = os.path.join(paths.data_dir(), "staging")

    # ---- global ---------------------------------------------------------
    def apply_global(self, glob):
        ctx = self.ctx
        for a in glob:
            if a["kind"] == "local_add_server":
                ctx.local.put_device({"deviceID": ctx.server_id, "name": "GameSyncServer",
                                      "addresses": _server_addresses(ctx), "compression": "metadata",
                                      "autoAcceptFolders": False})
                self.log(f"Added the server to this device")
            elif a["kind"] == "server_add_device":
                ctx.server.put_device({"deviceID": ctx.local_id,
                                       "name": ctx.settings.get("device_name") or socket.gethostname(),
                                       "addresses": ["dynamic"], "compression": "metadata",
                                       "autoAcceptFolders": False})
                self.log("Server now accepts this device")

    # ---- entries ----------------------------------------------------------
    def apply_entry(self, e, res):
        for a in res["actions"]:
            k = a["kind"]
            self.log(f"[{e['id']}] {a['text']}")
            getattr(self, "_" + k)(e, res, a)

    def _adopt(self, e, res, a):
        site = catalog.load_site()
        site.setdefault("overrides", {})[e["id"]] = {"folder_id": e["folder_id"],
                                                    "server_dir": e["server_dir"], "auto": True}
        catalog.save_site(site)

    def _server_create(self, e, res, a):
        ctx = self.ctx
        f = ctx.server.default_folder()
        f.update({"id": e["folder_id"], "label": e["name"], "path": a["server_path"],
                  "type": "sendreceive", "paused": False, "versioning": _versioning(),
                  "ignorePerms": True, "modTimeWindowS": 2,
                  "devices": [{"deviceID": ctx.server_id}, {"deviceID": ctx.local_id}]})
        ctx.server.put_folder(f)
        ctx.server_folders[e["folder_id"]] = f
        if _ignore_lines(e):
            ctx.server.set_ignores(e["folder_id"], server_ignores([], _ignore_lines(e)))
        res["server_was_empty"] = True

    def _server_ignores(self, e, res, a):
        self.ctx.server.set_ignores(e["folder_id"], a["lines"])

    def _server_share(self, e, res, a):
        ctx = self.ctx
        f = ctx.server.folder(e["folder_id"])
        f["devices"].append({"deviceID": ctx.local_id})
        ctx.server.put_folder(f)

    def _server_versioning(self, e, res, a):
        f = self.ctx.server.folder(e["folder_id"])
        f["versioning"] = _versioning()
        self.ctx.server.put_folder(f)

    def _local_remove_legacy(self, e, res, a):
        self.ctx.local.delete_folder(a["legacy_id"])
        self.ctx.local_folders.pop(a["legacy_id"], None)
        # The server stops offering the old folder to this device (other devices keep it).
        try:
            f = self.ctx.server.folder(a["legacy_id"])
            if not f:
                return                                   # already gone from the server
            keep = [d for d in f.get("devices", []) if d.get("deviceID") != self.ctx.local_id]
            if len(keep) != len(f.get("devices", [])):
                f["devices"] = keep
                self.ctx.server.put_folder(f)
        except SyncthingError:
            pass

    def _local_share(self, e, res, a):
        f = self.ctx.local.folder(e["folder_id"])
        f["devices"].append({"deviceID": self.ctx.server_id})
        self.ctx.local.put_folder(f)

    def _local_type(self, e, res, a):
        f = self.ctx.local.folder(e["folder_id"])
        f["type"] = "sendreceive"
        self.ctx.local.put_folder(f)

    def _local_versioning(self, e, res, a):
        f = self.ctx.local.folder(e["folder_id"])
        f["versioning"] = _versioning(90)
        self.ctx.local.put_folder(f)

    def _local_ignores(self, e, res, a):
        lines = _ignore_lines(e)
        self.ctx.local.set_ignores(e["folder_id"], with_junk(lines) or lines)

    def _local_repoint(self, e, res, a):
        self.ctx.local.delete_folder(e["folder_id"])
        self._local_join(e, res, a)

    def _local_join(self, e, res, a):
        """Join a folder. The NAS copy arrives first; afterwards every local file that was
        newer than the NAS copy (or missing from the NAS) is put back and sent out.

        The local files are snapshotted BEFORE Syncthing sees the folder: once the folder
        is added, Syncthing may overwrite local files with the NAS copy straight away.
        """
        ctx, fid, path = self.ctx, e["folder_id"], a["path"]
        os.makedirs(path, exist_ok=True)
        backup = self._backup(e, path)
        if backup:
            self.log(f"[{e['id']}] Backup saved: {backup}")
        snap = self._snapshot(e, path)

        server_has_data = not res.get("server_was_empty")
        f = ctx.local.default_folder()
        f.update({"id": fid, "label": e["name"], "path": path, "paused": True,
                  "type": "receiveonly" if server_has_data else "sendreceive",
                  "versioning": _versioning(90), "fsWatcherEnabled": False, "rescanIntervalS": 0,
                  "ignorePerms": True, "modTimeWindowS": 2,
                  "devices": [{"deviceID": ctx.local_id}, {"deviceID": ctx.server_id}]})
        ctx.local.put_folder(f)
        ctx.local.set_ignores(fid, with_junk(_ignore_lines(e)) or _ignore_lines(e))
        f["paused"] = False
        ctx.local.put_folder(f)
        if not server_has_data:
            self.log(f"[{e['id']}] Seeding the NAS from this device")
            return

        self._wait_synced(fid)
        ctx.local.revert(fid)                       # folder now mirrors the NAS exactly
        time.sleep(2)
        ctx.local.wait_idle(fid, timeout=600)
        kept = self._restore_newer(e, path, snap)
        f = ctx.local.folder(fid)
        f["type"] = "sendreceive"
        ctx.local.put_folder(f)
        ctx.local.scan(fid)
        self.log(f"[{e['id']}] Joined: NAS copy applied, {len(kept)} newer local file(s) kept and sent out")

    def _wait_synced(self, fid, timeout=900):
        """Wait until this device has the server's full index and pulled everything it can.

        In a receive-only folder, local files that differ from the NAS stay 'needed' until
        the revert, so those are not waited for."""
        ctx = self.ctx
        want = (ctx.server.db_status(fid) or {}).get("localFiles", 0)
        end = time.time() + timeout
        stuck_since, last = None, None
        while time.time() < end:
            srv = ctx.server.db_status(fid) or {}
            if srv.get("state") == "error":
                raise SyncthingError(f"{fid}: the server reports an error: {srv.get('error')}")
            s = ctx.local.db_status(fid)
            if s.get("state") == "error":
                raise SyncthingError(f"{fid}: this device reports an error: {s.get('error')}")
            changed = (s.get("receiveOnlyChangedFiles", 0) + s.get("receiveOnlyChangedDirectories", 0)
                       + s.get("receiveOnlyChangedSymlinks", 0) + s.get("receiveOnlyChangedDeletes", 0))
            if (s.get("state") == "idle" and s.get("globalFiles", 0) >= want
                    and s.get("needTotalItems", 0) <= changed):
                return
            # Files that keep failing (a protected or read-only folder) never arrive: stop after a
            # minute without progress and say why, instead of waiting out the whole timeout.
            now = (s.get("state"), s.get("needTotalItems"), s.get("pullErrors") or s.get("errors") or 0)
            if now[0] == "idle" and now[2]:
                if now != last:
                    stuck_since, last = time.time(), now
                elif time.time() - stuck_since >= STUCK_S:
                    try:
                        errs = ctx.local._req("GET", "/rest/folder/errors", params={"folder": fid}).get("errors") or []
                    except SyncthingError:
                        errs = []
                    texts = [e.get("error") or "" for e in errs]
                    first = f" ({errs[0].get('path')}: {texts[0]})" if errs else ""
                    raise SyncthingError(f"{fid}: {now[2]} file(s) could not be written here{first}."
                                         + write_block_hint(texts))
            else:
                stuck_since, last = None, None
            time.sleep(3)
        raise SyncthingError(f"{fid}: timed out waiting for the NAS copy")

    def _snapshot(self, e, path):
        """Copy every syncable local file aside with its timestamp: {rel: (mtime, staged)}."""
        stage = os.path.join(self.stage_root, e["id"], _ts())
        match = ignore_matcher(JUNK + _ignore_lines(e))
        snap = {}
        for root, dirs, files in os.walk(path):
            dirs[:] = [d for d in dirs if not d.startswith(".st")]
            for name in files:
                full = os.path.join(root, name)
                rel = os.path.relpath(full, path).replace("\\", "/")
                if match(rel) or ".sync-conflict-" in name:
                    continue
                dest = os.path.join(stage, rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                try:
                    shutil.copy2(full, dest)
                    snap[rel] = (os.stat(full).st_mtime, dest)
                except OSError:
                    pass
        return snap

    def _restore_newer(self, e, path, snap):
        """After the NAS copy arrived: put back local files that were newer or NAS-less."""
        kept, future_cut = [], time.time() + 86400
        skew = self.ctx.clock_skew                  # this device's clock error vs the server
        for rel, (lm, staged) in snap.items():
            cur = os.path.join(path, rel)
            lm = lm - skew                          # local timestamp on the server's (UTC) clock
            if lm >= future_cut:
                continue                            # bad clock: never counts as newest
            if os.path.isfile(cur):
                cm = os.stat(cur).st_mtime
                if lm <= cm + 2 or _same_file(cur, staged):
                    continue                        # the NAS copy is as new or newer
            os.makedirs(os.path.dirname(cur), exist_ok=True)
            shutil.copy2(staged, cur)
            kept.append(rel)
            self.log(f"[{e['id']}] Keeping newer local file: {rel}")
        return kept

    def _backup(self, e, path):
        files = []
        for root, dirs, fs in os.walk(path):
            dirs[:] = [d for d in dirs if not d.startswith(".st")]
            files += [os.path.join(root, f) for f in fs]
        if not files:
            return None
        os.makedirs(os.path.join(self.backup_root, e["id"]), exist_ok=True)
        zpath = os.path.join(self.backup_root, e["id"], f"{_ts()}.zip")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for f in files:
                try:
                    z.write(f, os.path.relpath(f, path))
                except OSError:
                    pass
        return zpath


def _same_file(a, b):
    try:
        if os.path.getsize(a) != os.path.getsize(b):
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            return fa.read() == fb.read()
    except OSError:
        return False


def ignore_matcher(lines):
    """Approximate Syncthing ignore rules: first matching pattern wins, '!' re-includes,
    a leading '/' anchors to the folder root, otherwise a pattern matches at any depth."""
    import fnmatch
    rules = []
    for ln in lines:
        ln = ln.strip()
        if not ln or ln.startswith("//"):
            continue
        neg = ln.startswith("!")
        pat = ln[1:] if neg else ln
        while pat[:4] in ("(?d)", "(?i)"):
            pat = pat[4:]
        rules.append((neg, pat.lower()))

    def ignored(rel):
        rel = rel.lower()
        parts = rel.split("/")
        for neg, pat in rules:
            if pat.startswith("/"):
                hit = fnmatch.fnmatch(rel, pat[1:]) or fnmatch.fnmatch(parts[0], pat[1:])
            else:
                hit = (fnmatch.fnmatch(rel, pat) or any(fnmatch.fnmatch(p, pat) for p in parts))
            if hit:
                return not neg
        return False
    return ignored
