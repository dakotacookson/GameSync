"""Glue: connect to both Syncthings, build a plan, apply it."""
import datetime as dt
import json
import os
import threading
import time

from . import bundled, catalog, engine, paths, settings as settings_mod
from .syncthing import Syncthing, SyncthingError, Unreachable, find_local

LOG_FILE = os.path.join(paths.data_dir(), "saveferry.log")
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
    """(this device's Syncthing, the server's Syncthing or None, settings).

    This device's Syncthing is either a separate one the user already has (SyncTrayzor, a normal
    install, Syncthing-Fork, or one given by address and key) or SaveFerry's built-in one; see
    bundled.resolve_mode. A separate one that is not answering is waited for, never replaced."""
    s = s or settings_mod.load()
    local = None
    existing_error = None
    if s.get("syncthing_mode", "auto") != "builtin" and s.get("syncthing_resolved") != "builtin":
        loc = s.get("local") or {}
        if loc.get("url") and loc.get("api_key"):
            local = Syncthing(loc["url"], loc["api_key"], name="this device")
            try:
                local.my_id()
            except Unreachable:
                if bundled.resolve_mode(s, True) == "existing":
                    raise                    # off or asleep: wait for it, not a setup problem
                local = None
            except SyncthingError as ex:
                raise SyncthingError(f"No running Syncthing found on this device at {loc['url']}: {ex}")
        else:
            try:
                local = find_local(s.get("local_config") or None)
            except SyncthingError as ex:
                existing_error = ex
    hub_mode = bool(s.get("hub", {}).get("enabled"))
    mode = "builtin" if hub_mode else bundled.resolve_mode(s, local is not None)
    if mode == "existing":
        if local is None:
            raise existing_error or SyncthingError("No running Syncthing found on this device.")
    else:
        url, key = bundled.DEVICE.ensure_running(s, log=log)
        local = Syncthing(url, key, name="this device")
        if not bundled.DEVICE.configured:
            _wait_ready(local)
            bundled.first_start_settings(local, device_on_hub=bundled.plays_here(s))
            bundled.DEVICE.configured = True
    if not hub_mode and s.get("syncthing_resolved") != mode and s.get("syncthing_mode", "auto") == "auto":
        s["syncthing_resolved"] = mode
        settings_mod.update(syncthing_resolved=mode)
    server = None
    srv = s.get("server", {})
    if hub_mode and not bundled.plays_here(s):
        return local, None, s                         # the hub is everyone's server, not a device
    if srv.get("url") and srv.get("api_key"):
        server = Syncthing(srv["url"], srv["api_key"], name="server", pin=_hub_cert(srv))
    return local, server, s


def _hub_cert(srv):
    """The hub's certificate fingerprint. Devices that joined before SaveFerry remembered it
    learn it on their next connection."""
    if not srv.get("hub"):
        return None                                  # a plain Syncthing server, not a hub
    if srv.get("hub_cert"):
        return srv["hub_cert"]
    import urllib.parse
    from . import pin
    try:
        u = urllib.parse.urlsplit(srv["url"])
        cert = pin.fingerprint(u.hostname, u.port or 443)
    except OSError:
        return None
    settings_mod.update(server=dict(settings_mod.load().get("server") or {}, hub_cert=cert))
    return cert


def connect_hub(s=None):
    """The hub's own Syncthing (on a hub). On a hub that only keeps saves this is the same one
    connect() returns; on a hub that also plays games it is a second, separate one."""
    s = s or settings_mod.load()
    inst = bundled.instance_for_hub(s)
    url, key = inst.ensure_running(s, log=log)
    st = Syncthing(url, key, name="the hub")
    if not inst.configured:
        _wait_ready(st)
        bundled.first_start_settings(st)
        inst.configured = True
    return st


def _wait_ready(st, timeout=60):
    end = time.time() + timeout
    while True:
        try:
            st.my_id()
            return
        except (Unreachable, SyncthingError):
            if time.time() > end:
                raise Unreachable("The built-in Syncthing did not start in time; trying again shortly",
                                  who="this device")
            time.sleep(1)


def share_server_connection(p, s):
    """On a device that is connected to the server: when the user allows it, put the server's
    address and key in the synced catalog and offer the catalog folder to every device the
    server knows, so a new phone or handheld can connect without typing the server's key."""
    ctx = p["ctx"]
    path = os.path.join(catalog.catalog_dir(), catalog.SERVER_FILE)
    if not s.get("share_server") or s.get("server", {}).get("hub"):
        # (a hub gives each device its own key through its approval queue: never shared)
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
        log("Shared the server connection with your other devices (through the SaveFerry catalog)")
    try:
        f = ctx.server.folder(catalog.CATALOG_FOLDER_ID)
    except SyncthingError:
        return                                        # catalog folder not created yet
    have = {d["deviceID"] for d in f.get("devices", [])}
    new = [d for d in ctx.server.devices() if d["deviceID"] not in have and d["deviceID"] != ctx.server_id]
    if new:
        f["devices"] += [{"deviceID": d["deviceID"]} for d in new]
        ctx.server.put_folder(f)
        log("Offered the SaveFerry catalog to " + ", ".join(d.get("name") or d["deviceID"][:7] for d in new))


def bootstrap_server(s):
    """On a device without server details: accept the SaveFerry catalog when a connected device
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
    f.update({"id": catalog.CATALOG_FOLDER_ID, "label": "SaveFerry catalog", "path": catalog.catalog_dir(),
              "type": "sendreceive", "devices": [{"deviceID": local.my_id()}] +
              [{"deviceID": dev} for dev in offers]})
    local.put_folder(f)
    log("Accepted the SaveFerry catalog from your server; waiting for its details to arrive")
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
            log(f"[{r['id']}] Paused: {ex.who} went offline. SaveFerry continues when it is back.")
            outcomes[r["id"]] = "waiting"
            break
        except (SyncthingError, OSError) as ex:
            log(f"[{r['id']}] FAILED: {ex}")
            outcomes[r["id"]] = f"failed: {ex}"
    return outcomes
