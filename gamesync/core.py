"""Glue: connect to both Syncthings, build a plan, apply it."""
import datetime as dt
import json
import os
import threading

from . import catalog, engine, paths, settings as settings_mod
from .syncthing import Syncthing, SyncthingError, Unreachable, find_local

LOG_FILE = os.path.join(paths.data_dir(), "gamesync.log")
_lock = threading.Lock()


listeners = []          # callables that receive every log line (the GUI uses this)


def log(msg):
    line = f"[{dt.datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %z')}] {msg}"
    with _lock:
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    for fn in list(listeners):
        try:
            fn(line)
        except Exception:
            pass
    try:
        print(line, flush=True)
    except (OSError, ValueError, AttributeError):
        pass                 # no console (pythonw)


def connect(s=None):
    s = s or settings_mod.load()
    loc = s.get("local") or {}
    if loc.get("url") and loc.get("api_key"):
        local = Syncthing(loc["url"], loc["api_key"], name="this device")
        try:
            local.my_id()
        except Unreachable:
            raise                            # off or asleep: wait for it, not a setup problem
        except SyncthingError as ex:
            raise SyncthingError(f"No running Syncthing found on this device at {loc['url']}: {ex}")
    else:
        local = find_local(s.get("local_config") or None)
    server = None
    srv = s.get("server", {})
    if srv.get("url") and srv.get("api_key"):
        server = Syncthing(srv["url"], srv["api_key"], name="server")
    return local, server, s


def share_server_connection(p, s):
    """On a device that is connected to the server: when the user allows it, put the server's
    address and key in the synced catalog and offer the catalog folder to every device the
    server knows, so a new phone or handheld can connect without typing the server's key."""
    ctx = p["ctx"]
    path = os.path.join(catalog.catalog_dir(), catalog.SERVER_FILE)
    if not s.get("share_server"):
        if os.path.exists(path):
            os.remove(path)
            log("Stopped sharing the server connection with your other devices")
        return
    srv = s["server"]
    data = {"url": srv["url"], "api_key": srv["api_key"], "storage_root": srv.get("storage_root", ""),
            "server_device_id": ctx.server_id, "shared_by": s.get("device_name")}
    try:
        with open(path, encoding="utf-8") as fh:
            same = {k: v for k, v in json.load(fh).items() if k in data} == data
    except (OSError, ValueError):
        same = False
    if not same:
        catalog._write_json(path, data)
        log("Shared the server connection with your other devices (through the GameSync catalog)")
    try:
        f = ctx.server.folder(catalog.CATALOG_FOLDER_ID)
    except SyncthingError:
        return                                        # catalog folder not created yet
    have = {d["deviceID"] for d in f.get("devices", [])}
    new = [d for d in ctx.server.devices() if d["deviceID"] not in have and d["deviceID"] != ctx.server_id]
    if new:
        f["devices"] += [{"deviceID": d["deviceID"]} for d in new]
        ctx.server.put_folder(f)
        log("Offered the GameSync catalog to " + ", ".join(d.get("name") or d["deviceID"][:7] for d in new))


def bootstrap_server(s):
    """On a device without server details: accept the GameSync catalog when a connected device
    offers it, then take the server's address and key from it. Returns a status for the UI."""
    path = os.path.join(catalog.catalog_dir(), catalog.SERVER_FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("url") and data.get("api_key"):
            s["server"]["url"], s["server"]["api_key"] = data["url"], data["api_key"]
            if data.get("storage_root") and not s["server"].get("storage_root"):
                s["server"]["storage_root"] = data["storage_root"]
            settings_mod.save(s)
            log(f"Connected to the server {data['url']} using the details shared by {data.get('shared_by') or 'another device'}")
            return "connected"
    except (OSError, ValueError):
        pass
    local, _server, _s = connect(s)
    if catalog.CATALOG_FOLDER_ID in {f["id"] for f in local.folders()}:
        return "waiting"                              # accepted; server.json not here yet
    offers = local.pending_folders().get(catalog.CATALOG_FOLDER_ID) or {}
    if not offers:
        return "no offer"
    f = local.default_folder()
    f.update({"id": catalog.CATALOG_FOLDER_ID, "label": "GameSync catalog", "path": catalog.catalog_dir(),
              "type": "sendreceive", "devices": [{"deviceID": local.my_id()}] +
              [{"deviceID": dev} for dev in offers]})
    local.put_folder(f)
    log("Accepted the GameSync catalog from your server; waiting for its details to arrive")
    return "waiting"


def build_plan(s=None):
    """Read-only: returns a dict describing what would change."""
    local, server, s = connect(s)
    if server is None:
        raise SyncthingError("The server is not set up yet (URL and API key).")
    entries, families = catalog.load()
    ctx = engine.Context(local, server, s, entries, families)
    glob, results = engine.plan(ctx, entries, families)
    return {"ctx": ctx, "global": glob, "results": results, "entries": entries}


def apply_plan(p, only=None):
    """Carry out a plan. `only` limits entries by id. Returns per-entry outcomes."""
    ctx = p["ctx"]
    ap = engine.Applier(ctx, log)
    ap.apply_global([a for a in p["global"] if a["kind"] not in ("note", "error")])
    entries_by_id = {}
    for r in p["results"]:
        entries_by_id[r["id"]] = r
    outcomes = {}
    # The catalog folder first, so new devices get custom entries before anything else.
    order = sorted(p["results"], key=lambda r: r["id"] != "_catalog")
    for r in order:
        if not r["actions"] or (only and r["id"] not in only and r["id"] != "_catalog"):
            continue
        entry = r["entry"]
        try:
            ap.apply_entry(entry, r)
            outcomes[r["id"]] = "done"
        except Unreachable as ex:
            # Something went offline mid-way: stop here; the next scan picks up where this left off.
            log(f"[{r['id']}] Paused: {ex.who} went offline. GameSync continues when it is back.")
            outcomes[r["id"]] = "waiting"
            break
        except (SyncthingError, OSError) as ex:
            log(f"[{r['id']}] FAILED: {ex}")
            outcomes[r["id"]] = f"failed: {ex}"
    return outcomes
