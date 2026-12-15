"""Offline tests: run with  python -m unittest discover -s tests -v"""
import json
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


class DataFolderMove(unittest.TestCase):
    """The data folder made under the app's earlier name moves to the new one, paths inside follow."""
    def test_old_folder_moves_and_recorded_paths_follow(self):
        import tempfile
        from gamesync import paths
        base = tempfile.mkdtemp(prefix="saveferry-move-")
        old = os.path.join(base, paths.OLD_APP_NAME)
        os.makedirs(os.path.join(old, "syncthing")); os.makedirs(os.path.join(old, "conflicts"))
        cat_old = os.path.join(old, "catalog")
        with open(os.path.join(old, "syncthing", "config.xml"), "w", encoding="utf-8") as f:
            f.write(f'<folder id="cat" path="{cat_old}"></folder>')
        with open(os.path.join(old, "conflicts", "history.json"), "w", encoding="utf-8") as f:
            json.dump([{"archived": os.path.join(cat_old, "x")}], f)
        new = paths._migrated(base)
        self.assertEqual(new, os.path.join(base, paths.APP_NAME))
        self.assertFalse(os.path.exists(old))
        cat_new = os.path.join(new, "catalog")
        with open(os.path.join(new, "syncthing", "config.xml"), encoding="utf-8") as f:
            self.assertIn(f'path="{cat_new}"', f.read())
        with open(os.path.join(new, "conflicts", "history.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)[0]["archived"], os.path.join(cat_new, "x"))
        self.assertEqual(paths._migrated(base), new)          # nothing left to move

    def test_new_folder_wins_when_both_exist(self):
        import tempfile
        from gamesync import paths
        base = tempfile.mkdtemp(prefix="saveferry-move-")
        os.makedirs(os.path.join(base, paths.OLD_APP_NAME)); os.makedirs(os.path.join(base, paths.APP_NAME))
        self.assertEqual(paths._migrated(base), os.path.join(base, paths.APP_NAME))
        self.assertTrue(os.path.isdir(os.path.join(base, paths.OLD_APP_NAME)))


class SharedFolderMove(unittest.TestCase):
    def test_android_catalog_moves_and_syncthing_follows(self):
        import tempfile
        from unittest import mock
        from gamesync import paths
        sd, data = tempfile.mkdtemp(prefix="saveferry-sd-"), tempfile.mkdtemp(prefix="saveferry-data-")
        os.makedirs(os.path.join(sd, "GameSync", "catalog"))
        os.makedirs(os.path.join(data, "syncthing"))
        cfg = os.path.join(data, "syncthing", "config.xml")
        with open(cfg, "w", encoding="utf-8") as f:
            f.write('<folder path="/storage/emulated/0/GameSync/catalog"></folder><folder path="/x/GameSyncX"></folder>')
        with mock.patch.object(paths, "_tokens", return_value={"%SDCARD%": sd}):
            self.assertTrue(paths.move_shared_folder(data))
            self.assertFalse(paths.move_shared_folder(data))
        self.assertTrue(os.path.isdir(os.path.join(sd, "SaveFerry", "catalog")))
        with open(cfg, encoding="utf-8") as f:
            self.assertEqual(f.read(), '<folder path="/storage/emulated/0/SaveFerry/catalog"></folder><folder path="/x/GameSyncX"></folder>')


class FolderHealth(unittest.TestCase):
    def test_a_file_changed_while_read_is_not_a_problem(self):
        class ST:
            def __init__(self, errs):
                self.errs = errs

            def db_status(self, fid):
                return {"state": "idle"}

            def _req(self, method, path, params=None):
                return {"errors": self.errs}
        quiet = engine.folder_health(ST([{"path": "site.json", "error": "hashing: file changed during hashing"}]), "f")
        self.assertIsNone(quiet["problem"])
        real = engine.folder_health(ST([{"path": "a.sav", "error": "permission denied"}]), "f")
        self.assertEqual(real["problem"], "1 file(s) could not be synced")
