"""Glue: connect to both Syncthings, build a plan, apply it."""
import datetime as dt
import os
import threading

from . import catalog, engine, paths, settings as settings_mod
from .syncthing import Syncthing, SyncthingError, find_local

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
        except SyncthingError as ex:
            raise SyncthingError(f"No running Syncthing found on this device at {loc['url']}: {ex}")
    else:
        local = find_local(s.get("local_config") or None)
    server = None
    srv = s.get("server", {})
    if srv.get("url") and srv.get("api_key"):
        server = Syncthing(srv["url"], srv["api_key"], name="server")
    return local, server, s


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
        except (SyncthingError, OSError) as ex:
            log(f"[{r['id']}] FAILED: {ex}")
            outcomes[r["id"]] = f"failed: {ex}"
    return outcomes
