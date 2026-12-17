"""Hub mode: the join queue, approval, per-device keys and the pass-through to the hub's
Syncthing. A stand-in Syncthing answers on 127.0.0.1; the hub side runs without TLS here."""
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class FakeSyncthing(http.server.BaseHTTPRequestHandler):
    key = "REAL-KEY"
    seen = []

    def log_message(self, *a):
        pass

    def _go(self):
        FakeSyncthing.seen.append((self.command, self.path, self.headers.get("X-API-Key")))
        ok = self.headers.get("X-API-Key") == self.key
        body = json.dumps({"myID": "HUB1234"} if ok else {"error": "bad key"}).encode()
        self.send_response(200 if ok else 403)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PUT = _go


class Hub(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gamesync-hub-")
        os.environ["GAMESYNC_DATA"] = self.tmp
        from gamesync import bundled, hub
        self.hub, self.bundled = hub, bundled
        self.st = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeSyncthing)
        threading.Thread(target=self.st.serve_forever, daemon=True).start()
        bundled.save_credentials({"port": self.st.server_address[1], "api_key": FakeSyncthing.key,
                                  "gui_user": "u", "gui_password": "p"})
        self.logs = []
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), hub.JoinHandler)
        self.srv.log = self.logs.append
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        FakeSyncthing.seen = []

    def tearDown(self):
        for srv in (self.srv, self.st):
            srv.shutdown()
            srv.server_close()
        os.environ.pop("GAMESYNC_DATA", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, path, body=None, headers=None, method=None):
        req = urllib.request.Request(self.base + path, method=method or ("POST" if body is not None else "GET"),
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers=dict({"Content-Type": "application/json"}, **(headers or {})))
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def ask(self, name="Handheld", secret="s" * 24):
        code, r = self.call("/hub/join", {"name": name, "device_id": "DEV1234", "secret": secret})
        self.assertEqual(code, 200)
        return r["request"]

    def test_a_device_waits_until_approved_then_gets_its_own_key(self):
        rid = self.ask()
        self.assertEqual(self.call(f"/hub/join/{rid}", headers={"X-Join-Secret": "s" * 24})[1],
                         {"status": "pending"})
        self.assertEqual(self.hub.public_state()["queue"][0]["name"], "Handheld")
        self.hub.approve(rid)
        r = self.call(f"/hub/join/{rid}", headers={"X-Join-Secret": "s" * 24})[1]
        self.assertEqual(r["status"], "approved")
        self.assertNotEqual(r["key"], FakeSyncthing.key)       # never the hub's real key
        code, body = self.call("/rest/system/status", headers={"X-API-Key": r["key"]})
        self.assertEqual((code, body["myID"]), (200, "HUB1234"))
        self.assertEqual(FakeSyncthing.seen[-1][2], FakeSyncthing.key)   # swapped on the hub

    def test_someone_else_cannot_collect_the_key(self):
        rid = self.ask()
        self.hub.approve(rid)
        r = self.call(f"/hub/join/{rid}", headers={"X-Join-Secret": "x" * 24})[1]
        self.assertEqual(r, {"status": "unknown"})

    def test_unapproved_and_denied_devices_are_refused(self):
        rid = self.ask()
        self.assertEqual(self.call("/rest/system/status", headers={"X-API-Key": "guess"})[0], 403)
        self.hub.deny(rid)
        self.assertEqual(self.call(f"/hub/join/{rid}", headers={"X-Join-Secret": "s" * 24})[1],
                         {"status": "denied"})
        self.assertEqual(FakeSyncthing.seen, [])               # nothing reached Syncthing

    def test_asking_twice_is_one_request(self):
        self.assertEqual(self.ask(), self.ask())
        self.assertEqual(len(self.hub.public_state()["queue"]), 1)

    def test_open_joining_approves_everyone_for_a_while(self):
        waiting = self.ask("Phone", "a" * 24)
        self.hub.open_for(10)
        later = self.ask("Laptop", "b" * 24)
        for rid, sec in ((waiting, "a" * 24), (later, "b" * 24)):
            self.assertEqual(self.call(f"/hub/join/{rid}", headers={"X-Join-Secret": sec})[1]["status"], "approved")
        self.hub.open_for(0)
        rid = self.ask("Stranger", "c" * 24)
        self.assertEqual(self.call(f"/hub/join/{rid}", headers={"X-Join-Secret": "c" * 24})[1]["status"], "pending")

    def test_an_approved_device_can_approve_the_next_one(self):
        first = self.ask("PC", "a" * 24)
        self.hub.approve(first)
        key = self.call(f"/hub/join/{first}", headers={"X-Join-Secret": "a" * 24})[1]["key"]
        second = self.ask("Handheld", "b" * 24)
        code, q = self.call("/hub/queue", headers={"X-API-Key": key})
        self.assertEqual([r["name"] for r in q["queue"]], ["Handheld"])
        self.assertNotIn("secret", json.dumps(q))
        self.assertNotIn("key", json.dumps(q["queue"]))
        code, _ = self.call("/hub/approve", {"id": second}, headers={"X-API-Key": key})
        self.assertEqual(code, 200)
        self.assertEqual(self.hub.load()["members"][-1]["approved_by"], "PC")

    def test_removed_device_loses_access(self):
        rid = self.ask()
        self.hub.approve(rid)
        key = self.call(f"/hub/join/{rid}", headers={"X-Join-Secret": "s" * 24})[1]["key"]
        self.hub.remove_member(rid)
        self.assertEqual(self.call("/rest/system/status", headers={"X-API-Key": key})[0], 403)

    def test_devices_cannot_stop_the_hub_or_read_its_key(self):
        rid = self.ask()
        self.hub.approve(rid)
        key = self.call(f"/hub/join/{rid}", headers={"X-Join-Secret": "s" * 24})[1]["key"]
        for method, path in (("POST", "/rest/system/shutdown"), ("POST", "/rest/system/restart"),
                             ("GET", "/rest/config"), ("GET", "/rest/config/gui"),
                             ("GET", "/rest/system/config")):
            self.assertEqual(self.call(path, {} if method == "POST" else None,
                                       headers={"X-API-Key": key}, method=method)[0], 403, path)
        self.assertEqual(FakeSyncthing.seen, [])

    def test_web_page_needs_the_password_and_a_session(self):
        H = {"X-GameSync-Hub": "1"}
        self.assertEqual(self.call("/hub/web/state")[1].get("no_password"), True)
        self.hub.set_password("correct horse")
        self.assertEqual(self.call("/hub/web/state")[0], 401)
        self.assertEqual(self.call("/hub/web/login", {"password": "wrong"}, headers=H)[0], 403)
        self.assertEqual(self.call("/hub/web/login", {"password": "correct horse"})[0], 403)  # no header
        req = urllib.request.Request(self.base + "/hub/web/login", data=json.dumps({"password": "correct horse"}).encode(),
                                     headers=dict(H, **{"Content-Type": "application/json"}), method="POST")
        with urllib.request.urlopen(req, timeout=10) as r:
            cookie = r.headers["Set-Cookie"].split(";")[0]
            self.assertIn("HttpOnly", r.headers["Set-Cookie"])
        rid = self.ask()
        code, st = self.call("/hub/web/state", headers={"Cookie": cookie})
        self.assertEqual((code, st["queue"][0]["name"]), (200, "Handheld"))
        self.assertEqual(self.call("/hub/web/act", {"action": "approve", "id": rid},
                                   headers=dict(H, Cookie=cookie))[0], 200)
        self.assertEqual(self.hub.load()["members"][0]["approved_by"], "the hub web page")
        self.assertNotIn("web_password", json.dumps(st))

    def test_device_side_join_saves_the_hub_as_its_server(self):
        from gamesync import settings
        hub = self.hub
        port = self.srv.server_address[1]
        real_call = hub._call

        def plain(host, p, path, body=None, headers=None, timeout=10, cert=None):   # no TLS in this test
            self.assertEqual(cert, "f" * 64)                         # every call checks the hub's certificate
            req = urllib.request.Request(f"http://{host}:{p}{path}", method="POST" if body is not None else "GET",
                                         data=json.dumps(body).encode() if body is not None else None,
                                         headers=dict({"Content-Type": "application/json"}, **(headers or {})))
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}")
        hub._call = plain
        real_fp = hub.pinning.fingerprint
        hub.pinning.fingerprint = lambda h, p: "f" * 64
        try:
            settings.update(hub={"enabled": False, "storage_root": "/srv/saves", "name": ""})
            j = hub.start_join("127.0.0.1", port, "Handheld", "DEV1234")
            self.assertEqual(j["status"], "pending")
            self.assertNotIn("secret", j)
            self.assertEqual(hub.poll_join(), "pending")
            hub.approve(hub.public_state()["queue"][0]["id"])
            self.assertEqual(hub.poll_join(), "approved")
            srv = settings.load()["server"]
            self.assertEqual(srv["url"], f"https://127.0.0.1:{port}")
            self.assertTrue(srv["hub"] and srv["api_key"] and srv["storage_root"] == "/srv/saves")
            self.assertEqual(srv["hub_cert"], "f" * 64)                # remembered for every later call
            self.assertIsNone(hub.join_state())
        finally:
            hub._call = real_call
            hub.pinning.fingerprint = real_fp


if __name__ == "__main__":
    unittest.main()
