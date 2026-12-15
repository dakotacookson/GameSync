"""Hub live stats: the activity list and the snapshot, against a fake Syncthing (no network)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gamesync import hubstats  # noqa: E402

DEV = {"AAAAAAA-X": "Deck", "BBBBBBB-Y": "Phone"}
FOL = {"f1": "RetroArch saves", "f2": "Dolphin GC"}


class Feed(unittest.TestCase):
    def setUp(self):
        hubstats.FEED.clear()

    def ev(self, kind, t, **data):
        return {"type": kind, "time": t, "data": data}

    def test_files_saved_close_together_are_one_line(self):
        for i, name in enumerate(("a.srm", "b.srm", "c.srm")):
            hubstats.record(self.ev("ItemFinished", f"2026-12-14T10:00:0{i}Z", folder="f1", item=f"x/{name}",
                                    action="update"), DEV, FOL)
        self.assertEqual(len(hubstats.FEED), 1)
        e = hubstats.FEED[0]
        self.assertEqual((e["kind"], e["n"], e["folder"], e["item"]), ("saved", 3, "RetroArch saves", "c.srm"))

    def test_syncthing_files_and_far_apart_events_are_kept_apart(self):
        hubstats.record(self.ev("ItemFinished", "2026-12-14T10:00:00Z", folder="f1", item=".stfolder",
                                action="update"), DEV, FOL)
        self.assertEqual(len(hubstats.FEED), 0)
        hubstats.record(self.ev("ItemFinished", "2026-12-14T10:00:00Z", folder="f1", item="a.srm", action="update"), DEV, FOL)
        hubstats.record(self.ev("ItemFinished", "2026-12-14T10:10:00Z", folder="f1", item="b.srm", action="update"), DEV, FOL)
        self.assertEqual(len(hubstats.FEED), 2)

    def test_devices_and_errors_use_names(self):
        hubstats.record(self.ev("DeviceConnected", "2026-12-14T10:00:00Z", id="AAAAAAA-X"), DEV, FOL)
        hubstats.record(self.ev("RemoteIndexUpdated", "2026-12-14T10:00:01Z", device="BBBBBBB-Y", folder="f2"), DEV, FOL)
        hubstats.record(self.ev("ItemFinished", "2026-12-14T10:00:02Z", folder="f2", item="card.raw",
                                action="update", error="permission denied"), DEV, FOL)
        kinds = [(e["kind"], e["device"], e["folder"]) for e in hubstats.FEED]
        self.assertEqual(kinds, [("online", "Deck", ""), ("change", "Phone", "Dolphin GC"), ("error", "", "Dolphin GC")])

    def test_times_in_any_zone_are_the_same_instant(self):
        self.assertEqual(int(hubstats._when("2026-12-14T22:49:01.123456789-05:00")),
                         int(hubstats._when("2026-12-15T03:49:01Z")))
        self.assertIsNone(hubstats._when("0001-01-01T00:00:00Z"))


class FakeST:
    def __init__(self):
        self.calls = 0

    def _req(self, method, path, params=None, **kw):
        self.calls += 1
        return {
            "/rest/config/devices": [{"deviceID": "HUB", "name": "hub"}, {"deviceID": "AAAAAAA-X", "name": "x"},
                                     {"deviceID": "BBBBBBB-Y", "name": "Phone"}],
            "/rest/config/folders": [{"id": "f1", "label": "RetroArch saves"}],
            "/rest/system/status": {"myID": "HUB", "uptime": 3600},
            "/rest/system/connections": {"total": {"inBytesTotal": 500, "outBytesTotal": 100},
                                         "connections": {"AAAAAAA-X": {"connected": True, "address": "tcp://1.2.3.4:22000",
                                                                       "inBytesTotal": 400, "outBytesTotal": 50}}},
            "/rest/stats/device": {"BBBBBBB-Y": {"lastSeen": "2026-12-13T10:00:00Z"}},
            "/rest/db/completion": {"completion": 100 if (params or {}).get("device") == "AAAAAAA-X" else 50,
                                    "needBytes": 0 if (params or {}).get("device") == "AAAAAAA-X" else 2048},
            "/rest/stats/folder": {"f1": {"lastFile": {"filename": "saves/mario.srm", "at": "2026-12-14T09:00:00Z"}}},
            "/rest/db/status": {"globalFiles": 12, "globalBytes": 4096, "state": "idle", "needBytes": 0},
        }.get(path)


class Snapshot(unittest.TestCase):
    def test_devices_folders_and_totals(self):
        fake = FakeST()
        hubstats._snap.update(t=0, v=None)
        members = {"members": [{"device_id": "AAAAAAA-X", "name": "Deck", "joined": 1, "ip": "1.2.3.4"}]}
        with mock.patch.object(hubstats, "_client", return_value=fake), \
                mock.patch("gamesync.hub.load", return_value=members), \
                mock.patch.object(hubstats.st, "load", return_value={"hub": {}}):
            v = hubstats.snapshot()
            calls = fake.calls
            self.assertIs(hubstats.snapshot(), v)              # reused for a few seconds
            self.assertEqual(fake.calls, calls)
        self.assertEqual([d["name"] for d in v["devices"]], ["Deck", "Phone"])   # online first, member name
        deck, phone = v["devices"]
        self.assertTrue(deck["online"] and deck["member"])
        self.assertEqual((phone["completion"], phone["need_bytes"]), (50, 2048))
        self.assertEqual(v["folders"][0]["last_file"], "mario.srm")
        self.assertEqual((v["totals"]["files"], v["totals"]["bytes"], v["totals"]["online"]), (12, 4096, 1))
        self.assertEqual(v["uptime"], 3600)


if __name__ == "__main__":
    unittest.main()


class Export(unittest.TestCase):
    def test_zip_has_every_save_and_no_syncthing_files(self):
        import io
        import tempfile
        import zipfile
        from gamesync import hub
        a, b = tempfile.mkdtemp(prefix="sf-exp-a-"), tempfile.mkdtemp(prefix="sf-exp-b-")
        for root, rel, data in ((a, "saves/mario.srm", b"M" * 512), (a, ".stversions/old.srm", b"old"),
                                (a, ".stfolder/x", b""), (b, "card.raw", b"C" * 64), (b, "~syncthing~tmp.tmp", b"t")):
            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
            with open(os.path.join(root, rel), "wb") as f:
                f.write(data)

        class Out(io.RawIOBase):                     # a socket-like stream: write only, no seek or tell
            def __init__(self):
                self.buf = bytearray()

            def writable(self):
                return True

            def write(self, d):
                self.buf += d
                return len(d)

        out = Out()
        with mock.patch.object(hub, "info", return_value={"name": "Test hub"}), \
                mock.patch("gamesync.settings.load", return_value={}):
            n = hub.export_zip(out, folders=[("RetroArch saves", a), ("Dolphin: GC", b), ("retroarch saves", b)])
        self.assertEqual(n, 3)
        z = zipfile.ZipFile(io.BytesIO(bytes(out.buf)))
        self.assertEqual(sorted(z.namelist()), ["Dolphin_ GC/card.raw", "README.txt", "RetroArch saves/saves/mario.srm",
                                                "retroarch saves (2)/card.raw"])
        self.assertEqual(z.read("RetroArch saves/saves/mario.srm"), b"M" * 512)
        self.assertIsNone(z.testzip())
