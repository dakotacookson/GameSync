"""The built-in Syncthing: which one is used, credentials, ports, and keeping it running.
A tiny stand-in program answers like Syncthing's API, so this runs anywhere (CI included)."""
import os
import shutil
import socket
import sys
import tempfile
import textwrap
import time
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAKE = textwrap.dedent('''
    import http.server, sys
    port, key = int(sys.argv[1]), sys.argv[2]
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            ok = self.headers.get("X-API-Key") == key
            self.send_response(200 if ok else 403); self.end_headers()
            self.wfile.write(b'{"ping":"pong"}' if ok else b"")
        def log_message(self, *a): pass
    http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
''')


class Bundled(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gamesync-bd-")
        os.environ["GAMESYNC_DATA"] = self.tmp
        from gamesync import bundled
        self.b = bundled
        self.fake = os.path.join(self.tmp, "fake_syncthing.py")
        with open(self.fake, "w") as fh:
            fh.write(FAKE)
        self._cmd, self._gen, self._bin = bundled._command, bundled._generate, bundled.binary
        bundled._command = lambda exe, b: [sys.executable, self.fake, str(b["port"]), b["api_key"]]
        bundled._generate = lambda exe, b: None
        bundled.binary = lambda: self.fake

    def tearDown(self):
        self.b.stop_all()                                    # (the stand-in has no shutdown API)
        self.b._command, self.b._generate, self.b.binary = self._cmd, self._gen, self._bin
        os.environ.pop("GAMESYNC_DATA", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def ping(self, url, key):
        req = urllib.request.Request(url + "/rest/system/ping", headers={"X-API-Key": key})
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status

    def wait_ping(self, url, key, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            try:
                return self.ping(url, key)
            except OSError:
                time.sleep(0.3)
        raise AssertionError("the built-in Syncthing never answered")

    def test_existing_syncthing_is_kept(self):
        self.assertEqual(self.b.resolve_mode({"syncthing_mode": "auto"}, existing_found=True), "existing")
        self.assertEqual(self.b.resolve_mode({"syncthing_mode": "auto"}, existing_found=False), "builtin")
        self.assertEqual(self.b.resolve_mode({"syncthing_mode": "existing"}, False), "existing")
        self.assertEqual(self.b.resolve_mode({"syncthing_mode": "builtin"}, True), "builtin")

    def test_the_choice_is_remembered(self):
        # A separate Syncthing slow to start after a reboot must not make SaveFerry start its own.
        s = {"syncthing_mode": "auto", "syncthing_resolved": "existing"}
        self.assertEqual(self.b.resolve_mode(s, existing_found=False), "existing")

    def test_no_builtin_in_this_build_means_existing(self):
        self.b.binary = lambda: None
        self.assertEqual(self.b.resolve_mode({"syncthing_mode": "auto"}, False), "existing")

    def test_credentials_are_made_once_and_kept_private(self):
        from gamesync import settings
        b1, changed = self.b.credentials()
        self.assertTrue(changed and len(b1["api_key"]) >= 32 and len(b1["gui_password"]) >= 32)
        b2, changed = self.b.credentials()
        self.assertFalse(changed)
        self.assertEqual(b1["api_key"], b2["api_key"])
        self.assertNotIn("builtin", settings.load())       # not in settings.json at all

    def test_two_parts_starting_together_agree_on_the_key(self):
        import threading
        keys = []
        ts = [threading.Thread(target=lambda: keys.append(self.b.credentials()[0]["api_key"]))
              for _ in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(set(keys)), 1)

    def test_syncthing_runs_without_its_web_page(self):
        cmd = self._cmd("syncthing", {"port": 8385, "api_key": "k"})
        d = cmd[cmd.index("--debug-gui-assets-dir") + 1]
        with open(os.path.join(d, "index.html")) as fh:
            self.assertIn("has no web page", fh.read())
        self.assertIn("127.0.0.1:8385", cmd)                 # never on the network
        self.assertIn("--no-upgrade", cmd)
        self.assertEqual("--no-console" in cmd, os.name == "nt")   # Linux/Android reject it

    def test_a_hub_that_plays_games_runs_two_separate_syncthings(self):
        s = {"hub": {"enabled": True, "play_here": True}}
        self.assertIs(self.b.instance_for_hub(s), self.b.HUB_WITH_GAMES)
        self.assertIs(self.b.instance_for_hub({"hub": {"enabled": True}}), self.b.DEVICE)  # identity kept
        u1, k1 = self.b.DEVICE.ensure_running(s)
        u2, k2 = self.b.HUB_WITH_GAMES.ensure_running(s)
        self.assertNotEqual(u1, u2)
        self.assertNotEqual(k1, k2)
        self.assertNotEqual(self.b.DEVICE.home(), self.b.HUB_WITH_GAMES.home())
        self.assertEqual((self.wait_ping(u1, k1), self.wait_ping(u2, k2)), (200, 200))

    def test_a_busy_port_is_skipped(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            taken = busy.getsockname()[1]
            self.assertNotEqual(self.b.free_port(taken), taken)

    def test_starts_answers_and_restarts_after_a_crash(self):
        s, saved = {}, []
        url, key = self.b.ensure_running(s)
        self.assertEqual(self.wait_ping(url, key), 200)
        self.b.DEVICE.proc.kill()                                  # it crashes
        time.sleep(4)                                        # the supervisor waits 2 s, then restarts
        self.assertEqual(self.wait_ping(url, key), 200)
        self.assertEqual(self.b.ensure_running(s), (url, key))   # still the same one

    def test_reuses_one_left_running(self):
        s = {}
        url, key = self.b.ensure_running(s)
        self.wait_ping(url, key)
        left = self.b.DEVICE.proc
        self.b.DEVICE.proc = None                            # SaveFerry restarted; Syncthing did not
        self.assertEqual(self.b.ensure_running(s), (url, key))
        self.assertIsNone(self.b.DEVICE.proc)                      # no second copy started
        left.kill()


if __name__ == "__main__":
    unittest.main()
