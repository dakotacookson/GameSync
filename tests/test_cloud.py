"""Save folders inside cloud-sync folders are never synced; joins stop early on write errors."""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gamesync import engine, paths  # noqa: E402
from gamesync.syncthing import SyncthingError  # noqa: E402


class CloudFolder(unittest.TestCase):
    def test_known_cloud_folders(self):
        home = os.path.expanduser("~")
        with mock.patch.dict(os.environ, {"OneDrive": os.path.join(home, "OneDrive")}):
            self.assertEqual(paths.cloud_folder(os.path.join(home, "OneDrive", "Documents", "Xenia", "content")), "OneDrive")
        for p, want in ((os.path.join(home, "OneDrive - Contoso", "Saves"), "OneDrive"),
                        (os.path.join(home, "Dropbox", "emu"), "Dropbox"),
                        (os.path.join("G:" + os.sep, "My Drive", "saves"), "Google Drive"),
                        (os.path.join(home, "iCloudDrive", "x"), "iCloud Drive"),
                        (os.path.join(home, "Nextcloud", "Games"), "Nextcloud"),
                        (os.path.join(home, "MEGA", "saves"), "MEGA")):
            with mock.patch.dict(os.environ, {"OneDrive": "", "OneDriveConsumer": "", "OneDriveCommercial": ""}):
                self.assertEqual(paths.cloud_folder(p), want, p)

    def test_ordinary_folders_are_not_cloud(self):
        home = os.path.expanduser("~")
        with mock.patch.dict(os.environ, {"OneDrive": os.path.join(home, "OneDrive")}):
            for p in (os.path.join(home, "AppData", "Roaming", "Dolphin Emulator", "GC"),
                      os.path.join("D:" + os.sep, "Games", "Box", "saves"),          # "Box" only right under home
                      os.path.join("D:" + os.sep, "Games", "MEGA Man", "saves"),
                      os.path.join(home, "OneDriveBackup", "x"), None, ""):
                self.assertIsNone(paths.cloud_folder(p), p)

    def test_dropbox_anywhere_from_its_settings(self):
        tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(tmp, "Dropbox"))
        with open(os.path.join(tmp, "Dropbox", "info.json"), "w") as fh:
            fh.write('{"personal": {"path": "%s"}}' % os.path.join(tmp, "Stuff").replace("\\", "\\\\"))
        with mock.patch.dict(os.environ, {"APPDATA": tmp, "OneDrive": ""}):
            self.assertEqual(paths.cloud_folder(os.path.join(tmp, "Stuff", "saves")), "Dropbox")


class PlanInCloud(unittest.TestCase):
    def ctx(self, local):
        return mock.Mock(skip=set(), local_folders=local, server_folders={})

    def test_a_cloud_save_folder_is_not_joined_and_says_why(self):
        e = {"id": "xbox360", "name": "Xbox 360 (Xenia)", "folder_id": "abc"}
        det = {"state": "found", "path": os.path.join(os.path.expanduser("~"), "OneDrive", "Documents", "Xenia")}
        with mock.patch.object(paths, "cloud_folder", return_value="OneDrive"):
            r = engine._plan_entry(self.ctx({}), e, det)
            self.assertEqual((r["status"], r["actions"]), ("in a cloud folder", []))
            self.assertIn("move its save", " ".join(r["notes"]))
            r = engine._plan_entry(self.ctx({"abc": {}}), e, det)        # already joined: stop syncing it
            self.assertEqual(r["status"], "needs changes")
            self.assertEqual(r["actions"][0]["kind"], "local_remove_legacy")


class StuckJoin(unittest.TestCase):
    def test_a_join_stops_when_files_keep_failing(self):
        ap = engine.Applier.__new__(engine.Applier)
        ap.ctx = mock.Mock()
        ap.ctx.server.db_status.return_value = {"localFiles": 4, "state": "idle"}
        ap.ctx.local.db_status.return_value = {"state": "idle", "globalFiles": 4, "needTotalItems": 6,
                                               "pullErrors": 6}
        ap.ctx.local._req.return_value = {"errors": [{"path": "4D5307F1", "error": "mkdir: The system cannot find the file specified."}]}
        clock = iter(range(0, 10000, 20))
        with mock.patch.object(engine.time, "time", side_effect=lambda: next(clock)), \
                mock.patch.object(engine.time, "sleep"), mock.patch.object(engine.os, "name", "nt"):
            with self.assertRaises(SyncthingError) as cm:
                ap._wait_synced("f1")
        self.assertIn("could not be written here", str(cm.exception))
        self.assertIn("Controlled folder access", str(cm.exception))


if __name__ == "__main__":
    unittest.main()


class FixedSyncthing(unittest.TestCase):
    def test_parallel_callers_all_get_the_fixed_copy(self):
        import threading
        from gamesync import bundled
        tmp = tempfile.mkdtemp()
        src = os.path.join(tmp, "mei", "syncthing.exe")
        os.makedirs(os.path.dirname(src))
        with open(src, "wb") as fh:
            fh.write(os.urandom(3 << 20))
        bundled._fixed.clear()
        out = []
        with mock.patch.object(bundled.paths, "data_dir", return_value=os.path.join(tmp, "data")):
            ts = [threading.Thread(target=lambda: out.append(bundled._fixed_copy(src))) for _ in range(6)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(set(out), {os.path.join(tmp, "data", "bin", "syncthing.exe")})
        bundled._fixed.clear()


class Junk(unittest.TestCase):
    def test_junk_rules_are_added_in_front_once(self):
        self.assertEqual(engine.with_junk(["!/default.sav", "*"])[-2:], ["!/default.sav", "*"])
        self.assertIsNone(engine.with_junk(engine.JUNK + ["*"]))

    def test_matcher_ignores_junk_any_case(self):
        m = engine.ignore_matcher(engine.JUNK)
        for rel in ("Desktop.ini", "PSP/SAVEDATA/X/Thumbs.db", ".sync_391a9b7d0c90.db", ".nextcloudsync.log"):
            self.assertTrue(m(rel), rel)
        self.assertFalse(m("PSP/SAVEDATA/X/DATA.BIN"))

    def test_upkeep_adds_rules_here_and_on_the_hub(self):
        local, server = mock.Mock(), mock.Mock()
        local.get_ignores.return_value, server.get_ignores.return_value = [], list(engine.JUNK)
        ctx = mock.Mock(local=local, server=server)
        n = engine.ensure_junk_ignores(ctx, [{"folder_id": "f1", "status": "ready"},
                                             {"folder_id": "f2", "status": "needs changes"}], lambda m: None)
        self.assertEqual(n, 1)
        local.set_ignores.assert_called_once_with("f1", engine.JUNK)
        server.set_ignores.assert_not_called()


class Preferred(unittest.TestCase):
    def test_a_preferred_folder_wins_even_when_empty(self):
        from gamesync import detect
        tmp = tempfile.mkdtemp()
        old, new = os.path.join(tmp, "data", "saves"), os.path.join(tmp, "Switch")
        os.makedirs(os.path.join(old, "0100F2C0115B6000"))
        with open(os.path.join(old, "0100F2C0115B6000", "s.sav"), "w") as fh:
            fh.write("x")
        entry = {"platforms": {"android": [{"path": new, "prefer": True}, {"path": old}]}}
        self.assertEqual(detect.detect_entry(entry, None, osn="android")["path"], old)     # not made yet
        os.makedirs(os.path.join(new, "0100F2C0115B6000"))
        got = detect.detect_entry(entry, None, osn="android")
        self.assertEqual(got["path"], new)
        self.assertEqual([a["path"] for a in got["alternates"]], [old])


class PausedHealth(unittest.TestCase):
    def test_a_paused_folder_is_not_unknown(self):
        st = mock.Mock()
        st.db_status.return_value = {"state": "idle", "needTotalItems": 0}
        st._req.side_effect = SyncthingError("GET /rest/folder/errors -> 404 b'folder is paused\n'")
        h = engine.folder_health(st, "f1")
        self.assertEqual((h["state"], h["problem"]), ("idle", None))


class OneCopy(unittest.TestCase):
    def test_a_second_copy_cannot_take_the_port(self):
        from gamesync import agent
        import http.server
        a = agent._Server(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
        try:
            with self.assertRaises(OSError):
                agent._Server(("127.0.0.1", a.server_address[1]), http.server.BaseHTTPRequestHandler)
        finally:
            a.server_close()


class ArchiveClash(unittest.TestCase):
    def test_a_folder_archived_twice_in_one_second_gets_two_copies(self):
        from gamesync import links
        tmp = tempfile.mkdtemp()
        os.environ["GAMESYNC_DATA"] = os.path.join(tmp, "data")
        try:
            src = os.path.join(tmp, "0100152000022000")
            os.makedirs(src)
            with open(os.path.join(src, "userdata.dat"), "w") as fh:
                fh.write("x")
            lk, m = {"id": "alt-test"}, {"entry": "switch~1"}
            a, b = links._archive(src, lk, m), links._archive(src, lk, m)
            self.assertNotEqual(a, b)
            self.assertTrue(os.path.isfile(os.path.join(b, "userdata.dat")))
        finally:
            os.environ.pop("GAMESYNC_DATA", None)
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(os.name == "nt", "the restart helper is a Windows cmd script")
class RestartHelper(unittest.TestCase):
    def _run(self, script_text, tmp):
        import subprocess
        script = os.path.join(tmp, "restart.cmd")
        with open(script, "w") as fh:
            fh.write(script_text)
        subprocess.Popen(["cmd.exe", "/c", script], creationflags=0x00000008 | 0x00000200 | 0x08000000,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return script

    def test_waits_for_the_old_copy_then_starts_the_app_with_its_arguments(self):
        import subprocess
        import time as _t
        from gamesync import selfupdate
        tmp = tempfile.mkdtemp()
        try:
            mark = os.path.join(tmp, "started.txt")
            busy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(4)"])
            t0 = _t.time()
            script = self._run(selfupdate.helper_script(
                busy.pid, sys.executable, None, ["-c", f"open(r'{mark}','w').write('ok')"]), tmp)
            while not os.path.exists(mark) and _t.time() - t0 < 40:
                _t.sleep(0.5)
            busy.wait()
            self.assertTrue(os.path.exists(mark))
            self.assertGreaterEqual(_t.time() - t0, 3)              # waited for the old one
            _t.sleep(1)
            self.assertFalse(os.path.exists(script))                 # cleans up after itself
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_puts_the_new_program_in_place(self):
        import time as _t
        from gamesync import selfupdate
        tmp = tempfile.mkdtemp()
        try:
            sysdir = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
            exe, new = os.path.join(tmp, "app.exe"), os.path.join(tmp, "app.exe.new")
            shutil.copy(os.path.join(sysdir, "whoami.exe"), exe)
            shutil.copy(os.path.join(sysdir, "hostname.exe"), new)
            with open(new, "rb") as fh:
                want = fh.read()
            self._run(selfupdate.helper_script(999999, exe, new, []), tmp)   # nothing to wait for
            t0 = _t.time()
            while os.path.exists(new) and _t.time() - t0 < 30:
                _t.sleep(0.5)
            with open(exe, "rb") as fh:
                self.assertEqual(fh.read(), want)
        finally:
            _t.sleep(1)
            shutil.rmtree(tmp, ignore_errors=True)

    def test_refuses_odd_versions_and_small_downloads(self):
        from gamesync import selfupdate
        with self.assertRaises(ValueError):
            selfupdate.update("latest; del *", lambda m: None)
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, "x.exe")
            with open(p, "wb") as fh:
                fh.write(b"MZ" + bytes(100))
            with self.assertRaises(OSError):
                selfupdate._check_exe(p)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
