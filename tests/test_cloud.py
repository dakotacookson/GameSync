"""Save folders inside cloud-sync folders are never synced; joins stop early on write errors."""
import os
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
