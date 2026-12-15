"""Every emulator of one system on a device is one save pool: merged game by game, newest wins."""
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DAY = 86400


class Pool(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="saveferry-pool-")
        os.environ["GAMESYNC_DATA"] = os.path.join(self.tmp, "data")
        from gamesync import links
        self.links = links
        self.log = []

    def tearDown(self):
        os.environ.pop("GAMESYNC_DATA", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def put(self, root, rel, text, age):
        p = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(text)
        t = time.time() - age
        os.utime(p, (t, t))

    def get(self, root, rel):
        p = os.path.join(root, *rel.split("/"))
        if not os.path.exists(p):
            return None
        with open(p) as fh:
            return fh.read()

    def merge(self, eid, mode, main, alts):
        entries = {eid: {"id": eid, "name": eid, "alt_units": mode}}
        alt_paths = {f"{eid}~{i}": a for i, a in enumerate(alts)}
        self.links.ensure_alternates(entries, {eid: main}, alt_paths, self.log.append)
        self.links.run({eid: main, **alt_paths}, self.log.append)
        return alt_paths

    def test_switch_emulators_are_one_pool(self):
        citron, yuzu = os.path.join(self.tmp, "citron"), os.path.join(self.tmp, "yuzu")
        self.put(citron, "0100F2C0115B6000/slot_01/progress.sav", "totk new (citron)", 60)
        self.put(yuzu, "0100F2C0115B6000/slot_01/progress.sav", "totk old (yuzu)", 3 * DAY)
        self.put(citron, "01006A800016E000/save_data/system_data.bin", "smash old (citron)", 5 * DAY)
        self.put(yuzu, "01006A800016E000/save_data/system_data.bin", "smash new (yuzu)", DAY)
        self.put(yuzu, "0100000000010000/save.bin", "odyssey only in yuzu", 2 * DAY)
        self.merge("switch", "children", citron, [yuzu])
        for root in (citron, yuzu):
            self.assertEqual(self.get(root, "0100F2C0115B6000/slot_01/progress.sav"), "totk new (citron)")
            self.assertEqual(self.get(root, "01006A800016E000/save_data/system_data.bin"), "smash new (yuzu)")
            self.assertEqual(self.get(root, "0100000000010000/save.bin"), "odyssey only in yuzu")
        arch = [f for _d, _s, fs in os.walk(os.path.join(self.tmp, "data", "linked")) for f in fs]
        self.assertEqual(sorted(arch), ["progress.sav", "system_data.bin"])      # replaced copies kept

    def test_3ds_matches_games_across_console_ids(self):
        a, b = os.path.join(self.tmp, "azahar"), os.path.join(self.tmp, "citra")
        self.put(a, "AAAA/1111/title/00040000/00055D00/data/00000001/main", "pokemon new", 60)
        self.put(b, "BBBB/2222/title/00040000/00055D00/data/00000001/main", "pokemon old", DAY)
        self.put(b, "BBBB/2222/extdata/00000000/00000EDF/user/x/a.dat", "smash extdata", DAY)
        self.merge("3ds", {"glob": ["*/*/title/*/*", "*/*/extdata/*/*"], "skip": 2}, a, [b])
        self.assertEqual(self.get(b, "BBBB/2222/title/00040000/00055D00/data/00000001/main"), "pokemon new")
        self.assertEqual(self.get(a, "AAAA/1111/extdata/00000000/00000EDF/user/x/a.dat"), "smash extdata")
        self.assertFalse(os.path.exists(os.path.join(a, "BBBB")))       # never under another console's IDs

    def test_file_systems_merge_each_file(self):
        a, b = os.path.join(self.tmp, "dolphin1"), os.path.join(self.tmp, "dolphin2")
        self.put(a, "01-GZLE-gczelda.gci", "ww new", 60)
        self.put(b, "01-GZLE-gczelda.gci", "ww old", DAY)
        self.put(b, "01-GALE-SuperSmashBros.gci", "melee only here", DAY)
        self.merge("gamecube", "files", a, [b])
        self.assertEqual(self.get(b, "01-GZLE-gczelda.gci"), "ww new")
        self.assertEqual(self.get(a, "01-GALE-SuperSmashBros.gci"), "melee only here")

    def test_identical_saves_are_left_alone(self):
        a, b = os.path.join(self.tmp, "a"), os.path.join(self.tmp, "b")
        self.put(a, "0100F2C0115B6000/s.sav", "same", DAY)
        self.put(b, "0100F2C0115B6000/s.sav", "same", DAY)
        self.merge("switch", "children", a, [b])
        self.assertEqual([f for _d, _s, fs in os.walk(os.path.join(self.tmp, "data", "linked")) for f in fs], [])


class Alternates(unittest.TestCase):
    def test_only_other_installs_with_saves_outside_cloud_folders(self):
        from gamesync import links, paths
        tmp = tempfile.mkdtemp()
        main, alt, empty, inside = (os.path.join(tmp, n) for n in (os.path.join("emu1", "main"), os.path.join("emu2", "p"),
                                                                    os.path.join("emu3", "p"), os.path.join("emu1", "main", "x")))
        for d in (main, alt, empty, inside):
            os.makedirs(d, exist_ok=True)
        cloud = os.path.join(os.path.expanduser("~"), "OneDrive", "Saves")
        r = {"id": "switch", "entry": {"alt_units": "children"}, "detect": {"path": main, "alternates": [
            {"path": alt, "exists": True, "newest": 5}, {"path": empty, "exists": True, "newest": 0},
            {"path": inside, "exists": True, "newest": 5}, {"path": cloud, "exists": True, "newest": 5}]}}
        from unittest import mock
        with mock.patch.object(paths, "cloud_folder", side_effect=lambda p: "OneDrive" if "OneDrive" in p else None):
            got = links.alternate_paths([r])
        self.assertEqual(list(got.values()), [alt])
        self.assertEqual(links.alternate_paths([dict(r, entry={})]), {})      # systems without a unit: none
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()


class Profiles(unittest.TestCase):
    def test_other_profiles_are_never_merged_and_one_profile_per_install(self):
        from gamesync import links
        tmp = tempfile.mkdtemp()
        citron = os.path.join(tmp, "citron", "save", "0000000000000000")
        yuzu = os.path.join(tmp, "yuzu", "save", "0000000000000000")
        mine = "0A1B2C3D4E5F60718293A4B5C6D7E8F9"
        for d in (os.path.join(citron, mine), os.path.join(citron, "0" * 32), os.path.join(citron, "11112222333344445555666677778888"),
                  os.path.join(yuzu, mine), os.path.join(yuzu, "AAAA0000AAAA0000AAAA0000AAAA0000")):
            os.makedirs(d)
        alt = lambda p, n: {"path": p, "exists": True, "newest": n}  # noqa: E731
        r = {"id": "switch", "entry": {"alt_units": "children"}, "detect": {"path": os.path.join(citron, mine), "alternates": [
            alt(os.path.join(citron, "0" * 32), 9), alt(os.path.join(citron, "11112222333344445555666677778888"), 9),
            alt(os.path.join(yuzu, "AAAA0000AAAA0000AAAA0000AAAA0000"), 9), alt(os.path.join(yuzu, mine), 1)]}}
        self.assertEqual(list(links.alternate_paths([r]).values()), [os.path.join(yuzu, mine)])
        shutil.rmtree(tmp, ignore_errors=True)


class SwitchUsers(unittest.TestCase):
    def test_only_users_the_emulator_lists_count(self):
        from gamesync import detect
        tmp = tempfile.mkdtemp()
        nand = os.path.join(tmp, "user", "nand")
        save = os.path.join(nand, "user", "save", "0000000000000000")
        me = "0A1B2C3D4E5F60718293A4B5C6D7E8F9"
        for p in (me, "0" * 32, "11112222333344445555666677778888"):
            os.makedirs(os.path.join(save, p, "0100F2C0115B6000"))
        pf = os.path.join(nand, "system", "save", "8000000000000010", "su", "avators")
        os.makedirs(pf)
        entry = bytes.fromhex(me)[::-1]
        with open(os.path.join(pf, "profiles.dat"), "wb") as fh:
            fh.write(bytes(16) + (entry + entry + bytes(0xC8 - 32)) + bytes(0xC8 * 7))
        self.assertEqual(detect.switch_profiles(os.path.join(save, me)), {me})
        self.assertTrue(detect._switch_profile_ok(os.path.join(save, me)))
        self.assertFalse(detect._switch_profile_ok(os.path.join(save, "0" * 32)))
        self.assertFalse(detect._switch_profile_ok(os.path.join(save, "11112222333344445555666677778888")))
        self.assertTrue(detect._switch_profile_ok(os.path.join(tmp, "Switch")))       # Peanuts' folder
        shutil.rmtree(tmp, ignore_errors=True)
