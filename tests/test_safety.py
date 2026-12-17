"""Progress protection, history, per-device profiles and accounts, Linux packaging and the hub's
pass-through rules, on temporary folders: python -m unittest discover -s tests -v"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gamesync import conflicts, detect, hub, links, paths, safety, selfupdate  # noqa: E402


def write(p, data, age_s=3600):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as fh:
        fh.write(data if isinstance(data, bytes) else data.encode())
    t = time.time() - age_s
    os.utime(p, (t, t))
    return p


def read(p):
    with open(p, "rb") as fh:
        return fh.read()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gamesync-test-")
        os.environ["GAMESYNC_DATA"] = os.path.join(self.tmp, "data")
        self.log = []

    def tearDown(self):
        os.environ.pop("GAMESYNC_DATA", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def d(self, *p):
        return os.path.join(self.tmp, *p)


class LinkSafety(Base):
    def setUp(self):
        super().setUp()
        self.a, self.b = self.d("citron", "0100"), self.d("peanuts", "0100")
        links.add("TotK", [{"entry": "citron", "rel": "slot_00"}, {"entry": "peanuts", "rel": "slot_00"}])
        self.roots = {"citron": self.d("citron", "0100"), "peanuts": self.d("peanuts", "0100")}

    def test_a_save_still_being_written_waits(self):
        write(os.path.join(self.a, "slot_00", "progress.sav"), "old", 7200)
        write(os.path.join(self.b, "slot_00", "progress.sav"), "new", 0)          # written just now
        self.assertTrue(links.run(self.roots, self.log.append))                   # put off
        self.assertEqual(read(os.path.join(self.a, "slot_00", "progress.sav")), b"old")
        write(os.path.join(self.b, "slot_00", "progress.sav"), "new", 60)          # finished
        self.assertFalse(links.run(self.roots, self.log.append))
        self.assertEqual(read(os.path.join(self.a, "slot_00", "progress.sav")), b"new")

    def test_a_folder_copy_that_fails_part_way_is_undone(self):
        for n in ("caption.sav", "progress.sav"):
            write(os.path.join(self.a, "slot_00", n), "A-" + n, 7200)
            write(os.path.join(self.b, "slot_00", n), "B-" + n, 600)
        write(os.path.join(self.b, "slot_00", "extra.sav"), "B-extra", 600)
        real = links._same
        calls = {"n": 0}

        def flaky(x, y):                       # the second file reads back wrong
            if x.endswith("progress.sav") and y.startswith(self.a):
                calls["n"] += 1
                if calls["n"] == 2:
                    return False
            return real(x, y)
        with mock.patch.object(links, "_same", flaky):
            links.run(self.roots, self.log.append)
        self.assertEqual(read(os.path.join(self.a, "slot_00", "caption.sav")), b"A-caption.sav")
        self.assertEqual(read(os.path.join(self.a, "slot_00", "progress.sav")), b"A-progress.sav")
        self.assertFalse(os.path.exists(os.path.join(self.a, "slot_00", "extra.sav")))
        self.assertTrue(any("left citron's copy alone" in x for x in self.log))

    def test_archived_copies_remember_where_they_came_from(self):
        write(os.path.join(self.a, "slot_00", "progress.sav"), "old", 7200)
        write(os.path.join(self.b, "slot_00", "progress.sav"), "new", 600)
        links.run(self.roots, self.log.append)
        origins = links.load_origins()
        self.assertEqual(len(origins), 1)
        self.assertEqual(os.path.normcase(list(origins.values())[0]["path"]),
                         os.path.normcase(os.path.join(self.a, "slot_00")))
        points = safety.history("citron", self.a)
        self.assertTrue(any(p["id"].startswith("lk|") for p in points))


class ConflictSaves(Base):
    def test_files_of_one_save_are_decided_together(self):
        root = self.d("switch")
        slot = os.path.join(root, "0100", "slot_00")
        # ours: progress older, caption newer; theirs: the other way round. Theirs has the newest.
        write(os.path.join(slot, "progress.sav"), "ours-p", 500)
        write(os.path.join(slot, "caption.sav"), "ours-c", 100)
        write(os.path.join(slot, "progress.sync-conflict-20261216-101500-ABCDEFG.sav"), "theirs-p", 50)
        write(os.path.join(slot, "caption.sync-conflict-20261216-101500-ABCDEFG.sav"), "theirs-c", 400)
        conflicts.resolve("switch", "Switch", root, self.log.append, units={"0100"})
        self.assertEqual(read(os.path.join(slot, "progress.sav")), b"theirs-p")
        self.assertEqual(read(os.path.join(slot, "caption.sav")), b"theirs-c")     # same side, though older

    def test_one_file_saves_are_still_decided_alone(self):
        root = self.d("gc")
        write(os.path.join(root, "a.gci"), "ours-a", 10)
        write(os.path.join(root, "a.sync-conflict-20261216-101500-ABCDEFG.gci"), "theirs-a", 500)
        write(os.path.join(root, "b.gci"), "ours-b", 500)
        write(os.path.join(root, "b.sync-conflict-20261216-101500-ABCDEFG.gci"), "theirs-b", 10)
        conflicts.resolve("gc", "GC", root, self.log.append, units=set())
        self.assertEqual(read(os.path.join(root, "a.gci")), b"ours-a")
        self.assertEqual(read(os.path.join(root, "b.gci")), b"theirs-b")

    def test_restore_by_id(self):
        root = self.d("gc")
        write(os.path.join(root, "a.gci"), "ours", 10)
        write(os.path.join(root, "a.sync-conflict-20261216-101500-ABCDEFG.gci"), "theirs", 500)
        rec = conflicts.resolve("gc", "GC", root, self.log.append)[0]
        conflicts.restore(rec["id"])
        self.assertEqual(read(os.path.join(root, "a.gci")), b"theirs")
        with self.assertRaises(FileNotFoundError):
            conflicts.restore("no-such-id")


class Profiles(Base):
    def entry(self, eid):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gamesync",
                               "builtin_catalog.json"), encoding="utf-8") as fh:
            return next(e for e in json.load(fh)["entries"] if e["id"] == eid)

    def portable(self, eid, exe, files):
        root = self.d("emu")
        write(os.path.join(root, exe), b"MZ")
        for f, age in files:
            write(os.path.join(root, *f.split("/")), b"x", age)
        e = self.entry(eid)
        e = dict(e, platforms={"windows": [r for r in e["platforms"]["windows"] if "exe" in r]})
        idx = detect.ExeIndex([(self.tmp, 3)], wanted={exe})
        return detect.detect_entry(e, idx, osn="windows")

    def test_rpcs3_any_user_number(self):
        d = self.portable("ps3", "rpcs3.exe", [("dev_hdd0/home/00000002/savedata/BLUS1/PARAM.SFO", 60),
                                                ("dev_hdd0/home/00000001/savedata/BLUS2/PARAM.SFO", 9000)])
        self.assertTrue(d["path"].replace("\\", "/").endswith("home/00000002/savedata"))

    def test_xenia_profile_folder_and_never_the_shared_zero_folder(self):
        d = self.portable("xbox360", "xenia_canary.exe", [
            ("portable.txt", 9000),
            ("content/0000000000000000/41560817/000B0000/upd", 10),            # title updates: not a profile
            ("content/E03000ABCDEF1234/41560817/00000001/save.bin", 60)])
        self.assertTrue(d["path"].replace("\\", "/").endswith("content/E03000ABCDEF1234"))

    def test_xenia_without_profiles_keeps_content(self):
        d = self.portable("xbox360", "xenia.exe", [("portable.txt", 9000),
                                                    ("content/41560817/00000001/save.bin", 60)])
        self.assertTrue(d["path"].replace("\\", "/").endswith("/content"))


class CemuAccounts(Base):
    def setUp(self):
        super().setUp()
        self.cemu = self.d("Cemu")
        self.root = os.path.join(self.cemu, "mlc01", "usr", "save")
        self.title = os.path.join(self.root, "00050000", "101c9400", "user")
        self.entries = {"wiiu": {"id": "wiiu", "name": "Wii U", "meta": {"accounts": "cemu"}}}

    def settings(self, value):
        write(os.path.join(self.cemu, "settings.xml"),
              f"<content><Account><PersistentId>{value}</PersistentId></Account></content>")

    def test_reads_the_account_as_hex_or_decimal(self):
        self.settings("80000002")
        self.assertEqual(links.cemu_account(self.root), "80000002")
        self.settings(str(0x80000003))
        self.assertEqual(links.cemu_account(self.root), "80000003")

    def test_other_devices_accounts_flow_into_mine_only(self):
        self.settings("80000002")
        write(os.path.join(self.root, "..", "..", "..", "catalog-placeholder"), b"")
        from gamesync import catalog
        catalog._write_json(os.path.join(catalog.catalog_dir(), links.ACCOUNTS_FILE),
                            {"wiiu": {"Deck": "80000001"}})
        write(os.path.join(self.title, "80000001", "save.dat"), "deck progress", 60)       # synced in
        write(os.path.join(self.title, "80000002", "save.dat"), "old", 9000)
        write(os.path.join(self.title, "80000005", "save.dat"), "someone else", 10)        # nobody's device
        links.ensure_accounts(self.entries, {"wiiu": self.root}, "PC", self.log.append)
        links.run({"wiiu": self.root}, self.log.append)
        self.assertEqual(read(os.path.join(self.title, "80000002", "save.dat")), b"deck progress")
        self.assertEqual(read(os.path.join(self.title, "80000005", "save.dat")), b"someone else")
        self.assertEqual(links.load_accounts()["wiiu"]["PC"], "80000002")
        # Newer progress here never goes into the other device's account folder.
        write(os.path.join(self.title, "80000002", "save.dat"), "pc progress", 30)
        links.run({"wiiu": self.root}, self.log.append)
        self.assertEqual(read(os.path.join(self.title, "80000001", "save.dat")), b"deck progress")


class LinuxPackaging(Base):
    def test_flatpak_snap_and_appimage_variants(self):
        home = self.d("home")
        appimage = os.path.join(home, "Applications", "Eden.AppImage.home")
        os.makedirs(appimage)
        e = {"platforms": {"linux": [{"path": "%XDG_DATA%/eden/nand/user/save/0000000000000000/*",
                                      "installed_if": "%XDG_DATA%/eden"}]}}
        with mock.patch.object(detect, "_environments", lambda: ([], [(appimage, appimage + "/.config")])):
            rules = detect.linux_variants(e)
        notes = [r["note"] for r in rules]
        self.assertEqual(notes, ["Flatpak", "Snap", "portable AppImage"])
        self.assertTrue(rules[0]["path"].startswith("%FLATPAK%/*/data/eden/"))
        self.assertTrue(rules[2]["path"].startswith(appimage.replace("\\", "/")) or
                        rules[2]["path"].startswith(appimage))

    def test_windows_rules_inside_a_wine_prefix(self):
        pfx = self.d("compatdata", "1234", "pfx")
        save = os.path.join(pfx, "drive_c", "users", "steamuser", "Documents", "Xenia", "content", "41560817",
                            "00000001", "s.bin")
        write(save, b"x", 60)
        e = {"id": "x", "meta": {}, "platforms": {"linux": [], "windows": [
            {"path": "%DOCUMENTS%/Xenia/content", "installed_if": "%DOCUMENTS%/Xenia"}]}}
        with mock.patch.object(detect, "_environments", lambda: ([pfx], [])), \
                mock.patch.object(paths, "os_name", lambda: "linux"):
            d = detect.detect_entry(e, detect.ExeIndex([], wanted=set()), osn="linux")
        self.assertEqual(d["state"], "found")
        self.assertTrue(d["path"].replace("\\", "/").endswith("steamuser/Documents/Xenia/content"))
        self.assertIn("Wine/Proton", d["via"])


class Arrivals(Base):
    def test_a_save_arriving_mid_game_is_kept_and_reported(self):
        root = self.d("saves")
        write(os.path.join(root, "a.sav"), "old", 600)
        before = safety.file_map(root)
        write(os.path.join(root, "a.sav"), "newer from the PC", 5)
        with mock.patch.object(paths, "app_running", lambda names: True):
            n = safety.check_arrivals("gc", {"name": "GameCube", "platforms": {"windows": [{"exe": ["Dolphin.exe"]}]}},
                                      root, before, safety.file_map(root), None, self.log.append)
        self.assertEqual(n["files"], 1)
        self.assertEqual(read(os.path.join(n["archive"], "a.sav")), b"newer from the PC")
        points = safety.history("gc", root)
        self.assertEqual(points[0]["what"], "arrived while the game was open")

    def test_no_notice_when_the_game_is_closed(self):
        root = self.d("saves")
        write(os.path.join(root, "a.sav"), "old", 600)
        before = safety.file_map(root)
        write(os.path.join(root, "a.sav"), "new", 5)
        with mock.patch.object(paths, "app_running", lambda names: False):
            self.assertIsNone(safety.check_arrivals("gc", {"name": "GC", "platforms": {"windows": [{"exe": ["Dolphin.exe"]}]}},
                                                    root, before, safety.file_map(root), time.time(), self.log.append))

    def test_where_programs_cannot_be_seen_recent_play_counts(self):
        with mock.patch.object(paths, "app_running", lambda names: None):
            self.assertTrue(safety.game_open({"platforms": {"android": [{"exe": ["x.exe"]}]}}, time.time() - 60))
            self.assertFalse(safety.game_open({}, time.time() - 7200))

    def test_process_names_from_every_os(self):
        names = safety.process_names({"platforms": {"windows": [{"exe": ["citron.exe", "sudachi.exe"]}],
                                                    "linux": [{"exe": ["Eden.AppImage"]}]}})
        self.assertEqual(names, {"citron", "sudachi", "eden"})


class MassDeletes(Base):
    def test_held_when_most_saves_vanish(self):
        root = self.d("saves")
        for i in range(10):
            write(os.path.join(root, f"{i}.sav"), "x")
        safety.record_count("f1", root)
        self.assertIsNone(safety.mass_delete("f1", root))
        for i in range(2):
            os.remove(os.path.join(root, f"{i}.sav"))                  # deleting one or two: normal
        self.assertIsNone(safety.mass_delete("f1", root))
        for i in range(2, 9):
            os.remove(os.path.join(root, f"{i}.sav"))
        self.assertEqual(safety.mass_delete("f1", root), {"before": 10, "now": 1})

    def test_small_folders_and_new_folders_are_not_held(self):
        root = self.d("saves")
        write(os.path.join(root, "a.sav"), "x")
        self.assertIsNone(safety.mass_delete("new", root))
        safety.record_count("f2", root)
        os.remove(os.path.join(root, "a.sav"))
        self.assertIsNone(safety.mass_delete("f2", root))


class History(Base):
    def test_syncthing_versions_listed_and_restored_as_newest(self):
        root = self.d("saves")
        write(os.path.join(root, "slot", "a.sav"), "current", 60)
        write(os.path.join(root, ".stversions", "slot", "a~20261210-101500.sav"), "older", 99999)
        points = safety.history("gc", root)
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0]["files"][0]["rel"], "slot/a.sav")
        safety.restore("gc", root, points[0])
        self.assertEqual(read(os.path.join(root, "slot", "a.sav")), b"older")
        self.assertGreater(os.path.getmtime(os.path.join(root, "slot", "a.sav")), time.time() - 30)
        again = safety.history("gc", root)                          # what it replaced is kept
        self.assertTrue(any(p["what"] == "what was there before a restore" for p in again))

    def test_never_writes_outside_the_save_folder(self):
        root = self.d("saves")
        os.makedirs(root)
        src = write(self.d("x.sav"), "x")
        n = safety.restore("gc", root, {"files": [{"rel": "../escape.sav", "src": src}]})
        self.assertEqual(n, 0)
        self.assertFalse(os.path.exists(self.d("escape.sav")))

    def test_prune_keeps_the_latest_few(self):
        base = os.path.join(os.environ["GAMESYNC_DATA"], "arrived", "gc")
        for day in range(1, 8):
            write(os.path.join(base, f"202601{day:02d}-120000", "a.sav"), "x")
        removed = safety.prune(days=1, keep=3, now=time.mktime((2026, 12, 1, 0, 0, 0, 0, 0, -1)))
        self.assertEqual(removed, 4)
        self.assertEqual(sorted(os.listdir(base)), ["20260105-120000", "20260106-120000", "20260107-120000"])


class HubPassThrough(unittest.TestCase):
    class FakeHub:
        def my_id(self):
            return "HUB"

        def folders(self):
            return [{"id": "gs-switch", "path": "/srv/saves/switch"}]

        def devices(self):
            return [{"deviceID": "HUB"}, {"deviceID": "OLDNAS"}]

    def setUp(self):
        self.member = {"id": "m1", "name": "Deck", "device_id": "DECK"}
        self.patch = mock.patch.object(hub, "load", lambda: {"members": [self.member, {"device_id": "PC"}],
                                                              "queue": []})
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def check(self, method, path, body=None):
        return hub.check_proxy(method, path, body, self.member, hst=self.FakeHub(), storage_root="/srv/saves")

    def test_reads_scans_and_ignores_are_fine(self):
        self.assertIsNone(self.check("GET", "/rest/db/status"))
        self.assertIsNone(self.check("POST", "/rest/db/scan"))
        self.assertIsNone(self.check("POST", "/rest/db/ignores", {"ignore": []}))

    def test_folders_stay_inside_the_storage_and_among_members(self):
        ok = {"id": "gs-gc", "path": "/srv/saves/gc", "devices": [{"deviceID": "HUB"}, {"deviceID": "DECK"}]}
        self.assertIsNone(self.check("PUT", "/rest/config/folders/gs-gc", ok))
        self.assertIsNotNone(self.check("PUT", "/rest/config/folders/x", dict(ok, path="/home/user/.ssh")))
        self.assertIsNotNone(self.check("PUT", "/rest/config/folders/x", dict(ok, path="/srv/saves/../etc")))
        self.assertIsNotNone(self.check("PUT", "/rest/config/folders/x",
                                        dict(ok, devices=[{"deviceID": "STRANGER"}])))
        self.assertIsNone(self.check("PUT", "/rest/config/folders/x", dict(ok, devices=[{"deviceID": "OLDNAS"}])))

    def test_a_device_only_describes_itself(self):
        body = {"deviceID": "DECK", "introducer": True, "autoAcceptFolders": True}
        self.assertIsNone(self.check("PUT", "/rest/config/devices/DECK", body))
        self.assertFalse(body["introducer"] or body["autoAcceptFolders"])
        self.assertIsNotNone(self.check("PUT", "/rest/config/devices/OTHER", {"deviceID": "OTHER"}))

    def test_everything_else_is_refused(self):
        for m, p in [("POST", "/rest/system/shutdown"), ("PUT", "/rest/config/options"), ("GET", "/rest/config"),
                     ("POST", "/rest/system/pause"), ("DELETE", "/rest/config/devices/PC"), ("GET", "/rest/debug/x")]:
            self.assertIsNotNone(self.check(m, p, {}), (m, p))


class Updates(unittest.TestCase):
    def test_newer_release_noticed(self):
        with mock.patch.object(selfupdate, "latest", lambda: "0.3.70"), \
                mock.patch.object(selfupdate, "RELEASES", "https://example.invalid/releases"):
            self.assertTrue(selfupdate.check("0.3.68")["newer"])
            self.assertFalse(selfupdate.check("0.3.70")["newer"])
            self.assertFalse(selfupdate.check("dev")["newer"])


if __name__ == "__main__":
    unittest.main()
