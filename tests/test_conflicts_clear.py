"""Clearing the conflict list: merged settings copies go, archived game saves stay."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gamesync import conflicts  # noqa: E402


class Clear(unittest.TestCase):
    def test_merged_settings_are_deleted_and_game_saves_kept(self):
        root = tempfile.mkdtemp(prefix="sf-conf-")
        outside = tempfile.mkdtemp(prefix="sf-outside-")

        def put(p, data=b"x"):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(data)
            return p
        merged = put(os.path.join(root, "_catalog", "20261215-050000", "site.json.old"))
        save = put(os.path.join(root, "retroarch", "20261215-050000", "mario.srm.old"))
        elsewhere = put(os.path.join(outside, "site.json"))
        hist = [{"entry": "_catalog", "file": "site.json", "kept": "both copies, merged", "archived": merged, "time": 1},
                {"entry": "retroarch", "file": "mario.srm", "kept": "the newer copy", "archived": save, "time": 2},
                {"entry": "_catalog", "file": "site.json", "kept": "both copies, merged", "archived": elsewhere, "time": 3}]
        with open(os.path.join(root, "history.json"), "w", encoding="utf-8") as f:
            json.dump(hist, f)
        with mock.patch.object(conflicts, "archive_root", return_value=root):
            self.assertEqual(conflicts.clear(), (3, 1))
            self.assertEqual(conflicts.load_history(), [])
        self.assertFalse(os.path.exists(merged))
        self.assertFalse(os.path.exists(os.path.join(root, "_catalog")))   # emptied folders removed
        self.assertTrue(os.path.exists(save))                              # a game save is never deleted
        self.assertTrue(os.path.exists(elsewhere))                         # nothing outside the archive


if __name__ == "__main__":
    unittest.main()
