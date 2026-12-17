"""Minimal Syncthing REST client (standard library only)."""
import json
import re
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from . import paths, pin as pinning


class SyncthingError(Exception):
    pass


class Unreachable(SyncthingError):
    """The Syncthing could not be reached (off, asleep, or another network). Not a fault:
    SaveFerry waits and tries again."""
    def __init__(self, msg, who="syncthing"):
        super().__init__(msg)
        self.who = who


def normalise_url(url):
    """'127.0.0.1' or '192.168.1.20:8384' -> 'https://...:8384' (Syncthing's default port and scheme)."""
    url = (url or "").strip().rstrip("/")
    if url and "://" not in url:
        url = "https://" + url
    host = url.split("://", 1)[1] if "://" in url else url
    if url and ":" not in host.split("/", 1)[0]:
        url += ":8384"
    return url


class Syncthing:
    def __init__(self, url, api_key, name="syncthing", pin=None):
        self.url = normalise_url(url)
        # Keys copied on a phone can pick up spaces, line breaks or invisible characters.
        self.api_key = re.sub(r"[\s​-‍﻿]", "", api_key or "")
        self.name = name
        self._ctx = ssl.create_default_context()
        self._ctx.check_hostname = False          # LAN devices use self-signed certs
        self._ctx.verify_mode = ssl.CERT_NONE
        self.pin = pin                            # the hub's certificate fingerprint, when known

    def events(self, since=0, types=(), timeout=60):
        """Syncthing's event stream (long poll): returns when something happens or after `timeout`."""
        params = {"since": since, "timeout": timeout}
        if types:
            params["events"] = ",".join(types)
        return self._req("GET", "/rest/events", params=params, timeout=timeout + 15) or []

    def _req(self, method, path, body=None, params=None, timeout=30):
        url = self.url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"X-API-Key": self.api_key,
                                              "Content-Type": "application/json"})
        try:
            with pinning.urlopen(req, timeout, self.pin, self._ctx) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            body = e.read()[:200]
            if e.code in (401, 403) and (b"CSRF" in body or e.code == 401):
                raise SyncthingError(
                    f"{self.name}: Syncthing at {self.url} did not accept the API key. Copy it again from "
                    "that Syncthing's web page: Actions → Settings → General. It is 32 characters "
                    "and upper/lower case matters.")
            raise SyncthingError(f"{self.name}: {method} {path} -> {e.code} {body!r}")
        except (urllib.error.URLError, OSError) as e:
            if pinning.is_pin_error(e):
                raise SyncthingError(f"{self.name}: {pinning.MESSAGE}")
            raise Unreachable(f"{self.name}: cannot reach {self.url} ({e})", who=self.name)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return raw.decode(errors="replace")

    def clock_skew(self):
        """Seconds this machine's clock is ahead of the remote machine's (UTC, from the
        HTTP Date header of a reply). None if it cannot be measured."""
        import email.utils
        req = urllib.request.Request(self.url + "/rest/system/ping", headers={"X-API-Key": self.api_key})
        try:
            t0 = time.time()
            with pinning.urlopen(req, 10, self.pin, self._ctx) as r:
                date = r.headers.get("Date")
            t1 = time.time()
        except (urllib.error.URLError, OSError):
            return None
        if not date:
            return None
        remote = email.utils.parsedate_to_datetime(date).timestamp()
        return round((t0 + t1) / 2 - remote)        # Date has 1 s resolution

    # --- system / config -------------------------------------------------
    def my_id(self):
        return self._req("GET", "/rest/system/status")["myID"]

    def version(self):
        return self._req("GET", "/rest/system/version")["version"]

    def folders(self):
        return self._req("GET", "/rest/config/folders")

    def folder(self, fid):
        try:
            return self._req("GET", f"/rest/config/folders/{urllib.parse.quote(fid, safe='')}")
        except SyncthingError as e:
            if "404" in str(e):
                return None
            raise

    def put_folder(self, f):
        return self._req("PUT", f"/rest/config/folders/{urllib.parse.quote(f['id'], safe='')}", f)

    def delete_folder(self, fid):
        return self._req("DELETE", f"/rest/config/folders/{urllib.parse.quote(fid, safe='')}")

    def default_folder(self):
        return self._req("GET", "/rest/config/defaults/folder")

    def devices(self):
        return self._req("GET", "/rest/config/devices")

    def put_device(self, d):
        return self._req("PUT", f"/rest/config/devices/{d['deviceID']}", d)

    def delete_device(self, device_id):
        return self._req("DELETE", f"/rest/config/devices/{device_id}")

    # --- database ----------------------------------------------------------
    def pending_folders(self):
        """Folders other devices offer to this one: {folder id: {device id: {label, time}}}."""
        data = self._req("GET", "/rest/cluster/pending/folders") or {}
        return {fid: (v.get("offeredBy") or {}) for fid, v in data.items()}

    def db_status(self, fid):
        return self._req("GET", "/rest/db/status", params={"folder": fid})

    def completion(self, fid, device):
        return self._req("GET", "/rest/db/completion", params={"folder": fid, "device": device})

    def scan(self, fid):
        return self._req("POST", "/rest/db/scan", params={"folder": fid})

    def local_changed(self, fid):
        out, page = [], 1
        while True:
            r = self._req("GET", "/rest/db/localchanged",
                          params={"folder": fid, "page": page, "perpage": 1000})
            files = r.get("files") or []
            out += files
            if len(files) < 1000:
                return out
            page += 1

    def browse(self, fid, levels=1, prefix=""):
        """Directory tree of the folder: a set of 'a/b' directory paths (up to levels deep)."""
        params = {"folder": fid, "levels": levels}
        if prefix:
            params["prefix"] = prefix
        out = set()

        def walk(node, base):
            if isinstance(node, list):              # v1.12+ format
                for n in node:
                    if "DIRECTORY" in str(n.get("type", "")).upper():
                        path = f"{base}/{n['name']}" if base else n["name"]
                        out.add(path)
                        walk(n.get("children") or [], path)
            elif isinstance(node, dict):            # old format: {name: {...} | [mtime, size]}
                for k, v in node.items():
                    if isinstance(v, dict):
                        path = f"{base}/{k}" if base else k
                        out.add(path)
                        walk(v, path)
        walk(self._req("GET", "/rest/db/browse", params=params) or [], "")
        return out

    def remote_need(self, fid, device, perpage=50):
        """Files `device` still lacks in this folder, as this device sees it (first page)."""
        r = self._req("GET", "/rest/db/remoteneed", params={"folder": fid, "device": device,
                                                            "page": 1, "perpage": perpage}) or {}
        return r.get("files") or []

    def file_info(self, fid, name):
        return self._req("GET", "/rest/db/file", params={"folder": fid, "file": name})

    def revert(self, fid):
        return self._req("POST", "/rest/db/revert", params={"folder": fid})

    def get_ignores(self, fid):
        return (self._req("GET", "/rest/db/ignores", params={"folder": fid}) or {}).get("ignore") or []

    def set_ignores(self, fid, lines):
        return self._req("POST", "/rest/db/ignores", {"ignore": lines}, params={"folder": fid})

    def wait_idle(self, fid, timeout=300, need_zero=True):
        """Wait until a folder has scanned and pulled everything it needs."""
        end = time.time() + timeout
        while time.time() < end:
            s = self.db_status(fid)
            if s.get("state") == "idle" and (not need_zero or s.get("needTotalItems", 0) == 0):
                return s
            time.sleep(2)
        raise SyncthingError(f"{self.name}: folder {fid} did not settle within {timeout}s")


# --- finding the local Syncthing -------------------------------------------

def _running_syncthing():
    """(executable, command line) of every running Syncthing process."""
    out = []
    if paths.os_name() == "windows":
        import subprocess
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "Get-CimInstance Win32_Process -Filter \"Name='syncthing.exe'\" | "
                 "ForEach-Object { $_.ExecutablePath + '|' + $_.CommandLine }"],
                capture_output=True, text=True, timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            for line in r.stdout.splitlines():
                if "|" in line:
                    exe, cmd = line.split("|", 1)
                    out.append((exe.strip(), cmd.strip()))
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        for pid in os.listdir("/proc") if os.path.isdir("/proc") else []:
            if not pid.isdigit():
                continue
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as fh:
                    args = fh.read().split(b"\0")
                if args and b"syncthing" in os.path.basename(args[0]):
                    out.append((args[0].decode(errors="replace"),
                                " ".join(a.decode(errors="replace") for a in args)))
            except OSError:
                continue
    return out


def _home_from_cmdline(cmd):
    import shlex
    try:
        parts = shlex.split(cmd, posix=paths.os_name() != "windows")
    except ValueError:
        parts = cmd.split()
    for i, p in enumerate(parts):
        p = p.strip('"')
        for flag in ("--home", "-home", "--config", "-config"):
            if p == flag and i + 1 < len(parts):
                return parts[i + 1].strip('"')
            if p.startswith(flag + "="):
                return p.split("=", 1)[1].strip('"')
    return None


def _config_candidates():
    c = []
    # 1. Whatever Syncthing is running right now (any install, any wrapper).
    for exe, cmd in _running_syncthing():
        home = _home_from_cmdline(cmd)
        if home:
            c.append(os.path.join(home, "config.xml"))
        d = os.path.dirname(exe)
        # SyncTrayzor (portable or installed) keeps the config beside its syncthing.exe.
        c += [os.path.join(d, "syncthing", "config.xml"), os.path.join(d, "config.xml")]
    # 2. Standard locations.
    if paths.os_name() == "windows":
        la = os.environ.get("LOCALAPPDATA", "")
        ad = os.environ.get("APPDATA", "")
        c += [os.path.join(la, "Syncthing", "config.xml"),
              os.path.join(ad, "SyncTrayzor", "syncthing", "config.xml"),
              os.path.join(la, "SyncTrayzor", "syncthing", "config.xml"),
              os.path.join(la, "Programs", "Syncthing", "config.xml")]
    elif paths.os_name() == "android":
        # Android apps cannot read each other's files, but Syncthing-Fork can export its
        # settings to shared storage (Settings > Import and Export > Export configuration).
        for base in ("/storage/emulated/0", "/sdcard"):
            c += [os.path.join(base, "backups", "syncthing", "config.xml"),
                  os.path.join(base, "Syncthing", "config.xml")]
    else:
        home = os.path.expanduser("~")
        c += [os.path.join(home, ".local", "state", "syncthing", "config.xml"),
              os.path.join(home, ".config", "syncthing", "config.xml"),
              os.path.join(home, ".var", "app", "com.github.zocker_160.SyncThingy", "config",
                           "syncthing", "config.xml")]
    seen, out = set(), []
    for p in c:
        k = os.path.normcase(os.path.abspath(p))
        if k not in seen:
            seen.add(k)
            out.append(p)
    return out


def read_local_config(path):
    root = ET.parse(path).getroot()
    gui = root.find("gui")
    addr = gui.findtext("address") or "127.0.0.1:8384"
    if addr.startswith("0.0.0.0"):
        addr = "127.0.0.1" + addr[len("0.0.0.0"):]
    scheme = "https" if gui.get("tls") == "true" else "http"
    return {"url": f"{scheme}://{addr}", "api_key": gui.findtext("apikey"), "config": path}


def find_local(preferred=None):
    """Return a connected client for this machine's Syncthing, trying each config found.

    A config only counts if its API key works, which skips stale installs.
    """
    cands = ([preferred] if preferred else []) + _config_candidates()
    errors = []
    for p in cands:
        if not p or not os.path.isfile(p):
            continue
        try:
            info = read_local_config(p)
            st = Syncthing(info["url"], info["api_key"], name="this device")
            st.my_id()
            st.config_path = p
            return st
        except (SyncthingError, ET.ParseError, AttributeError) as e:
            errors.append(f"{p}: {e}")
    raise SyncthingError("No running Syncthing found on this device. " + " | ".join(errors))
