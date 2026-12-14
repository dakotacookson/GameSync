"""Help users add games the catalog misses.

suggestions(): folders on this device that look like saves but are not synced.
rule_for(path): turn a folder the user picked into a rule that also works on
                other devices (environment-relative path, or "next to foo.exe").
"""
import os
import re
import time

from . import catalog, detect, paths

SAVE_DIR_NAMES = {"save", "saves", "savedata", "savegame", "savegames", "saved games", "memcards",
                  "memcard", "battery", "sav", "savefiles", "save files", "gamesaves"}
SAVE_EXTS = {".sav", ".srm", ".mcd", ".mcr", ".gci", ".dsv", ".ps2", ".vmp", ".eep", ".fla",
             ".sra", ".save", ".rxdata", ".savegame", ".sl2", ".ess"}
NOISE = {"microsoft", "google", "mozilla", "nvidia", "nvidia corporation", "amd", "intel", "packages",
         "temp", "crashdumps", "discord", "spotify", "code", "npm", "npm-cache", "pip", "jetbrains",
         "steam", "epicgameslauncher", "adobe", "zoom", "slack", "teams", "gamesync", "syncthing",
         "synctrayzor", "onedrive", "programs", "electron", "chromium", "brave", "opera software",
         "comms", "connecteddevicesplatform", "d3dscache", "fontcache", "squirreltemp", "github desktop",
         "claude", "anthropic", "python", "node", "nuget", "docker", "obs-studio", "vlc", "windowsapps",
         "elevateddiagnostics", "peerdistrepub", "cache", "caches", "logs", "temp", "tmp"}
SKIP_EXES = ("unins", "crash", "update", "vc_redist", "dxsetup", "setup", "launcher_helper",
             "unitycrashhandler", "dotnet", "7z", "reshade")


def _token_bases():
    """(token, absolute folder) pairs, most specific first."""
    home = os.path.expanduser("~")
    pairs = []
    if paths.os_name() == "windows":
        for tok in ("%SAVEDGAMES%", "%DOCUMENTS%"):
            v = paths.expand(tok)
            if v:
                pairs.append((tok, v))
        la = os.environ.get("LOCALAPPDATA")
        if la:
            pairs.append(("%USERPROFILE%/AppData/LocalLow", os.path.join(home, "AppData", "LocalLow")))
            pairs.append(("%LOCALAPPDATA%", la))
        if os.environ.get("APPDATA"):
            pairs.append(("%APPDATA%", os.environ["APPDATA"]))
        pairs.append(("%USERPROFILE%", home))
    else:
        for tok in ("%FLATPAK%", "%XDG_DATA%", "%XDG_CONFIG%", "%DOCUMENTS%"):
            pairs.append((tok, paths.expand(tok)))
        pairs.append(("~", home))
    return [(t, os.path.normpath(p)) for t, p in pairs if p]


def _under(path, base):
    p, b = os.path.normcase(os.path.normpath(path)), os.path.normcase(os.path.normpath(base))
    return p == b or p.startswith(b.rstrip("\\/") + os.sep)


def _stop_dirs():
    """Folders the program search must never climb into (unrelated programs live there)."""
    home = os.path.expanduser("~")
    stops = {os.path.normcase(os.path.normpath(p)) for _, p in _token_bases()}
    stops |= {os.path.normcase(os.path.join(home, n)) for n in ("Desktop", "Downloads", "Documents")}
    return stops


def _exe_beside(path, levels=3):
    """Walk up from path looking for a folder with a program in it."""
    d = os.path.normpath(path)
    stops = _stop_dirs()
    for _ in range(levels + 1):
        if os.path.normcase(d) in stops or os.path.dirname(d) == d:
            break
        try:
            exes = [f for f in os.listdir(d) if f.lower().endswith((".exe", ".appimage", ".x86_64"))
                    and not any(s in f.lower() for s in SKIP_EXES)]
        except OSError:
            exes = []
        if exes:
            def score(f):
                try:
                    return os.path.getsize(os.path.join(d, f))
                except OSError:
                    return 0
            return d, sorted(exes, key=score, reverse=True)
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None, []


def _pretty(name):
    name = os.path.splitext(name)[0]
    name = re.sub(r"[_\-.]+", " ", name)
    name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)
    return name.strip().title() if name.islower() else name.strip()


GENERIC = {"save", "saves", "savedata", "savegame", "savegames", "saved", "saved games", "base", "user",
           "data", "sync", "my games", "renpy", "godot", "app_userdata", "profiles", "profile",
           "default", "steam", "remote", "local", "storage", "memcards", "battery", "sav", "userdata",
           "game", "games", "files", "mods", "slots", "slot"}


def _name_parts(rel):
    """The folder that names the game: the last part of the path that is not generic."""
    parts = [p for p in rel.replace("\\", "/").split("/") if p and p != "."]
    idx = len(parts) - 1
    while idx > 0 and (parts[idx].lower() in GENERIC or re.fullmatch(r"[0-9a-f-]{8,}", parts[idx].lower())):
        idx -= 1
    return parts, idx


def _clean_name(n):
    n = re.sub(r"-\d{6,}$", "", n)                     # Ren'Py adds -<timestamp>
    return _pretty(n)


def rule_for(path):
    """Return {"name", "rule", "explain", "portable": bool} for a folder the user picked."""
    path = os.path.normpath(path)
    osn = paths.os_name()
    for tok, base in _token_bases():
        if _under(path, base) and os.path.normcase(path) != os.path.normcase(base):
            rel = os.path.relpath(path, base).replace("\\", "/")
            first = rel.split("/")[0]
            if tok == "%USERPROFILE%" and first.lower() in ("desktop", "downloads"):
                break                                    # not a standard place: try "next to a program"
            parts, idx = _name_parts(rel)
            game_dir = "/".join(parts[:idx + 1])
            rule = {"path": f"{tok}/{rel}", "installed_if": f"{tok}/{game_dir}"}
            friendly = {"%APPDATA%": "AppData\\Roaming", "%LOCALAPPDATA%": "AppData\\Local",
                        "%DOCUMENTS%": "Documents", "%SAVEDGAMES%": "Saved Games",
                        "%USERPROFILE%": "your user folder"}.get(tok, tok)
            return {"name": _clean_name(parts[idx]), "rule": rule, "os": osn, "portable": True,
                    "explain": f"In {friendly}\\{rel.replace('/', chr(92))} for whoever is signed in, on any {osn.title()} device."}
    d, exes = _exe_beside(path)
    if d:
        rel = os.path.relpath(path, d).replace("\\", "/")
        exe = exes[0]
        return {"name": _pretty(exe) if len(os.path.splitext(exe)[0]) > 4 else _pretty(os.path.basename(d)),
                "rule": {"exe": [exe.lower()], "save": rel}, "os": osn, "portable": True,
                "explain": f"In {'the program folder' if rel == '.' else rel} next to {exe}, wherever it is installed and on any drive."}
    parts, idx = _name_parts(path)
    return {"name": _clean_name(parts[idx]) if parts else "New game", "rule": {"path": path.replace("\\", "/")}, "os": osn,
            "portable": False,
            "explain": "At this exact folder. Other devices need their own location added."}


def suggestions(managed_paths, dismissed=(), limit=40):
    """Folders that look like saves and are not managed yet."""
    managed = [os.path.normcase(os.path.normpath(p)) for p in list(managed_paths) + list(dismissed) if p]
    cutoff = time.time() + 86400

    def is_managed(p):
        n = os.path.normcase(os.path.normpath(p))
        return any(n == m or n.startswith(m + os.sep) or m.startswith(n + os.sep) for m in managed)

    found = {}

    def consider(d, files, reason):
        if is_managed(d) or d in found:
            return
        newest = 0.0
        for f in files[:200]:
            try:
                m = os.stat(os.path.join(d, f)).st_mtime
                if m < cutoff:
                    newest = max(newest, m)
            except OSError:
                pass
        found[d] = {"path": d, "files": len(files), "newest": newest, "reason": reason,
                    **rule_for(d)}

    def walk(root, depth, max_depth):
        try:
            entries = list(os.scandir(root))
        except OSError:
            return
        files = [e.name for e in entries if e.is_file(follow_symlinks=False)]
        name = os.path.basename(root).lower()
        if depth > 0 and files:
            if name in SAVE_DIR_NAMES:
                consider(root, files, f"folder named '{os.path.basename(root)}'")
            elif sum(1 for f in files if os.path.splitext(f)[1].lower() in SAVE_EXTS) >= 1:
                consider(root, files, "contains save files")
        if depth >= max_depth:
            return
        for e in entries:
            if e.is_dir(follow_symlinks=False):
                low = e.name.lower()
                if low in NOISE or low.startswith((".", "$")) or low in detect.SKIP_DIRS:
                    continue
                walk(e.path, depth + 1, max_depth)

    for _, base in _token_bases():
        if os.path.isdir(base) and not base.endswith(os.path.expanduser("~")):
            walk(base, 0, 3)
    for root, depth in detect.default_library_roots():
        walk(root, 0, min(depth, 4))
    # Keep only the outermost of nested suggestions (e.g. a save folder and its 'sync' subfolder).
    keys = sorted(found, key=len)
    kept = []
    for k in keys:
        nk = os.path.normcase(k)
        if not any(nk.startswith(os.path.normcase(o).rstrip("\\/") + os.sep) for o in kept):
            kept.append(k)
    out = sorted((found[k] for k in kept), key=lambda s: s["newest"], reverse=True)
    return out[:limit]


def unique_id(name):
    base = catalog.slug(name)
    existing = {e["id"] for e in catalog.load()[0]}
    eid, n = base, 2
    while eid in existing:
        eid, n = f"{base}-{n}", n + 1
    return eid
