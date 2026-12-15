"""The catalog: what to look for, and where it lives on the NAS.

Three layers, later ones win:
  1. builtin_catalog.json   ships with the app, generic, for everyone
  2. custom entries         <catalog dir>/<id>.json, added from any device
  3. site.json              <catalog dir>/site.json, this household's overrides,
                            e.g. mapping an entry onto an existing NAS folder

The catalog dir is itself a Syncthing folder (CATALOG_FOLDER_ID), so custom
entries and site overrides reach every device. One file per entry means two
devices editing different entries can never conflict.
"""
import json
import os
import re

from . import paths

CATALOG_FOLDER_ID = "gs-catalog"
CATALOG_SERVER_DIR = "_gamesync/catalog"
BUILTIN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "builtin_catalog.json")
SITE_FILE = "site.json"


def catalog_dir():
    if paths.os_name() == "android":
        # Syncthing-Fork is a separate app and cannot see SaveFerry's private files, so the
        # synced catalog lives in shared storage.
        d = paths.expand("%SDCARD%/SaveFerry/catalog")
        old = paths.expand(f"%SDCARD%/{paths.OLD_APP_NAME}/catalog")
        if not os.path.isdir(d) and os.path.isdir(old):
            d = old                      # made under the app's earlier name: Syncthing-Fork syncs it there
    else:
        d = os.path.join(paths.data_dir(), "catalog")
    os.makedirs(d, exist_ok=True)
    return d


def slug(s):
    s = re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")
    return s or "entry"


def validate(entry):
    errs = []
    if not entry.get("id") or slug(entry["id"]) != entry["id"]:
        errs.append("id must be lower-case letters, digits and dashes")
    if not entry.get("name"):
        errs.append("name is required")
    plats = entry.get("platforms")
    if not isinstance(plats, dict) or not any(plats.get(k) for k in ("windows", "linux", "android")):
        errs.append("at least one platform needs a save-location rule")
    for osn, rules in (plats or {}).items():
        for r in rules or []:
            if not any(k in r for k in ("path", "exe", "config", "find")):
                errs.append(f"{osn}: each rule needs path, exe, config or find")
            if "config" in r and "key" not in r:
                errs.append(f"{osn}: a config rule needs a key")
    return errs


def normalise(entry):
    entry = dict(entry)
    entry["id"] = slug(entry.get("id") or entry.get("name", ""))
    entry.setdefault("kind", "game")
    entry.setdefault("folder_id", "gs-" + entry["id"])
    entry.setdefault("server_dir", entry["id"])
    entry.setdefault("ignore", [])
    plats = entry.setdefault("platforms", {})
    for k in ("windows", "linux", "android"):
        plats.setdefault(k, [])
    return entry


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def load_builtin():
    data = _read_json(BUILTIN_FILE, {"entries": [], "families": []})
    for e in data.get("entries", []):
        e["origin"] = "built-in"
    return data.get("entries", []), data.get("families", [])


# Other shared data kept in the synced catalog folder; never read as catalog entries.
SERVER_FILE = "server.json"          # the server's address and key, shared with the user's devices
RESERVED_FILES = {SITE_FILE, "meta_overrides.json", "links.json", SERVER_FILE}


def load_custom():
    entries, families = [], []
    d = catalog_dir()
    for f in sorted(os.listdir(d)):
        if not f.endswith(".json") or f in RESERVED_FILES or ".sync-conflict-" in f:
            continue
        e = _read_json(os.path.join(d, f), None)
        if not isinstance(e, dict) or not (e.get("id") or e.get("family")):
            continue                     # not a catalog entry (data from a newer version?)
        if "family" in e:
            families.append(e)
        else:
            e["origin"] = "custom"
            entries.append(e)
    return entries, families


def load_site():
    return _read_json(os.path.join(catalog_dir(), SITE_FILE), {"overrides": {}})


def apply_site(entries, site=None):
    """Apply household overrides (folder IDs, NAS folder names, extra ignores)."""
    site = site or load_site()
    ov = site.get("overrides", {})
    out = []
    for e in entries:
        o = ov.get(e["id"])
        if o:
            e = dict(e)
            for k in ("folder_id", "server_dir", "name"):
                if o.get(k):
                    e[k] = o[k]
            if o.get("ignore"):
                e["ignore"] = list(e.get("ignore", [])) + list(o["ignore"])
            if o.get("disabled"):
                continue
        out.append(e)
    return out


def load():
    """Return (entries, families): built-in merged with custom, overrides not yet applied
    (call apply_site after family expansion, since generated entries can be overridden too)."""
    b_entries, b_families = load_builtin()
    c_entries, c_families = load_custom()
    by_id = {}
    for e in b_entries + c_entries:                 # custom replaces built-in with the same id
        if e.get("deleted"):
            by_id.pop(slug(e.get("id")), None)
            continue
        e = normalise(e)
        by_id[e["id"]] = e
    fam_by_id = {f["family"]: f for f in b_families + c_families}
    return list(by_id.values()), list(fam_by_id.values())


def save_entry(entry):
    entry = normalise(entry)
    entry.pop("origin", None)
    errs = validate(entry)
    if errs:
        raise ValueError("; ".join(errs))
    _write_json(os.path.join(catalog_dir(), entry["id"] + ".json"), entry)
    return entry


def save_site(site):
    _write_json(os.path.join(catalog_dir(), SITE_FILE), site)


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)
