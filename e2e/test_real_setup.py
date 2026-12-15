"""End-to-end test on a real SaveFerry setup. Run by maintainers only, never in CI.

It talks to the running SaveFerry apps, so set up every device first. It never edits a real save:
it moves one small probe file through a shared save folder, deletes it again, and checks the rest
read-only (pausing, the same save on every device, linked saves agreeing).

Run it:
    set GAMESYNC_E2E=1
    python -m unittest e2e.test_real_setup -v

It needs e2e.json in SaveFerry's data folder (%APPDATA%\\SaveFerry on Windows). That file stays on
your machine and must never be committed:
    {
      "devices": [
        {"name": "PC", "api": "http://127.0.0.1:8765"},
        {"name": "Handheld", "api": "http://127.0.0.1:18765",
         "adb": ["C:/path/to/adb.exe", "-s", "<device serial>"]}
      ],
      "nas_share": "\\\\<nas>\\<share>"
    }
A device with "adb" is an Android device reached over adb; one without is this computer.
"nas_share" (optional) is the network share holding the server's save folders.
"""
import hashlib
import json
import os
import subprocess
import sys
import time
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gamesync import convert, links, paths  # noqa: E402

CONFIG = os.path.join(paths.data_dir(), "e2e.json")
ENABLED = os.environ.get("GAMESYNC_E2E") == "1" and os.path.exists(CONFIG)
TRAVEL_S = 150               # a sync window opens every minute: two windows and a margin


def _cfg():
    with open(CONFIG, encoding="utf-8-sig") as fh:
        return json.load(fh)


class Device:
    def __init__(self, d):
        self.name, self.api, self.adb = d["name"], d["api"].rstrip("/"), d.get("adb")

    def state(self):
        with urllib.request.urlopen(self.api + "/api/state", timeout=30) as r:
            return json.load(r)

    def entries(self):
        return {e["id"]: e for e in (self.state().get("summary") or {}).get("entries", [])
                if e.get("state") != "absent" and e.get("path")}

    @staticmethod
    def q(path):
        """Quote a path for the Android shell (names like Majora's Mask hold apostrophes)."""
        return "'" + path.replace("'", "'\\''") + "'"

    def _sh(self, cmd):
        r = subprocess.run(self.adb + ["shell", cmd], capture_output=True, text=True, timeout=60)
        return r.stdout

    def write(self, path, text):
        if self.adb:
            self._sh(f"printf '%s' '{text}' > {self.q(path)}")
        else:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)

    def read(self, path):
        if self.adb:
            out = self._sh(f"[ -f {self.q(path)} ] && cat {self.q(path)} || echo __MISSING__")
            return None if out.strip() == "__MISSING__" else out
        try:
            with open(path, encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            return None

    def remove(self, path):
        if self.adb:
            self._sh(f"rm -f {self.q(path)}")
        elif os.path.exists(path):
            os.remove(path)

    def sha(self, path):
        if self.adb:
            out = self._sh(f"sha256sum {self.q(path)} 2>/dev/null").split()
            return out[0] if out else None
        try:
            with open(path, "rb") as fh:
                return hashlib.sha256(fh.read()).hexdigest()
        except OSError:
            return None


def join(base, *parts, android=False):
    return "/".join([base.rstrip("/")] + list(parts)) if android else os.path.join(base, *parts)


def say(msg):
    print(f"  [{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def wait_for(fn, timeout=TRAVEL_S, step=2, what=None):
    start = time.time()
    end = start + timeout
    while time.time() < end:
        v = fn()
        if v:
            if what:
                say(f"{what}: {time.time() - start:.0f}s")
            return v
        time.sleep(step)
    v = fn()
    if what:
        say(f"{what}: {'ok' if v else 'GAVE UP'} after {time.time() - start:.0f}s")
    return v


@unittest.skipUnless(ENABLED, "real-setup test: set GAMESYNC_E2E=1 and create e2e.json")
class RealSetup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = _cfg()
        cls.devices = [Device(d) for d in cfg["devices"]]
        cls.nas = cfg.get("nas_share")
        cls.sweep()                               # probes an interrupted run left behind

    @classmethod
    def tearDownClass(cls):
        cls.sweep()

    @classmethod
    def sweep(cls):
        """Remove every probe file this test ever made, on every device (and the NAS)."""
        for d in cls.devices:
            for e in d.entries().values():
                if e.get("internal"):
                    continue
                if d.adb:
                    d._sh(f"find {d.q(e['path'])} -maxdepth 3 -name 'gamesync-e2e-probe-*' -delete 2>/dev/null")
                else:
                    for root, _dirs, files in os.walk(e["path"]):
                        for f in files:
                            if f.startswith("gamesync-e2e-probe-"):
                                os.remove(os.path.join(root, f))
                if cls.nas and e.get("server_dir") and os.path.isdir(os.path.join(cls.nas, e["server_dir"])):
                    base = os.path.join(cls.nas, e["server_dir"])
                    for f in os.listdir(base):
                        if f.startswith("gamesync-e2e-probe-"):
                            os.remove(os.path.join(base, f))

    def shared_folder(self):
        """A save folder every device has (RetroArch's if possible): (folder id, {device: entry})."""
        per = [{e["folder_id"]: e for e in d.entries().values() if e.get("folder_id")
                and not e.get("internal") and e.get("status") == "ready"} for d in self.devices]
        common = set(per[0]).intersection(*per[1:])
        self.assertTrue(common, "no save folder is ready on every device")
        fid = next((f for f in sorted(common) if per[0][f]["id"] == "retroarch"), sorted(common)[0])
        return fid, [p[fid] for p in per]

    def test_1_every_device_is_up_and_ready(self):
        for d in self.devices:
            s = d.state()
            self.assertFalse(s.get("error"), f"{d.name}: {s.get('error')}")
            bad = [f"{e['id']}={e['status']}" for e in d.entries().values()
                   if e["status"] not in ("ready", "no saves yet")]
            self.assertEqual(bad, [], f"{d.name} has folders that are not ready")

    def test_2_gamesync_drives_every_save_folder(self):
        for d in self.devices:
            s = d.state()
            if not s["settings"].get("gamesync_drives_sync", True):
                continue
            drv = wait_for(lambda: d.state().get("drive", {}).get("folders"), timeout=60)
            self.assertTrue(drv, f"{d.name} does not report driving its folders")
            for fid, f in drv.items():
                if not f["driven"]:
                    continue                      # still joining
                self.assertEqual((f["watcher"], f["rescan_s"]), (False, 0),
                                 f"{d.name}: Syncthing still scans {fid} on its own")
            # Idle devices open a window only for a change or the safety check (sync_check_s).
            check = int(s["settings"].get("sync_check_s", 900))
            last = d.state()["drive"].get("last_window", 0)
            self.assertGreater(last, time.time() - check - 180,
                               f"{d.name}: no sync window within the safety-check interval")

    def test_3_probe_travels_every_way_and_is_removed(self):
        fid, ents = self.shared_folder()
        for src_i, src in enumerate(self.devices):
            name = f"gamesync-e2e-probe-{src.name.lower()}-{int(time.time())}.txt"
            text = f"probe {time.time()}"
            src_path = join(ents[src_i]["path"], name, android=bool(src.adb))
            src.write(src_path, text)
            say(f"wrote probe on {src.name} in {fid}")
            try:
                for i, d in enumerate(self.devices):
                    if d is src:
                        continue
                    p = join(ents[i]["path"], name, android=bool(d.adb))
                    got = wait_for(lambda: d.read(p) == text, what=f"{fid} probe {src.name} -> {d.name}")
                    self.assertTrue(got, f"{fid}: probe from {src.name} never reached {d.name}")
                if self.nas and ents[src_i].get("server_dir"):
                    nas_path = os.path.join(self.nas, ents[src_i]["server_dir"], name)
                    self.assertTrue(wait_for(lambda: os.path.exists(nas_path),
                                             what=f"{fid} probe {src.name} -> NAS"),
                                    f"{fid}: probe from {src.name} never reached the NAS")
            finally:
                src.remove(src_path)
            for i, d in enumerate(self.devices):
                p = join(ents[i]["path"], name, android=bool(d.adb))
                self.assertTrue(wait_for(lambda: d.read(p) is None, what=f"{fid} delete reached {d.name}"),
                                f"{fid}: deleting the probe never reached {d.name}")

    def test_4_same_save_on_every_device(self):
        """Every save file in the shared folder is byte-identical on every device."""
        fid, ents = self.shared_folder()
        here = next((i for i, d in enumerate(self.devices) if not d.adb), None)
        self.assertIsNotNone(here, "needs this computer in the device list")
        base = ents[here]["path"]
        names = []
        for root, dirs, files in os.walk(base):
            dirs[:] = [x for x in dirs if not x.startswith(".st")]
            for f in files:
                if ".sync-conflict-" not in f and not f.startswith((".", "~syncthing~", "gamesync-e2e-")):
                    names.append(os.path.relpath(os.path.join(root, f), base).replace("\\", "/"))
        self.assertTrue(names, f"{fid} has no saves to compare")
        want = {rel: self.devices[here].sha(os.path.join(base, *rel.split("/"))) for rel in names[:40]}

        def differing():
            out = []
            for i, d in enumerate(self.devices):
                if i != here:
                    out += [f"{rel} on {d.name}" for rel, h in want.items()
                            if d.sha(join(ents[i]["path"], *rel.split("/"), android=bool(d.adb))) != h]
            return out
        left = differing()
        if left:                                  # some may still be travelling: one shared wait
            say(f"{len(left)} files differ; waiting for them to arrive")
            wait_for(lambda: not differing(), timeout=TRAVEL_S, step=10, what=f"{fid} saves in step")
            left = differing()
        self.assertEqual(left, [], f"{fid}: saves differ between devices")

    def test_5_linked_saves_agree_on_this_computer(self):
        """Apps sharing a game's save on this computer hold the same save (checked through the
        converters, so a SoH file and a RetroArch .srm count as the same when their slot is)."""
        try:
            with open(os.path.join(paths.data_dir(), "links_auto.json"), encoding="utf-8") as fh:
                auto_links = json.load(fh)["links"]
        except (OSError, ValueError, KeyError):
            self.skipTest("no automatic links on this computer")
        here = next(d for d in self.devices if not d.adb)
        ents = here.entries()
        disagree = []
        for lk in auto_links:
            files = []
            for m in lk["members"]:
                e = ents.get(m["entry"])
                p = e and os.path.join(e["path"], *m["rel"].split("/"))
                if p and os.path.isdir(p):                     # a whole save folder (Switch)
                    tree = {}
                    for root, _d, fs in os.walk(p):
                        for f in fs:
                            with open(os.path.join(root, f), "rb") as fh:
                                tree[os.path.relpath(os.path.join(root, f), p)] = hashlib.sha256(fh.read()).hexdigest()
                    files.append((None, json.dumps(tree, sort_keys=True).encode()))
                elif p and links._exists(p, m):
                    files.append((m.get("format"), links._get(p, m)))   # a card member: its file
            if len(files) < 2:
                continue                          # an app has not made this save yet
            a_fmt, a = files[0]
            for b_fmt, b in files[1:]:
                same = a == b if (a_fmt is None or b_fmt is None) else convert.same_save(a_fmt, a, b_fmt, b)
                if not same:
                    disagree.append(lk["title"])
                    break
        self.assertEqual(disagree, [], "linked apps hold different saves")


if __name__ == "__main__":
    unittest.main()
