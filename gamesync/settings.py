"""Per-device settings (never synced: they hold this device's API keys)."""
import json
import os
import socket

from . import paths

DEFAULTS = {
    "device_name": socket.gethostname(),
    "server": {"url": "", "api_key": "", "storage_root": "/storage"},
    "local_config": "",          # path to this device's Syncthing config.xml; blank = find it
    # This device's Syncthing, when its config file cannot be read (Android: Syncthing-Fork).
    "local": {"url": "", "api_key": ""},
    "library_roots": [],         # extra folders to search for emulators and ports
    "rom_folders": [],
    # Share the server's address and API key with the household's other devices through the
    # synced catalog folder, so they connect without typing it (off unless the user turns it on).
    "share_server": False,
    "remove_unused_folders": True,   # SaveFerry owns Syncthing: unused folders are removed
    "gamesync_drives_sync": True,    # folders stay paused; SaveFerry opens each sync window
    "sync_check_s": 900,             # safety check; saves are collected the moment the server has them
    # Which Syncthing this device uses: "auto" (a separate one if there is one, else the
    # built-in one), "builtin" or "existing" (SyncTrayzor, a normal install, Syncthing-Fork).
    "syncthing_mode": "auto",
    # Hub mode (Windows/Linux): this machine keeps every device's saves in storage_root and
    # devices join it through an approval queue (see hub.py).
    "hub": {"enabled": False, "storage_root": "", "name": ""},
    "hub_auto_join": True,           # with no server set, find a hub on the home network and ask to join
    "steamgriddb_key": "",           # optional: better box art from SteamGridDB
    "auto_apply": False,         # False = show the plan and wait for "Apply"
    "interval_s": 300,           # how often the background agent rescans
    "ui_port": 8765,
}


def path():
    return os.path.join(paths.data_dir(), "settings.json")


def load():
    s = json.loads(json.dumps(DEFAULTS))
    try:
        with open(path(), encoding="utf-8") as fh:
            data = json.load(fh)
        for k, v in data.items():
            if isinstance(v, dict) and isinstance(s.get(k), dict):
                s[k].update(v)
            else:
                s[k] = v
    except (OSError, ValueError):
        pass
    return s


def save(s):
    tmp = path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(s, fh, indent=2)
    os.replace(tmp, path())


def update(**values):
    """Change only these settings, on the file as it is now (never a stale copy of the rest)."""
    s = load()
    s.update(values)
    save(s)
    return s


def public(s):
    """Settings safe to show in the UI (API keys hidden)."""
    out = json.loads(json.dumps(s))
    if out.get("server", {}).get("api_key"):
        out["server"]["api_key"] = "set"
    if out.get("builtin"):
        out["builtin"] = {"port": out["builtin"].get("port")}     # its key and login stay private
    if out.get("steamgriddb_key"):
        out["steamgriddb_key"] = "set"
    if out.get("local", {}).get("api_key"):
        out["local"]["api_key"] = "set"
    return out
