"""SaveFerry's own Syncthing, shipped inside the app, so nobody has to install Syncthing.

It runs hidden as a child process with its own settings folder and is only reachable by
SaveFerry:
  * its API and web page listen on 127.0.0.1 only (a hub lets approved devices reach its API
    through SaveFerry's own port - see hub.py);
  * it has no web page: Syncthing's interface is replaced by a one-line note (no_page_dir), and
    behind that its login is a long random one nobody is shown;
  * its address and API key are generated here and used by SaveFerry directly - nothing to copy.
SaveFerry restarts it if it stops, never lets it update itself (the bundled version is pinned and
checked when the app is built) and stops it when SaveFerry exits.

Usually there is one (DEVICE, folder data_dir/syncthing). A hub that also plays games runs two:
the hub's (data_dir/hub-syncthing, syncing on 22000 like any hub) and this computer's own device
Syncthing, which then talks only to its own hub over 127.0.0.1 (port 22001). A hub that only
keeps saves uses the usual one, so its identity never changes. See instance_for_hub().

A separate Syncthing (SyncTrayzor, a normal install, Syncthing-Fork on Android) keeps working:
see resolve_mode(). The two never manage the same device.
"""
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time

from . import paths

VERSION = "v2.2.0"                       # the version CI bundles (see .github/workflows)
GUI_PORT = 8385                          # never 8384: that is a separate Syncthing's default
NO_PAGE = ("<!DOCTYPE html><title>SaveFerry</title><p>This Syncthing is part of SaveFerry and has no "
           "web page. Open SaveFerry instead.</p>")


def binary():
    """The bundled Syncthing program, or None when this build has none."""
    exe = "syncthing.exe" if os.name == "nt" else "syncthing"
    cands = [os.environ.get("GAMESYNC_SYNCTHING_BIN")]               # Android: set by the app
    if getattr(sys, "frozen", False):
        cands += [os.path.join(getattr(sys, "_MEIPASS", ""), "syncthing", exe),
                  os.path.join(os.path.dirname(sys.executable), "syncthing", exe)]
    cands.append(os.path.join(paths.data_dir(), "syncthing-bin", exe))  # a developer's copy
    for c in cands:
        if c and os.path.isfile(c):
            return _fixed_copy(c) if os.name == "nt" and getattr(sys, "_MEIPASS", None) and \
                c.startswith(sys._MEIPASS) else c
    return None


_fixed = {}
_fixed_lock = threading.Lock()


def _fixed_copy(src):
    with _fixed_lock:                    # two threads asking at start-up would copy over each other
        return _fixed_copy_locked(src)


def _fixed_copy_locked(src):
    """On Windows the bundled program is unpacked to a new temp folder on every start. Windows
    Security (Controlled folder access) and the firewall trust a program by its path, so it runs
    from one fixed copy instead: <data>/bin/syncthing.exe, replaced when the bundled one changes."""
    if src in _fixed:
        return _fixed[src]
    dst = os.path.join(paths.data_dir(), "bin", os.path.basename(src))
    out = src
    try:
        if not (os.path.isfile(dst) and _same_bytes(src, dst)):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp = dst + ".new"
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)             # fails while an older copy runs: the temp one is used
        if _same_bytes(src, dst):
            out = dst
    except OSError:
        try:                                 # an older copy that is running may already match
            out = dst if os.path.isfile(dst) and _same_bytes(src, dst) else src
        except OSError:
            out = src
    _fixed[src] = out
    return out


def _same_bytes(a, b):
    if os.path.getsize(a) != os.path.getsize(b):
        return False
    import hashlib
    def h(p):
        d = hashlib.sha256()
        with open(p, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                d.update(chunk)
        return d.digest()
    return h(a) == h(b)


_claimed = set()                         # ports our own Syncthings use (even before they listen)
_port_lock = threading.Lock()


def free_port(preferred, host="127.0.0.1"):
    """`preferred` if nothing is listening there, otherwise the next free one."""
    for port in range(preferred, preferred + 200):
        if port in _claimed:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    raise OSError(f"no free port near {preferred}")


def _hidden():
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}


def _generate(exe, b):
    """First start: keys and a config whose web page is locked."""
    h = b.get("home") or DEVICE.home()
    if os.path.isfile(os.path.join(h, "config.xml")):
        return
    os.makedirs(h, exist_ok=True)
    subprocess.run([exe, "generate", "--home", h, "--gui-user", b["gui_user"],
                    "--gui-password", "-"], input=b["gui_password"], text=True,
                   capture_output=True, timeout=120, check=True, **_hidden())


def no_page_dir(h=None):
    """Syncthing's web page is replaced by a one-line note: its interface starts from index.html,
    so with that file swapped (through Syncthing's own --debug-gui-assets-dir option, the official
    program unmodified) the interface never loads. The API SaveFerry uses is unaffected."""
    d = os.path.join(h or DEVICE.home(), "no-web-page")
    for sub in ("", "default"):
        os.makedirs(os.path.join(d, sub), exist_ok=True)
        with open(os.path.join(d, sub, "index.html"), "w", encoding="utf-8") as fh:
            fh.write(NO_PAGE)
    return d


def _command(exe, b):
    h = b.get("home") or DEVICE.home()
    return [exe, "serve", "--home", h, "--gui-address", f"127.0.0.1:{b['port']}",
            "--debug-gui-assets-dir", no_page_dir(h),
            "--gui-apikey", b["api_key"], "--no-browser", "--no-restart", "--no-upgrade",
            "--log-file", os.path.join(h, "syncthing.log"),
            "--log-max-size", str(5 * 1024 * 1024), "--log-max-old-files", "2"] + \
        (["--no-console"] if os.name == "nt" else [])     # a Windows-only option


def _env(h):
    """Android starts apps without HOME or TMPDIR; Syncthing needs both (Syncthing-Fork sets them
    too). They point inside the built-in Syncthing's own folder."""
    env = dict(os.environ)
    tmp = os.path.join(h, "tmp")
    os.makedirs(tmp, exist_ok=True)
    if not env.get("HOME") or not os.path.isdir(env["HOME"]):
        env["HOME"] = h
    if not env.get("TMPDIR") or not os.path.isdir(env["TMPDIR"]):
        env["TMPDIR"] = tmp
    env["STNOUPGRADE"] = "1"
    return env


def _kill_tree(p):
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, **_hidden())
    else:
        try:
            os.killpg(p.pid, 15)
        except OSError:
            p.terminate()
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()


def _ping(b):
    import urllib.request
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{b['port']}/rest/system/ping",
                                     headers={"X-API-Key": b["api_key"]})
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status == 200
    except OSError:
        return False


class Instance:
    """One built-in Syncthing: its folder, its port, its process."""

    def __init__(self, folder, gui_port, label):
        self.folder, self.gui_port, self.label = folder, gui_port, label
        self.lock, self.cred_lock = threading.Lock(), threading.Lock()
        self.proc = self.supervisor = None
        self.stopping = self.restarting = False
        self.configured = False                    # first_start_settings applied this session
        self.port_in_use = None

    def home(self):
        return os.path.join(paths.data_dir(), self.folder)

    # credentials ---------------------------------------------------------------------------
    def cred_path(self):
        return os.path.join(self.home(), "gamesync-credentials.json")

    def credentials(self, s=None):
        """Port, API key and locked web-page login: made once, under a lock, and kept in a
        private file of their own (never synced, never shown), so two parts of SaveFerry starting
        at the same moment always agree on them. Returns (creds, changed)."""
        with self.cred_lock:
            try:
                with open(self.cred_path(), encoding="utf-8") as fh:
                    b = json.load(fh)
            except (OSError, ValueError):
                b = {}
            legacy = ((s or {}).get("builtin") or {}) if self is DEVICE else {}   # v0.3.27/28
            for k in ("api_key", "gui_user", "gui_password", "port"):
                if not b.get(k) and legacy.get(k):
                    b[k] = legacy[k]
            changed = False
            if not b.get("api_key"):
                b["api_key"] = secrets.token_urlsafe(32)
                changed = True
            if not b.get("gui_password"):
                b["gui_user"], b["gui_password"] = "gamesync", secrets.token_urlsafe(32)
                changed = True
            if not b.get("port"):
                b["port"] = self.gui_port
                changed = True
            if changed or not os.path.isfile(self.cred_path()):
                self.save_credentials(b)
            return dict(b, home=self.home()), changed

    def save_credentials(self, b):
        os.makedirs(self.home(), exist_ok=True)
        tmp = self.cred_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({k: v for k, v in b.items() if k != "home"}, fh)
        os.replace(tmp, self.cred_path())

    # running --------------------------------------------------------------------------------
    def _launch(self, exe, b):
        extra = _hidden() if os.name == "nt" else {"start_new_session": True}   # one group to end
        with open(os.path.join(self.home(), "syncthing-output.log"), "wb") as out:   # this run only
            self.proc = subprocess.Popen(sys.modules[__name__]._command(exe, b), stdin=subprocess.DEVNULL,
                                         stdout=out, stderr=subprocess.STDOUT, env=_env(self.home()),
                                         **extra)
        return self.proc

    def last_lines(self, n=8):
        """The end of Syncthing's own log (and its console output), to show why it stopped."""
        out = []
        for name in ("syncthing-output.log", "syncthing.log"):
            try:
                with open(os.path.join(self.home(), name), "rb") as fh:
                    fh.seek(0, 2)
                    fh.seek(max(0, fh.tell() - 4000))
                    out += [ln.decode("utf-8", "replace").strip() for ln in fh.read().splitlines()[-n:]]
            except OSError:
                continue
        return [ln for ln in out if ln][-n:]

    def _supervise(self, exe, b, log):
        """Keep it running: restart after a crash, waiting longer each time it fails quickly."""
        delay = 2
        while not self.stopping:
            p = self.proc
            if p is None:
                return
            started = time.time()
            p.wait()
            if self.stopping:
                return
            delay = 2 if time.time() - started > 300 else min(delay * 2, 120)
            log(f"[syncthing] {self.label} stopped (code {p.returncode}); restarting in {delay}s")
            for ln in self.last_lines():
                log(f"[syncthing]   {ln}")
            self.restarting = True                 # ensure_running must not start a second copy
            time.sleep(delay)
            try:
                if not self.stopping:
                    with self.lock:
                        self._launch(exe, b)
            finally:
                self.restarting = False

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def is_up(self):
        """Answering right now (also when this session reused one already running)."""
        if self.running():
            return True
        return os.path.isfile(self.cred_path()) and _ping(self.credentials()[0])

    def _port_is_ours(self, b):
        """The saved port is free, or our own Syncthing already answers there (SaveFerry restarted
        while its Syncthing kept running)."""
        try:
            if free_port(b["port"]) == b["port"]:
                return True
        except OSError:
            pass
        return _ping(b)

    def ensure_running(self, s=None, save=None, log=lambda m: None):
        """Start it if it is not running. Returns (url, api_key)."""
        mod = sys.modules[__name__]
        exe = mod.binary()
        if not exe:
            raise FileNotFoundError("this SaveFerry build has no built-in Syncthing")
        with self.lock, _port_lock:
            b, _changed = self.credentials(s)
            others = {i.port_in_use for i in (DEVICE, HUB_WITH_GAMES) if i is not self and i.port_in_use}
            if b["port"] in others:               # (two of ours starting at once on a busy machine)
                b["port"] = free_port(b["port"] + 1)
                self.save_credentials(b)
            if not self.running() and _ping(b):
                self.port_in_use = b["port"]
                return f"http://127.0.0.1:{b['port']}", b["api_key"]   # still running from last time
            if self.restarting:
                from .syncthing import Unreachable
                raise Unreachable(f"{self.label} is restarting", who="this device")
            if not self.running():
                if not self._port_is_ours(b):
                    _claimed.update(others)
                    b["port"] = free_port(b["port"])
                    self.save_credentials(b)
                self.port_in_use = b["port"]
                _claimed.add(b["port"])
                mod._generate(exe, b)
                self.stopping = False
                self._launch(exe, b)
                log(f"[syncthing] Started {self.label} {VERSION}")
                if self.supervisor is None or not self.supervisor.is_alive():
                    self.supervisor = threading.Thread(target=self._supervise, args=(exe, b, log),
                                                       daemon=True)
                    self.supervisor.start()
        return f"http://127.0.0.1:{b['port']}", b["api_key"]

    def stop(self, b=None):
        """Stop it. Syncthing runs as a small watcher process plus the real worker, so it is asked
        to shut down through its API (which ends both cleanly); the whole process tree is ended
        only if that does not work."""
        b = b or (self.credentials()[0] if os.path.isfile(self.cred_path()) else None)
        self.stopping = True
        p = self.proc
        if b and _ping(b):
            try:
                import urllib.request
                urllib.request.urlopen(urllib.request.Request(
                    f"http://127.0.0.1:{b['port']}/rest/system/shutdown", method="POST", data=b"",
                    headers={"X-API-Key": b["api_key"]}), timeout=10).read()
            except OSError:
                pass
            end = time.time() + 20
            while time.time() < end and _ping(b):
                time.sleep(0.5)
        if p and p.poll() is None:
            _kill_tree(p)
        self.proc = None
        _claimed.discard(self.port_in_use)
        self.port_in_use = None


DEVICE = Instance("syncthing", GUI_PORT, "the built-in Syncthing")
HUB_WITH_GAMES = Instance("hub-syncthing", GUI_PORT + 1, "the hub's Syncthing")


def plays_here(s):
    """A hub that also syncs this computer's own games."""
    h = (s or {}).get("hub") or {}
    return bool(h.get("enabled") and h.get("play_here"))


def instance_for_hub(s):
    """The Syncthing holding the hub's storage. A hub that only keeps saves uses the usual one
    (its identity stays the same); a hub that also plays games keeps the hub in its own."""
    return HUB_WITH_GAMES if plays_here(s) else DEVICE


def first_start_settings(st, device_on_hub=False):
    """Once it answers: no usage-report prompt, no crash reports, no self-updates, and the safe
    folder defaults every SaveFerry folder uses. device_on_hub: this computer's own Syncthing on a
    hub that also plays games - it talks only to its own hub, so it listens on 127.0.0.1:22001
    and announces nothing (the hub has 22000 and the network)."""
    opts = st._req("GET", "/rest/config/options")
    want = {"urAccepted": -1, "crashReportingEnabled": False, "autoUpgradeIntervalH": 0,
            "startBrowser": False}
    if device_on_hub:
        want.update(listenAddresses=["tcp://127.0.0.1:22001"], localAnnounceEnabled=False,
                    globalAnnounceEnabled=False, relaysEnabled=False, natEnabled=False)
    if any(opts.get(k) != v for k, v in want.items()):
        opts.update(want)
        st._req("PUT", "/rest/config/options", opts)
    d = st.default_folder()
    if not d.get("ignorePerms") or d.get("modTimeWindowS") != 2:
        d.update({"ignorePerms": True, "modTimeWindowS": 2})
        st._req("PUT", "/rest/config/defaults/folder", d)


def stop_all():
    for inst in (DEVICE, HUB_WITH_GAMES):
        if inst.running() or os.path.isfile(inst.cred_path()):
            inst.stop()


# The usual (device) Syncthing, as module functions - what most of SaveFerry calls.
def home():
    return DEVICE.home()


def credentials(s=None):
    return DEVICE.credentials(s)


def save_credentials(b):
    return DEVICE.save_credentials(b)


def ensure_running(s=None, save=None, log=lambda m: None):
    return DEVICE.ensure_running(s, save, log)


def running():
    return DEVICE.running()


def is_up():
    return DEVICE.is_up()


def stop(b=None):
    return DEVICE.stop(b)


def last_lines(n=8):
    return DEVICE.last_lines(n)


# --------------------------------------------------------------------------- which Syncthing

def resolve_mode(s, existing_found):
    """'existing' or 'builtin' for this device. The setting is "auto" (default), "builtin" or
    "existing". Auto uses a separate Syncthing when there is one, the built-in one otherwise -
    and remembers its answer, so a separate Syncthing that is merely slow to start after a reboot
    never makes SaveFerry start a second one beside it."""
    mode = s.get("syncthing_mode", "auto")
    if mode in ("builtin", "existing"):
        return mode
    if s.get("syncthing_resolved") in ("builtin", "existing"):
        return s["syncthing_resolved"]
    if existing_found:
        return "existing"
    return "builtin" if binary() else "existing"
