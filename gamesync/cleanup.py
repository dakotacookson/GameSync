"""SaveFerry owns Syncthing: folders it does not use are removed (their files are never touched).

Each device writes the folders it uses to the synced catalog (devices/<name>.json). Then:
  * on this device, a Syncthing folder SaveFerry does not use is removed from Syncthing;
  * on the server, a folder no SaveFerry device uses is removed from Syncthing, but only once
    every SaveFerry device has reported recently, so a device that is offline (or still on an
    older version) never loses its folders.
Removing a folder only stops syncing it; the files stay where they are.
"""
import json
import os
import time

from . import catalog
from .syncthing import SyncthingError

USAGE_DIR = "devices"
FRESH_S = 7 * 86400                     # a report older than this means "not known": no removals
CATALOG_ID = "gs-catalog"


def _usage_dir():
    d = os.path.join(catalog.catalog_dir(), USAGE_DIR)
    os.makedirs(d, exist_ok=True)
    return d


def in_use(p):
    """Folder IDs this device's SaveFerry uses: every detected save folder, the catalog, and a
    SaveFerry folder whose save folder is missing right now (an unplugged SD card or drive)."""
    ctx = p["ctx"]
    used = {CATALOG_ID}
    known = set()
    for r in p["results"]:
        fid = r.get("folder_id")
        if not fid:
            continue
        known.add(fid)
        if (r.get("detect") or {}).get("state") in ("found", "installed") and \
                r.get("status") not in ("not on this device", "skipped on this device"):
            used.add(fid)
    for fid, f in (ctx.local_folders or {}).items():
        if fid in known and not os.path.isdir(f.get("path") or ""):
            used.add(fid)                # its drive is not here right now: kept
    return used


def publish(p, device):
    ctx = p["ctx"]
    if not ctx.local_id:
        return
    data = {"device": device, "syncthing_id": ctx.local_id, "folders": sorted(in_use(p)),
            "time": int(time.time())}
    catalog._write_json(os.path.join(_usage_dir(), catalog.slug(device or "device") + ".json"), data)


def _reports():
    out = {}
    d = _usage_dir()
    for n in os.listdir(d):
        if n.endswith(".json"):
            try:
                with open(os.path.join(d, n), encoding="utf-8") as fh:
                    r = json.load(fh)
                out[r["syncthing_id"]] = r
            except (OSError, ValueError, KeyError):
                continue
    return out


def _gamesync_devices():
    """Devices running SaveFerry: those with a library snapshot in the catalog."""
    names = set()
    d = os.path.join(catalog.catalog_dir(), "library")
    try:
        for n in os.listdir(d):
            if n.endswith(".json"):
                names.add(n[:-5])
    except OSError:
        pass
    return names


def run(p, log):
    """Remove the Syncthing folders SaveFerry does not use. Returns what was removed."""
    ctx = p["ctx"]
    removed = []
    if not any(r.get("id") != "_catalog" for r in p["results"]):
        return removed                   # a new device still waiting for the catalog: not yet
    used = in_use(p)
    # This device
    for fid, f in list((ctx.local_folders or {}).items()):
        if fid in used:
            continue
        try:
            ctx.local.delete_folder(fid)
            ctx.local_folders.pop(fid, None)
            removed.append(("this device", f.get("label") or fid, f.get("path")))
            log(f"[cleanup] Stopped syncing '{f.get('label') or fid}' on this device (not a SaveFerry "
                f"folder); its files stay in {f.get('path')}")
        except SyncthingError as ex:
            log(f"[cleanup] Could not remove '{f.get('label') or fid}': {ex}")
    # The server: only when every SaveFerry device has reported recently
    if not ctx.server:
        return removed
    reports = _reports()
    now = time.time()
    fresh = {k: r for k, r in reports.items() if now - r.get("time", 0) < FRESH_S}
    reporting = {catalog.slug(r.get("device") or "") for r in fresh.values()}
    missing = _gamesync_devices() - reporting
    if missing:
        return removed                   # a SaveFerry device has not reported: wait for it
    used_anywhere = {CATALOG_ID}
    for r in fresh.values():
        used_anywhere |= set(r.get("folders") or [])
    try:
        server_folders = ctx.server.folders()
    except SyncthingError:
        return removed
    for f in server_folders:
        if f["id"] in used_anywhere:
            continue
        try:
            ctx.server.delete_folder(f["id"])
            removed.append(("server", f.get("label") or f["id"], f.get("path")))
            log(f"[cleanup] Stopped syncing '{f.get('label') or f['id']}' on the server (no SaveFerry "
                f"device uses it); its files stay on the server in {f.get('path')}")
        except SyncthingError as ex:
            log(f"[cleanup] Could not remove '{f.get('label') or f['id']}' from the server: {ex}")
    return removed


def prune_devices(st, keep, log, folder_ids=None):
    """Forget Syncthing devices that are no longer part of this setup (an old server, the old
    Syncthing of a device that now uses SaveFerry's built-in one): they are taken off every folder
    (or only `folder_ids`) and removed. `keep`: device IDs to keep (this device, its server, the
    hub's members). Only files' sharing changes; no file is touched. Returns the names removed."""
    keep = set(keep)
    names = {d["deviceID"]: d.get("name") or d["deviceID"][:7] for d in st.devices()}
    for f in st.folders():
        if folder_ids is not None and f["id"] not in folder_ids:
            continue
        devs = [d for d in f.get("devices", []) if d["deviceID"] in keep]
        if len(devs) != len(f.get("devices", [])):
            f["devices"] = devs
            st.put_folder(f)
    still = {d["deviceID"] for f in st.folders() for d in f.get("devices", [])}
    gone = []
    for dev, name in names.items():
        if dev not in keep and dev not in still:
            st.delete_device(dev)
            gone.append(name)
    if gone:
        log("Removed old devices from Syncthing: " + ", ".join(sorted(gone)))
    return gone

