"""Shared saves across formats: N64 recompilations vs RetroArch .srm, Dusk vs Dolphin (temporary folders)."""
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gamesync import convert  # noqa: E402
from gamesync.convert import n64  # noqa: E402


def flash(tag):
    b = bytearray(os.urandom(0x20000))
    b[36:42] = b"ZELDA3"
    b[100:100 + len(tag)] = tag
    return bytes(b)


def srm_with(chip, pak=b"PAK!"):
    s = bytearray(b"\xff" * n64.SRM_SIZE)
    s[0x800:0x800 + len(pak)] = pak
    s[0x28800:0x48800] = n64._swap32(chip)
    return bytes(s)


def put(path, data, age_s):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    t = time.time() - age_s
    os.utime(path, (t, t))


def get(path):
    with open(path, "rb") as fh:
        return fh.read()


class Formats(unittest.TestCase):
    def test_flash_round_trip_keeps_the_controller_pak(self):
        chip = flash(b"one")
        out = convert.convert("n64:flash", chip, "retroarch-n64:flash", srm_with(flash(b"old"), b"MYPAK"))
        self.assertEqual(convert.to_raw("retroarch-n64:flash", out), chip)
        self.assertEqual(out[0x800:0x805], b"MYPAK")
        self.assertTrue(convert.same_save("n64:flash", chip, "retroarch-n64:flash", out))

    def test_unknown_formats_are_refused(self):
        with self.assertRaises(convert.CannotConvert):
            convert.convert("n64:flash", flash(b"x"), "someemu:flash", None)

    def test_eeprom_512_bytes_goes_into_a_2k_srm_area_and_back(self):
        port = bytes(range(256)) * 2
        srm = convert.convert("n64:eeprom", port, "retroarch-n64:eeprom", None)
        self.assertEqual(srm[:512], port)
        self.assertEqual(convert.convert("retroarch-n64:eeprom", srm, "n64:eeprom", port), port)

    def test_fresh_srm_is_formatted_like_mupen(self):
        srm = n64.fresh_srm()
        self.assertEqual(len(srm), n64.SRM_SIZE)
        self.assertEqual(set(srm[:0x800]), {0xFF})
        pak = srm[0x800:0x8800]
        self.assertEqual(pak[32:64], pak[96:128])            # ID block and its backups
        self.assertEqual(pak[256:512], pak[512:768])         # index table and its backup

    def test_wrong_size_is_refused(self):
        with self.assertRaises(convert.CannotConvert):
            convert.convert("n64:flash", b"\0" * 100, "retroarch-n64:flash", None)


ENTRIES = {
    "zelda64recompiled": {"id": "zelda64recompiled", "name": "Majora (recomp)",
                          "meta": {"reader": "port", "system": "n64", "game": "The Legend of Zelda: Majora's Mask"}},
    "spaghettikart": {"id": "spaghettikart", "name": "Mario Kart 64 (port)",
                      "meta": {"reader": "port", "system": "n64", "game": "Mario Kart 64"}},
    "retroarch": {"id": "retroarch", "name": "RetroArch", "meta": {"reader": "files"}},
    "dusk": {"id": "dusk", "name": "Dusk", "meta": {"reader": "gci", "system": "gc"}},
    "gamecube": {"id": "gamecube", "name": "Dolphin", "meta": {"reader": "gci", "system": "gc"}},
}


class Links(unittest.TestCase):
    """Links come from the library's grouping: nothing per game is written down anywhere."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gamesync-cv-")
        os.environ["GAMESYNC_DATA"] = os.path.join(self.tmp, "data")
        from gamesync import catalog, links, meta
        meta.ONLINE = False
        self.links, self.catalog, self.meta = links, catalog, meta
        self._cat = catalog.catalog_dir
        catalog.catalog_dir = lambda: os.makedirs(os.path.join(self.tmp, "cat"), exist_ok=True) or             os.path.join(self.tmp, "cat")
        self.paths = {k: os.path.join(self.tmp, k, "USA" if k in ("gamecube",) else "") for k in ENTRIES}
        self.paths["dusk"] = os.path.join(self.tmp, "dusk", "USA", "Card A")
        for d in self.paths.values():
            os.makedirs(d, exist_ok=True)
        self.rec = os.path.join(self.paths["zelda64recompiled"], "mm.n64.us.1.0.bin")
        self.ra = os.path.join(self.paths["retroarch"], "Legend of Zelda, The - Majora's Mask (USA).srm")
        self.ra2 = os.path.join(self.paths["retroarch"], "Mupen64Plus-Next",
                                "Legend of Zelda, The - Majora's Mask (USA).srm")
        self.log = []

    def tearDown(self):
        self.catalog.catalog_dir = self._cat
        os.environ.pop("GAMESYNC_DATA", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sync(self):
        items = []
        for eid, path in self.paths.items():
            items += self.meta.scan_saves(ENTRIES[eid], path)
        for it in items:
            it["device"] = "here"
        games = self.meta.merge(items, {})
        self.links.from_library(games, "here", ENTRIES, self.paths, self.log.append)
        self.links.run(self.paths, self.log.append)

    def test_recomp_newer_goes_into_every_retroarch_copy(self):
        new = flash(b"recomp")
        put(self.rec, new, 10)
        put(self.ra, srm_with(flash(b"ra-old"), b"PAK1"), 5000)
        put(self.ra2, srm_with(flash(b"ra-older"), b"PAK2"), 9000)
        self.sync()
        for p, pak in ((self.ra, b"PAK1"), (self.ra2, b"PAK2")):
            self.assertEqual(convert.to_raw("retroarch-n64:flash", get(p)), new)
            self.assertEqual(get(p)[0x800:0x804], pak)
        archived = [f for _d, _s, fs in os.walk(os.path.join(self.tmp, "data", "linked")) for f in fs]
        self.assertEqual(len(archived), 2)

    def test_retroarch_newer_goes_into_the_recomp(self):
        new = flash(b"ra-new")
        put(self.rec, flash(b"recomp-old"), 5000)
        put(self.ra, srm_with(new), 10)
        self.sync()
        self.assertEqual(get(self.rec), new)
        self.sync()                                   # nothing more to do the second time
        self.assertEqual(len([ln for ln in self.log if "copied" in ln]), 1)

    def test_regions_never_mix(self):
        put(os.path.join(self.paths["spaghettikart"], "default.sav"), b"k" * 512, 10)
        put(os.path.join(self.paths["spaghettikart"], "Mario Kart 64 (USA).z64"), b"rom", 10)
        eur = os.path.join(self.paths["retroarch"], "Mario Kart 64 (E) (V1.1) [!].srm")
        put(eur, srm_with(bytes(0x20000)), 5000)
        before = get(eur)
        self.sync()
        self.assertEqual(get(eur), before)

    def test_dusk_save_reaches_dolphins_card_even_if_dolphin_never_saved_it(self):
        put(os.path.join(self.paths["dusk"], "01-GZ2E-gczelda2.gci"), b"GZ2E01 tp save", 10)
        put(os.path.join(self.paths["gamecube"], "Card A", "01-GALE-smash.gci"), b"GALE01 smash", 10)
        self.sync()
        self.assertEqual(get(os.path.join(self.paths["gamecube"], "Card A", "01-GZ2E-gczelda2.gci")),
                         b"GZ2E01 tp save")
        self.assertEqual(get(os.path.join(self.paths["gamecube"], "Card A", "01-GALE-smash.gci")),
                         b"GALE01 smash")

    def test_app_not_set_up_yet_gets_the_save(self):
        shutil.rmtree(self.paths["gamecube"])          # Dolphin installed, never started
        put(os.path.join(self.paths["dusk"], "01-GZ2E-gczelda2.gci"), b"GZ2E01 tp save", 10)
        self.sync()
        self.assertEqual(get(os.path.join(self.paths["gamecube"], "Card A", "01-GZ2E-gczelda2.gci")),
                         b"GZ2E01 tp save")

    def test_a_fresh_blank_save_never_wins(self):
        real = flash(b"real progress")
        put(self.rec, real, 5000)
        put(self.ra, srm_with(bytes([255]) * 0x20000), 10)    # RetroArch just made an empty save
        self.sync()
        self.assertEqual(get(self.rec), real)
        self.assertEqual(convert.to_raw("retroarch-n64:flash", get(self.ra)), real)


if __name__ == "__main__":
    unittest.main()
