"""DS saves: melonDS's raw .sav and DraStic's .dsv (raw + DeSmuME footer), kept as one save."""
import os
import shutil
import struct
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gamesync import convert  # noqa: E402
from gamesync.convert import nds  # noqa: E402

DAY = 86400


def footer(size, kind=0, addr=3):
    """A footer laid out exactly like the one DraStic wrote on a real device (checked byte for byte)."""
    return nds.SNIP + struct.pack("<IIIIII", size, size, kind, addr, size, 0) + nds.COOKIE


def save(seed, size=0x80000):
    return bytes((seed + i * 7) & 0xFF for i in range(size))


class Formats(unittest.TestCase):
    def test_footer_is_122_bytes_and_matches_the_real_one(self):
        f = footer(0x80000)
        self.assertEqual(len(f), 122)
        self.assertEqual(f[82:106], bytes.fromhex("00000800" "00000800" "00000000" "03000000" "00000800" "00000000"))

    def test_raw_to_dsv_keeps_the_existing_footer(self):
        old_dsv = save(1) + footer(0x80000)
        out = convert.convert("nds-raw", save(2), "nds-dsv", old_dsv)
        self.assertEqual(out, save(2) + footer(0x80000))

    def test_dsv_to_raw_drops_the_footer(self):
        self.assertEqual(convert.convert("nds-dsv", save(3) + footer(0x80000), "nds-raw", None), save(3))

    def test_a_dsv_without_footer_stays_without_one(self):
        self.assertEqual(convert.convert("nds-raw", save(4, 65536), "nds-dsv", save(9, 65536)), save(4, 65536))
        self.assertEqual(convert.convert("nds-raw", save(4, 65536), "nds-dsv", None), save(4, 65536))

    def test_bad_sizes_and_mismatched_chips_are_refused(self):
        with self.assertRaises(convert.CannotConvert):
            convert.convert("nds-raw", b"", "nds-dsv", None)                       # an empty .sav
        with self.assertRaises(convert.CannotConvert):
            convert.convert("nds-raw", save(1, 1000), "nds-dsv", None)              # not a save chip size
        with self.assertRaises((convert.CannotConvert, ValueError)):
            convert.convert("nds-raw", save(1, 65536), "nds-dsv", save(2) + footer(0x80000))  # other chip
        bad = save(1) + footer(0x40000)[:82] + struct.pack("<II", 0x40000, 0x40000) + footer(0)[90:]
        with self.assertRaises(convert.CannotConvert):
            convert.convert("nds-dsv", bad, "nds-raw", None)                        # footer lies about size

    def test_same_save_ignores_the_footer(self):
        self.assertTrue(convert.same_save("nds-raw", save(5), "nds-dsv", save(5) + footer(0x80000)))
        self.assertFalse(convert.same_save("nds-raw", save(5), "nds-dsv", save(6) + footer(0x80000)))


class Pairs(unittest.TestCase):
    """The six states found in a real DraStic folder synced with melonDS."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="saveferry-nds-")
        os.environ["GAMESYNC_DATA"] = os.path.join(self.tmp, "data")
        from gamesync import links
        self.links = links
        self.dir = os.path.join(self.tmp, "Drastic", "backup")
        os.makedirs(self.dir)
        self.paths = {"ds-melonds": self.dir}
        self.entries = {"ds-melonds": {"id": "ds-melonds", "meta": {"reader": "files", "system": "nds"}}}
        self.log = []

    def tearDown(self):
        os.environ.pop("GAMESYNC_DATA", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def put(self, name, data, age_s):
        p = os.path.join(self.dir, name)
        with open(p, "wb") as fh:
            fh.write(data)
        t = time.time() - age_s
        os.utime(p, (t, t))
        return p

    def get(self, name):
        with open(os.path.join(self.dir, name), "rb") as fh:
            return fh.read()

    def pair_and_run(self):
        lst = self.links.load()
        by_id = {lk["id"]: lk for lk in lst}
        self.links._ds_pairs(self.entries, self.paths, lst, by_id, [])
        self.links._save(lst)
        self.links.run(self.paths, self.log.append)

    def test_newer_melonds_save_goes_into_the_dsv_keeping_its_footer(self):
        self.put("Plat (US).sav", save(10), 60)
        self.put("Plat (US).dsv", save(1) + footer(0x80000), 300 * DAY)
        self.pair_and_run()
        self.assertEqual(self.get("Plat (US).dsv"), save(10) + footer(0x80000))
        self.assertEqual(self.get("Plat (US).sav"), save(10))

    def test_newer_drastic_save_goes_into_the_sav(self):
        self.put("HG (U).sav", save(1), 300 * DAY)
        self.put("HG (U).dsv", save(20) + footer(0x80000), 60)
        self.pair_and_run()
        self.assertEqual(self.get("HG (U).sav"), save(20))

    def test_an_empty_sav_never_wins_and_is_rebuilt_from_the_dsv(self):
        self.put("SS (U).dsv", save(30) + footer(0x80000), 2 * DAY)
        self.put("SS (U).sav", b"", 60)                                   # newer, but empty
        self.pair_and_run()
        self.assertEqual(self.get("SS (U).sav"), save(30))
        self.assertEqual(self.get("SS (U).dsv"), save(30) + footer(0x80000))

    def test_a_future_dated_copy_is_held_until_a_new_save(self):
        self.put("DQ9 (U).sav", save(40, 65536), 90 * DAY)
        dsv = self.put("DQ9 (U).dsv", save(41, 65536) + footer(65536), -3000 * DAY)   # a wrong clock
        self.pair_and_run()
        self.assertEqual(self.get("DQ9 (U).dsv"), save(41, 65536) + footer(65536))        # untouched
        self.assertTrue(any("wrong clock" in line for line in self.log))
        self.put("DQ9 (U).sav", save(42, 65536), 0)                         # the user saves in melonDS
        self.pair_and_run()
        self.assertEqual(self.get("DQ9 (U).dsv"), save(42, 65536) + footer(65536))
        self.assertTrue(os.path.getmtime(dsv) < time.time() + DAY)

    def test_identical_copies_are_left_alone_and_missing_partners_are_made(self):
        self.put("Scrib.sav", save(50, 65536), 10 * DAY)
        self.put("Scrib.dsv", save(50, 65536), 10 * DAY)
        self.put("OnlyMelon (U).sav", save(51), 60)
        before = os.path.getmtime(os.path.join(self.dir, "Scrib.dsv"))
        self.pair_and_run()
        self.assertEqual(os.path.getmtime(os.path.join(self.dir, "Scrib.dsv")), before)
        self.assertEqual(self.get("OnlyMelon (U).dsv"), save(51))       # DraStic reads a raw .dsv

    def test_a_folder_with_only_sav_files_gets_no_dsv_files(self):
        self.put("A (U).sav", save(60), 60)
        self.put("B (U).sav", save(61), 60)
        self.pair_and_run()
        self.assertEqual(sorted(os.listdir(self.dir)), ["A (U).sav", "B (U).sav"])

    def test_replaced_copies_are_archived(self):
        self.put("Plat (US).sav", save(10), 60)
        self.put("Plat (US).dsv", save(1) + footer(0x80000), 300 * DAY)
        self.pair_and_run()
        arch = [os.path.join(d, f) for d, _, fs in os.walk(os.path.join(self.tmp, "data", "linked")) for f in fs]
        self.assertEqual(len(arch), 1)
        with open(arch[0], "rb") as fh:
            self.assertEqual(fh.read(), save(1) + footer(0x80000))


if __name__ == "__main__":
    unittest.main()
