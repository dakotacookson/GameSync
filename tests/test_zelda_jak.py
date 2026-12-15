"""Slot converters (Ocarina of Time <-> Ship of Harkinian) and Jak bank checks, on made-up saves."""
import json
import os
import shutil
import struct
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gamesync import convert  # noqa: E402
from gamesync.convert import n64, ps2, structs as S, zelda as z  # noqa: E402


def oot_chip(deaths, rupees, name_pal=(21, 18, 23, 20, 62, 62, 62, 62)):
    vals = S.unpack(z.OOT_SAVE, bytes(z.OOT_SLOT_SIZE))
    vals.update(deaths=deaths, rupees=rupees, healthCapacity=48, health=48, playerName=list(name_pal))
    raw = S.pack(z.OOT_SAVE, vals)
    return z.oot_chip_with(None, 1, raw, "us")


def soh_file(deaths, rupees):
    vals = S.unpack(z.OOT_SAVE, bytes(z.OOT_SLOT_SIZE))
    vals.update(deaths=deaths, rupees=rupees, healthCapacity=48, health=48,
                playerName=[21, 18, 23, 20, 62, 62, 62, 62])
    vals["equips"]["buttonItems"] = vals["equips"]["buttonItems"] + [255, 255, 255, 255]   # SoH: 8
    doc = {"sections": {"base": {"data": dict(vals, isMasterQuest=False, n64ddFlag=False, dogParams=7),
                                 "version": 1},
                        "sohStats": {"data": {"playTimer": 123}, "version": 1}}, "version": 1}
    return json.dumps(doc, indent=4).encode()


def put(path, data, age):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    t = time.time() - age
    os.utime(path, (t, t))


class Ocarina(unittest.TestCase):
    def test_slot_round_trip_and_names(self):
        chip = oot_chip(3, 99)
        raw = z.oot_raw_from_chip(chip, 1, "us")
        self.assertEqual(z.oot_chip_with(chip, 1, raw, "us"), chip)
        self.assertEqual(chip[0x20 + 0x24:0x20 + 0x28], bytes([182, 179, 184, 181]))   # US letters
        self.assertEqual(z.oot_raw_from_chip(chip, 2, "us"), b"")                     # empty slot

    def test_soh_to_retroarch_keeps_soh_extras_and_checksums(self):
        srm = n64._srm("sram")["from_raw"](oot_chip(9, 10))
        out = convert.convert("soh:json", soh_file(1, 500), "retroarch-n64:sram|oot.us:1", srm)
        chip = convert.to_raw("retroarch-n64:sram", out)
        z.oot_check(chip)
        v = S.unpack(z.OOT_SAVE, z.oot_raw_from_chip(chip, 1, "us"))
        self.assertEqual((v["deaths"], v["rupees"]), (1, 500))
        back = json.loads(convert.convert("retroarch-n64:sram|oot.us:1", out, "soh:json", soh_file(7, 7)))
        base = back["sections"]["base"]["data"]
        self.assertEqual((base["deaths"], base["rupees"]), (1, 500))
        self.assertEqual(base["dogParams"], 7)                                       # port-only kept
        self.assertEqual(len(base["equips"]["buttonItems"]), 8)
        self.assertEqual(back["sections"]["sohStats"]["data"]["playTimer"], 123)

    def test_one_slot_counts_not_the_rest_of_the_file(self):
        chip = oot_chip(3, 99)
        a = n64._srm("sram")["from_raw"](chip)
        b = bytearray(a)
        b[0x800:0x804] = b"PAK!"                  # a different controller pak, same Ocarina save
        self.assertTrue(convert.equal("retroarch-n64:sram|oot.us:1", a, bytes(b)))
        self.assertFalse(convert.equal("retroarch-n64:sram", a, bytes(b)))

    def test_damaged_slot_is_refused(self):
        chip = bytearray(oot_chip(3, 99))
        chip[0x20 + 0x30] ^= 0xFF                 # break the main copy
        chip[0x3D10 + 0x30] ^= 0xFF               # and the backup
        with self.assertRaises(ValueError):
            z.oot_raw_from_chip(bytes(chip), 1, "us")

    def test_randomizer_and_master_quest_are_never_converted(self):
        doc = json.loads(soh_file(1, 1))
        doc["sections"]["base"]["data"]["isMasterQuest"] = True
        with self.assertRaises(ValueError):
            z.soh_raw(json.dumps(doc).encode())


def mm_flash_with_slot2(rupees):
    vals = S.unpack(z.MM_SAVE, bytes(z.MM_SAVE_SIZE))
    vals["saveInfo"]["playerData"]["rupees"] = rupees
    raw = S.pack(z.MM_SAVE, vals) + bytes(z.MM_OWL_SIZE)
    return z.mm_chip_with(bytes([255]) * 0x20000, 2, raw)


def ship_file(rupees):
    vals = S.unpack(z.MM_SAVE, bytes(z.MM_SAVE_SIZE))
    vals["saveInfo"]["playerData"]["rupees"] = rupees
    vals["shipSaveInfo"] = {"dpadEquips": {"dpadItems": [[7, 7, 7, 7]] * 4, "dpadSlots": [[3, 3, 3, 3]] * 4},
                            "pauseSaveEntrance": 1234}
    vals["isOwlSave"] = 0
    owl = S.unpack(z.MM_OWL, bytes(z.MM_OWL_SIZE))
    return json.dumps({"newCycleSave": {"save": vals}, "owlSave": owl, "type": "2S2H_SAVE",
                       "version": 5}, indent=4).encode()


class NewSlotFiles(unittest.TestCase):
    """A port gets a file for a slot it never used, made from its own file for another slot."""

    def test_soh_file2_from_retroarch_slot2(self):
        chip = z.oot_chip_with(oot_chip(3, 99), 2, S.pack(z.OOT_SAVE, dict(
            S.unpack(z.OOT_SAVE, bytes(z.OOT_SLOT_SIZE)), deaths=8, rupees=250, healthCapacity=64,
            health=64, playerName=[10, 11, 12, 13, 62, 62, 62, 62])), "us")
        srm = n64._srm("sram")["from_raw"](chip)
        file1 = soh_file(1, 500)
        out = convert.convert("retroarch-n64:sram|oot.us:2", srm, "soh:json", None, file1)
        doc = json.loads(out)
        base = doc["sections"]["base"]["data"]
        self.assertEqual((base["deaths"], base["rupees"]), (8, 250))
        self.assertEqual(doc["sections"]["sohStats"]["data"]["playTimer"], 0)   # not file 1's
        self.assertFalse(base["isMasterQuest"])
        self.assertEqual(base["dogParams"], 0)

    def test_2ship_file2_from_retroarch_slot2(self):
        srm = n64._srm("flash")["from_raw"](mm_flash_with_slot2(321))
        out = convert.convert("retroarch-n64:flash|mm:2", srm, "2ship:json", None, ship_file(5))
        save = json.loads(out)["newCycleSave"]["save"]
        self.assertEqual(save["saveInfo"]["playerData"]["rupees"], 321)
        self.assertEqual(save["shipSaveInfo"]["pauseSaveEntrance"], -1)        # 2 Ship's "none"
        self.assertEqual(save["shipSaveInfo"]["dpadEquips"]["dpadItems"][0], [255, 255, 255, 255])

    def test_an_empty_slot_makes_no_file(self):
        srm = n64._srm("flash")["from_raw"](mm_flash_with_slot2(321))
        self.assertTrue(convert.is_blank("retroarch-n64:flash|mm:1", srm))


class Jak(unittest.TestCase):
    def bank(self, game="jak3", count=5):
        data = os.urandom(ps2.BANK_SIZE[game] // 4 * 4)
        hdr = bytearray(ps2.HEADER)
        struct.pack_into("<III", hdr, 0, count, ps2.mc_checksum(data), ps2.MC_MAGIC)
        struct.pack_into("<I", hdr, ps2.HEADER - 4, count)
        return bytes(hdr) + data + bytes(hdr)

    def test_good_bank_and_card_padding(self):
        b = self.bank()
        self.assertEqual(ps2.bank_state(b, "jak3"), "ok")
        card_file = b + bytes(0x1000)
        self.assertEqual(convert.convert("ps2card:jak3", card_file, "opengoal:jak3", None), b)
        self.assertEqual(convert.convert("opengoal:jak3", b, "ps2card:jak3", bytes(len(card_file))), card_file)

    def test_damaged_bank_is_refused(self):
        b = bytearray(self.bank())
        b[0x500] ^= 1
        with self.assertRaises(convert.CannotConvert):
            convert.convert("opengoal:jak3", bytes(b), "ps2card:jak3", bytes(len(b) + 0x1000))

    def test_empty_bank_is_blank(self):
        self.assertTrue(convert.is_blank("ps2card:jak3", bytes(ps2.BANK_SIZE["jak3"] + 0x1800)))

    def test_card_ecc_matches_known_vector(self):
        self.assertEqual(ps2.page_ecc(bytes(128)), bytes([0x77, 0x7F, 0x7F]))


if __name__ == "__main__":
    unittest.main()
