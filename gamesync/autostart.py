"""Start SaveFerry automatically when the user signs in (Windows and Linux).

Windows: a shortcut in the Startup folder. Linux: a systemd user service where systemd runs the
user's session (most desktops, and the Steam Deck in both Game and Desktop Mode), otherwise an
XDG autostart entry (desktops without systemd). A service file the user installed themselves
(saveferry.service from the release, e.g. on a hub) is only ever enabled or disabled, never
rewritten or removed.
"""
import os
import shutil
import subprocess
import sys

from . import paths

UNIT = "saveferry.service"
MARK = "# written by SaveFerry"


def _command():
    if getattr(sys, "frozen", False):
        return [sys.executable, "run", "--no-window"]
    return [sys.executable, "-m", "gamesync", "run", "--no-window"]


def _quote(a):
    return '"' + a.replace("\\", "\\\\").replace('"', '\\"') + '"' if any(c in a for c in ' "\\') else a


def _config():
    return os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")


def _unit_path():
    return os.path.join(_config(), "systemd", "user", UNIT)


def _desktop_path():
    return os.path.join(_config(), "autostart", "saveferry.desktop")


def _systemd():
    if not shutil.which("systemctl"):
        return False
    try:
        return subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True,
                              timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _sysctl(*args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=20)


def supported():
    return paths.os_name() in ("windows", "linux")


def linux_enabled():
    if os.path.isfile(_desktop_path()):
        return True
    if os.path.isfile(_unit_path()) and _systemd():
        return _sysctl("is-enabled", UNIT).stdout.strip() in ("enabled", "enabled-runtime", "linked")
    return False


def linux_set(enabled):
    """Turn starting at sign-in on or off. Returns whether it is now on."""
    if _systemd():
        unit = _unit_path()
        if enabled and not os.path.isfile(unit):
            os.makedirs(os.path.dirname(unit), exist_ok=True)
            with open(unit, "w", encoding="utf-8") as fh:
                fh.write(f"{MARK}\n[Unit]\nDescription=SaveFerry (game-save sync)\n"
                         f"After=network-online.target\n\n[Service]\n"
                         f"ExecStart={' '.join(_quote(a) for a in _command())}\n"
                         f"Restart=on-failure\nRestartSec=10\n\n[Install]\nWantedBy=default.target\n")
            _sysctl("daemon-reload")
        if os.path.isfile(unit):
            # Enabled only: it starts at the next sign-in (this copy is already running).
            _sysctl("enable" if enabled else "disable", UNIT)
    if enabled and not _systemd():
        os.makedirs(os.path.dirname(_desktop_path()), exist_ok=True)
        with open(_desktop_path(), "w", encoding="utf-8") as fh:
            fh.write("[Desktop Entry]\nType=Application\nName=SaveFerry\nComment=Game-save sync\n"
                     f"Exec={' '.join(_quote(a) for a in _command())}\nX-GNOME-Autostart-enabled=true\n"
                     "NoDisplay=true\n")
    elif not enabled and os.path.isfile(_desktop_path()):
        os.remove(_desktop_path())
    return linux_enabled()
