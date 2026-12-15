"""Platform detection and path-token expansion.

Catalog entries use tokens so one entry can describe every OS:
  %APPDATA% %LOCALAPPDATA% %USERPROFILE% %DOCUMENTS% %SAVEDGAMES%   (Windows)
  ~ %XDG_DATA% %XDG_CONFIG% %FLATPAK%                                 (Linux)
  %SDCARD%                                                            (Android)
"""
import os
import re
import sys
import time

APP_NAME = "SaveFerry"
OLD_APP_NAME = "GameSync"          # the app's earlier name: its data folder is moved on first start


def os_name():
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "android" or "ANDROID_ROOT" in os.environ or "ANDROID_DATA" in os.environ:
        return "android"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def _win_shell_folder(value_name):
    """Real location of a Windows known folder (handles OneDrive redirection)."""
    try:
        import winreg
        key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            v, _ = winreg.QueryValueEx(k, value_name)
            return os.path.expandvars(v)
    except OSError:
        return None


def _tokens():
    home = os.path.expanduser("~")
    t = {}
    if os_name() == "windows":
        t["%DOCUMENTS%"] = _win_shell_folder("Personal") or os.path.join(home, "Documents")
        t["%SAVEDGAMES%"] = (_win_shell_folder("{4C5C32FF-BB9D-43b0-B5B4-2D72E54EAAA4}")
                             or os.path.join(home, "Saved Games"))
    else:
        t["%DOCUMENTS%"] = os.path.join(home, "Documents")
        t["%XDG_DATA%"] = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
        t["%XDG_CONFIG%"] = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
        t["%FLATPAK%"] = os.path.join(home, ".var", "app")
        # /sdcard, /storage/self/primary and /storage/emulated/0 are one place; use the real one.
        t["%SDCARD%"] = os.path.realpath(os.environ.get("EXTERNAL_STORAGE") or "/storage/emulated/0")
    return t


def expand(p):
    """Expand tokens, env vars and ~; return a normalised absolute path (or None)."""
    if not p:
        return None
    for k, v in _tokens().items():
        p = p.replace(k, v)
    p = os.path.expanduser(os.path.expandvars(p))
    if "%" in p or "$" in p:          # an unresolved variable: not valid on this OS
        return None
    return os.path.normpath(p)


def canonical(p):
    """One spelling per folder, for comparisons: links resolved (Android's /sdcard is
    /storage/emulated/0), trailing slashes and case (Windows) normalised."""
    if not p:
        return ""
    try:
        p = os.path.realpath(os.path.expanduser(p))
    except (OSError, ValueError):
        p = os.path.abspath(os.path.expanduser(p))
    return os.path.normcase(os.path.normpath(p))


def same_path(a, b):
    if not a or not b:
        return False
    return canonical(a) == canonical(b)


def inside(child, parent):
    """True when child is a folder strictly inside parent."""
    c, p = canonical(child), canonical(parent)
    return bool(c and p) and c != p and c.startswith(p.rstrip("\\/") + os.sep)


def android_packages():
    """Apps installed on this Android device (written by the app at start), or an empty set."""
    try:
        with open(os.path.join(data_dir(), "android_packages.txt"), encoding="utf-8") as fh:
            return {ln.strip() for ln in fh if ln.strip()}
    except OSError:
        return set()


ANDROID_DATA = re.compile(r"[\\/]Android[\\/]data[\\/]([A-Za-z0-9_.]+)")


def android_data_package(path):
    """The app whose private Android/data folder a path is in, or None."""
    m = ANDROID_DATA.search(path or "")
    return m.group(1) if m else None


def data_dir():
    """Where the agent keeps settings, backups, conflict copies and the catalog."""
    if os.environ.get("GAMESYNC_DATA"):            # set by the Android app
        d = os.environ["GAMESYNC_DATA"]
        os.makedirs(d, exist_ok=True)
        return d
    if os_name() == "windows":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    global _DATA_DIR
    if _DATA_DIR is None:
        _DATA_DIR = _migrated(base)
    os.makedirs(_DATA_DIR, exist_ok=True)
    return _DATA_DIR


_DATA_DIR = None
# Files that store the data folder's own full path (Syncthing's record of the catalog folder, the
# conflict archive's index); rewritten when the folder moves.
_PATH_FILES = (os.path.join("syncthing", "config.xml"), os.path.join("hub-syncthing", "config.xml"),
               os.path.join("conflicts", "history.json"))


def move_shared_folder(data_dir):
    """Android: the catalog folder in shared storage, made under the app's earlier name, moves to
    the new name before Syncthing starts, and Syncthing's record of its path follows. If the move
    fails the old folder stays in use (catalog.catalog_dir falls back to it)."""
    root = _tokens()["%SDCARD%"]
    old, new = os.path.join(root, OLD_APP_NAME), os.path.join(root, APP_NAME)
    if not os.path.isdir(old) or os.path.exists(new):
        return False
    try:
        os.rename(old, new)
    except OSError:
        return False
    pat = re.compile("/" + OLD_APP_NAME + "/catalog(?![A-Za-z0-9_])")
    for rel in _PATH_FILES:
        f = os.path.join(data_dir, rel)
        try:
            with open(f, encoding="utf-8") as h:
                text = h.read()
        except OSError:
            continue
        out = pat.sub("/" + APP_NAME + "/catalog", text)
        if out != text:
            with open(f + ".moving", "w", encoding="utf-8") as h:
                h.write(out)
            os.replace(f + ".moving", f)
    return True


def _migrated(base):
    """The data folder, moved from the app's earlier name when only that one exists. If the move
    fails (an older copy still running holds its files), the old folder is used as it is and the
    move is tried again next start. Decided once per process so every caller agrees."""
    new, old = os.path.join(base, APP_NAME), os.path.join(base, OLD_APP_NAME)
    if os.path.isdir(new) or not os.path.isdir(old):
        return new
    try:
        os.rename(old, new)
    except OSError:
        return old
    for rel in _PATH_FILES:
        f = os.path.join(new, rel)
        try:
            with open(f, encoding="utf-8") as h:
                text = h.read()
        except OSError:
            continue
        out = text
        for a, b in ((old, new), (old.replace("\\", "\\\\"), new.replace("\\", "\\\\"))):
            out = out.replace(a, b)
        if out != text:
            tmp = f + ".moving"
            with open(tmp, "w", encoding="utf-8") as h:
                h.write(out)
            os.replace(tmp, f)
    return new


# --- time ------------------------------------------------------------------
# Every comparison uses POSIX timestamps (seconds since 1970-01-01 UTC). They are the
# same instant on every device whatever its time zone, so "newest wins" is never
# confused by time zones. Only wrong clocks and FAT/exFAT drives need extra care.

def utc_now():
    return time.time()


def utc_iso(ts):
    import datetime as _dt
    return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def filesystem_of(path):
    """File system type of the drive holding path ('NTFS', 'exFAT', 'FAT32', 'ext4', ...)."""
    if os_name() == "windows":
        try:
            import ctypes
            root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
            name = ctypes.create_unicode_buffer(64)
            if ctypes.windll.kernel32.GetVolumeInformationW(root, None, 0, None, None, None, name, 64):
                return name.value
        except (AttributeError, OSError):
            return None
        return None
    try:
        best, fstype = "", None
        with open("/proc/mounts") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) > 2 and os.path.abspath(path).startswith(parts[1]) and len(parts[1]) > len(best):
                    best, fstype = parts[1], parts[2]
        return fstype
    except OSError:
        return None


def is_local_time_fs(path):
    """FAT and exFAT store local time without a time zone, so timestamps can shift."""
    fs = (filesystem_of(path) or "").lower()
    return fs in ("fat", "fat32", "vfat", "exfat", "msdos", "fat16")


def newest_mtime(folder, limit=20000):
    """Newest file mtime under folder, ignoring timestamps in the future (bad clocks).

    Returns (newest, future_files) where future_files lists paths dated > 1 day ahead.
    """
    cutoff = time.time() + 86400
    newest, future, seen = 0.0, [], 0
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".st")]
        for f in files:
            if ".sync-conflict-" in f or f.startswith(".syncthing."):
                continue
            seen += 1
            if seen > limit:
                return newest, future
            try:
                m = os.stat(os.path.join(root, f)).st_mtime
            except OSError:
                continue
            if m > cutoff:
                future.append(os.path.join(root, f))
            elif m > newest:
                newest = m
    return newest, future


def app_running(names):
    """True if a program whose name starts with one of `names` is running, False if not, None
    when this device cannot tell (then callers must assume it is running)."""
    names = tuple(n.lower() for n in names)
    try:
        if os.name == "nt":
            import subprocess
            out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                                 timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            procs = [ln.split('","')[0].strip('"').lower() for ln in out.splitlines() if ln]
            if not procs:
                return None
        else:
            procs = []
            for pid in os.listdir("/proc"):
                if pid.isdigit():
                    try:
                        with open(f"/proc/{pid}/comm") as fh:
                            procs.append(fh.read().strip().lower())
                    except OSError:
                        continue
            if len(procs) < 5:                       # Android hides other apps' processes
                return None
    except (OSError, ValueError):
        return None
    return any(p.startswith(names) for p in procs)


# Folders a cloud-sync app keeps in step with its own servers. A save folder inside one is never
# synced by SaveFerry: two sync tools on the same files fight (placeholders, locks, conflict copies),
# and the cloud app's protection can block writes. The user moves the app's save location instead.
CLOUD_NAMES = {"onedrive": "OneDrive", "dropbox": "Dropbox", "google drive": "Google Drive",
               "my drive": "Google Drive", "icloud drive": "iCloud Drive", "iclouddrive": "iCloud Drive",
               "nextcloud": "Nextcloud", "pcloud drive": "pCloud", "pclouddrive": "pCloud"}
HOME_ONLY = {"mega": "MEGA", "box": "Box", "box sync": "Box"}     # common words: only right under home


def _cloud_roots():
    """[(folder, service)] for cloud folders that can sit anywhere (OneDrive's and Dropbox's own
    settings say where)."""
    import json
    roots = [(os.environ[v], "OneDrive") for v in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
             if os.environ.get(v)]
    infos = [os.path.join(os.environ.get(v) or "-", "Dropbox", "info.json") for v in ("APPDATA", "LOCALAPPDATA")]
    for info in infos + [os.path.expanduser("~/.dropbox/info.json")]:
        try:
            with open(info, encoding="utf-8") as fh:
                roots += [(v["path"], "Dropbox") for v in json.load(fh).values()
                          if isinstance(v, dict) and v.get("path")]
        except (OSError, ValueError, TypeError, KeyError):
            pass
    return roots


def cloud_folder(path):
    """The cloud-sync service whose folder holds `path` ("OneDrive", "Dropbox"...), or None."""
    if not path or os_name() == "android":
        return None
    full = os.path.normcase(os.path.abspath(path))
    for root, name in _cloud_roots():
        r = os.path.normcase(os.path.abspath(root))
        if full == r or full.startswith(r.rstrip("\\/") + os.sep):
            return name
    home = os.path.normcase(os.path.abspath(os.path.expanduser("~")))
    parts = [x for x in re.split(r"[\\/]+", full) if x]
    for i, part in enumerate(parts):
        low = part.lower()
        if low in CLOUD_NAMES:
            return CLOUD_NAMES[low]
        if low.startswith("onedrive - ") or low.startswith("dropbox ("):
            return "OneDrive" if low.startswith("onedrive") else "Dropbox"
        if low in HOME_ONLY and os.path.normcase(os.sep.join(parts[:i])).lstrip(os.sep) == home.lstrip(os.sep):
            return HOME_ONLY[low]
    return None
