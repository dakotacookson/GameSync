"""Hub mode: this machine is the always-on home for every device's saves, in place of a NAS
running its own Syncthing.

* Its built-in Syncthing keeps the save folders under the hub's storage folder. Like on every
  device, it listens on 127.0.0.1 only.
* The hub's GameSync opens one port on the home network (JOIN_PORT, HTTPS with the built-in
  Syncthing's certificate):
    /hub/info          what this hub is
    /hub/join          a device asks to join; it waits in the queue
    /hub/join/<id>     the device asks whether it was approved (with its own secret)
    /hub/queue ...     approved devices see and approve the queue (any approved device can)
    /rest/...          approved devices reach the Syncthing API through here
  Every approved device gets its own key. The hub swaps it for the real API key, which never
  leaves the hub, so one device can be removed without touching the others.
* Devices find the hub with a broadcast on the home network (DISCOVERY_PORT): no address to type.
* Joining needs approval: in `gamesync hub` on the hub, in the app on any device that already
  joined, or for everyone for a few minutes ("open"), for setting up several devices at once.
"""
import hashlib
import http.server
import json
import os
import secrets
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import bundled, paths

DISCOVERY_PORT = 21089
JOIN_PORT = 8766
ASK = b"GAMESYNC-HUB?"
APPROVED_KEY_KEPT_S = 3600            # the new device must collect its key within an hour
BLOCKED = ("/rest/system/shutdown", "/rest/system/restart", "/rest/system/upgrade",
           "/rest/system/reset", "/rest/config/gui", "/rest/system/config")

_lock = threading.RLock()
_started = False


def _now():
    return time.time()


def _hash(x):
    return hashlib.sha256(x.encode()).hexdigest()


# --------------------------------------------------------------------------- the hub's own record

def _path():
    return os.path.join(paths.data_dir(), "hub.json")


def load():
    with _lock:
        try:
            with open(_path(), encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            d = {}
        if not d.get("hub_id"):
            d["hub_id"] = secrets.token_hex(8)        # made once; devices know the hub by it
            _save(d)
        d.setdefault("queue", [])
        d.setdefault("members", [])
        d.setdefault("open_until", 0)
        return d


def _save(d):
    with _lock:
        os.makedirs(paths.data_dir(), exist_ok=True)
        tmp = _path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=1)
        os.replace(tmp, _path())


def _prune(d):
    now = _now()
    keep = []
    for q in d["queue"]:
        if q["status"] == "pending" and now - q["time"] > 7 * 86400:
            continue                                    # nobody answered in a week
        if q["status"] != "pending" and now - q.get("answered", now) > APPROVED_KEY_KEPT_S:
            continue                                    # answered; its key (if any) is gone too
        keep.append(q)
    d["queue"] = keep[-50:]


def request_join(name, device_id, secret, ip):
    """A device asks to join. Asking again with the same secret returns the same request."""
    if not secret or len(secret) < 16:
        raise ValueError("a join request needs a secret")
    with _lock:
        d = load()
        _prune(d)
        for q in d["queue"]:
            if q["secret"] == _hash(secret):
                return q
        q = {"id": secrets.token_hex(4), "name": str(name or "device")[:60],
             "device_id": str(device_id or "")[:63], "ip": ip, "time": _now(),
             "status": "pending", "secret": _hash(secret)}
        d["queue"].append(q)
        if _now() < d["open_until"]:
            _approve(d, q, "open joining")
        _save(d)
        return q


def _approve(d, q, by):
    key = secrets.token_urlsafe(32)
    q.update(status="approved", answered=_now(), key=key, by=by)
    d["members"] = [m for m in d["members"] if m["id"] != q["id"]]
    d["members"].append({"id": q["id"], "name": q["name"], "device_id": q["device_id"],
                         "key": _hash(key), "joined": _now(), "approved_by": by, "ip": q["ip"]})


def approve(rid, by="the hub"):
    with _lock:
        d = load()
        q = next((q for q in d["queue"] if q["id"] == rid and q["status"] == "pending"), None)
        if not q:
            raise ValueError(f"no waiting request {rid}")
        _approve(d, q, by)
        _save(d)
        return q["name"]


def deny(rid, by="the hub"):
    with _lock:
        d = load()
        q = next((q for q in d["queue"] if q["id"] == rid and q["status"] == "pending"), None)
        if not q:
            raise ValueError(f"no waiting request {rid}")
        q.update(status="denied", answered=_now(), by=by)
        _save(d)
        return q["name"]


def remove_member(mid):
    with _lock:
        d = load()
        before = len(d["members"])
        d["members"] = [m for m in d["members"] if m["id"] != mid]
        if len(d["members"]) == before:
            raise ValueError(f"no device {mid}")
        _save(d)


def open_for(minutes):
    """Approve every device that asks during the next few minutes (0 closes it again)."""
    with _lock:
        d = load()
        d["open_until"] = _now() + max(0, min(60, float(minutes))) * 60 if minutes else 0
        for q in d["queue"]:
            if q["status"] == "pending" and d["open_until"]:
                _approve(d, q, "open joining")
        _save(d)
        return d["open_until"]


def status(rid, secret):
    """What a waiting device sees: pending, denied, or approved with its own key."""
    with _lock:
        d = load()
        _prune(d)
        q = next((q for q in d["queue"] if q["id"] == rid and q["secret"] == _hash(secret or "")), None)
        if not q:
            return {"status": "unknown"}
        out = {"status": q["status"]}
        if q["status"] == "approved" and q.get("key"):
            from . import settings as st
            out["key"] = q["key"]
            out["storage_root"] = st.load().get("hub", {}).get("storage_root", "")
        return out


def member_for(key):
    if not key:
        return None
    h = _hash(key)
    return next((m for m in load()["members"] if secrets.compare_digest(m["key"], h)), None)


def public_state():
    d = load()
    _prune(d)
    return {"hub_id": d["hub_id"], "open_until": d["open_until"] if d["open_until"] > _now() else 0,
            "queue": [{k: q[k] for k in ("id", "name", "device_id", "ip", "time")}
                      for q in d["queue"] if q["status"] == "pending"],
            "members": [{k: m.get(k) for k in ("id", "name", "device_id", "ip", "joined", "approved_by")}
                        for m in d["members"]]}


# --------------------------------------------------------------------------- the hub's network side

def info(s):
    try:
        from ._version import VERSION
    except ImportError:
        VERSION = "dev"
    h = s.get("hub", {})
    return {"app": "gamesync-hub", "name": h.get("name") or s.get("device_name") or socket.gethostname(),
            "hub_id": load()["hub_id"], "port": JOIN_PORT, "version": VERSION}


class JoinHandler(http.server.BaseHTTPRequestHandler):
    server_version = "GameSync-hub"

    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_PUT(self):
        self._route("PUT")

    def do_PATCH(self):
        self._route("PATCH")

    def do_DELETE(self):
        self._route("DELETE")

    def _route(self, method):
        from . import settings as st
        u = urllib.parse.urlsplit(self.path)
        try:
            if u.path == "/hub/info":
                return self._send(200, info(st.load()))
            if u.path == "/hub/join" and method == "POST":
                b = json.loads(self._body() or b"{}")
                q = request_join(b.get("name"), b.get("device_id"), b.get("secret"), self.client_address[0])
                self.server.log(f"[hub] {q['name']} ({self.client_address[0]}) asks to join"
                                + (" - approved (open joining)" if q["status"] == "approved" else
                                   f"; approve it with: gamesync hub approve {q['id']}"))
                return self._send(200, {"request": q["id"], "status": q["status"]})
            if u.path.startswith("/hub/join/") and method == "GET":
                return self._send(200, status(u.path.rsplit("/", 1)[1], self.headers.get("X-Join-Secret")))
            m = member_for(self.headers.get("X-API-Key"))
            if not m:
                return self._send(403, {"error": "this device has not been approved by the hub"})
            if u.path == "/hub/queue" and method == "GET":
                return self._send(200, public_state())
            if u.path in ("/hub/approve", "/hub/deny", "/hub/open", "/hub/remove") and method == "POST":
                b = json.loads(self._body() or b"{}")
                if u.path == "/hub/approve":
                    name = approve(b.get("id"), by=m["name"])
                    self.server.log(f"[hub] {m['name']} approved {name}")
                elif u.path == "/hub/deny":
                    name = deny(b.get("id"), by=m["name"])
                    self.server.log(f"[hub] {m['name']} turned down {name}")
                elif u.path == "/hub/open":
                    open_for(b.get("minutes", 10))
                    self.server.log(f"[hub] {m['name']} opened joining for {b.get('minutes', 10)} minutes")
                else:
                    remove_member(b.get("id"))
                    self.server.log(f"[hub] {m['name']} removed a device")
                return self._send(200, public_state())
            if u.path.startswith("/rest/"):
                return self._proxy(method, u)
            return self._send(404, {"error": "not found"})
        except ValueError as ex:
            return self._send(400, {"error": str(ex)})
        except (BrokenPipeError, ConnectionResetError):
            return

    def _proxy(self, method, u):
        # Never: stopping the hub, or reading its whole config (which holds the real API key).
        if any(u.path.startswith(p) for p in BLOCKED) or u.path.rstrip("/") == "/rest/config":
            return self._send(403, {"error": "not allowed through the hub"})
        b, _ = bundled.credentials()
        url = f"http://127.0.0.1:{b['port']}{u.path}" + (f"?{u.query}" if u.query else "")
        body = self._body() if method in ("POST", "PUT", "PATCH") else None
        req = urllib.request.Request(url, data=body, method=method,
                                     headers={"X-API-Key": b["api_key"],
                                              "Content-Type": self.headers.get("Content-Type") or "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=150) as r:
                return self._send(r.status, r.read(), r.headers.get("Content-Type") or "application/json")
        except urllib.error.HTTPError as e:
            return self._send(e.code, e.read(), e.headers.get("Content-Type") or "text/plain")
        except OSError as e:
            return self._send(502, {"error": f"the hub's Syncthing is not answering: {e}"})


def _tls():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(os.path.join(bundled.home(), "https-cert.pem"),
                        os.path.join(bundled.home(), "https-key.pem"))
    return ctx


def _answer_broadcasts(get_info, log):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("", DISCOVERY_PORT))
    while True:
        try:
            data, addr = sock.recvfrom(256)
            if data.startswith(ASK):
                sock.sendto(json.dumps(get_info()).encode(), addr)
        except OSError:
            time.sleep(1)


def serve(log):
    """Start the hub's network side (once). The built-in Syncthing must have run once already,
    for its certificate."""
    global _started
    from . import settings as st
    with _lock:
        if _started:
            return
        srv = http.server.ThreadingHTTPServer(("0.0.0.0", JOIN_PORT), JoinHandler)
        srv.daemon_threads = True
        srv.log = log
        srv.socket = _tls().wrap_socket(srv.socket, server_side=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        threading.Thread(target=_answer_broadcasts, args=(lambda: info(st.load()), log), daemon=True).start()
        _started = True
        log(f"[hub] This machine is the hub: devices on the home network can find it and ask to "
            f"join (port {JOIN_PORT})")


# --------------------------------------------------------------------------- the device side

def _client_ctx():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False                         # the hub uses Syncthing's own certificate
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _local_broadcasts():
    out = {"255.255.255.255"}
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not ip.startswith("127."):
                out.add(ip.rsplit(".", 1)[0] + ".255")
    except OSError:
        pass
    try:                                               # the address used for the home network
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            if not ip.startswith("127."):
                out.add(ip.rsplit(".", 1)[0] + ".255")
    except OSError:
        pass
    return out


def _home_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return ""


def find_hubs(timeout=2.0):
    """GameSync hubs on the home network: [{name, hub_id, host, port, version}]. A hub heard
    through several network adapters is listed once, at the address on this device's own home
    network."""
    found = {}
    mine = _home_ip().rsplit(".", 1)[0] + "."
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.3)
    try:
        for addr in _local_broadcasts():
            try:
                sock.sendto(ASK, (addr, DISCOVERY_PORT))
            except OSError:
                pass
        end = time.time() + timeout
        while time.time() < end:
            try:
                data, (ip, _port) = sock.recvfrom(2048)
                d = json.loads(data)
                if d.get("app") == "gamesync-hub" and (d["hub_id"] not in found or ip.startswith(mine)):
                    found[d["hub_id"]] = dict(d, host=ip)
            except (socket.timeout, ValueError, KeyError):
                continue
    finally:
        sock.close()
    return sorted(found.values(), key=lambda h: h["name"])


def _call(host, port, path, body=None, headers=None, timeout=10):
    req = urllib.request.Request(f"https://{host}:{port}{path}", method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers=dict({"Content-Type": "application/json"}, **(headers or {})))
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_client_ctx()) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error")
        except ValueError:
            msg = None
        raise ValueError(msg or f"the hub answered {e.code}")


def _join_path():
    return os.path.join(paths.data_dir(), "hub-join.json")


def join_state():
    try:
        with open(_join_path(), encoding="utf-8") as fh:
            d = json.load(fh)
        d.pop("secret", None)
        return d
    except (OSError, ValueError):
        return None


def start_join(host, port, name, device_id):
    """Ask a hub to let this device join. The answer is collected by poll_join()."""
    port = int(port or JOIN_PORT)
    hi = _call(host, port, "/hub/info")
    if hi.get("app") != "gamesync-hub":
        raise ValueError(f"{host} is not a GameSync hub")
    secret = secrets.token_urlsafe(24)
    r = _call(host, port, "/hub/join", {"name": name, "device_id": device_id, "secret": secret})
    d = {"host": host, "port": port, "hub_id": hi["hub_id"], "hub_name": hi["name"],
         "request": r["request"], "secret": secret, "status": r["status"], "time": time.time()}
    with open(_join_path(), "w", encoding="utf-8") as fh:
        json.dump(d, fh)
    return join_state()


def cancel_join():
    try:
        os.remove(_join_path())
    except OSError:
        pass


def poll_join(log=lambda m: None):
    """Check a waiting join. When approved, this device's server becomes the hub. Returns the
    status, or None when nothing is waiting."""
    from . import settings as st
    try:
        with open(_join_path(), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None
    r = _call(d["host"], d["port"], f"/hub/join/{d['request']}", headers={"X-Join-Secret": d["secret"]})
    if r.get("status") == "approved" and r.get("key"):
        storage = r.get("storage_root") or ""
        s = st.load()
        srv = dict(s.get("server") or {})
        srv.update(url=f"https://{d['host']}:{d['port']}", api_key=r["key"], hub=d["hub_id"],
                   hub_name=d["hub_name"])
        if storage:
            srv["storage_root"] = storage
        st.update(server=srv)
        cancel_join()
        log(f"[hub] Joined the hub {d['hub_name']} ({d['host']}); saves now sync through it")
        return "approved"
    if r.get("status") != d.get("status"):
        d["status"] = r.get("status")
        with open(_join_path(), "w", encoding="utf-8") as fh:
            json.dump(d, fh)
        if d["status"] == "denied":
            log(f"[hub] The hub {d['hub_name']} turned down this device")
    return d["status"]


def member_call(s, path, body=None):
    """As an approved device: see or answer the hub's join queue."""
    srv = s.get("server") or {}
    if not srv.get("hub"):
        raise ValueError("this device is not connected to a GameSync hub")
    u = urllib.parse.urlsplit(srv["url"])
    return _call(u.hostname, u.port or JOIN_PORT, path, body, headers={"X-API-Key": srv["api_key"]})


# --------------------------------------------------------------------------- setting up a hub

def docker_storage(container_path="/storage"):
    """Where a Syncthing running in Docker keeps its folders on this machine: the host folder
    mounted at container_path (the server storage root devices used). Lets a new hub take over
    the very same files. Returns (host folder, container name) or (None, None)."""
    import shutil
    import subprocess
    if not shutil.which("docker"):
        return None, None
    try:
        out = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Image}}"],
                             capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None, None
    for line in out.splitlines():
        name, _, image = line.partition("\t")
        if "syncthing" not in image.lower() and "syncthing" not in name.lower():
            continue
        try:
            mounts = json.loads(subprocess.run(["docker", "inspect", "-f", "{{json .Mounts}}", name],
                                               capture_output=True, text=True, timeout=20).stdout or "[]")
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
        for m in mounts or []:
            if m.get("Destination", "").rstrip("/") == container_path.rstrip("/") and m.get("Source"):
                return m["Source"], name
    return None, None


def cli(args):
    """gamesync hub [setup --storage DIR | off | list | approve ID | deny ID | open MIN | remove ID]
    With no command: a terminal screen showing who asks to join, to approve or turn them down."""
    from . import settings as st
    cmd = args.action or "watch"
    if cmd == "setup":
        root = args.storage
        if not root:
            root, name = docker_storage(args.container_path)
            if root:
                print(f"Found the save folders of the Docker Syncthing '{name}': {root}")
        if not root:
            raise SystemExit("Give the folder for the hub's saves: gamesync hub setup --storage /path/to/saves")
        root = os.path.abspath(os.path.expanduser(root))
        if not os.path.isdir(root):
            raise SystemExit(f"{root} is not a folder")
        s = st.load()
        st.update(hub=dict(s.get("hub") or {}, enabled=True, storage_root=root, name=args.name or ""),
                  syncthing_mode="builtin")
        print(f"This machine is now the GameSync hub; saves are kept in {root}.")
        print("Start (or restart) GameSync:  systemctl --user restart gamesync   (or: gamesync run --no-window)")
        print("Then devices on your home network find it by themselves; approve them with: gamesync hub")
        return
    if cmd == "off":
        s = st.load()
        st.update(hub=dict(s.get("hub") or {}, enabled=False))
        print("Hub mode is off. Restart GameSync for it to take effect.")
        return
    if cmd == "watch":
        return _watch()
    if cmd in ("approve", "deny", "remove") and not args.arg:
        raise SystemExit(f"which one? gamesync hub {cmd} ID   (see: gamesync hub list)")
    if cmd == "list":
        body = {"action": "queue"}
    elif cmd == "open":
        body = {"action": "open", "minutes": float(args.arg or 10)}
    else:
        body = {"action": cmd, "id": args.arg}
    print(_render(_local_api(body)))


def _local_api(body):
    from . import settings as st
    port = int(st.load().get("ui_port", 8765))
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/hub", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "X-GameSync": "1"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise SystemExit(json.loads(e.read() or b"{}").get("error") or str(e))
    except OSError:
        raise SystemExit("GameSync is not running on this machine (start it: gamesync run --no-window)")


def _render(st_):
    lines = []
    if st_.get("open_until"):
        lines.append(f"Joining is OPEN until {time.strftime('%H:%M', time.localtime(st_['open_until']))}: "
                     "every device that asks is approved.")
    q = st_.get("queue") or []
    lines.append(f"Waiting to join ({len(q)}):" if q else "Nobody is waiting to join.")
    for r in q:
        lines.append(f"  [{r['id']}] {r['name']}  from {r['ip']}  device {r['device_id'][:7] or '?'}  "
                     f"asked {time.strftime('%H:%M', time.localtime(r['time']))}")
    m = st_.get("members") or []
    lines.append(f"Joined ({len(m)}):")
    for r in m:
        lines.append(f"  [{r['id']}] {r['name']}  from {r.get('ip') or '?'}  approved by {r.get('approved_by')}")
    return "\n".join(lines)


def _watch():
    print("GameSync hub - devices asking to join. Commands: a ID (approve), d ID (turn down), "
          "o MIN (let everyone in for MIN minutes), r ID (remove a device), Enter (refresh), q (quit)")
    while True:
        print("\n" + _render(_local_api({"action": "queue"})))
        try:
            line = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if not line:
            continue
        if line in ("q", "quit", "exit"):
            return
        cmd, _, arg = line.partition(" ")
        action = {"a": "approve", "d": "deny", "o": "open", "r": "remove"}.get(cmd[:1].lower())
        if not action:
            print("a ID, d ID, o MIN, r ID or q")
            continue
        body = {"action": action}
        body["minutes" if action == "open" else "id"] = float(arg or 10) if action == "open" else arg.strip()
        try:
            _local_api(body)
        except SystemExit as ex:
            print(ex)
