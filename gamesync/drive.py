"""SaveFerry drives syncing; Syncthing only carries the files.

On this device every game save folder is kept paused in Syncthing, with its own rescans and
change watcher off (rescanIntervalS 0, fsWatcherEnabled false), so Syncthing never moves anything
by itself. SaveFerry opens a short sync window - unpause, scan, upload and download until the
folder is in step with the other devices, pause again - when a save here has finished changing,
and every minute to collect saves from other devices. Conversions between apps run only while
the folders are paused: Syncthing never sends a save a game or a converter is still writing, and
never changes a file while it is being converted.
The server is not driven: it is the medium that holds saves until each device collects them.
"""
import os
import time

from .syncthing import SyncthingError

# Every SaveFerry folder, on every device and the server: permissions are never synced (Windows and
# Android have none to give, so a Linux server would stamp its own and record that as an edit),
# and times within 2 s count as equal (network drives and FAT/exFAT round them). Without this a
# server re-versions files it receives, and its "edit" beats a real delete from another device.
SAFE = {"ignorePerms": True, "modTimeWindowS": 2}

QUIET_S = 5                 # a save counts as finished once it has not changed for this long
WINDOW_TIMEOUT_S = 180      # a window never stays open longer (a device offline: next window)


def signature(path):
    """Changes whenever a file in the save folder is added, removed or rewritten."""
    sig = []
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if not d.startswith(".st")]
        for f in files:
            if f.startswith((".syncthing.", "~syncthing~")) or f.endswith(".gamesync-tmp"):
                continue                          # Syncthing's or SaveFerry's half-written files
            try:
                st = os.stat(os.path.join(root, f))
            except OSError:
                continue
            sig.append((os.path.relpath(os.path.join(root, f), path), st.st_size, st.st_mtime_ns))
    return hash(tuple(sorted(sig)))


def take_control(local, fid):
    """Pause the folder and switch off Syncthing's own scanning. Returns the folder, or None for
    one SaveFerry must not drive yet (still joining: receive-only)."""
    f = local.folder(fid)
    if not f or f.get("type") != "sendreceive":
        return None
    want = dict(SAFE, fsWatcherEnabled=False, paused=True, rescanIntervalS=0)
    if any(f.get(k) != v for k, v in want.items()):
        f.update(want)
        local.put_folder(f)
    return f


def make_safe(st, fids):
    """Apply SAFE to these folders on a Syncthing that SaveFerry does not drive (the server)."""
    for f in st.folders():
        if f["id"] in fids and any(f.get(k) != v for k, v in SAFE.items()):
            f.update(SAFE)
            st.put_folder(f)


def release(local, fid):
    """Hand the folder back to Syncthing (when the user turns SaveFerry's driving off)."""
    f = local.folder(fid)
    if f and (f.get("paused") or not f.get("fsWatcherEnabled") or not f.get("rescanIntervalS")):
        f.update({"fsWatcherEnabled": True, "paused": False, "rescanIntervalS": 3600})
        local.put_folder(f)


def _set_paused(local, fid, paused):
    f = local.folder(fid)
    if f and f.get("paused") != paused:
        f["paused"] = paused
        local.put_folder(f)
    return f


def _in_step(local, fid, f):
    s = local.db_status(fid)
    if s.get("state") != "idle" or s.get("needTotalItems", 0):
        return False                              # still scanning or downloading
    for d in f.get("devices", []):                # every connected device has our changes
        try:
            c = local.completion(fid, d["deviceID"])
        except SyncthingError:
            continue
        if c and c.get("remoteState", "valid") == "valid" and c.get("completion", 100) < 100:
            if _we_hold_any(local, fid, d["deviceID"]):
                return False
    return True


def _we_hold_any(local, fid, device):
    """Does `device` still lack a file that this device has, in the version everyone should
    have? Files only some other device ever had, or that this device ignores, are not ours to
    send: waiting for them would hold every window open until it times out."""
    try:
        need = local.remote_need(fid, device)
    except SyncthingError:
        return True
    for item in need:
        try:
            info = local.file_info(fid, item["name"])
        except SyncthingError:
            continue                              # not in our index at all
        mine, glob = info.get("local") or {}, info.get("global") or {}
        if not mine or mine.get("ignored") or mine.get("invalid") or mine.get("localFlags"):
            continue
        if mine.get("version") == glob.get("version"):
            return True                           # ours to send; still on its way
    return False


def window(local, fids, log=None, sig=None, server_done=None):
    """Let Syncthing upload and download these folders, then pause them again.

    A save made or deleted while the window is open would otherwise be missed (Syncthing does
    not watch by itself): just before closing, each folder is scanned once more. sig(fid), if
    given, is taken right before that last scan and returned as {fid: signature}, so anything
    changed after it is still seen as a change next time.

    server_done(fid), if given, asks the server whether this device now has everything it
    holds. Without it a window could close before the server's list of new saves even arrived
    (our own list then still says nothing is missing), and the save would never be pulled."""
    opened, snaps = {}, {}

    def done(fid):
        if not _in_step(local, fid, opened[fid]):
            return False
        try:
            return server_done is None or server_done(fid)
        except Exception:
            return True                           # the server cannot tell: do not hold the window
    try:
        for fid in fids:
            f = _set_paused(local, fid, False)
            if f:
                opened[fid] = f
        time.sleep(2)
        for fid in opened:
            local.scan(fid)                       # only now does Syncthing look at our changes
        end = time.time() + WINDOW_TIMEOUT_S
        waiting = set(opened)
        while waiting and time.time() < end:
            time.sleep(2)
            waiting = {fid for fid in waiting if not done(fid)}
        if waiting and log:
            log(f"[sync] Not every device was reachable for {', '.join(sorted(waiting))}; "
                "the rest moves in a later window")
        last_look = [fid for fid in opened if fid not in waiting]
        for fid in last_look:
            if sig:
                snaps[fid] = sig(fid)
            local.scan(fid)                       # changes made during the window
        end = time.time() + 60
        while last_look and time.time() < end:
            time.sleep(1)
            last_look = [fid for fid in last_look if not done(fid)]
    finally:
        for fid in opened:
            try:
                _set_paused(local, fid, True)
            except SyncthingError:
                pass
    return snaps
