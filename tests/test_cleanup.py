"""GameSync owns Syncthing: unused folders are removed, files never touched (fake Syncthings)."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class FakeST:
    def __init__(self, folders):
        self._folders = {f["id"]: f for f in folders}
        self.deleted = []

    def folders(self):
        return list(self._folders.values())

    def delete_folder(self, fid):
        self.deleted.append(fid)
        self._folders.pop(fid, None)


class Ctx:
    pass


class Cleanup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gamesync-cl-")
        from gamesync import catalog, cleanup
        self.catalog, self.cleanup = catalog, cleanup
        self._cat = catalog.catalog_dir
        catalog.catalog_dir = lambda: os.makedirs(os.path.join(self.tmp, "cat"), exist_ok=True) or \
            os.path.join(self.tmp, "cat")
        self.saves = os.path.join(self.tmp, "saves")
        os.makedirs(self.saves)

    def tearDown(self):
        self.catalog.catalog_dir = self._cat
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plan(self, local, server, results):
        ctx = Ctx()
        ctx.local, ctx.server, ctx.local_id = local, server, "ME"
        ctx.local_folders = {f["id"]: f for f in local.folders()}
        return {"ctx": ctx, "results": results}

    def report(self, device, sid, folders, age=0):
        d = os.path.join(self.catalog.catalog_dir(), "devices")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, device + ".json"), "w") as fh:
            json.dump({"device": device, "syncthing_id": sid, "folders": folders, "time": time.time() - age}, fh)
        os.makedirs(os.path.join(self.catalog.catalog_dir(), "library"), exist_ok=True)
        open(os.path.join(self.catalog.catalog_dir(), "library", device + ".json"), "w").close()

    def results(self):
        return [{"id": "_catalog", "folder_id": "gs-catalog", "detect": {"state": "found"}, "status": "ready"},
                {"id": "switch", "folder_id": "gs-switch", "detect": {"state": "found", "path": self.saves},
                 "status": "ready"}]

    def test_unused_folders_go_files_stay(self):
        docs = os.path.join(self.tmp, "Documents")
        os.makedirs(docs)
        open(os.path.join(docs, "keep.txt"), "w").close()
        local = FakeST([{"id": "gs-switch", "path": self.saves}, {"id": "docs", "path": docs},
                        {"id": "gs-catalog", "path": self.tmp}])
        server = FakeST([{"id": "gs-switch"}, {"id": "docs"}, {"id": "old-yuzu"}, {"id": "gs-catalog"}])
        self.report("me", "ME", ["gs-catalog", "gs-switch"])
        self.cleanup.run(self.plan(local, server, self.results()), lambda m: None)
        self.assertEqual(local.deleted, ["docs"])
        self.assertEqual(sorted(server.deleted), ["docs", "old-yuzu"])
        self.assertTrue(os.path.exists(os.path.join(docs, "keep.txt")))

    def test_server_waits_for_every_gamesync_device(self):
        local = FakeST([{"id": "gs-switch", "path": self.saves}])
        server = FakeST([{"id": "gs-switch"}, {"id": "gs-psp"}])
        self.report("me", "ME", ["gs-catalog", "gs-switch"])
        self.report("handheld", "HH", ["gs-psp"], age=30 * 86400)   # offline for a month
        self.cleanup.run(self.plan(local, server, self.results()), lambda m: None)
        self.assertEqual(server.deleted, [])

    def test_unplugged_drive_keeps_its_folder(self):
        local = FakeST([{"id": "gs-psp", "path": os.path.join(self.tmp, "sdcard", "PSP")}])
        res = self.results() + [{"id": "psp", "folder_id": "gs-psp", "detect": {"state": "absent"},
                                 "status": "not on this device"}]
        self.cleanup.run(self.plan(local, FakeST([]), res), lambda m: None)
        self.assertEqual(local.deleted, [])

    def test_new_device_waits_for_its_plan(self):
        local = FakeST([{"id": "my-old-game-folder", "path": self.saves}])
        res = [{"id": "_catalog", "folder_id": "gs-catalog", "detect": {"state": "found"}, "status": "ready"}]
        self.cleanup.run(self.plan(local, FakeST([]), res), lambda m: None)
        self.assertEqual(local.deleted, [])


if __name__ == "__main__":
    unittest.main()
