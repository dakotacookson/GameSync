"""SaveFerry updates and restarts itself (Windows app).

A restart must never depend on anything outside the app: Task Scheduler, for one, starts no
task on a handheld running on battery (its default), so an update pushed that way simply never
started. Instead the running app hands over to a tiny helper script it starts itself. The helper
waits for SaveFerry to exit, puts the new program in place and starts it again. It inherits the
app's own desktop session, so the restarted app is exactly where the old one was.
"""
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request

from . import paths

try:
    from ._version import RELEASES                 # stamped in by the release build
except ImportError:                                # a source checkout: no self-update
    RELEASES = None
VERSION_RE = re.compile(r"\d+\.\d+\.\d+")
MIN_SIZE = 5 * 1024 * 1024                         # a real SaveFerry.exe is far larger


def can_update():
    return os.name == "nt" and bool(getattr(sys, "frozen", False)) and bool(RELEASES)


def download_url(version):
    return f"{RELEASES}/download/v{version}/SaveFerry-{version}-windows.exe"


def _check_exe(path):
    if os.path.getsize(path) < MIN_SIZE:
        raise OSError("the download is too small to be SaveFerry")
    with open(path, "rb") as fh:
        if fh.read(2) != b"MZ":
            raise OSError("the download is not a Windows program")


def helper_script(pid, exe, new, args):
    """A cmd script: wait for `pid` to exit, move `new` over `exe` (when given), start `exe`."""
    q = lambda s: '"' + s.replace('"', '') + '"'
    lines = ["@echo off", "setlocal enabledelayedexpansion", "set n=0",
             ":wait",
             f'tasklist /FI "PID eq {int(pid)}" 2>nul | find "{int(pid)}" >nul',
             "if not errorlevel 1 (ping -n 2 127.0.0.1 >nul & set /a n+=1 & if !n! lss 120 goto wait)"]
    if new:
        lines += ["set m=0",
                  ":move",
                  f"move /y {q(new)} {q(exe)} >nul 2>&1",
                  "if errorlevel 1 (ping -n 2 127.0.0.1 >nul & set /a m+=1 & if !m! lss 60 goto move)"]
    lines += [f'start "" {q(exe)} {" ".join(q(a) for a in args)}', 'del "%~f0"']
    return "\r\n".join(lines) + "\r\n"


def _handover(new, log):
    exe = sys.executable
    args = [a for a in sys.argv[1:]] or ["run", "--no-window"]
    script = os.path.join(paths.data_dir(), "saveferry-restart.cmd")
    with open(script, "w", encoding="ascii", errors="replace") as fh:
        fh.write(helper_script(os.getpid(), exe, new, args))
    flags = 0x00000008 | 0x00000200 | 0x08000000    # DETACHED_PROCESS | NEW_PROCESS_GROUP | NO_WINDOW
    subprocess.Popen(["cmd.exe", "/c", script], creationflags=flags, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log("Restarting SaveFerry" + (" with the new version" if new else ""))
    time.sleep(1)
    from . import bundled
    try:
        bundled.stop_all()                        # our Syncthing goes with us
    finally:
        os._exit(0)


def restart(log):
    if not (os.name == "nt" and getattr(sys, "frozen", False)):
        raise ValueError("only the Windows app restarts itself")
    threading.Thread(target=_handover, args=(None, log), daemon=True).start()


def update(version, log):
    """Download SaveFerry `version` and restart into it. Runs in the background."""
    if not VERSION_RE.fullmatch(version or ""):
        raise ValueError("give a version such as 0.3.64")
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
        except Exception as ex:                    # noqa: BLE001 - reported, the app keeps running
            log(f"Update to {version} failed: {ex}")
            try:
                os.remove(new)
            except OSError:
                pass
            return
        _handover(new, log)

    threading.Thread(target=work, daemon=True).start()
