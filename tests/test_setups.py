"""All-in-one setups (Batocera, RetroBat, RetroDECK, EmuDeck), Android's private folders, and one
real folder reached two ways. Temporary folders only."""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gamesync import detect, paths  # noqa: E402


def touch(p):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as fh:
        fh.write(b"x")


class NoIndex:
    markers = {}

    def find(self, names):
        return []


class Setups(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gamesync-setups-")
        self._roots, self._os = dict(detect.DISTRO_ROOTS), paths.os_name
        osn = self._os()
        self.osn = "windows" if osn == "windows" else "linux"
        detect.DISTRO_ROOTS[self.osn] = [os.path.join(self.tmp, "userdata", "saves")]

    def tearDown(self):
        detect.DISTRO_ROOTS.clear()
        detect.DISTRO_ROOTS.update(self._roots)
        paths.os_name = self._os
        os.environ.pop("GAMESYNC_DATA", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def entry(self, rule):
        return {"id": "x", "name": "X", "platforms": {self.osn: [rule]}}

    def test_a_memory_card_folder_is_found_by_its_shape_inside_a_setup(self):
        card = os.path.join(self.tmp, "userdata", "saves", "ps2", "pcsx2", "memcards")
        touch(os.path.join(card, "Mcd001.ps2"))
        touch(os.path.join(self.tmp, "userdata", "saves", "ps2", "other", "memcards", "readme.txt"))
        d = detect.detect_entry(self.entry({"find": "memcards", "near": ["Mcd001.ps2"]}), NoIndex(), self.osn)
        self.assertEqual(d["state"], "found")
        self.assertEqual(os.path.normcase(d["path"]), os.path.normcase(os.path.normpath(card)))

    def test_switch_saves_are_found_under_any_emulator_folder_name(self):
        tid = os.path.join(self.tmp, "userdata", "saves", "switch", "whatever-fork", "nand", "user", "save",
                           "0000000000000000", "A" * 32)
        touch(os.path.join(tid, "0100000000010000", "save.bin"))
        d = detect.detect_entry(self.entry({"find": "nand/user/save/0000000000000000/*"}), NoIndex(), self.osn)
        self.assertEqual(os.path.normcase(d["path"]), os.path.normcase(os.path.normpath(tid)))

    @unittest.skipIf(sys.platform == "win32", "symlinks need extra rights on Windows")
    def test_a_linked_save_folder_is_synced_at_its_real_path(self):
        real = os.path.join(self.tmp, "real", "saves")
        touch(os.path.join(real, "game.srm"))
        link = os.path.join(self.tmp, "Emulation", "saves", "retroarch")
        os.makedirs(os.path.dirname(link))
        os.symlink(real, link)
        d = detect.detect_entry(self.entry({"path": link}), NoIndex(), self.osn)
        self.assertEqual(os.path.realpath(d["path"]), os.path.realpath(real))
        self.assertFalse(os.path.islink(d["path"]))


class AndroidLocked(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gamesync-locked-")
        os.environ["GAMESYNC_DATA"] = self.tmp
        self._exp = paths.expand

    def tearDown(self):
        paths.expand = self._exp
        os.environ.pop("GAMESYNC_DATA", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_an_installed_app_with_unreadable_private_saves_is_reported_as_locked(self):
        sd = os.path.join(self.tmp, "sdcard")
        os.makedirs(os.path.join(sd, "Android", "data"))          # the app's folder can't be opened
        paths.expand = lambda t: t.replace("%SDCARD%", sd) if t else t
        with open(os.path.join(self.tmp, "android_packages.txt"), "w") as fh:
            fh.write("org.emu.app\n")
        e = {"id": "emu", "name": "Emu", "platforms": {"android": [
            {"path": "%SDCARD%/Android/data/org.emu.app/files/saves"}]}}
        d = detect.detect_entry(e, NoIndex(), "android")
        self.assertEqual((d["state"], d.get("locked")), ("absent", "org.emu.app"))

    def test_an_app_that_is_not_installed_is_simply_absent(self):
        sd = os.path.join(self.tmp, "sdcard")
        os.makedirs(sd)
        paths.expand = lambda t: t.replace("%SDCARD%", sd) if t else t
        e = {"id": "emu", "name": "Emu", "platforms": {"android": [
            {"path": "%SDCARD%/Android/data/org.emu.app/files/saves"}]}}
        d = detect.detect_entry(e, NoIndex(), "android")
        self.assertEqual(d["state"], "absent")
        self.assertIsNone(d.get("locked"))


if __name__ == "__main__":
    unittest.main()
