"""Android rules, checked against a fake internal-storage tree shaped like a real handheld."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gamesync import catalog, detect, paths  # noqa: E402
from gamesync.syncthing import normalise_url  # noqa: E402

TREE = {
    "RetroArch/saves/Banjo-Kazooie (U) [!].srm": "",
    "Android/data/com.retroarch.aarch64/files/retroarch.cfg":
        'savefile_directory = "{S}/RetroArch/saves"\n',
    "Android/data/org.citron.citron_emu/files/nand/user/save/0000000000000000/"
    "0A1B2C3D4E5F60718293A4B5C6D7E8F9/0100F2C0115B6000/save.bin": "",
    "Azahar/config/config.ini": "",
    "Azahar/sdmc/Nintendo 3DS/00000000000000000000000000000000/x/title/00040000/0011C400/data/s": "",
    "Azahar/nand/data/x": "",
    "Drastic/system/drastic_bios_arm7.bin": "",
    "Drastic/backup/Pokemon Platinum.dsv": "",
    "dolphin-mmj/GC/USA/Card A/01-GALE-SuperSmashBros.gci": "",
    "dolphin-mmj/Wii/title/00010000/x": "",
    "SOH/shipofharkinian.json": "",
    "SOH/Save/file1.sav": "",
    "Dusk/config.json": "",
    "Dusk/USA/Card A/01-GZ2E-gczelda2.gci": "",
    "Android/data/dev.nxnative.android.peanuts/files/saves/01006A800016E000/save_data/system_data.bin": "",
}

EXPECT = {
    "retroarch": "RetroArch/saves",
    "switch": "Android/data/org.citron.citron_emu/files/nand/user/save/0000000000000000/"
              "0A1B2C3D4E5F60718293A4B5C6D7E8F9",
    "3ds": "Azahar/sdmc/Nintendo 3DS",
    "ds-melonds": "Drastic/backup",
    "gamecube": "dolphin-mmj/GC/USA",
    "wii": "dolphin-mmj/Wii/title",
    "soh": "SOH/Save",
    "dusk": "Dusk/USA/Card A",
    "peanuts": "Android/data/dev.nxnative.android.peanuts/files/saves",
}


class AndroidRules(unittest.TestCase):
    def test_handheld_layout(self):
        with tempfile.TemporaryDirectory() as sd:
            sd = os.path.realpath(sd)          # Windows' short 8.3 temp names resolve to long ones
            for rel, text in TREE.items():
                p = os.path.join(sd, rel)
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write(text.replace("{S}", sd.replace("\\", "/")))
            with mock.patch.object(paths, "os_name", return_value="android"), \
                    mock.patch.dict(os.environ, {"EXTERNAL_STORAGE": sd}):
                entries, _families = catalog.load_builtin()
                by_id = {e["id"]: catalog.normalise(e) for e in entries}
                self.assertTrue(catalog.catalog_dir().startswith(paths.expand(sd)))
                for eid, rel in EXPECT.items():
                    r = detect.detect_entry(by_id[eid], None, osn="android")
                    self.assertEqual(r["state"], "found", eid)
                    self.assertEqual(os.path.normcase(os.path.normpath(r["path"])),
                                     os.path.normcase(os.path.normpath(os.path.join(sd, rel))), eid)
                # Nothing installed for these, so nothing is created.
                for eid in ("psp", "ps2", "ps1-duckstation", "gamecube-eur"):
                    self.assertEqual(detect.detect_entry(by_id[eid], None, osn="android")["state"],
                                     "absent", eid)


# Someone else's handheld: other forks, their own folder names, things one level down.
OTHER_TREE = {
    "Android/data/com.retroarch/files/retroarch.cfg": 'savefile_directory = "{S}/Emu/RA/saves"\n',
    "Emu/RA/saves/Tetris.srm": "",
    "Android/data/dev.eden.eden_emulator/files/nand/user/save/0000000000000000/"
    "AAAABBBBCCCCDDDDEEEEFFFF00001111/0100000000010000/a": "",
    "Emulation/citra/sdmc/Nintendo 3DS/x/y/title/00040000/00055D00/data/s": "",
    "Android/data/org.dolphinemu.mmjr2/files/Config/Dolphin.ini": "",
    "Android/data/org.dolphinemu.mmjr2/files/GC/USA/Card A/01-GZLE-gczelda.gci": "",
    "Emulation/PPSSPP/PSP/SAVEDATA/ULUS10041/PARAM.SFO": "",
    "Games/OOT/shipofharkinian.json": "",
    "Games/OOT/Save/file1.sav": "",
    "Random/USA/Card A/not-a-save.txt": "",            # no Dolphin.ini / Dusk config nearby
}
OTHER_EXPECT = {
    "retroarch": "Emu/RA/saves",
    "switch": "Android/data/dev.eden.eden_emulator/files/nand/user/save/0000000000000000/"
              "AAAABBBBCCCCDDDDEEEEFFFF00001111",
    "3ds": "Emulation/citra/sdmc/Nintendo 3DS",
    "gamecube": "Android/data/org.dolphinemu.mmjr2/files/GC/USA",
    "psp": "Emulation/PPSSPP/PSP/SAVEDATA",
    "soh": "Games/OOT/Save",
}


class AndroidOtherLayouts(unittest.TestCase):
    def test_found_by_shape(self):
        with tempfile.TemporaryDirectory() as sd:
            sd = os.path.realpath(sd)          # Windows' short 8.3 temp names resolve to long ones
            for rel, text in OTHER_TREE.items():
                p = os.path.join(sd, rel)
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write(text.replace("{S}", sd.replace("\\", "/")))
            with mock.patch.object(paths, "os_name", return_value="android"), \
                    mock.patch.dict(os.environ, {"EXTERNAL_STORAGE": sd}):
                entries, _families = catalog.load_builtin()
                by_id = {e["id"]: catalog.normalise(e) for e in entries}
                for eid, rel in OTHER_EXPECT.items():
                    r = detect.detect_entry(by_id[eid], None, osn="android")
                    self.assertEqual(r["state"], "found", eid)
                    self.assertEqual(os.path.normcase(os.path.normpath(r["path"])),
                                     os.path.normcase(os.path.normpath(os.path.join(sd, rel))), eid)
                for eid in ("dusk", "wii", "ds-melonds"):
                    self.assertEqual(detect.detect_entry(by_id[eid], None, osn="android")["state"],
                                     "absent", eid)


class SamePlace(unittest.TestCase):
    def test_spellings_and_nesting(self):
        with tempfile.TemporaryDirectory() as d:
            real = os.path.join(d, "emulated", "0")
            os.makedirs(os.path.join(real, "RetroArch", "saves", "PSP", "SAVEDATA"))
            self.assertTrue(paths.same_path(real, real + os.sep))
            self.assertTrue(paths.inside(os.path.join(real, "RetroArch", "saves", "PSP", "SAVEDATA"),
                                         os.path.join(real, "RetroArch", "saves")))
            self.assertFalse(paths.inside(os.path.join(real, "RetroArch", "saves"),
                                          os.path.join(real, "RetroArch", "saves")))
            self.assertFalse(paths.inside(os.path.join(real, "RetroArch", "saves2"),
                                          os.path.join(real, "RetroArch", "saves")))
            link = os.path.join(d, "sdcard")
            try:
                os.symlink(real, link, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks not allowed here")
            self.assertTrue(paths.same_path(os.path.join(link, "RetroArch", "saves"),
                                            os.path.join(real, "RetroArch", "saves")))


class Urls(unittest.TestCase):
    def test_missing_scheme_and_port(self):
        self.assertEqual(normalise_url("127.0.0.1"), "https://127.0.0.1:8384")
        self.assertEqual(normalise_url("http://192.168.1.20:8384/"), "http://192.168.1.20:8384")
        self.assertEqual(normalise_url("nas.local"), "https://nas.local:8384")


if __name__ == "__main__":
    unittest.main()
