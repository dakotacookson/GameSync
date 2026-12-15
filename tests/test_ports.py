"""Ports linked to emulators: Super Mario 64 (Ghostship's PC-order default.sav vs cartridge saves),
Xbox 360 recompilations vs Xenia, and libultraship ports found by their default.sav."""
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gamesync import convert  # noqa: E402
from gamesync.convert import n64, sf64, sm64  # noqa: E402


def block(stars, order="big"):
    b = bytearray(0x38)
    b[0], b[1] = 9, 1                                  # cap level / area
    b[2:4] = (0x1234).to_bytes(2, order)               # cap position x
    b[8:12] = (0x00ABCDEF).to_bytes(4, order)          # flags
    b[0xC] = stars
    b[0x34:0x36] = sm64.MAGIC.to_bytes(2, order)
    b[0x36:0x38] = (sum(b[:0x36]) & 0xFFFF).to_bytes(2, order)
    return bytes(b)


def eeprom(stars, order="big", tail=None):
    """A Mario 64 EEPROM: file A (both copies) with `stars`, files B-D unwritten."""
    files = block(stars, order) * 2 + b"\0" * 0x38 * 6
    return files + (tail if tail is not None else sm64._fresh_menu(order == "big") * 2)


def put(path, data, age_s):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    t = time.time() - age_s
    os.utime(path, (t, t))


def get(path):
    with open(path, "rb") as fh:
        return fh.read()


def sf64_save(planets, order="big"):
    """A Star Fox 64 EEPROM: both copies, medals as u16 in `order`, checksum over those bytes."""
    d = bytearray(0xFE)
    d[0] = planets
    for i in range(10):
        d[0x4A + 2 * i:0x4C + 2 * i] = (0x0100 + i).to_bytes(2, order)
    copy = bytes(d) + sf64.checksum(bytes(d)).to_bytes(2, order)
    return copy * 2


class StarFoxFormats(unittest.TestCase):
    def test_cartridge_to_starship_and_back(self):
        cart = sf64_save(0x5A)
        port = convert.convert("n64:eeprom|sf64", cart, "lus-sf64", None)
        self.assertEqual(port[0x4A:0x4C], bytes([0x00, 0x01]))      # medal 0x0100 as a PC writes it
        self.assertEqual(port[0xFF], 0x95)                           # checksum high byte, PC order
        self.assertEqual(sf64.byte_order(port), "little")
        self.assertEqual(convert.convert("lus-sf64", port, "n64:eeprom|sf64", cart), cart)

    def test_the_wrong_byte_order_is_refused(self):
        with self.assertRaises(convert.CannotConvert):
            convert.convert("n64:eeprom|sf64", sf64_save(1, "little"), "lus-sf64", None)

    def test_a_damaged_copy_is_refused(self):
        bad = bytearray(sf64_save(1))
        bad[5] ^= 0x40
        with self.assertRaises(convert.CannotConvert):
            convert.convert("n64:eeprom|sf64", bytes(bad), "lus-sf64", None)


class MarioFormats(unittest.TestCase):
    def test_cartridge_to_ghostship_reverses_the_fields_and_back(self):
        cart = eeprom(0x7F)
        port = convert.convert("n64:eeprom|sm64", cart, "lus-sm64", None)
        self.assertEqual(port[0x34:0x36], b"\x41\x44")         # "DA" as a PC writes it
        self.assertEqual(port[2:4], b"\x34\x12")
        self.assertEqual(sm64.byte_order(port), "little")
        back = convert.convert("lus-sm64", port, "n64:eeprom|sm64", cart)
        self.assertEqual(back, cart)

    def test_ghostship_keeps_its_own_data_after_the_save_files(self):
        mine = eeprom(1, "little", tail=b"SHIPDATA" * 8)
        out = convert.convert("n64:eeprom|sm64", eeprom(0x7F), "lus-sm64", mine)
        self.assertEqual(out[0x1C0:], b"SHIPDATA" * 8)
        self.assertEqual(out[0xC], 0x7F)

    def test_a_pc_order_file_is_never_read_as_a_cartridge(self):
        with self.assertRaises(convert.CannotConvert):
            convert.convert("n64:eeprom|sm64", eeprom(5, "little"), "lus-sm64", None)
        with self.assertRaises(convert.CannotConvert):
            convert.convert("lus-sm64", eeprom(5, "big"), "n64:eeprom|sm64", None)

    def test_a_bad_checksum_is_refused(self):
        bad = bytearray(eeprom(5))
        bad[0xD] ^= 1
        with self.assertRaises(convert.CannotConvert):
            convert.convert("n64:eeprom|sm64", bytes(bad), "lus-sm64", None)

    def test_into_a_retroarch_srm(self):
        srm = convert.convert("lus-sm64", eeprom(0x7F, "little"), "retroarch-n64:eeprom|sm64", None)
        self.assertEqual(len(srm), n64.SRM_SIZE)
        self.assertEqual(srm[:0x1C0], eeprom(0x7F)[:0x1C0])


ENTRIES = {
    "ghostship": {"id": "ghostship", "name": "Super Mario 64 (Ghostship)",
                  "meta": {"reader": "port", "system": "n64", "game": "Super Mario 64"}},
    "retroarch": {"id": "retroarch", "name": "RetroArch", "meta": {"reader": "files"}},
    "unleashedrecomp": {"id": "unleashedrecomp", "name": "Sonic Unleashed (Unleashed Recompiled)",
                        "meta": {"reader": "port", "system": "xbox360", "game": "Sonic Unleashed",
                                 "x360": {"title": "534507D4", "file": "SYS-DATA"}}},
    "xbox360": {"id": "xbox360", "name": "Xbox 360 (Xenia)", "meta": {"reader": "xenia", "system": "xbox360"}},
}


class PortLinks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gamesync-ports-")
        os.environ["GAMESYNC_DATA"] = os.path.join(self.tmp, "data")
        from gamesync import catalog, links, meta
        meta.ONLINE = False
        self.links, self.catalog, self.meta = links, catalog, meta
        self._cat = catalog.catalog_dir
        catalog.catalog_dir = lambda: os.makedirs(os.path.join(self.tmp, "cat"), exist_ok=True) or \
            os.path.join(self.tmp, "cat")
        self.paths = {k: os.path.join(self.tmp, k) for k in ENTRIES}
        for d in self.paths.values():
            os.makedirs(d, exist_ok=True)
        gs = self.paths["ghostship"]
        put(os.path.join(gs, "sm64.o2r"), b"PK", 0)
        put(os.path.join(gs, "Super Mario 64 (USA).z64"), b"\x80\x37\x12\x40", 0)
        self.port = os.path.join(gs, "default.sav")
        self.srm = os.path.join(self.paths["retroarch"], "Super Mario 64 (USA).srm")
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

    def test_newer_ghostship_save_reaches_retroarch_in_cartridge_order(self):
        put(self.port, eeprom(0x7F, "little"), 10)
        put(self.srm, convert.convert("n64:eeprom|sm64", eeprom(1), "retroarch-n64:eeprom|sm64", None), 5000)
        self.sync()
        lk = [x for x in self.links.load() if "Mario" in x["title"]]
        self.assertEqual(sorted(m["format"] for m in lk[0]["members"]),
                         ["lus-sm64", "retroarch-n64:eeprom|sm64"])
        self.assertEqual(get(self.srm)[:0x1C0], eeprom(0x7F)[:0x1C0])

    def test_newer_retroarch_save_reaches_ghostship_reversed(self):
        put(self.port, eeprom(1, "little", tail=b"SHIPDATA" * 8), 5000)
        put(self.srm, convert.convert("n64:eeprom|sm64", eeprom(0x7F), "retroarch-n64:eeprom|sm64", None), 10)
        self.sync()
        out = get(self.port)
        self.assertEqual(sm64.byte_order(out), "little")
        self.assertEqual(out[0xC], 0x7F)
        self.assertEqual(out[0x1C0:], b"SHIPDATA" * 8)

    def test_a_cartridge_order_default_sav_is_read_by_its_content(self):
        put(self.port, eeprom(0x7F, "big"), 10)          # e.g. a port that writes cartridge order
        put(self.srm, convert.convert("n64:eeprom|sm64", eeprom(1), "retroarch-n64:eeprom|sm64", None), 5000)
        self.sync()
        lk = [x for x in self.links.load() if "Mario" in x["title"]][0]
        self.assertIn("n64:eeprom|sm64", [m["format"] for m in lk["members"]])
        self.assertEqual(get(self.srm)[:0x1C0], eeprom(0x7F)[:0x1C0])

    def test_unleashed_links_with_an_existing_xenia_container(self):
        xen = os.path.join(self.paths["xbox360"], "B13EBABEBABEBABE", "534507D4", "00000001", "SonicUnleashed",
                           "SYS-DATA")
        put(xen, b"XENIA-SAVE" * 10, 5000)
        put(os.path.join(self.paths["unleashedrecomp"], "SYS-DATA"), b"RECOMP-SAVE" * 10, 10)
        self.sync()
        self.assertEqual(get(xen), b"RECOMP-SAVE" * 10)

    def test_a_recomp_without_a_title_id_links_by_its_own_file_name(self):
        ENTRIES["marathonrecomp"] = {"id": "marathonrecomp", "name": "Marathon", "meta": {
            "reader": "port", "system": "xbox360", "game": "Sonic 2006",
            "x360": {"file": "SonicNextSaveData.bin"}}}
        self.paths["marathonrecomp"] = os.path.join(self.tmp, "marathonrecomp")
        try:
            xen = os.path.join(self.paths["xbox360"], "B13EBABEBABEBABE", "4D5307D1", "00000001", "Save",
                               "SonicNextSaveData.bin")
            other = os.path.join(self.paths["xbox360"], "B13EBABEBABEBABE", "11111111", "00000001", "X", "SYS-DATA")
            put(xen, b"OLD" * 10, 5000)
            put(other, b"UNRELATED", 5000)
            put(os.path.join(self.paths["marathonrecomp"], "SonicNextSaveData.bin"), b"NEW" * 10, 10)
            self.sync()
            self.assertEqual(get(xen), b"NEW" * 10)
            self.assertEqual(get(other), b"UNRELATED")
        finally:
            ENTRIES.pop("marathonrecomp")

    def test_no_xenia_container_means_no_link(self):
        put(os.path.join(self.paths["unleashedrecomp"], "SYS-DATA"), b"RECOMP-SAVE", 10)
        self.sync()
        self.assertFalse([x for x in self.links.load() if x["id"].startswith("auto-x360")])


class SameFormat(unittest.TestCase):
    """Battery saves of one game under two ROM names (or in two apps) stay in step, but only
    when they are plainly the same format."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gamesync-same-")
        os.environ["GAMESYNC_DATA"] = os.path.join(self.tmp, "data")
        from gamesync import catalog, links, meta
        meta.ONLINE = False
        self.links, self.catalog, self.meta = links, catalog, meta
        self._cat = catalog.catalog_dir
        catalog.catalog_dir = lambda: os.makedirs(os.path.join(self.tmp, "cat"), exist_ok=True) or             os.path.join(self.tmp, "cat")
        self.ra = os.path.join(self.tmp, "retroarch")
        self.entries = {"retroarch": {"id": "retroarch", "name": "RetroArch", "meta": {"reader": "files"}},
                        "sm64coopdx": {"id": "sm64coopdx", "name": "sm64coopdx",
                                       "meta": {"reader": "port", "system": "n64", "game": "Super Mario 64",
                                                "region": "us"}}}
        self.paths = {"retroarch": self.ra, "sm64coopdx": os.path.join(self.tmp, "coop")}
        for d in self.paths.values():
            os.makedirs(d, exist_ok=True)
        self.log = []

    def tearDown(self):
        self.catalog.catalog_dir = self._cat
        os.environ.pop("GAMESYNC_DATA", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sync(self):
        items = []
        for eid, path in self.paths.items():
            items += self.meta.scan_saves(self.entries[eid], path)
        for it in items:
            it["device"] = "here"
        games = self.meta.merge(items, {})
        self.links.from_library(games, "here", self.entries, self.paths, self.log.append)
        self.links.run(self.paths, self.log.append)

    def test_two_rom_names_of_one_snes_game_stay_in_step(self):
        a = os.path.join(self.ra, "Super Metroid (USA).srm")
        b = os.path.join(self.ra, "snes", "Super Metroid (USA, Europe).srm")
        put(a, b"OLD!" * 2048, 5000)
        put(b, b"NEW!" * 2048, 10)
        self.sync()
        self.assertEqual(get(a), b"NEW!" * 2048)

    def test_different_sizes_are_never_linked(self):
        a = os.path.join(self.ra, "Super Metroid (USA).srm")
        b = os.path.join(self.ra, "snes", "Super Metroid (USA, Europe).srm")
        put(a, b"OLD!" * 2048, 5000)
        put(b, b"NEW!" * 1024, 10)
        self.sync()
        self.assertEqual(get(a), b"OLD!" * 2048)

    def test_regions_still_never_mix(self):
        a = os.path.join(self.ra, "Super Metroid (USA).srm")
        b = os.path.join(self.ra, "Super Metroid (Japan).srm")
        put(a, b"OLD!" * 2048, 5000)
        put(b, b"NEW!" * 2048, 10)
        self.sync()
        self.assertEqual(get(a), b"OLD!" * 2048)

    def test_starship_links_to_a_us_cartridge_save_in_pc_order(self):
        self.entries["starship"] = {"id": "starship", "name": "Starship", "meta": {
            "reader": "port", "system": "n64", "game": "Star Fox 64", "region": "us"}}
        self.paths["starship"] = os.path.join(self.tmp, "starship")
        put(os.path.join(self.paths["starship"], "sf64.o2r"), b"PK", 0)
        port = os.path.join(self.paths["starship"], "default.sav")
        put(port, convert.convert("n64:eeprom|sf64", sf64_save(0x7F), "lus-sf64", None), 10)
        srm = os.path.join(self.ra, "Star Fox 64 (USA).srm")
        put(srm, convert.convert("n64:eeprom|sf64", sf64_save(1), "retroarch-n64:eeprom|sf64", None), 5000)
        self.sync()
        self.assertEqual(get(srm)[:0x200], sf64_save(0x7F))

    def test_sm64coopdx_links_as_a_us_cartridge_save(self):
        put(os.path.join(self.paths["sm64coopdx"], "sm64_save_file.bin"), eeprom(0x7F, "big"), 10)
        srm = os.path.join(self.ra, "Super Mario 64 (USA).srm")
        put(srm, convert.convert("n64:eeprom|sm64", eeprom(1), "retroarch-n64:eeprom|sm64", None), 5000)
        self.sync()
        self.assertEqual(get(srm)[:0x1C0], eeprom(0x7F)[:0x1C0])


class PortFamily(unittest.TestCase):
    def test_a_libultraship_port_with_default_sav_syncs_only_that_file(self):
        from gamesync import detect
        tmp = tempfile.mkdtemp(prefix="gamesync-lus-")
        try:
            d = os.path.join(tmp, "Starship")
            for f in ("Starship.exe", "sf64.o2r", "default.sav"):
                put(os.path.join(d, f), b"x", 0)

            class Index:
                markers = {".o2r": {d}}
            fam = [{"family": "libultraship", "id_template": "{slug}", "name_template": "{name}",
                    "platforms": {"windows": [{"marker": ".o2r", "saves": ["Save"]},
                                              {"marker": ".o2r", "file": "default.sav"}]},
                    "meta": {"reader": "port"}}]
            out = detect.expand_families(fam, [], Index(), "windows")
            self.assertEqual(len(out), 1)
            self.assertEqual(out[0]["ignore"], ["!/default.sav", "*"])
            self.assertEqual(out[0]["meta"]["system"], "n64")
            self.assertEqual(os.path.normpath(out[0]["platforms"]["windows"][0]["path"]), os.path.normpath(d))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_a_known_program_or_a_leftover_folder_is_not_a_new_game(self):
        from gamesync import detect
        tmp = tempfile.mkdtemp(prefix="gamesync-lus-")
        try:
            kart = os.path.join(tmp, "Kart")
            for f in ("Spaghettify.exe", "mk64.o2r", "default.sav"):
                put(os.path.join(kart, f), b"x", 0)
            old = os.path.join(tmp, "old-copy")              # the index remembers an .o2r that is gone
            put(os.path.join(old, "default.sav"), b"x", 0)

            class Index:
                markers = {".o2r": {kart, old}}
            fam = [{"family": "libultraship", "platforms": {"windows": [{"marker": ".o2r", "file": "default.sav"}]}}]
            known = [{"id": "spaghettikart", "platforms": {"windows": [{"exe": ["spaghettify.exe"], "save": "."}]}}]
            self.assertEqual(detect.expand_families(fam, known, Index(), "windows"), [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
