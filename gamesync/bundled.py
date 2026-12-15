"""GameSync's own Syncthing, shipped inside the app, so nobody has to install Syncthing.

It runs hidden as a child process with its own settings folder (data_dir/syncthing) and is only
reachable by GameSync:
  * its API and web page listen on 127.0.0.1 only (a hub opens the API to the home network only
    for devices it has approved - see hub.py);
  * it has no web page: Syncthing's interface is replaced by a one-line note (no_page_dir), and
    behind that its login is a long random one nobody is shown;
  * its address and API key are generated here and used by GameSync directly - nothing to copy.
GameSync restarts it if it stops, never lets it update itself (the bundled version is pinned and
checked when the app is built) and stops it when GameSync exits.

A separate Syncthing (SyncTrayzor, a normal install, Syncthing-Fork on Android) keeps working:
see resolve_mode(). The two never manage the same device.
"""
import os
import secrets
import socket
import subprocess
import sys
import threading
import time

from . import paths

VERSION = "v2.2.0"                       # the version CI bundles (see .github/workflows)
GUI_PORT = 8385                          # never 8384: that is a separate Syncthing's default
_lock = threading.Lock()
_cred_lock = threading.Lock()
_proc = None
_supervisor = None
_stopping = False
configured = False                       # first_start_settings applied in this session
_restarting = False                      # the supervisor is waiting to restart it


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
            return c
    return None


def home():
    return os.path.join(paths.data_dir(), "syncthing")


def free_port(preferred, host="127.0.0.1"):
    """`preferred` if nothing is listening there, otherwise the next free one."""
    for port in range(preferred, preferred + 200):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    raise OSError(f"no free port near {preferred}")


def _cred_path():
    return os.path.join(home(), "gamesync-credentials.json")


def credentials(s=None):
    """The built-in Syncthing's port, API key and locked web-page login: made once, under a lock,
    and kept in a private file of their own (never synced, never shown), so two parts of GameSync
    starting at the same moment always agree on them. Returns (creds, changed)."""
    import json
    with _cred_lock:
        try:
            with open(_cred_path(), encoding="utf-8") as fh:
                b = json.load(fh)
        except (OSError, ValueError):
            b = {}
        legacy = (s or {}).get("builtin") or {}             # from v0.3.27/28 settings.json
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
            b["port"] = GUI_PORT
            changed = True
        if changed or not os.path.isfile(_cred_path()):
            save_credentials(b)
        return b, changed


def save_credentials(b):
    import json
    os.makedirs(home(), exist_ok=True)
    tmp = _cred_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(b, fh)
    os.replace(tmp, _cred_path())


def _hidden():
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}


def _generate(exe, b):
    """First start: keys and a config whose web page is locked."""
    if os.path.isfile(os.path.join(home(), "config.xml")):
        return
    os.makedirs(home(), exist_ok=True)
    subprocess.run([exe, "generate", "--home", home(), "--gui-user", b["gui_user"],
                    "--gui-password", "-"], input=b["gui_password"], text=True,
                   capture_output=True, timeout=120, check=True, **_hidden())


NO_PAGE = ("<!DOCTYPE html><title>GameSync</title><p>This Syncthing is part of GameSync and has no "
           "web page. Open GameSync instead.</p>")


def no_page_dir():
    """Syncthing's web page is replaced by a one-line note: its interface starts from index.html,
    so with that file swapped (through Syncthing's own --debug-gui-assets-dir option, the official
    program unmodified) the interface never loads. The API GameSync uses is unaffected."""
    d = os.path.join(home(), "no-web-page")
    for sub in ("", "default"):
        os.makedirs(os.path.join(d, sub), exist_ok=True)
        with open(os.path.join(d, sub, "index.html"), "w", encoding="utf-8") as fh:
            fh.write(NO_PAGE)
    return d


def _command(exe, b):
    return [exe, "serve", "--home", home(), "--gui-address", f"127.0.0.1:{b['port']}",
            "--debug-gui-assets-dir", no_page_dir(),
            "--gui-apikey", b["api_key"], "--no-browser", "--no-restart", "--no-upgrade",
            "--log-file", os.path.join(home(), "syncthing.log"),
            "--log-max-size", str(5 * 1024 * 1024), "--log-max-old-files", "2"] +         (["--no-console"] if os.name == "nt" else [])     # a Windows-only option


def _env():
    """Android starts apps without HOME or TMPDIR; Syncthing needs both (Syncthing-Fork sets them
    too). They point inside the built-in Syncthing's own folder."""
    env = dict(os.environ)
    tmp = os.path.join(home(), "tmp")
    os.makedirs(tmp, exist_ok=True)
    if not env.get("HOME") or not os.path.isdir(env["HOME"]):
        env["HOME"] = home()
    if not env.get("TMPDIR") or not os.path.isdir(env["TMPDIR"]):
        env["TMPDIR"] = tmp
    env["STNOUPGRADE"] = "1"
    return env


def _launch(exe, b):
    global _proc
    extra = _hidden() if os.name == "nt" else {"start_new_session": True}   # one group to end
    with open(os.path.join(home(), "syncthing-output.log"), "wb") as out:   # this run only
        _proc = subprocess.Popen(_command(exe, b), stdin=subprocess.DEVNULL, stdout=out,
                                 stderr=subprocess.STDOUT, env=_env(), **extra)
    return _proc


def last_lines(n=8):
    """The end of Syncthing's own log (and its console output), to show why it stopped."""
    out = []
    for name in ("syncthing-output.log", "syncthing.log"):
        try:
            with open(os.path.join(home(), name), "rb") as fh:
                fh.seek(0, 2)
                fh.seek(max(0, fh.tell() - 4000))
                out += [ln.decode("utf-8", "replace").strip() for ln in fh.read().splitlines()[-n:]]
        except OSError:
            continue
    return [ln for ln in out if ln][-n:]


def _supervise(exe, b, log):
    """Keep it running: restart after a crash, waiting longer each time it fails quickly."""
    delay = 2
    while not _stopping:
        p = _proc
        if p is None:
            return
        started = time.time()
        p.wait()
        if _stopping:
            return
        delay = 2 if time.time() - started > 300 else min(delay * 2, 120)
        log(f"[syncthing] The built-in Syncthing stopped (code {p.returncode}); restarting in {delay}s")
        for ln in last_lines():
            log(f"[syncthing]   {ln}")
        global _restarting
        _restarting = True                        # ensure_running must not start a second copy
        time.sleep(delay)
        try:
            if not _stopping:
                with _lock:
                    _launch(exe, b)
        finally:
            _restarting = False


def running():
    return _proc is not None and _proc.poll() is None


def is_up():
    """Answering right now (also when this session reused one already running)."""
    if running():
        return True
    return os.path.isfile(_cred_path()) and _ping(credentials()[0])


def ensure_running(s=None, save=None, log=lambda m: None):
    """Start the built-in Syncthing if it is not running. Returns (url, api_key)."""
    global _supervisor, _stopping
    exe = binary()
    if not exe:
        raise FileNotFoundError("this GameSync build has no built-in Syncthing")
    with _lock:
        b, _changed = credentials(s)
        if not running() and _ping(b):
            return f"http://127.0.0.1:{b['port']}", b["api_key"]   # still running from last time
        if _restarting:
            from .syncthing import Unreachable
            raise Unreachable("The built-in Syncthing is restarting", who="this device")
        if not running():
            if not _port_is_ours(b):
                b["port"] = free_port(b["port"])
                save_credentials(b)
            _generate(exe, b)
            _stopping = False
            _launch(exe, b)
            log(f"[syncthing] Started the built-in Syncthing {VERSION}")
            if _supervisor is None or not _supervisor.is_alive():
                _supervisor = threading.Thread(target=_supervise, args=(exe, b, log), daemon=True)
                _supervisor.start()
    return f"http://127.0.0.1:{b['port']}", b["api_key"]


def _port_is_ours(b):
    """The saved port is free, or our own Syncthing already answers there (GameSync restarted
    while its Syncthing kept running)."""
    try:
        if free_port(b["port"]) == b["port"]:
            return True
    except OSError:
        pass
    return _ping(b)


def _ping(b):
    import urllib.request
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{b['port']}/rest/system/ping",
                                     headers={"X-API-Key": b["api_key"]})
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status == 200
    except OSError:
        return False


def first_start_settings(st):
    """Once it answers: no usage-report prompt, no crash reports, no self-updates, and the safe
    folder defaults every GameSync folder uses."""
    opts = st._req("GET", "/rest/config/options")
    want = {"urAccepted": -1, "crashReportingEnabled": False, "autoUpgradeIntervalH": 0,
            "startBrowser": False}
    if any(opts.get(k) != v for k, v in want.items()):
        opts.update(want)
        st._req("PUT", "/rest/config/options", opts)
    d = st.default_folder()
    if not d.get("ignorePerms") or d.get("modTimeWindowS") != 2:
        d.update({"ignorePerms": True, "modTimeWindowS": 2})
        st._req("PUT", "/rest/config/defaults/folder", d)


def stop(b=None):
    b = b or (credentials()[0] if os.path.isfile(_cred_path()) else None)
    """Stop it. Syncthing runs as a small watcher process plus the real worker, so it is asked to
    shut down through its API (which ends both cleanly); the whole process tree is ended only if
    that does not work."""
    global _stopping, _proc
    _stopping = True
    p = _proc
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
    _proc = None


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


# --------------------------------------------------------------------------- which Syncthing

def resolve_mode(s, existing_found):
    """'existing' or 'builtin' for this device. The setting is "auto" (default), "builtin" or
    "existing". Auto uses a separate Syncthing when there is one, the built-in one otherwise -
    and remembers its answer, so a separate Syncthing that is merely slow to start after a reboot
    never makes GameSync start a second one beside it."""
    mode = s.get("syncthing_mode", "auto")
    if mode in ("builtin", "existing"):
        return mode
    if s.get("syncthing_resolved") in ("builtin", "existing"):
        return s["syncthing_resolved"]
    if existing_found:
        return "existing"
    return "builtin" if binary() else "existing"
