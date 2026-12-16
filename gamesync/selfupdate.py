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


def can_update():
    return frozen_windows() and bool(RELEASES)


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
    if not frozen_windows():
        raise ValueError("only the Windows app restarts itself")

    def work():
        spawn(sys.executable, _args(), {ENV_PID: str(os.getpid())})
        _exit_after(log, "Restarting SaveFerry")

    threading.Thread(target=work, daemon=True).start()


def update(version, log):
    """Download SaveFerry `version` and restart into it. Runs in the background."""
    if not VERSION_RE.fullmatch(version or ""):
        raise ValueError("give a version such as 0.3.66")
    if not can_update():
        raise ValueError("only the Windows app updates itself")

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
