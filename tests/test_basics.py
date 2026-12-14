"""Offline tests: run with  python -m unittest discover -s tests -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gamesync import catalog, detect, engine, paths  # noqa: E402


class IgnoreRules(unittest.TestCase):
    def test_allow_list(self):
        ign = engine.ignore_matcher(["!/default.sav", "*"])
        self.assertFalse(ign("default.sav"))
        self.assertTrue(ign("game.o2r"))
        self.assertTrue(ign("logs/x.log"))

    def test_names_at_any_depth(self):
        ign = engine.ignore_matcher(["config.json", "*.db", "texture_dumps"])
        self.assertTrue(ign("config.json"))
        self.assertTrue(ign("a/b/c.db"))
        self.assertTrue(ign("texture_dumps/x.png"))
        self.assertFalse(ign("USA/Card A/01-GZ2E-gczelda2.gci"))


class Catalog(unittest.TestCase):
    def test_builtin_entries_are_valid(self):
        entries, families = catalog.load_builtin()
        self.assertTrue(families)
        ids = set()
        for e in entries:
            e = catalog.normalise(dict(e))
            self.assertFalse(catalog.validate(e), e.get("id"))
            self.assertNotIn(e["id"], ids)
            ids.add(e["id"])
        self.assertGreater(len(ids), 20)

    def test_tokens_expand(self):
        # Tokens for another OS expand to None (the rule does not apply there).
        for tok in ("%APPDATA%", "%LOCALAPPDATA%", "%DOCUMENTS%", "%XDG_DATA%", "%SDCARD%"):
            out = paths.expand(tok + "/x")
            self.assertTrue(out is None or "%" not in out, tok)


class MixedLayout(unittest.TestCase):
    def test_detects_nested_copy(self):
        class Srv:
            def browse(self, fid, levels=1):
                return {"USA", "USA/Card A", "texture_dumps"}

        class Ctx:
            server = Srv()
        self.assertEqual(engine._mixed_layout(Ctx(), "x", r"C:\x\Dusk\USA\Card A"), "USA/Card A")
        self.assertIsNone(engine._mixed_layout(Ctx(), "x", r"C:\x\Other\Saves"))


class Time(unittest.TestCase):
    def test_utc_text(self):
        self.assertEqual(paths.utc_iso(0), "1970-01-01 00:00:00 UTC")


if __name__ == "__main__":
    unittest.main()


class CatalogMerge(unittest.TestCase):
    def test_both_devices_additions_survive(self):
        from gamesync import conflicts
        pc = {"links": [{"id": "auto-triforce", "t": 1}], "x": {"retroarch": {"folder_id": "a"}}}
        thor = {"links": [{"id": "auto-peanuts", "t": 2}], "x": {"dusk": {"folder_id": "b"}}}
        m = conflicts.merge(thor, pc)
        self.assertEqual({l["id"] for l in m["links"]}, {"auto-triforce", "auto-peanuts"})
        self.assertEqual(set(m["x"]), {"retroarch", "dusk"})
        self.assertEqual(conflicts.merge({"v": 2}, {"v": 1})["v"], 2)
