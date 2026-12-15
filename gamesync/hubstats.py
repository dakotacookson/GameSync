"""Live numbers and recent activity for a hub: who is online, what is moving, what the hub keeps.

Everything comes from the hub's own Syncthing (on 127.0.0.1, with its real API key, which never
leaves this machine): connections and transfer totals, each device's sync completion, each
folder's size and last change, and its event stream, which feeds a short activity list. Nothing
here changes anything; a stats failure never touches syncing.
"""
import collections
import datetime
import os
import shutil
import threading
import time

from . import bundled, syncthing
from . import settings as st

FEED_MAX = 150
FEED = collections.deque(maxlen=FEED_MAX)      # newest last: {t, kind, text, device, folder, n}
MERGE_S = 90                                   # repeats within this many seconds become one line
SNAP_S = 3                                     # a snapshot is reused for this many seconds
_lock = threading.Lock()
_snap = {"t": 0, "v": None}
_prev = {}                                     # key -> (time, in bytes, out bytes), for rates
_started = False
NOISE = (".stfolder", ".stignore", ".stversions", "~syncthing~", ".syncthing.")


def _client():
    b, _ = bundled.instance_for_hub(st.load()).credentials()
    return syncthing.Syncthing(f"http://127.0.0.1:{b['port']}", b["api_key"], "the hub's Syncthing")


def _when(text):
    """Syncthing's RFC 3339 times (nanoseconds, any zone) as POSIX seconds; None for 'never'."""
    if not text or text.startswith("0001-") or text.startswith("1970-"):
        return None
    head, _, rest = text.partition(".")
    zone = ""
    if rest:
        n = 0
        while n < len(rest) and rest[n].isdigit():
            n += 1
        digits = rest[:n]
        zone = rest[len(digits):]
        head += "." + digits[:6]
    else:
        for i in range(len(head) - 1, 9, -1):          # 2026-12-14T22:49:01Z or ...-05:00
            if head[i] in "Z+-":
                head, zone = head[:i], head[i:]
                break
    try:
        return datetime.datetime.fromisoformat(head + zone.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


# --------------------------------------------------------------------------- the activity list

def _names(c):
    """Device ID -> name (hub members first, then Syncthing's own names), folder ID -> label."""
    from . import hub
    dev = {d["deviceID"]: d.get("name") or d["deviceID"][:7] for d in c._req("GET", "/rest/config/devices") or []}
    for m in hub.load()["members"]:
        if m.get("device_id"):
            dev[m["device_id"]] = m["name"]
    from .catalog import CATALOG_FOLDER_ID
    fol = {f["id"]: f.get("label") or f["id"] for f in c._req("GET", "/rest/config/folders") or []}
    if CATALOG_FOLDER_ID in fol:                       # labelled when it was made, maybe under the old name
        fol[CATALOG_FOLDER_ID] = "SaveFerry catalog (shared settings)"
    return dev, fol


def _add(kind, text, t=None, device="", folder="", merge_key=None, item=""):
    t = t or time.time()
    with _lock:
        last = FEED[-1] if FEED else None
        if merge_key and last and last.get("key") == merge_key and t - last["t"] < MERGE_S:
            last["n"] += 1
            last["t"] = t
            last["item"] = item or last.get("item", "")
            return
        FEED.append({"t": t, "kind": kind, "text": text, "device": device, "folder": folder,
                     "n": 1, "key": merge_key, "item": item})


def _noise(path):
    name = os.path.basename(path or "")
    return not name or any(name.startswith(n) or n in path for n in NOISE)


def record(ev, dev, fol):
    """One Syncthing event as a line in the activity list (or nothing, for events nobody needs)."""
    kind, d, t = ev.get("type"), ev.get("data") or {}, _when(ev.get("time"))
    if kind == "ItemFinished":
        if _noise(d.get("item")):
            return
        f = fol.get(d.get("folder"), d.get("folder", ""))
        if d.get("error"):
            _add("error", f"Couldn't store {os.path.basename(d['item'])}: {d['error']}", t, folder=f)
        elif d.get("action") == "delete":
            _add("removed", "Removed", t, folder=f, merge_key=("removed", f), item=os.path.basename(d["item"]))
        else:
            _add("saved", "Saved", t, folder=f, merge_key=("saved", f), item=os.path.basename(d["item"]))
    elif kind == "RemoteIndexUpdated":
        name, f = dev.get(d.get("device"), (d.get("device") or "")[:7]), fol.get(d.get("folder"), d.get("folder", ""))
        _add("change", "Sent changes", t, device=name, folder=f, merge_key=("change", name, f))
    elif kind == "DeviceConnected":
        _add("online", "Came online", t, device=dev.get(d.get("id"), (d.get("id") or "")[:7]))
    elif kind == "DeviceDisconnected":
        _add("offline", "Went offline", t, device=dev.get(d.get("id"), (d.get("id") or "")[:7]))
    elif kind == "FolderErrors":
        f = fol.get(d.get("folder"), d.get("folder", ""))
        for e in (d.get("errors") or [])[:3]:
            _add("error", f"{os.path.basename(e.get('path', ''))}: {e.get('error', '')}", t, folder=f)


TYPES = ("ItemFinished", "RemoteIndexUpdated", "DeviceConnected", "DeviceDisconnected", "FolderErrors")


def _watch(log):
    """Follow the hub's event stream. After Syncthing restarts its event numbers start again, so
    the stream is read from the start and events already listed (by time) are skipped."""
    since, names_at, dev, fol, last_t = 0, 0, {}, {}, 0
    while True:
        try:
            c = _client()
            if time.time() - names_at > 60:
                dev, fol = _names(c)
                names_at = time.time()
            evs = c.events(since=since, types=TYPES, timeout=50)
            if evs and since and min(e.get("id", 0) for e in evs) < since:
                since = 0                              # numbering restarted
            for ev in evs:
                since = max(since, ev.get("id", 0))
                t = _when(ev.get("time")) or time.time()
                if t <= last_t:
                    continue
                last_t = t
                d = ev.get("data") or {}
                if (d.get("id") or d.get("device")) and (d.get("id") or d.get("device")) not in dev:
                    dev, fol = _names(c)
                    names_at = time.time()
                record(ev, dev, fol)
        except (syncthing.SyncthingError, OSError, ValueError, KeyError):
            since = 0                                  # Syncthing restarting: start the stream over
            time.sleep(10)
        except Exception as ex:                        # never let a stats problem end the thread
            log(f"[hub] Activity list paused: {ex}")
            time.sleep(30)


def start(log):
    global _started
    with _lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_watch, args=(log,), daemon=True, name="hub-activity").start()


# --------------------------------------------------------------------------- the numbers

def _rate(key, now, inb, outb):
    prev = _prev.get(key)
    _prev[key] = (now, inb, outb)
    if not prev or now - prev[0] < 0.5:
        return 0, 0
    dt = now - prev[0]
    return max(0, (inb - prev[1]) / dt), max(0, (outb - prev[2]) / dt)


def snapshot():
    """Devices, folders, totals and the latest activity, at most SNAP_S seconds old."""
    with _lock:
        if _snap["v"] and time.time() - _snap["t"] < SNAP_S:
            return _snap["v"]
    from . import hub
    c, now = _client(), time.time()
    dev_names, fol_names = _names(c)
    me = (c._req("GET", "/rest/system/status") or {})
    my_id, uptime = me.get("myID"), me.get("uptime", 0)
    conns = c._req("GET", "/rest/system/connections") or {}
    seen = c._req("GET", "/rest/stats/device") or {}
    members = {m.get("device_id"): m for m in hub.load()["members"]}

    devices = []
    for did, name in dev_names.items():
        if did == my_id:
            continue
        cn = (conns.get("connections") or {}).get(did) or {}
        inb, outb = cn.get("inBytesTotal", 0), cn.get("outBytesTotal", 0)
        rin, rout = _rate(did, now, inb, outb)
        try:
            comp = c._req("GET", "/rest/db/completion", params={"device": did}) or {}
        except syncthing.SyncthingError:
            comp = {}
        m = members.get(did) or {}
        devices.append({"name": name, "id": did[:7], "online": bool(cn.get("connected")),
                        "address": cn.get("address", "") if cn.get("connected") else "",
                        "client": cn.get("clientVersion", ""), "last_seen": _when((seen.get(did) or {}).get("lastSeen")),
                        "in_rate": rin, "out_rate": rout, "in_total": inb, "out_total": outb,
                        "completion": comp.get("completion"), "need_bytes": comp.get("needBytes", 0),
                        "member": bool(m), "joined": m.get("joined"), "ip": m.get("ip", "")})
    devices.sort(key=lambda d: (not d["online"], -(d["last_seen"] or 0)))

    fstats = c._req("GET", "/rest/stats/folder") or {}
    folders = []
    for fid, label in fol_names.items():
        try:
            ds = c._req("GET", "/rest/db/status", params={"folder": fid}) or {}
        except syncthing.SyncthingError:
            ds = {}
        lf = (fstats.get(fid) or {}).get("lastFile") or {}
        folders.append({"label": label, "files": ds.get("globalFiles", 0), "bytes": ds.get("globalBytes", 0),
                        "state": ds.get("state", ""), "need_bytes": ds.get("needBytes", 0),
                        "errors": ds.get("errors", 0) + ds.get("pullErrors", 0),
                        "last_file": "" if _noise(lf.get("filename")) else os.path.basename(lf.get("filename", "")),
                        "last_at": _when(lf.get("at")), "last_deleted": bool(lf.get("deleted"))})
    folders.sort(key=lambda f: -(f["last_at"] or 0))

    tot = conns.get("total") or {}
    tin, tout = _rate("_total", now, tot.get("inBytesTotal", 0), tot.get("outBytesTotal", 0))
    root = (st.load().get("hub") or {}).get("storage_root") or ""
    try:
        du = shutil.disk_usage(root) if root else None
    except OSError:
        du = None
    with _lock:
        feed = [{k: v for k, v in e.items() if k != "key"} for e in list(FEED)[-60:]][::-1]
    v = {"time": now, "uptime": uptime, "devices": devices, "folders": folders, "feed": feed,
         "totals": {"bytes": sum(f["bytes"] for f in folders), "files": sum(f["files"] for f in folders),
                    "folders": len(folders), "online": sum(d["online"] for d in devices), "devices": len(devices),
                    "in_rate": tin, "out_rate": tout, "in_total": tot.get("inBytesTotal", 0),
                    "out_total": tot.get("outBytesTotal", 0),
                    "syncing": sum(1 for f in folders if f["state"] in ("syncing", "sync-preparing", "scanning"))},
         "disk": {"free": du.free, "total": du.total} if du else None}
    with _lock:
        _snap.update(t=now, v=v)
    return v
