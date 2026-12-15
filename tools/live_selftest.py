"""Live end-to-end test of the 'NAS wins, newer local saves kept' join.

Uses this device's Syncthing and the configured server. Creates a throwaway folder
gs-selftest (NAS path <storage>/_gamesync/selftest), runs two simulated devices
through it, checks the result, then removes the folder from both Syncthings.
The test files on the NAS are left in _gamesync/selftest; delete them on the server.

    python tools/live_selftest.py
"""
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gamesync import core, engine  # noqa: E402
from gamesync.syncthing import SyncthingError  # noqa: E402

FID = "gs-selftest"


def write(p, txt, age_days):
    with open(p, "w") as f:
        f.write(txt)
    t = time.time() - age_days * 86400
    os.utime(p, (t, t))


def main():
    base = os.path.join(tempfile.gettempdir(), "gamesync-selftest")
    shutil.rmtree(base, ignore_errors=True)
    a, b = os.path.join(base, "deviceA"), os.path.join(base, "deviceB")
    os.makedirs(a)
    os.makedirs(b)
    entry = {"id": "gamesync-selftest", "name": "SaveFerry self-test", "folder_id": FID,
             "server_dir": "_gamesync/selftest", "ignore": [], "platforms": {}}
    local, server, s = core.connect()
    ctx = engine.Context(local, server, s, [], [])
    ap = engine.Applier(ctx, lambda m: print("   ", m, flush=True))
    _wait = ap._wait_synced
    ap._wait_synced = lambda fid, timeout=900: _wait(fid, timeout=180)
    for st_ in (local, server):                 # leftovers from an interrupted run
        try:
            st_.delete_folder(FID)
        except SyncthingError:
            pass
    ok = True
    try:
        print("1) Device A seeds the NAS: save.gci (100 days old) + nasonly.gci")
        write(os.path.join(a, "save.gci"), "old progress", 100)
        write(os.path.join(a, "nasonly.gci"), "only on nas", 50)
        write(os.path.join(a, "nasnewer.gci"), "NAS is newer", 1)
        res = {}
        ap._server_create(entry, res, {"server_path": ctx.storage_root + "/_gamesync/selftest"})
        ap._local_join(entry, res, {"path": a})
        for _ in range(60):
            st = server.db_status(FID)
            if st.get("localFiles", 0) >= 3 and st.get("needTotalItems", 0) == 0:
                break
            time.sleep(2)
        print("   NAS has", server.db_status(FID).get("localFiles"), "files")
        local.delete_folder(FID)

        print("2) Device B joins with a NEWER save.gci + localonly.gci")
        write(os.path.join(b, "save.gci"), "NEW progress", 0)
        write(os.path.join(b, "localonly.gci"), "only on this device", 1)
        write(os.path.join(b, "nasnewer.gci"), "stale local", 30)
        ap._local_join(entry, {}, {"path": b})

        print("3) Results on device B:")
        for name, expect in (("save.gci", "NEW progress"), ("localonly.gci", "only on this device"),
                             ("nasonly.gci", "only on nas"), ("nasnewer.gci", "NAS is newer")):
            p = os.path.join(b, name)
            got = open(p).read() if os.path.exists(p) else None
            ok &= got == expect
            print(f"   {'PASS' if got == expect else 'FAIL'}  {name}: {got!r}")
        for _ in range(30):
            n = server.db_status(FID).get("localFiles")
            if n == 4:
                break
            time.sleep(2)
        print(f"   {'PASS' if n == 4 else 'FAIL'}  NAS has {n} files (expected 4)")
        ok &= n == 4
        if n == 4:
            # the NAS must now hold the NEW save, not the old one
            gi = local.file_info(FID, "save.gci").get("global", {})
            print(f"   NAS save.gci size {gi.get('size')} (new content is 12 bytes)")
            ok &= gi.get("size") == 12
    finally:
        for st_ in (local, server):
            try:
                st_.delete_folder(FID)
            except SyncthingError:
                pass
        shutil.rmtree(base, ignore_errors=True)
    print("SELFTEST", "PASSED" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
