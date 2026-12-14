"""Linked saves, on temporary folders: python -m unittest discover -s tests -v"""
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class LinkedSaves(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gamesync-test-")
        os.environ["GAMESYNC_DATA"] = os.path.join(self.tmp, "data")
        from gamesync import links
        self.links = links
        self.a = os.path.join(self.tmp, "dusk", "USA", "Card A")
        self.b = os.path.join(self.tmp, "dolphin", "GC", "USA")
        os.makedirs(self.a)
        os.makedirs(self.b)
        self.paths = {"dusk": self.a, "gamecube": self.b}
        self.log = []
        links.add("Twilight Princess", [{"entry": "dusk", "rel": "01-GZ2E-gczelda2.gci"},
                                        {"entry": "gamecube", "rel": "01-GZ2E-gczelda2.gci"}])

    def tearDown(self):
        os.environ.pop("GAMESYNC_DATA", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, folder, text, age_s):
        p = os.path.join(folder, "01-GZ2E-gczelda2.gci")
        with open(p, "w") as fh:
            fh.write(text)
        t = time.time() - age_s
        os.utime(p, (t, t))
        return p

    def read(self, folder):
        with open(os.path.join(folder, "01-GZ2E-gczelda2.gci")) as fh:
            return fh.read()

    def run_links(self):
        self.links.run(self.paths, self.log.append)

    def archived(self):
        out = []
        for d, _dirs, files in os.walk(os.path.join(self.tmp, "data", "linked")):
            out += [os.path.join(d, f) for f in files]
        return out

    def test_newest_copy_wins_and_old_is_archived(self):
        self.write(self.a, "new progress", 10)
        self.write(self.b, "old progress", 5000)
        self.run_links()
        self.assertEqual(self.read(self.b), "new progress")
        self.assertEqual(len(self.archived()), 1)
        with open(self.archived()[0]) as fh:
            self.assertEqual(fh.read(), "old progress")

    def test_other_direction(self):
        self.write(self.a, "old", 5000)
        self.write(self.b, "newer in dolphin", 10)
        self.run_links()
        self.assertEqual(self.read(self.a), "newer in dolphin")

    def test_missing_copy_is_created(self):
        self.write(self.a, "only in dusk", 10)
        self.run_links()
        self.assertEqual(self.read(self.b), "only in dusk")
        self.assertEqual(self.archived(), [])

    def test_future_dated_file_never_wins(self):
        self.write(self.a, "real", 10)
        self.write(self.b, "bad clock", -5 * 86400)
        self.run_links()
        self.assertEqual(self.read(self.b), "real")

    def test_identical_copies_are_left_alone(self):
        self.write(self.a, "same", 10)
        self.write(self.b, "same", 99)
        self.run_links()
        self.assertEqual(self.log, [])
        self.assertEqual(self.archived(), [])

    def test_app_not_on_this_device_is_skipped(self):
        self.write(self.a, "x", 10)
        self.links.run({"dusk": self.a}, self.log.append)
        self.assertFalse(os.path.exists(os.path.join(self.b, "01-GZ2E-gczelda2.gci")))


class Metadata(unittest.TestCase):
    def setUp(self):
        from gamesync import meta
        meta.ONLINE = False                      # no network in tests

    def test_names(self):
        from gamesync.meta import clean_title, title_key
        self.assertEqual(clean_title("3541 - Legend of Zelda, The - Twilight Princess (USA) [!]"),
                         "The Legend of Zelda - Twilight Princess")
        self.assertEqual(clean_title("Kid Icarus_ Uprising (CTR-P-AKDE) (v0.1.0) (U).piratelegit"),
                         "Kid Icarus Uprising")
        self.assertEqual(title_key("Jak II (USA)"), title_key("Jak 2"))
        self.assertEqual(title_key("The Legend of Zelda: Ocarina of Time"),
                         title_key("Legend of Zelda, The - Ocarina of Time"))

    def test_ids_from_names(self):
        from gamesync.meta import ids_from_name
        self.assertEqual(ids_from_name("Mario Kart 8 Deluxe[0100152000022000][US][v0].nsp")["switch"],
                         "0100152000022000")
        ids = ids_from_name("0004000000030100 Kid Icarus_ Uprising (CTR-P-AKDE) (U).cia")
        self.assertEqual((ids["3ds"], ids["code"]), ("0004000000030100", "AKDE"))

    def test_rom_hacks_do_not_merge(self):
        from gamesync.meta import merge
        items = [{"kind": "rom", "system": "gba", "title": t, "ids": {"code": "BPEE"}, "key": "rom:gba:" + t}
                 for t in ("Pokemon - Emerald Version", "Pokemon Unbound Hack")]
        self.assertEqual(len(merge(items, {})), 2)

    def test_rom_hack_borrows_original_cover(self):
        from gamesync.meta import merge
        items = [{"kind": "rom", "system": "gba", "title": "Pokemon - Emerald Version", "ids": {"code": "BPEE"},
                  "key": "rom:gba:emerald", "cover": "https://art.example/emerald.png"},
                 {"kind": "rom", "system": "gba", "title": "Pokemon Emerled Legacy", "ids": {"code": "BPEE"},
                  "key": "rom:gba:hack"}]
        hack = next(g for g in merge(items, {}) if "Legacy" in g["title"])
        self.assertEqual(hack["cover"], "https://art.example/emerald.png")
        self.assertEqual(hack["cover_from"], "Pokemon - Emerald Version")

    def test_port_merges_with_rom(self):
        from gamesync.meta import merge
        items = [{"kind": "rom", "system": "n64", "title": "Banjo-Kazooie", "ids": {"code": "NBKE"},
                  "key": "rom:n64:bk.z64", "stem": "Banjo-Kazooie (U) [!]"},
                 {"kind": "save", "system": "n64", "title": "Banjo-Kazooie", "ids": {}, "port": True,
                  "entry": "banjorecompiled", "key": "save:banjorecompiled:*"},
                 {"kind": "save", "system": None, "title": "Banjo-Kazooie", "ids": {}, "entry": "retroarch",
                  "stem": "Banjo-Kazooie (U) [!]", "files": ["Banjo-Kazooie (U) [!].srm"],
                  "key": "save:retroarch:Banjo-Kazooie (U) [!]"}]
        games = merge(items, {})
        self.assertEqual(len(games), 1)
        self.assertEqual(len(games[0]["copies"]), 3)


if __name__ == "__main__":
    unittest.main()
