"""Switch save sharing between a native port, Peanuts and a Switch emulator (temporary folders)."""
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TOTK = "0100F2C0115B6000"
OOT2 = "0400486024DEC000"


def put(path, text, age_s):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    t = time.time() - age_s
    os.utime(path, (t, t))


def read(path):
    with open(path) as fh:
        return fh.read()


class SwitchLinks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gamesync-sw-")
        os.environ["GAMESYNC_DATA"] = os.path.join(self.tmp, "data")
        from gamesync import catalog, links, paths
        self.links, self.catalog = links, catalog
        self._cat = catalog.catalog_dir
        catalog.catalog_dir = lambda: os.makedirs(os.path.join(self.tmp, "cat"), exist_ok=True) or \
            os.path.join(self.tmp, "cat")
        self.peanuts = os.path.join(self.tmp, "peanuts", "saves")
        self.citron = os.path.join(self.tmp, "citron", "PROFILE")
        self.triforce = os.path.join(self.tmp, "triforce", "user", "save")
        for d in (self.peanuts, self.citron, self.triforce):
            os.makedirs(d)
        self.entries = {
            "peanuts": {"id": "peanuts", "name": "Peanuts", "meta": {"link_titles_to": ["switch"]}},
            "switch": {"id": "switch", "name": "Switch", "meta": {}},
            "triforce": {"id": "triforce", "name": "Triforce",
                         "meta": {"switch_title": OOT2, "link_titles_to": ["switch"]}},
        }
        self.paths = {"peanuts": self.peanuts, "switch": self.citron, "triforce": self.triforce}
        self.log = []

    def tearDown(self):
        self.catalog.catalog_dir = self._cat
        os.environ.pop("GAMESYNC_DATA", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sync(self):
        self.links.ensure_auto(self.entries, self.paths, self.log.append)
        self.links.run(self.paths, self.log.append)

    def test_newest_game_folder_wins_and_emulator_files_stay(self):
        put(os.path.join(self.peanuts, TOTK, "slot_00", "progress.sav"), "peanuts newer", 10)
        put(os.path.join(self.citron, TOTK, "slot_00", "progress.sav"), "citron older", 5000)
        put(os.path.join(self.citron, TOTK, "ExtraData0"), "citron only", 5000)
        self.sync()
        self.assertEqual(read(os.path.join(self.citron, TOTK, "slot_00", "progress.sav")), "peanuts newer")
        self.assertEqual(read(os.path.join(self.citron, TOTK, "ExtraData0")), "citron only")
        archived = [f for _d, _s, fs in os.walk(os.path.join(self.tmp, "data", "linked")) for f in fs]
        self.assertIn("progress.sav", archived)

    def test_emulator_newer_flows_back(self):
        put(os.path.join(self.peanuts, TOTK, "option.sav"), "old", 5000)
        put(os.path.join(self.citron, TOTK, "option.sav"), "played in citron", 10)
        self.sync()
        self.assertEqual(read(os.path.join(self.peanuts, TOTK, "option.sav")), "played in citron")

    def test_port_links_by_its_title_id_only(self):
        acct = os.path.join(self.triforce, "5a3c9e1f0b7d24680000000000000001")
        put(os.path.join(acct, "slot_00", "progress.sav"), "triforce", 10)
        put(os.path.join(self.citron, TOTK, "slot_00", "progress.sav"), "zelda totk", 5000)
        self.sync()
        # The Switch 2 Ocarina save goes to its own title ID in the emulator ...
        self.assertEqual(read(os.path.join(self.citron, OOT2, "slot_00", "progress.sav")), "triforce")
        # ... and never touches a different game's save.
        self.assertEqual(read(os.path.join(self.citron, TOTK, "slot_00", "progress.sav")), "zelda totk")

    def test_links_are_created_once(self):
        put(os.path.join(self.peanuts, TOTK, "a.sav"), "x", 10)
        self.sync()
        self.sync()
        self.assertEqual(len([lk for lk in self.links.load() if lk["game"] == "switch:" + TOTK]), 1)

    def test_automatic_links_stay_on_this_device(self):
        put(os.path.join(self.peanuts, TOTK, "a.sav"), "x", 10)
        self.sync()
        import json
        shared = os.path.join(self.tmp, "cat", "links.json")
        if os.path.exists(shared):
            with open(shared) as fh:
                self.assertFalse([lk for lk in json.load(fh)["links"] if lk.get("auto")])
        self.assertTrue([lk for lk in self.links.load() if lk.get("auto")])

    def test_automatic_links_stay_on_this_device(self):
        put(os.path.join(self.peanuts, TOTK, "a.sav"), "x", 10)
        self.sync()
        import json
        shared = os.path.join(self.tmp, "cat", "links.json")
        if os.path.exists(shared):
            with open(shared) as fh:
                self.assertFalse([lk for lk in json.load(fh)["links"] if lk.get("auto")])
        self.assertTrue([lk for lk in self.links.load() if lk.get("auto")])


if __name__ == "__main__":
    unittest.main()
