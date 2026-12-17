"""Find where each catalog entry keeps its saves on this device.

Each catalog entry has, per OS, a list of rules. A rule is one of:

  {"path": "%APPDATA%/yuzu/nand/user/save", "installed_if": "%APPDATA%/yuzu"}
      A fixed location. Counts as installed if installed_if (or the path) exists.

  {"exe": ["citron.exe", "yuzu.exe"], "save": "user/nand/user/save", "installed_if": "user"}
      A portable install: look for the program in the library folders, then the
      save folder is relative to the program's folder.

  {"exe": ["retroarch.exe"], "config": "retroarch.cfg", "key": "savefile_directory",
   "fallback": "saves"}
  {"config": "%APPDATA%/Azahar/config/qt-config.ini", "key": "sdmc_directory",
   "append": "Nintendo 3DS"}
      Read the save folder out of the emulator's own settings file
      (ini, toml or cfg style "key = value"). Relative values resolve against the
      program folder; a leading ":" (RetroArch style) means the program folder too.

Every rule may also carry "append" (a subfolder added to the result).
"""
import glob
import os
import re
import string

from . import paths

SKIP_DIRS = {"windows", "$recycle.bin", "system volume information", "node_modules", ".git",
             "__pycache__", "shadercache", "shader_cache", "logs", "cache", "dist"}


WIN_SKIP_AT_DRIVE_ROOT = {"windows", "program files", "program files (x86)", "programdata", "users",
                          "$recycle.bin", "system volume information", "recovery", "perflogs",
                          "msocache", "windowsapps", "$windows.~bt", "$windows.~ws", "intel", "amd",
                          "nvidia", "drivers", "$sysreset", "config.msi"}


def _fixed_drives():
    out = []
    try:
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for i, letter in enumerate(string.ascii_uppercase):
            if mask & (1 << i):
                root = f"{letter}:\\"
                # 3 = fixed disk; skip network, optical and removable drives.
                if ctypes.windll.kernel32.GetDriveTypeW(root) == 3:
                    out.append(root)
    except (AttributeError, OSError):
        out = [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
    return out


def _steam_libraries():
    """Steam library folders (steamapps/common), on any OS."""
    vdfs = []
    if paths.os_name() == "windows":
        for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
            if base:
                vdfs.append(os.path.join(base, "Steam", "steamapps", "libraryfolders.vdf"))
    else:
        home = os.path.expanduser("~")
        vdfs += [os.path.join(home, ".steam", "steam", "steamapps", "libraryfolders.vdf"),
                 os.path.join(home, ".local", "share", "Steam", "steamapps", "libraryfolders.vdf"),
                 os.path.join(home, ".var", "app", "com.valvesoftware.Steam", ".local", "share", "Steam",
                              "steamapps", "libraryfolders.vdf")]
    libs = []
    for v in vdfs:
        try:
            with open(v, encoding="utf-8", errors="replace") as fh:
                for m in re.finditer(r'"path"\s+"([^"]+)"', fh.read()):
                    libs.append(os.path.join(m.group(1).replace("\\\\", "\\"), "steamapps", "common"))
        except OSError:
            pass
    return libs


def _registry_install_dirs():
    """InstallLocation of every installed program (Windows)."""
    out = []
    try:
        import winreg
    except ImportError:
        return out
    hives = [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
             (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
             (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")]
    for hive, key in hives:
        try:
            with winreg.OpenKey(hive, key) as k:
                for i in range(winreg.QueryInfoKey(k)[0]):
                    try:
                        with winreg.OpenKey(k, winreg.EnumKey(k, i)) as sk:
                            loc, _ = winreg.QueryValueEx(sk, "InstallLocation")
                            if loc and os.path.isdir(loc.strip('"')):
                                out.append(loc.strip('"'))
                    except OSError:
                        continue
        except OSError:
            continue
    return out


def default_library_roots():
    """(folder, depth) pairs searched for portable emulators and ports, on every drive."""
    roots = []
    home = os.path.expanduser("~")
    if paths.os_name() == "windows":
        for d in _fixed_drives():
            roots.append((d, 4))                       # the whole drive, system folders skipped
        for pf in {os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")}:
            if pf:
                roots.append((pf, 4))            # e.g. Steam\Games\<emulator>\citron.exe
        roots += [(os.path.join(home, n), 4) for n in ("Desktop", "Downloads", "Documents", "Games")]
        roots.append((os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"), 3))
        roots += [(p, 1) for p in _registry_install_dirs()]
    elif paths.os_name() == "android":
        # Internal storage and every SD card / USB drive mounted under /storage.
        try:
            roots += [(os.path.join("/storage", d), 4) for d in os.listdir("/storage")
                      if d not in ("self", "emulated")]
        except OSError:
            pass
        roots.append(("/storage/emulated/0", 4))
        return [(r, depth) for r, depth in roots if os.path.isdir(r)]
    else:
        roots += [(os.path.join(home, n), 4) for n in ("Games", "Emulation", "Applications", "Desktop",
                                                         "Downloads", "opt", "bin")]
        roots += [("/opt", 3), ("/usr/games", 1)]
        for media in ("/run/media", "/media", "/mnt"):  # extra drives and SD cards
            roots.append((media, 5))
        roots += [(os.path.join(p, "drive_c"), 4) for p in wine_prefixes()]   # Windows programs
    roots += [(p, 3) for p in _steam_libraries()]
    return [(r, depth) for r, depth in roots if r and os.path.isdir(r)]


class ExeIndex:
    """Program name -> folders containing it, searched across the library roots.

    Only names in `wanted` are recorded. Folders containing a file with one of the
    `marker_exts` (such as .o2r for libultraship ports) are recorded too.
    """

    def __init__(self, roots, wanted=None, marker_exts=(".o2r",)):
        self.wanted = {w.lower() for w in wanted} if wanted else None
        self.marker_exts = tuple(marker_exts)
        self.by_name, self.markers, self._seen = {}, {}, set()
        for r, depth in roots:
            self._walk(r, 0, depth, top=r)

    def _walk(self, d, depth, max_depth, top):
        key = os.path.normcase(os.path.abspath(d))
        if key in self._seen:
            return
        self._seen.add(key)
        try:
            entries = list(os.scandir(d))
        except OSError:
            return
        at_drive_root = depth == 0 and len(top) <= 3
        for e in entries:
            try:
                if e.is_file(follow_symlinks=False):
                    n = e.name.lower()
                    if self.wanted is None or n in self.wanted:
                        self.by_name.setdefault(n, []).append(d)
                    if n.endswith(self.marker_exts):
                        self.markers.setdefault(os.path.splitext(n)[1], set()).add(d)
                elif e.is_dir(follow_symlinks=False) and depth < max_depth:
                    low = e.name.lower()
                    if low in SKIP_DIRS or low.startswith("."):
                        continue
                    if at_drive_root and low in WIN_SKIP_AT_DRIVE_ROOT:
                        continue
                    self._walk(e.path, depth + 1, max_depth, top)
            except OSError:
                continue

    def find(self, names):
        out = []
        for n in names:
            for d in self.by_name.get(n.lower(), []):
                if d not in out:
                    out.append(d)
        return out


def wanted_names(entries, families=()):
    names = set(DISTRO_PROGRAMS)
    for e in list(entries) + list(families):
        for rules in (e.get("platforms") or {}).values():
            for r in rules or []:
                names.update(x.lower() for x in r.get("exe", []))
    return names


def _marker_matches(rule, exe_index, known_exes=frozenset()):
    """Folders holding a marker file type (e.g. .o2r = a libultraship port), named after
    the program found beside it. Checked on disk now (the drive index can be stale), and a
    program a catalog entry already names is that entry's install, never a new game."""
    out = []
    for d in sorted(exe_index.markers.get(rule["marker"], ())):
        try:
            names = os.listdir(d)
        except OSError:
            continue
        if not any(f.lower().endswith(rule["marker"]) for f in names):
            continue
        exes = [f for f in names if f.lower().endswith((".exe", ".appimage")) and "unins" not in f.lower()]
        if not exes or any(f.lower() in known_exes for f in exes):
            continue
        name = os.path.splitext(sorted(exes, key=len)[0])[0]
        if rule.get("file"):
            # One save file beside the program (libultraship's EEPROM: default.sav): the folder
            # is synced with everything but that file ignored.
            if os.path.isfile(os.path.join(d, rule["file"])):
                out.append((d, name, ".", ["!/" + rule["file"], "*"]))
            continue
        for sub in rule.get("saves", []):
            if os.path.isdir(os.path.join(d, sub)):
                out.append((d, name, sub, None))
                break
    return out


def expand_families(families, entries, exe_index=None, osn=None, claimed_paths=()):
    """Turn family rules (e.g. every '*Recompiled' folder) into entries for this device.

    IDs come from the matched folder name, so the same game gets the same ID on
    every device and OS. Explicit catalog entries win over generated ones, both by
    ID and by save folder.
    """
    osn = osn or paths.os_name()
    taken = {e["id"] for e in entries}
    claimed = {os.path.normcase(p) for p in claimed_paths if p}
    out = []
    for fam in families:
        for rule in (fam.get("platforms") or {}).get(osn) or []:
            if "marker" in rule:
                if exe_index is None:
                    continue
                known = {x.lower() for e in entries for rules in (e.get("platforms") or {}).values()
                         for r in rules or [] for x in (r.get("exe") or [])}
                for d, name, sub, ignore in _marker_matches(rule, exe_index, known):
                    save = os.path.normpath(os.path.join(d, sub))
                    if os.path.normcase(save) in claimed or os.path.normcase(d) in claimed:
                        continue
                    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
                    eid = fam.get("id_template", "{slug}").format(slug=slug)
                    if eid in taken:
                        continue
                    taken.add(eid)
                    out.append({
                        "id": eid, "folder_id": "gs-" + eid, "server_dir": eid,
                        "name": fam.get("name_template", "{name}").format(name=name),
                        "kind": fam.get("kind", "game"), "family": fam["family"],
                        "meta": dict(fam.get("meta") or {}, game=name, **({"system": "n64"} if ignore else {})),
                        "confidence": fam.get("confidence", "unverified"),
                        "ignore": ignore or fam.get("ignore", []),
                        "platforms": {osn: [{"path": save, "installed_if": d}]},
                    })
                continue
            pattern = paths.expand(rule["glob"])
            if not pattern:
                continue
            for m in sorted(glob.glob(pattern)):
                if not os.path.isdir(m):
                    continue
                name = os.path.basename(m.rstrip("\\/"))
                if rule.get("require") and not os.path.exists(os.path.join(m, rule["require"])):
                    continue
                slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
                eid = fam.get("id_template", "{slug}").format(slug=slug)
                if eid in taken:
                    continue
                taken.add(eid)
                game = (fam.get("names") or {}).get(name.lower(), name)
                meta = dict(fam.get("meta") or {})
                if meta.pop("game_from_name", False):
                    meta["game"] = game
                out.append({
                    "id": eid, "folder_id": "gs-" + eid, "server_dir": eid,
                    "meta": meta,
                    "name": fam.get("name_template", "{name}").format(name=game),
                    "kind": fam.get("kind", "game"), "family": fam["family"],
                    "confidence": fam.get("confidence", "verified"),
                    "ignore": fam.get("ignore", []),
                    "platforms": {osn: [{"path": os.path.join(m, rule.get("save", "")),
                                         "installed_if": m,
                                         "unverified": bool(rule.get("unverified"))}]},
                })
    return out


_KEY_CACHE = {}


def read_config_value(file, key):
    """Return the value of `key = value` / `key=value` in an ini/toml/cfg file."""
    if not file or not os.path.isfile(file):
        return None
    pat = _KEY_CACHE.get(key)
    if pat is None:
        pat = _KEY_CACHE[key] = re.compile(r'^\s*' + re.escape(key) + r'\s*=\s*"?(.*?)"?\s*$')
    try:
        with open(file, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = pat.match(line)
                if m:
                    return m.group(1).strip()
    except OSError:
        return None
    return None


def _resolve_value(value, base_dir):
    if value is None or value == "" or value.lower() == "default":
        return None
    if value.startswith(":"):                      # RetroArch: ":\saves" = program folder
        value = value[1:].lstrip("\\/")
        return os.path.normpath(os.path.join(base_dir, value)) if base_dir else None
    value = paths.expand(value)
    if value is None:
        return None
    if not os.path.isabs(value):
        if not base_dir:
            return None
        value = os.path.join(base_dir, value)
    return os.path.normpath(value)


def _join(p, sub):
    return os.path.normpath(os.path.join(p, sub)) if (p and sub) else p


def _expand_globs(cands):
    """A '*' in a save path means 'pick among matching folders' (e.g. a Switch profile ID,
    which is random per install and must stay outside the synced folder)."""
    out = []
    for c in cands:
        if "*" not in c["path"]:
            out.append(c)
            continue
        for m in glob.glob(c["path"]):
            if os.path.isdir(m):
                out.append(dict(c, path=os.path.normpath(m)))
    return out


# All-in-one emulation setups keep every emulator's saves under their own folder, laid out by
# system (Batocera /userdata/saves, RetroBat <install>/saves, RetroDECK <user folder>/retrodeck/saves,
# EmuDeck's Emulation/saves links). Their layouts are not documented in full, so save folders are
# recognised inside them by their own shape ('find' rules), never by a guessed path.
DISTRO_ROOTS = {
    "linux": ["~/retrodeck/saves", "/run/media/*/retrodeck/saves", "/run/media/*/*/retrodeck/saves",
              "/userdata/saves", "~/Emulation/saves", "/run/media/*/Emulation/saves"],
    "windows": ["C:/RetroBat/saves", "D:/RetroBat/saves", "E:/RetroBat/saves"],
}
DISTRO_PROGRAMS = {"retrobat.exe": "saves"}      # a RetroBat installed anywhere: the folder beside it


def _find_roots(exe_index=None):
    """Storage searched by 'find' rules: on Android, internal storage plus every SD card or
    USB drive; on Windows and Linux, the save folders of all-in-one emulation setups."""
    if paths.os_name() != "android":
        roots = []
        for pat in DISTRO_ROOTS.get(paths.os_name(), []):
            roots += glob.glob(os.path.expanduser(pat))
        if exe_index is not None:
            for exe, sub in DISTRO_PROGRAMS.items():
                roots += [os.path.join(d, sub) for d in exe_index.find([exe])]
        out = []
        for r in roots:
            if os.path.isdir(r) and paths.canonical(r) not in {paths.canonical(x) for x in out}:
                out.append(r)
        return out
    roots = [paths.expand("%SDCARD%")]
    try:
        roots += [os.path.join("/storage", d) for d in os.listdir("/storage") if d not in ("self", "emulated")]
    except OSError:
        pass
    return [r for r in roots if r and os.path.isdir(r)]


def eval_rule(rule, exe_index):
    out = _expand_globs(_eval_rule(rule, exe_index))
    if rule.get("match"):
        # Only folders of the right shape count (e.g. a PS3 user folder is 8 digits, a Xenia
        # profile 16 hex digits and never all zeros).
        pat = re.compile(rule["match"])
        out = [c for c in out if pat.search(c["path"].replace("\\", "/").rstrip("/"))]
    for c in out:
        c["unverified"] = bool(rule.get("unverified"))
        if rule.get("note"):
            c["via"] += f" ({rule['note']})"
    return out


# --------------------------------------------------------------------------- Linux packaging
# The same app can be installed many ways on Linux. Every Linux rule is also tried inside
# Flatpak and Snap sandboxes and portable AppImage homes, and every Windows rule inside each
# Wine, Proton, Bottles, Lutris or Heroic prefix, so no catalog entry needs a rule per package.

WIN_TOKENS = {"%USERPROFILE%": "", "%APPDATA%": "AppData/Roaming", "%LOCALAPPDATA%": "AppData/Local",
              "%DOCUMENTS%": "Documents", "%SAVEDGAMES%": "Saved Games"}
RULE_KEYS = ("path", "installed_if", "config", "relative_to")
_env_cache = {"t": 0.0, "v": None}


def wine_prefixes():
    """Wine prefixes on this device (folders holding drive_c)."""
    home = os.path.expanduser("~")
    pats = [os.path.join(home, ".wine"),
            os.path.join(home, ".local/share/bottles/bottles/*"),
            os.path.join(home, ".var/app/com.usebottles.bottles/data/bottles/bottles/*"),
            os.path.join(home, "Games/*"), os.path.join(home, "Games/Heroic/Prefixes/*/*"),
            os.path.join(home, ".local/share/lutris/prefixes/*")]
    for lib in _steam_libraries():                            # <library>/steamapps/common
        pats.append(os.path.join(glob.escape(os.path.dirname(lib)), "compatdata", "*", "pfx"))
    out, seen = [], set()
    for pat in pats:
        for d in glob.glob(pat):
            key = paths.canonical(d)
            if key not in seen and os.path.isdir(os.path.join(d, "drive_c", "users")):
                seen.add(key)
                out.append(d)
    return out


def appimage_homes():
    """Portable AppImages: an X.AppImage.home folder beside the AppImage is its home folder."""
    home = os.path.expanduser("~")
    out = []
    for base in ("Applications", "Games", "Downloads", "Desktop", "bin", "Emulation", "opt", "AppImages"):
        for depth in ("", "*"):
            for h in glob.glob(os.path.join(home, base, depth, "*.[Aa]pp[Ii]mage.home")):
                if os.path.isdir(h):
                    cfg = h[:-len(".home")] + ".config"
                    out.append((h, cfg if os.path.isdir(cfg) else os.path.join(h, ".config")))
    return out


def _environments():
    if _env_cache["v"] is None or _env_cache["t"] < __import__("time").time() - 60:
        _env_cache.update(t=__import__("time").time(), v=(wine_prefixes(), appimage_homes()))
    return _env_cache["v"]


def _swap(rule, mapping, note):
    """A copy of `rule` with each token mapped; None when a key uses a token not in `mapping`
    or no token at all (a fixed drive path)."""
    out = dict(rule, note=note)
    used = False
    for k in RULE_KEYS:
        v = rule.get(k)
        if not isinstance(v, str):
            continue
        for tok, rep in mapping.items():
            if v.startswith(tok):
                out[k] = rep + v[len(tok):]
                used = True
                break
        else:
            if "%" in v or k in ("path", "config"):
                return None
    return out if used else None


def linux_variants(entry):
    """Extra rules for an entry on Linux: its Linux rules in Flatpak, Snap and AppImage homes,
    its Windows rules in Wine-style prefixes (portable Windows installs are found by the
    program search, which includes every prefix's drive_c)."""
    plats = entry.get("platforms") or {}
    out = []
    prefixes, homes = _environments()
    for r in plats.get("linux") or []:
        if any("%FLATPAK%" in str(r.get(k, "")) for k in RULE_KEYS) or not any(k in r for k in ("path", "config")):
            continue
        maps = [({"%XDG_CONFIG%": "%FLATPAK%/*/config", "%XDG_DATA%": "%FLATPAK%/*/data"}, "Flatpak"),
                ({"%XDG_CONFIG%": "~/snap/*/current/.config", "%XDG_DATA%": "~/snap/*/current/.local/share"}, "Snap")]
        maps += [({"%XDG_CONFIG%": glob.escape(cfg), "%XDG_DATA%": glob.escape(os.path.join(h, ".local", "share")),
                   "~/": glob.escape(h) + "/"}, "portable AppImage") for h, cfg in homes]
        for mapping, note in maps:
            v = _swap(r, mapping, note)
            if v:
                v.setdefault("installed_if", v.get("path") or v.get("config"))
                if "*" not in v["installed_if"] and note != "portable AppImage":
                    continue
                out.append(v)
    for r in plats.get("windows") or []:
        if "exe" in r:
            out.append(dict(r, note="Windows program on Linux"))
            continue
        for pfx in prefixes:
            users = glob.escape(os.path.join(pfx, "drive_c", "users")) + "/*"
            mapping = {tok: users + ("/" + sub if sub else "") for tok, sub in WIN_TOKENS.items()}
            v = _swap(r, mapping, "inside a Wine/Proton prefix")
            if v:
                v["installed_if"] = v.get("installed_if") or v.get("path") or v.get("config")
                out.append(v)
    return out


def _eval_rule(rule, exe_index):
    """Return candidate dicts: {path, installed, via}."""
    out = []
    append = rule.get("append")

    if "exe" in rule:
        for d in exe_index.find(rule["exe"]):
            marker = rule.get("installed_if")
            if marker and not os.path.exists(os.path.join(d, marker)):
                continue
            save = None
            via = f"program in {d}"
            if "config" in rule:
                cfg = os.path.join(d, rule["config"])
                save = _resolve_value(read_config_value(cfg, rule["key"]), d)
                if save:
                    via += f", setting {rule['key']} in {rule['config']}"
            if not save and rule.get("save") is not None:
                save = os.path.normpath(os.path.join(d, rule["save"]))
            if not save and rule.get("fallback"):
                save = os.path.normpath(os.path.join(d, rule["fallback"]))
                via += " (default folder)"
            if save:
                out.append({"path": _join(save, append), "installed": True, "via": via})
        return out

    if "find" in rule:
        # Recognise a save folder by its layout wherever the user put it: the top of each
        # storage drive, up to two folders down, or inside any app's Android/data folder.
        android = paths.os_name() == "android"
        pres = (("", "*", os.path.join("*", "*"), os.path.join("Android", "data", "*", "files")) if android
                else ("", "*", os.path.join("*", "*"), os.path.join("*", "*", "*")))
        for root in _find_roots(exe_index):
            for pre in pres:
                for m in glob.glob(os.path.join(root, pre, rule["find"])):
                    m = os.path.normpath(m)
                    if os.path.isdir(m) and all(os.path.exists(os.path.normpath(os.path.join(m, n)))
                                                for n in rule.get("near", [])):
                        out.append({"path": _join(m, append), "installed": True,
                                    "via": f"recognised by its folder layout ({rule['find']})"})
        return out

    if "config" in rule and "*" in rule["config"] and "exe" not in rule:
        for cfg in glob.glob(paths.expand(rule["config"]) or ""):
            out += _eval_rule(dict(rule, config=cfg.replace("\\", "/")), exe_index)
        return out

    if "config" in rule:
        cfg = paths.expand(rule["config"])
        value = read_config_value(cfg, rule["key"])
        base = os.path.dirname(cfg) if cfg else None
        save = _resolve_value(value, paths.expand(rule["relative_to"]) if rule.get("relative_to") else base)
        if save:
            out.append({"path": _join(save, append), "installed": True,
                        "via": f"setting {rule['key']} in {cfg}"})
        return out

    if "path" in rule:
        p = paths.expand(rule["path"])
        if not p:
            return out
        inst = paths.expand(rule.get("installed_if")) if rule.get("installed_if") else p
        # A wildcard in installed_if asks for real content (e.g. at least one save folder).
        installed = bool(inst and (glob.glob(inst) if "*" in inst else os.path.exists(inst)))
        if rule.get("installed_if") and "*" in rule["installed_if"] and not installed:
            return out                                       # no real saves yet: not this app's folder
        if installed or os.path.isdir(p) or "*" in p:      # a wildcard is matched just after
            out.append({"path": _join(p, append), "installed": True, "via": "standard location"})
    return out


def _locked_android(entry, rules):
    """The package of an installed app whose saves are in its private Android/data folder that
    this app cannot open (Android 11 and newer), or None."""
    pkgs = list((entry.get("meta") or {}).get("android_packages") or [])
    for r in rules:
        for k in ("path", "installed_if"):
            pk = paths.android_data_package(r.get(k) or "")
            if pk and pk not in pkgs:
                pkgs.append(pk)
    installed = paths.android_packages()
    for pk in pkgs:
        if pk in installed:
            d = os.path.join(paths.expand("%SDCARD%") or "/storage/emulated/0", "Android", "data", pk)
            try:
                os.listdir(d)
            except OSError:
                return pk
    return None


ZERO_PROFILE = "0" * 32


def switch_profiles(profile_dir):
    """The user profiles a Switch emulator (yuzu and its forks) really has, as save-folder names,
    from its nand/system/save/8000000000000010/su/avators/profiles.dat; None when that file is
    not there. Each folder name is the profile's 16-byte ID written backwards in hex."""
    nand = profile_dir
    for _ in range(4):                       # <nand>/user/save/0000000000000000/<profile>
        nand = os.path.dirname(nand)
    pf = os.path.join(nand, "system", "save", "8000000000000010", "su", "avators", "profiles.dat")
    try:
        with open(pf, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    out = set()
    for i in range(16, len(data) - 15, 0xC8):  # a 16-byte header, then 0xC8-byte user entries
        uid = data[i:i + 16]
        if any(uid):
            out.add(uid[::-1].hex().upper())
    return out or None


def _switch_profile_ok(path):
    """A Switch save folder that belongs to a real user of its emulator (never the all-zero
    folder, never a folder its emulator does not list as a user)."""
    name = os.path.basename(path.rstrip("\\/")).upper()
    if name == ZERO_PROFILE:
        return False
    if not re.fullmatch(r"[0-9A-F]{32}", name):
        return True                          # not a profile folder (Peanuts' Switch/<title ID>)
    users = switch_profiles(path.rstrip("\\/"))
    return users is None or name in users


def detect_entry(entry, exe_index, osn=None):
    """Detect one catalog entry on this device.

    Returns {"state": "found"|"installed"|"absent", "path", "via", "alternates", "future"}.
      found     - a save folder exists (with files or not)
      installed - the emulator/game is here but has no save folder yet (we can create it)
      absent    - nothing on this device; do not create anything
    """
    osn = osn or paths.os_name()
    rules = list((entry.get("platforms") or {}).get(osn) or [])
    if osn == "linux" and osn == paths.os_name():
        rules += linux_variants(entry)
    cands, seen = [], set()
    for rule in rules:
        for c in eval_rule(rule, exe_index):
            key = paths.canonical(c["path"])
            if key in seen:
                continue
            seen.add(key)
            c["exists"] = os.path.isdir(c["path"])
            c["prefer"] = bool(rule.get("prefer"))
            c["newest"], c["future"] = paths.newest_mtime(c["path"]) if c["exists"] else (0.0, [])
            cands.append(c)

    if (entry.get("meta") or {}).get("system") == "switch":
        cands = [c for c in cands if _switch_profile_ok(c["path"])]

    # Unverified rules (and entries) never create folders: only an existing save folder counts.
    all_unverified = entry.get("confidence") == "unverified"
    cands = [c for c in cands if c["exists"] or not (c["unverified"] or all_unverified)]
    existing = [c for c in cands if c["exists"]]
    if not existing and osn == "android":
        locked = _locked_android(entry, rules)
        if locked:
            return {"state": "absent", "path": None, "via": None, "alternates": [], "future": [],
                    "locked": locked}
    if not cands:
        return {"state": "absent", "path": None, "via": None, "alternates": [], "future": []}

    pool = existing or cands
    # A folder the user set up for the app (rule "prefer") wins while it exists; otherwise the
    # folder with the most recent real save activity.
    best = max(pool, key=lambda c: (c.get("prefer") and c["exists"], c["newest"]))
    if os.path.islink(best["path"].rstrip("\\/")):
        # A shortcut to the real save folder (EmuDeck's Emulation/saves/*): sync the real folder,
        # so the same saves can never be synced twice through two paths.
        best = dict(best, path=os.path.realpath(best["path"]), via=best["via"] + " (followed a link)")
    others = [{"path": c["path"], "via": c["via"], "exists": c["exists"], "newest": c["newest"]}
              for c in cands if c is not best]
    return {
        "state": "found" if best["exists"] else "installed",
        "path": best["path"],
        "via": best["via"],
        "newest": best["newest"],
        "alternates": others,
        "future": best["future"][:5],
    }
