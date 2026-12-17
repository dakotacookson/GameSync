"""SaveFerry updates and restarts itself (Windows app).

A restart must never depend on anything outside the app. Task Scheduler, for one, starts no task
on a handheld running on battery (its default). A cmd helper script was tried too: on a machine
with no console its piped commands could wait forever. So SaveFerry hands over to itself:

  restart: the running app starts a new copy of SaveFerry.exe with SAVEFERRY_WAIT_PID set and
           exits. The new copy waits (a real Windows wait on the process) until the old one is
           gone, then carries on starting up as usual.
  update:  the download is saved as SaveFerry.exe.new and started with SAVEFERRY_WAIT_PID and
           SAVEFERRY_REPLACE (the path of SaveFerry.exe). Once the old copy is gone it copies
           itself over SaveFerry.exe, starts that, and exits; the new SaveFerry.exe then
           deletes SaveFerry.exe.new.

Every copy is started by the running app, so it stays in the same desktop session.
"""
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

try:
    from ._version import RELEASES                 # stamped in by the release build
except ImportError:                                # a source checkout: no self-update
    RELEASES = None

VERSION_RE = re.compile(r"\d+\.\d+\.\d+")
MIN_SIZE = 5 * 1024 * 1024                         # a real SaveFerry.exe is far larger
WAIT_S = 120
ENV_PID, ENV_REPLACE = "SAVEFERRY_WAIT_PID", "SAVEFERRY_REPLACE"
_FLAGS = 0x00000008 | 0x00000200                   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
_BREAKAWAY = 0x01000000                            # CREATE_BREAKAWAY_FROM_JOB


def frozen_windows():
    return os.name == "nt" and bool(getattr(sys, "frozen", False))


def frozen_linux():
    return sys.platform.startswith("linux") and bool(getattr(sys, "frozen", False))         and "ANDROID_ROOT" not in os.environ


def can_update():
    """True where SaveFerry replaces itself: the Windows app and the Linux build. Android
    updates go through the system installer (the app shows the download)."""
    return (frozen_windows() or frozen_linux()) and bool(RELEASES)


def _vtuple(v):
    return tuple(int(x) for x in v.split("."))


_latest = {"t": 0.0, "v": None}


def latest(max_age_s=6 * 3600):
    """The newest released version (from the releases page), or None when it can't be read.
    Asked at most every few hours."""
    if not RELEASES:
        return None
    if _latest["v"] and time.time() - _latest["t"] < max_age_s:
        return _latest["v"]
    try:
        req = urllib.request.Request(RELEASES + "/latest", method="HEAD", headers={"User-Agent": "SaveFerry"})
        with urllib.request.urlopen(req, timeout=15) as r:
            m = re.search(r"/tag/v(\d+\.\d+\.\d+)$", r.geturl())
    except OSError:
        return _latest["v"]
    if m:
        _latest.update(t=time.time(), v=m.group(1))
    return _latest["v"]


def check(current):
    """{"latest", "newer", "can_update", "page"} for the app's update notice."""
    v = latest()
    newer = bool(v and VERSION_RE.fullmatch(current or "") and _vtuple(v) > _vtuple(current))
    return {"current": current, "latest": v, "newer": newer, "can_update": can_update(),
            "page": f"{RELEASES}/latest" if RELEASES else None}


def linux_arch():
    m = __import__("platform").machine().lower()
    return "arm64" if m in ("aarch64", "arm64") else "x86_64"


def download_url(version):
    return f"{RELEASES}/download/v{version}/SaveFerry-{version}-windows.exe"


def _check_exe(path):
    if os.path.getsize(path) < MIN_SIZE:
        raise OSError("the download is too small to be SaveFerry")
    with open(path, "rb") as fh:
        if fh.read(2) != b"MZ":
            raise OSError("the download is not a Windows program")


def wait_for_exit(pid, timeout_s=WAIT_S):
    """Wait until process `pid` has ended. True when it has (or never existed)."""
    if os.name != "nt":
        end = time.time() + timeout_s
        while time.time() < end:
            try:
                os.kill(pid, 0)
            except OSError:
                return True
            time.sleep(0.5)
        return False
    import ctypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x00100000, False, int(pid))   # SYNCHRONIZE
    if not h:
        return True                                  # already gone
    try:
        return k.WaitForSingleObject(h, int(timeout_s * 1000)) == 0
    finally:
        k.CloseHandle(h)


def spawn(exe, args, env_extra):
    """Start `exe args` on its own (no console, not tied to us), with extra environment."""
    env = {k: v for k, v in os.environ.items() if k not in (ENV_PID, ENV_REPLACE)}
    env.update(env_extra)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"        # a fresh SaveFerry, not a child of this one
    for a in list(env):                               # PyInstaller's own temp-folder variables
        if a.startswith("_MEI") or a.startswith("_PYI"):
            env.pop(a)
    kw = dict(env=env, close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
              stderr=subprocess.DEVNULL)
    if os.name == "nt":
        try:
            return subprocess.Popen([exe] + list(args), creationflags=_FLAGS | _BREAKAWAY, **kw)
        except OSError:                               # a job that forbids breaking away
            return subprocess.Popen([exe] + list(args), creationflags=_FLAGS, **kw)
    return subprocess.Popen([exe] + list(args), start_new_session=True, **kw)


def on_start(argv):
    """Called first thing when SaveFerry starts. Waits for the copy being replaced; when this copy
    is a download that must take its place, puts itself in place, starts it and returns False
    (this process then exits). True: carry on starting."""
    pid = os.environ.pop(ENV_PID, None)
    target = os.environ.pop(ENV_REPLACE, None)
    if pid and pid.isdigit():
        wait_for_exit(int(pid))
    if target:
        me = sys.executable
        for _ in range(60):                           # the old program may stay locked a moment
            try:
                shutil.copyfile(me, target + ".tmp")
                os.replace(target + ".tmp", target)
                break
            except OSError:
                time.sleep(1)
        spawn(target, argv, {})
        return False
    if frozen_windows():
        leftover = sys.executable + ".new"
        for _ in range(20):                           # the copy that put us in place exits soon
            if not os.path.exists(leftover):
                break
            try:
                os.remove(leftover)
            except OSError:
                time.sleep(0.5)
    return True


def _args():
    return list(sys.argv[1:]) or ["run", "--no-window"]


def _exit_after(log, text):
    log(text)
    time.sleep(1)
    from . import bundled
    try:
        bundled.stop_all()                            # our Syncthing goes with us
    finally:
        os._exit(0)


def restart(log):
    if frozen_linux():
        threading.Thread(target=_exec_self, args=(log, "Restarting SaveFerry"), daemon=True).start()
        return
    if not frozen_windows():
        raise ValueError("only the Windows and Linux apps restart themselves")

    def work():
        spawn(sys.executable, _args(), {ENV_PID: str(os.getpid())})
        _exit_after(log, "Restarting SaveFerry")

    threading.Thread(target=work, daemon=True).start()


def _exec_self(log, text):
    """Linux: become the (new) program in place: same process, so a systemd service or the
    terminal that started SaveFerry carries on with it."""
    log(text)
    time.sleep(1)
    from . import bundled
    try:
        bundled.stop_all()
    except Exception:                                 # noqa: BLE001 - starting again matters more
        pass
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_MEI", "_PYI"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    os.execve(sys.executable, [sys.executable] + _args(), env)


def _update_linux(version, log):
    import tarfile
    exe = sys.executable
    part, new = exe + ".tar.gz.part", exe + ".new"
    url = f"{RELEASES}/download/v{version}/SaveFerry-{version}-linux-{linux_arch()}.tar.gz"
    try:
        log(f"Downloading SaveFerry {version}")
        req = urllib.request.Request(url, headers={"User-Agent": "SaveFerry"})
        with urllib.request.urlopen(req, timeout=120) as r, open(part, "wb") as fh:
            while chunk := r.read(1 << 20):
                fh.write(chunk)
        with tarfile.open(part, "r:gz") as tf:
            m = next((m for m in tf.getmembers() if m.isfile() and m.name.rsplit("/", 1)[-1] == "saveferry"), None)
            if m is None:
                raise OSError("the download has no saveferry program in it")
            with tf.extractfile(m) as src, open(new, "wb") as fh:
                shutil.copyfileobj(src, fh)
        if os.path.getsize(new) < MIN_SIZE:
            raise OSError("the download is too small to be SaveFerry")
        with open(new, "rb") as fh:
            if fh.read(4) != b"\x7fELF":
                raise OSError("the download is not a Linux program")
        os.chmod(new, 0o755)
        os.replace(new, exe)                          # Linux lets a running program be replaced
    except Exception as ex:                           # noqa: BLE001 - reported, the app keeps running
        log(f"Update to {version} failed: {ex}")
        for f in (part, new):
            try:
                os.remove(f)
            except OSError:
                pass
        return
    try:
        os.remove(part)
    except OSError:
        pass
    _exec_self(log, f"Updating SaveFerry to {version}")


def update(version, log):
    """Download SaveFerry `version` and restart into it. Runs in the background."""
    if not VERSION_RE.fullmatch(version or ""):
        raise ValueError("give a version such as 0.3.66")
    if not can_update():
        raise ValueError("this copy of SaveFerry cannot update itself; download the new version")
    if frozen_linux():
        threading.Thread(target=_update_linux, args=(version, log), daemon=True).start()
        return

    def work():
        new = sys.executable + ".new"
        try:
            log(f"Downloading SaveFerry {version}")
            req = urllib.request.Request(download_url(version), headers={"User-Agent": "SaveFerry"})
            with urllib.request.urlopen(req, timeout=120) as r, open(new, "wb") as fh:
                while chunk := r.read(1 << 20):
                    fh.write(chunk)
            _check_exe(new)
            spawn(new, _args(), {ENV_PID: str(os.getpid()), ENV_REPLACE: sys.executable})
        except Exception as ex:                       # noqa: BLE001 - reported, the app keeps running
            log(f"Update to {version} failed: {ex}")
            try:
                os.remove(new)
            except OSError:
                pass
            return
        _exit_after(log, f"Updating SaveFerry to {version}")

    threading.Thread(target=work, daemon=True).start()
