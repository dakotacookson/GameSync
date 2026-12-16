"""SaveFerry drives syncing: folders stay paused and only move inside SaveFerry's windows."""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gamesync import drive  # noqa: E402


class FakeST:
    def __init__(self, folders):
        self.f = {f["id"]: dict(f) for f in folders}
        self.history = []                          # (fid, paused) every time a folder is saved
        self.scanned = []

    def folder(self, fid):
        return dict(self.f[fid]) if fid in self.f else None

    def put_folder(self, f):
        self.f[f["id"]] = dict(f)
        self.history.append((f["id"], f.get("paused")))

    def scan(self, fid):
        assert not self.f[fid]["paused"], "scanned a paused folder"
        self.scanned.append(fid)

    def db_status(self, fid):
        return {"state": "idle", "needTotalItems": 0}

    def completion(self, fid, device):
        return {"completion": 100}

    def remote_need(self, fid, device):            # (only asked when completion < 100)
        return [{"name": "our.sav"}]

    def file_info(self, fid, name):
        return {"local": {"version": [1]}, "global": {"version": [1]}}


class Drive(unittest.TestCase):
    def test_take_control_pauses_and_stops_syncthing_scanning(self):
        st = FakeST([{"id": "gs-psp", "type": "sendreceive", "paused": False,
                      "fsWatcherEnabled": True, "rescanIntervalS": 3600}])
        self.assertTrue(drive.take_control(st, "gs-psp"))
        f = st.folder("gs-psp")
        self.assertEqual((f["paused"], f["fsWatcherEnabled"], f["rescanIntervalS"]), (True, False, 0))
        self.assertEqual((f["ignorePerms"], f["modTimeWindowS"]), (True, 2))
        drive.take_control(st, "gs-psp")
        self.assertEqual(len(st.history), 1)       # already in hand: nothing rewritten

    def test_server_folders_never_sync_permissions(self):
        st = FakeST([{"id": "gs-psp", "ignorePerms": False, "modTimeWindowS": 0},
                     {"id": "photos", "ignorePerms": False}])
        st.folders = lambda: [dict(f) for f in st.f.values()]
        drive.make_safe(st, {"gs-psp"})
        self.assertEqual((st.f["gs-psp"]["ignorePerms"], st.f["gs-psp"]["modTimeWindowS"]), (True, 2))
        self.assertFalse(st.f["photos"]["ignorePerms"])

    def test_a_joining_folder_is_left_alone(self):
        st = FakeST([{"id": "gs-new", "type": "receiveonly", "paused": False}])
        self.assertFalse(drive.take_control(st, "gs-new"))
        self.assertEqual(st.history, [])

    def test_window_opens_scans_and_closes(self):
        st = FakeST([{"id": "a", "type": "sendreceive", "paused": True, "devices": [{"deviceID": "S"}]},
                     {"id": "b", "type": "sendreceive", "paused": True, "devices": []}])
        drive.window(st, ["a", "b"])
        self.assertEqual(sorted(set(st.scanned)), ["a", "b"])
        self.assertTrue(st.folder("a")["paused"] and st.folder("b")["paused"])

    def test_a_change_during_the_window_is_not_lost(self):
        st = FakeST([{"id": "a", "type": "sendreceive", "paused": True}])
        files = {"v": 1}
        orig = st.db_status
        st.db_status = lambda fid: (files.update(v=2), orig(fid))[1]   # a delete mid-window
        snaps = drive.window(st, ["a"], sig=lambda fid: files["v"])
        self.assertEqual(st.scanned, ["a", "a"])             # looked again before closing
        self.assertEqual(snaps, {"a": 2})
        self.assertTrue(st.f["a"]["paused"])

    def test_window_closes_even_when_a_device_is_offline(self):
        st = FakeST([{"id": "a", "type": "sendreceive", "paused": True, "devices": [{"deviceID": "S"}]}])
        st.completion = lambda fid, d: {"completion": 40}
        old = drive.WINDOW_TIMEOUT_S
        drive.WINDOW_TIMEOUT_S = 3
        try:
            drive.window(st, ["a"], log=lambda m: None)
        finally:
            drive.WINDOW_TIMEOUT_S = old
        self.assertTrue(st.folder("a")["paused"])

    def test_window_waits_until_the_server_says_we_have_everything(self):
        # Our own list says nothing is missing (the server's list has not arrived yet): the
        # window must stay open until the server sees this device complete.
        st = FakeST([{"id": "a", "type": "sendreceive", "paused": True}])
        asked = []

        def server_done(fid):
            asked.append(fid)
            return len(asked) >= 3
        drive.window(st, ["a"], server_done=server_done)
        self.assertGreaterEqual(len(asked), 3)
        self.assertTrue(st.folder("a")["paused"])

    def test_a_server_that_cannot_answer_does_not_hold_the_window(self):
        st = FakeST([{"id": "a", "type": "sendreceive", "paused": True}])

        def broken(fid):
            raise OSError("server offline")
        drive.window(st, ["a"], server_done=broken)
        self.assertTrue(st.folder("a")["paused"])

    def test_signature_sees_changes_but_not_half_written_files(self):
        d = tempfile.mkdtemp(prefix="gs-drive-")
        try:
            open(os.path.join(d, "save.sav"), "w").close()
            a = drive.signature(d)
            open(os.path.join(d, ".syncthing.save.sav.tmp"), "w").close()
            self.assertEqual(drive.signature(d), a)
            with open(os.path.join(d, "save.sav"), "w") as fh:
                fh.write("progress")
            self.assertNotEqual(drive.signature(d), a)
        finally:
            shutil.rmtree(d)


class InStep(unittest.TestCase):
    def st(self, need, files):
        st = FakeST([{"id": "a", "type": "sendreceive", "paused": False, "devices": [{"deviceID": "HUB"}]}])
        st.completion = lambda fid, d: {"completion": 90, "remoteState": "valid"}
        st.remote_need = lambda fid, d: [{"name": n} for n in need]
        st.file_info = lambda fid, n: files[n]
        return st

    def test_waits_for_a_save_this_device_is_sending(self):
        v = [{"id": "X", "value": 3}]
        st = self.st(["save.srm"], {"save.srm": {"local": {"version": v}, "global": {"version": v}}})
        self.assertFalse(drive._in_step(st, "a", st.folder("a")))

    def test_does_not_wait_for_files_it_cannot_send(self):
        st = self.st(["game.exe", "config.json", "old.sav"], {
            "game.exe": {"local": {}, "global": {"version": [1]}},                 # never had it
            "config.json": {"local": {"version": [1], "ignored": True}, "global": {"version": [1]}},
            "old.sav": {"local": {"version": [1]}, "global": {"version": [2]}}})   # someone newer
        self.assertTrue(drive._in_step(st, "a", st.folder("a")))


class ServerIgnores(unittest.TestCase):
    def test_rules_are_added_never_removed_and_star_stays_last(self):
        from gamesync.engine import server_ignores
        self.assertEqual(server_ignores([], ["!/default.sav", "*"]), ["!/default.sav", "*"])
        self.assertIsNone(server_ignores(["sync.ffs_db", "x"], ["sync.ffs_db"]))
        self.assertEqual(server_ignores(["!/default.sav", "*"], ["logs"]), ["!/default.sav", "logs", "*"])


if __name__ == "__main__":
    unittest.main()
