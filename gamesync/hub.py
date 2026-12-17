"""Hub mode: this machine is the always-on home for every device's saves, in place of a NAS
running its own Syncthing.

* Its built-in Syncthing keeps the save folders under the hub's storage folder. Like on every
  device, it listens on 127.0.0.1 only.
* The hub's SaveFerry opens one port on the home network (JOIN_PORT, HTTPS with the built-in
  Syncthing's certificate):
    /hub/info          what this hub is
    /hub/join          a device asks to join; it waits in the queue
    /hub/join/<id>     the device asks whether it was approved (with its own secret)
    /hub/queue ...     approved devices see and approve the queue (any approved device can)
    /rest/...          approved devices reach the Syncthing API through here
  Every approved device gets its own key. The hub swaps it for the real API key, which never
  leaves the hub, so one device can be removed without touching the others.
* Devices find the hub with a broadcast on the home network (DISCOVERY_PORT): no address to type.
* Joining needs approval: in `saveferry hub` on the hub, in the app on any device that already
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

from . import bundled, paths, pin as pinning

DISCOVERY_PORT = 21089
JOIN_PORT = 8766
ASK = b"GAMESYNC-HUB?"
APPROVED_KEY_KEPT_S = 3600            # the new device must collect its key within an hour
BLOCKED = ("/rest/system/shutdown", "/rest/system/restart", "/rest/system/upgrade",
           "/rest/system/reset", "/rest/config/gui", "/rest/system/config")

# What an approved device may change on the hub's Syncthing, through the hub. Anything else is
# refused: a device sets up its own save folders (inside the hub's storage, shared only with
# approved devices), its own device entry, ignores and scans - never the hub's other settings.
WRITE_OK = ("/rest/db/scan", "/rest/db/ignores")


def _hub_st():
    from . import settings as st
    from .syncthing import Syncthing
    b, _ = bundled.instance_for_hub(st.load()).credentials()
    return Syncthing(f"http://127.0.0.1:{b['port']}", b["api_key"], name="the hub")


def _inside(path, roots):
    if not isinstance(path, str) or not path or ".." in path.replace("\\", "/").split("/"):
        return False
    p = os.path.normcase(os.path.normpath(path))
    for r in roots:
        r = os.path.normcase(os.path.normpath(r))
        if p == r or p.startswith(r.rstrip("\\/") + os.sep):
            return True
    return False


def check_proxy(method, path, body, member, hst=None, storage_root=None):
    """None when an approved device may make this call through the hub; otherwise the reason it
    may not. May rewrite `body` (a dict or list) in place. Raises nothing."""
    if any(path.startswith(p) for p in BLOCKED) or path.rstrip("/") == "/rest/config" \
            or path.startswith("/rest/debug"):
        return "not allowed through the hub"
    if method == "GET":
        return None
    if method == "POST" and path in WRITE_OK:
        return None
    try:
        hst = hst or _hub_st()
        d = load()
        # The hub, approved devices, and devices the hub already knows (a device can't add others).
        allowed_devices = ({hst.my_id()} | {m.get("device_id") for m in d["members"] if m.get("device_id")}
                           | {x.get("deviceID") for x in hst.devices()})
        if path.startswith("/rest/config/folders"):
            if method == "DELETE":
                return None                          # stops syncing it; its files stay on the hub
            roots = [r for r in [storage_root] if r]
            roots += list({os.path.dirname(os.path.normpath(f.get("path") or "")) for f in hst.folders()
                           if f.get("path")})
            for f in body if isinstance(body, list) else [body]:
                if not isinstance(f, dict):
                    return "a folder must be described as an object"
                if "path" in f and not _inside(f["path"], roots):
                    return "a save folder must be inside the hub's storage folder"
                for dv in f.get("devices") or []:
                    if (dv or {}).get("deviceID") not in allowed_devices:
                        return "a save folder can only be shared with devices approved by the hub"
            return None
        if path.startswith("/rest/config/devices") and method in ("PUT", "PATCH", "POST"):
            own = member.get("device_id")
            for dv in body if isinstance(body, list) else [body]:
                if not isinstance(dv, dict):
                    return "a device must be described as an object"
                did = dv.get("deviceID") or path.rstrip("/").rsplit("/", 1)[-1]
                if own and did != own:
                    return "a device can only describe itself to the hub"
                if not own:
                    _bind_device(member["id"], did)
                dv["introducer"] = False             # never: they would add devices of their own
                dv["autoAcceptFolders"] = False      # never: folders outside the storage folder
            return None
    except Exception as ex:                              # noqa: BLE001 - refused, never passed on
        return f"the hub could not check this request ({ex})"
    return "not allowed through the hub"


def _bind_device(mid, device_id):
    """A device that joined before its Syncthing ID was known: the first ID it describes is its own."""
    with _lock:
        d = load()
        for m in d["members"]:
            if m["id"] == mid and not m.get("device_id"):
                m["device_id"] = device_id
        _save(d)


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


def add_member(name, device_id, ip, by):
    """Add a device without the queue (the hub's own computer). Returns its key."""
    with _lock:
        d = load()
        q = {"id": secrets.token_hex(4), "name": str(name)[:60], "device_id": device_id, "ip": ip,
             "time": _now(), "status": "pending", "secret": _hash(secrets.token_urlsafe(24))}
        d["members"] = [m for m in d["members"] if m.get("device_id") != device_id]
        _approve(d, q, by)
        _save(d)
        return q["key"]


def prune(hst, log):
    """Devices that are no longer members (removed, or never approved) lose the hub's folders
    and are forgotten by its Syncthing. Skipped while a member's Syncthing ID is unknown."""
    from . import cleanup
    members = load()["members"]
    if not members or any(not m.get("device_id") for m in members):
        return []
    return cleanup.prune_devices(hst, {hst.my_id()} | {m["device_id"] for m in members}, log)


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


# --------------------------------------------------------------------------- exporting every save

EXPORT_SKIP = (".stfolder", ".stversions", ".stignore", "~syncthing~", ".syncthing.")


def export_folders():
    """[(label, path)] of every folder the hub keeps, except SaveFerry's own catalog."""
    from . import catalog, syncthing
    from . import settings as st
    b, _ = bundled.instance_for_hub(st.load()).credentials()
    c = syncthing.Syncthing(f"http://127.0.0.1:{b['port']}", b["api_key"], "the hub's Syncthing")
    return [(f.get("label") or f["id"], f["path"]) for f in c._req("GET", "/rest/config/folders") or []
            if f["id"] != catalog.CATALOG_FOLDER_ID]


def export_name():
    return time.strftime("SaveFerry-saves-%Y-%m-%d.zip")


def export_zip(out, folders=None):
    """Every save the hub keeps as one zip, written straight to `out` (a stream; no temporary file,
    so even a large collection needs no spare disk space). One top folder per synced folder.
    Files that vanish or can't be read mid-way are skipped. Returns the number of files."""
    import zipfile
    from . import settings as st
    folders = export_folders() if folders is None else folders
    n, used = 0, set()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, allowZip64=True, strict_timestamps=False) as z:
        for label, root in folders:
            top = "".join(ch if ch.isalnum() or ch in " ._-()&'+,!" else "_" for ch in label).strip(" .") or "folder"
            base, i = top, 2
            while top.lower() in used:
                top, i = f"{base} ({i})", i + 1
            used.add(top.lower())
            for dp, dns, fns in os.walk(root):
                dns[:] = sorted(d for d in dns if not d.startswith(EXPORT_SKIP))
                for fn in sorted(fns):
                    if fn.startswith(EXPORT_SKIP):
                        continue
                    full = os.path.join(dp, fn)
                    arc = top + "/" + os.path.relpath(full, root).replace(os.sep, "/")
                    try:
                        z.write(full, arc)
                        n += 1
                    except (OSError, ValueError):
                        continue
        z.writestr("README.txt", f"Saves exported from the SaveFerry hub {info(st.load())['name']} on "
                                 f"{time.strftime('%Y-%m-%d %H:%M')}.\nOne folder per synced folder; "
                                 f"{n} files.\n")
    return n


# --------------------------------------------------------------------------- the hub's web page
# For a hub without a screen: https://<hub>:8766/ shows who asks to join, to approve them from any
# browser at home. It needs the hub's web password (set with `saveferry hub password`); without one
# the page only says how to set it.

SESSION_S = 12 * 3600
_sessions = {}                                         # token -> expiry
_failures = {}                                         # ip -> [times of failed logins]


def set_password(pw):
    if len(pw or "") < 8:
        raise ValueError("use at least 8 characters")
    salt = secrets.token_hex(16)
    with _lock:
        d = load()
        d["web_password"] = {"salt": salt, "hash": hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(),
                                                                       200_000).hex()}
        _save(d)
    _sessions.clear()                                  # everyone logs in again


def has_password():
    return bool(load().get("web_password"))


def check_password(pw, ip):
    now = _now()
    recent = [t for t in _failures.get(ip, []) if now - t < 600]
    if len(recent) >= 10:
        raise ValueError("too many wrong passwords; try again in 10 minutes")
    wp = load().get("web_password")
    ok = bool(wp) and secrets.compare_digest(
        hashlib.pbkdf2_hmac("sha256", (pw or "").encode(), wp["salt"].encode(), 200_000).hex(), wp["hash"])
    if not ok:
        _failures[ip] = recent + [now]
        time.sleep(1)
        return None
    _failures.pop(ip, None)
    token = secrets.token_urlsafe(32)
    _sessions[token] = now + SESSION_S
    return token


def _session_ok(cookie_header):
    for part in (cookie_header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == "gshub" and _sessions.get(v, 0) > _now():
            return True
    return False


WEB_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SaveFerry hub</title><link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'><defs><linearGradient id='sea' x1='0' y1='0' x2='1' y2='1'><stop offset='0' stop-color='%230b2f48'/><stop offset='1' stop-color='%2313a5b3'/></linearGradient></defs><rect width='24' height='24' rx='5.3' fill='url%28%23sea%29'/><g fill='%23fff'><path d='M3.5 14.5h17l-2.6 4.6-.7.8H6.8l-.7-.8z'/><path d='M11.4 3h1.2v11.5h-1.2z'/><path d='M13.2 4.6 19 13.3h-5.8z'/><path d='M10.8 6.6v6.7H6.2z'/></g><path d='M12.6 3l3 .9-3 .9z' fill='%23f2c46d'/><path d='M3 21.6q.9-1.1 1.8 0t1.8 0 1.8 0 1.8 0 1.8 0 1.8 0 1.8 0 1.8 0 1.8 0 1.8 0' fill='none' stroke='%23fff' stroke-opacity='.75' stroke-width='.95' stroke-linecap='round'/></svg>"><style>
body{font:15px "Segoe UI",system-ui,sans-serif;background:#0a131c;color:#e6eef4;margin:0 auto;padding:28px 24px;max-width:780px;-webkit-font-smoothing:antialiased}
.top{display:flex;gap:14px;align-items:center;margin:0 0 22px;padding-bottom:18px;background:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='40' height='10'%3E%3Cpath d='M0 5q5-4 10 0t10 0 10 0 10 0' fill='none' stroke='%232b4052' stroke-width='1.5'/%3E%3C/svg%3E") repeat-x 0 100%/40px 10px}
.top svg{border-radius:10px;flex:none;box-shadow:0 6px 18px rgba(27,168,181,.3)}
h1{font-size:22px;margin:0}.sub{color:#94a8b9;margin:2px 0 0}h3{font-size:15px;margin:0 0 6px}
.card{background:#13212d;border:1px solid #213345;border-radius:14px;padding:18px;margin:0 0 14px}
.row{display:flex;gap:10px;align-items:center;padding:10px 0;border-bottom:1px solid #213345}.row:last-child{border:0}.grow{flex:1}
.faint{color:#62788b;font-size:13px}button{background:#182836;color:#e6eef4;border:1px solid #2b4052;border-radius:9px;padding:8px 14px;font:inherit;font-weight:600;cursor:pointer}
button:hover{background:#1d2e3d}button.p{background:#1ba8b5;border-color:#1ba8b5;color:#fff}button.p:hover{background:#1696a2}
input{background:#0e1923;color:#e6eef4;border:1px solid #2b4052;border-radius:9px;padding:9px 12px;font:inherit;outline:none}input:focus{border-color:#1ba8b5}
.tiles{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:0 0 14px}.tile{background:#13212d;border:1px solid #213345;border-radius:14px;padding:14px}
.tile b{display:block;font-size:22px}.tile span{color:#94a8b9;font-size:12.5px}.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#62788b;margin-right:7px}.dot.on{background:#35c98a}
.bar{height:4px;border-radius:4px;background:#213345;margin-top:5px;overflow:hidden}.bar i{display:block;height:100%;background:#1ba8b5}
.mono{font-family:Consolas,monospace;font-size:12.5px}.ok{color:#35c98a}.warn{color:#f2a33a}.bad{color:#ff7a8a}
.live{color:#35c98a;font-size:12px;font-weight:700;margin-left:8px}@media(max-width:640px){.tiles{grid-template-columns:repeat(2,1fr)}}
a.btnlink{background:#1ba8b5;color:#fff;border-radius:9px;padding:8px 14px;font-weight:600;text-decoration:none;font-size:14px}a.btnlink:hover{background:#1696a2}
code{background:#0e1923;border-radius:6px;padding:1px 6px}#err{color:#ff7a8a}</style></head><body>
<div class="top"><svg width='40' height='40' xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'><defs><linearGradient id='sea' x1='0' y1='0' x2='1' y2='1'><stop offset='0' stop-color='#0b2f48'/><stop offset='1' stop-color='#13a5b3'/></linearGradient></defs><rect width='24' height='24' rx='5.3' fill='url(#sea)'/><g fill='#fff'><path d='M3.5 14.5h17l-2.6 4.6-.7.8H6.8l-.7-.8z'/><path d='M11.4 3h1.2v11.5h-1.2z'/><path d='M13.2 4.6 19 13.3h-5.8z'/><path d='M10.8 6.6v6.7H6.2z'/></g><path d='M12.6 3l3 .9-3 .9z' fill='#f2c46d'/><path d='M3 21.6q.9-1.1 1.8 0t1.8 0 1.8 0 1.8 0 1.8 0 1.8 0 1.8 0 1.8 0 1.8 0 1.8 0' fill='none' stroke='#fff' stroke-opacity='.75' stroke-width='.95' stroke-linecap='round'/></svg><div><h1>SaveFerry hub <span id="name" class="faint"></span></h1><p class="sub">Devices on your home network ask to come aboard here. Approve the ones you know.</p></div></div>
<div id="login" class="card" style="display:none"><p id="nopw" style="display:none">This hub has no web password yet. On the hub, run <code>saveferry hub password</code>.</p>
<form id="lf"><input type="password" id="pw" placeholder="Hub password" autocomplete="current-password"> <button class="p">Log in</button></form><p id="err"></p></div>
<div id="main" style="display:none"><div class="tiles" id="tiles"></div>
<div class="card"><h3 style="margin-top:0">Devices <span class="live">● live</span></h3><div id="devs"></div></div>
<div class="card"><h3 style="margin-top:0">Live activity</h3><div id="feed" style="max-height:340px;overflow:auto"></div></div>
<div class="card"><div class="row" style="border:0;padding:0 0 6px"><h3 class="grow" style="margin:0">What the hub keeps</h3><a class="btnlink" href="/hub/web/export">Export all saves (.zip)</a></div><div id="folders"></div></div><div class="card"><h3 style="margin-top:0">Waiting to join</h3><div id="queue"></div><div id="open" style="margin-top:10px"></div></div>
<div class="card"><h3 style="margin-top:0">Joined devices</h3><div id="members"></div></div><button onclick="act({action:'logout'})">Log out</button></div>
<script>
const $=s=>document.querySelector(s),esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const t=ts=>new Date(ts*1000).toLocaleTimeString([],{timeStyle:"short"});
async function call(path,body){const r=await fetch(path,body?{method:"POST",headers:{"Content-Type":"application/json","X-GameSync-Hub":"1"},body:JSON.stringify(body),credentials:"same-origin"}:{credentials:"same-origin"});const j=await r.json().catch(()=>({}));if(!r.ok)throw Object.assign(new Error(j.error||r.statusText),{code:r.status,j});return j}
async function load(){try{const s=await call("/hub/web/state");$("#login").style.display="none";$("#main").style.display="";$("#name").textContent=s.name;
$("#queue").innerHTML=s.queue.length?s.queue.map(r=>`<div class="row"><div class="grow"><b>${esc(r.name)}</b><div class="faint">from ${esc(r.ip)} · asked ${t(r.time)}</div></div><button class="p" onclick="act({action:'approve',id:'${esc(r.id)}'})">Approve</button><button onclick="act({action:'deny',id:'${esc(r.id)}'})">Turn down</button></div>`).join(""):`<div class="faint">Nobody is waiting.</div>`;
$("#open").innerHTML=s.open_until?`Open joining until ${t(s.open_until)} <button onclick="act({action:'open',minutes:0})">Close</button>`:`<button onclick="act({action:'open',minutes:10})">Let everyone join for 10 minutes</button>`;
$("#members").innerHTML=s.members.length?s.members.map(r=>`<div class="row"><div class="grow">${esc(r.name)}<div class="faint">${esc(r.ip||"")} · approved by ${esc(r.approved_by||"")}</div></div><button onclick="if(confirm('Remove ${esc(r.name)}? It stops syncing through this hub.'))act({action:'remove',id:'${esc(r.id)}'})">Remove</button></div>`).join(""):`<div class="faint">None yet.</div>`;
}catch(e){$("#main").style.display="none";$("#login").style.display="";$("#nopw").style.display=e.j&&e.j.no_password?"":"none";$("#lf").style.display=e.j&&e.j.no_password?"none":""}}
const B=n=>{n=Number(n)||0;const u=["B","KB","MB","GB","TB"];let i=0;while(n>=1024&&i<4){n/=1024;i++}return(i?n.toFixed(n<10?1:0):Math.round(n))+" "+u[i]},R=n=>n>=1?B(n)+"/s":"idle";
const ago=ts=>{if(!ts)return"never";const s=Date.now()/1000-ts;return s<60?"just now":s<3600?Math.floor(s/60)+" min ago":s<86400?Math.floor(s/3600)+" h ago":Math.floor(s/86400)+" d ago"};
const EVT={saved:n=>n>1?"Saved "+n+" files":"Saved",change:n=>n>1?"Sent "+n+" batches of changes":"Sent changes",online:()=>"Came on board",offline:()=>"Went offline",removed:n=>n>1?"Removed "+n+" files":"Removed",error:()=>""};
async function live(){if($("#main").style.display!=="")return;try{const h=await call("/hub/web/stats"),T=h.totals||{};
const tile=(v,l)=>`<div class="tile"><b>${v}</b><span>${l}</span></div>`;
$("#tiles").innerHTML=tile(`${T.online||0} / ${T.devices||0}`,"devices online")+tile(B(T.bytes),`saves kept · ${(T.files||0).toLocaleString()} files`)+tile("↓ "+R(T.in_rate),"arriving · ↑ "+R(T.out_rate))+tile(h.disk?B(h.disk.free):"-","free on the storage drive");
$("#devs").innerHTML=(h.devices||[]).map(d=>{const p=d.completion==null?null:Math.floor(d.completion);return `<div class="row"><div class="grow"><span class="dot ${d.online?"on":""}"></span><b>${esc(d.name)}</b> <span class="${p>=100?"ok":"warn"}" style="font-size:13px">${p==null?"":p>=100?"up to date":p+"%"}</span><div class="faint">${d.online?"online":"last seen "+ago(d.last_seen)}${d.need_bytes?" · "+B(d.need_bytes)+" to catch up":""}</div>${p!=null&&p<100?`<div class="bar"><i style="width:${p}%"></i></div>`:""}</div><div class="mono faint" style="text-align:right">${d.online?"↓ "+R(d.in_rate)+"<br>↑ "+R(d.out_rate):""}</div></div>`}).join("")||`<div class="faint">No devices yet.</div>`;
$("#feed").innerHTML=(h.feed||[]).map(e=>`<div class="row"><div class="grow">${e.device?`<b>${esc(e.device)}</b> · `:""}${e.kind==="error"?`<span class="bad">${esc(e.text)}</span>`:(EVT[e.kind]||(()=>""))(e.n)}${e.item&&e.kind!=="change"?` <span class="mono">${esc(e.item)}</span>`:""}${e.folder?`<div class="faint">${esc(e.folder)}</div>`:""}</div><span class="faint">${ago(e.t)}</span></div>`).join("")||`<div class="faint">Quiet waters. Activity shows up here the moment a device saves.</div>`;
$("#folders").innerHTML=(h.folders||[]).map(f=>`<div class="row"><div class="grow"><b>${esc(f.label)}</b><div class="faint">${f.last_at?`<span class="mono">${esc(f.last_file)}</span> · ${ago(f.last_at)}`:"no changes yet"}</div></div><span class="faint">${(f.files||0).toLocaleString()} files · ${B(f.bytes)}</span> <span class="${f.errors?"bad":/sync|scan/.test(f.state)?"warn":"ok"}" style="font-size:13px;min-width:64px;text-align:right">${f.errors?f.errors+" error"+(f.errors>1?"s":""):/sync|scan/.test(f.state)?esc(f.state):"ok"}</span></div>`).join("");
}catch(e){}}
async function act(b){try{await call("/hub/web/act",b)}catch(e){alert(e.message)}load()}
$("#lf").onsubmit=async e=>{e.preventDefault();$("#err").textContent="";try{await call("/hub/web/login",{password:$("#pw").value});$("#pw").value="";await load();live()}catch(x){$("#err").textContent=x.message}};
load().then(live);setInterval(()=>{if($("#main").style.display==="")load()},10000);setInterval(live,3000);
</script></body></html>"""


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
    server_version = "SaveFerry-hub"

    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", ctype="application/json", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        try:
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionError, ssl.SSLError, socket.timeout):
            self.close_connection = True         # the browser went away mid-reply: nothing to do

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
            if u.path.startswith("/hub/web") or u.path in ("/", "/index.html"):
                return self._web(method, u, st)
            if u.path == "/hub/join" and method == "POST":
                b = json.loads(self._body() or b"{}")
                q = request_join(b.get("name"), b.get("device_id"), b.get("secret"), self.client_address[0])
                self.server.log(f"[hub] {q['name']} ({self.client_address[0]}) asks to join"
                                + (" - approved (open joining)" if q["status"] == "approved" else
                                   f"; approve it with: saveferry hub approve {q['id']}"))
                return self._send(200, {"request": q["id"], "status": q["status"]})
            if u.path.startswith("/hub/join/") and method == "GET":
                return self._send(200, status(u.path.rsplit("/", 1)[1], self.headers.get("X-Join-Secret")))
            m = member_for(self.headers.get("X-API-Key"))
            if not m:
                return self._send(403, {"error": "this device has not been approved by the hub"})
            if u.path == "/hub/queue" and method == "GET":
                return self._send(200, public_state())
            if u.path == "/hub/stats" and method == "GET":
                from . import hubstats                 # what an approved device's Hub view shows
                return self._send(200, dict(hubstats.snapshot(), name=info(st.load())["name"]))
            if u.path == "/hub/export" and method == "GET":
                self.server.log(f"[hub] {m['name']} is downloading an export of every save")
                return self._export()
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
            if u.path == "/hub/versions" and method == "GET":
                from . import safety
                fid = urllib.parse.parse_qs(u.query).get("folder", [""])[0]
                return self._send(200, {"points": safety.public(safety.syncthing_versions(
                    _hub_folder_path(fid), source="the hub"))})
            if u.path == "/hub/restore" and method == "POST":
                from . import safety
                b = json.loads(self._body() or b"{}")
                fid = str(b.get("folder") or "")
                root = _hub_folder_path(fid)
                point = next((p for p in safety.syncthing_versions(root, source="the hub")
                              if p["id"] == b.get("id")), None)
                if not point:
                    return self._send(404, {"error": "that copy is no longer kept on the hub"})
                n = safety.restore("hub-" + fid, root, point)
                try:
                    _hub_st().scan(fid)
                except Exception:                       # noqa: BLE001 - its watcher sees it anyway
                    pass
                self.server.log(f"[hub] {m['name']} put back {n} older file(s) in {fid}")
                return self._send(200, {"restored": n})
            if u.path.startswith("/rest/"):
                return self._proxy(method, u, m)
            return self._send(404, {"error": "not found"})
        except ValueError as ex:
            return self._send(400, {"error": str(ex)})
        except (BrokenPipeError, ConnectionResetError):
            return

    def _web(self, method, u, st):
        """The hub's web page and its calls (a browser session, never a device key)."""
        sec = {"X-Frame-Options": "DENY", "Cache-Control": "no-store",
               "Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline'; "
                                          "style-src 'unsafe-inline'; frame-ancestors 'none'"}
        if u.path in ("/", "/index.html") and method == "GET":
            return self._send(200, WEB_PAGE.encode(), "text/html; charset=utf-8", sec)
        if method == "POST" and self.headers.get("X-GameSync-Hub") != "1":
            return self._send(403, {"error": "forbidden"})          # only the page itself posts
        if u.path == "/hub/web/login" and method == "POST":
            if not has_password():
                return self._send(403, {"error": "no web password set", "no_password": True})
            token = check_password(json.loads(self._body() or b"{}").get("password"), self.client_address[0])
            if not token:
                return self._send(403, {"error": "wrong password"})
            return self._send(200, {"ok": True}, headers=dict(sec, **{
                "Set-Cookie": f"gshub={token}; Path=/; Max-Age={SESSION_S}; HttpOnly; Secure; SameSite=Strict"}))
        if not has_password():
            return self._send(401, {"error": "no web password set", "no_password": True})
        if not _session_ok(self.headers.get("Cookie")):
            return self._send(401, {"error": "log in first"})
        if u.path == "/hub/web/state" and method == "GET":
            return self._send(200, dict(public_state(), name=info(st.load())["name"]), headers=sec)
        if u.path == "/hub/web/export" and method == "GET":
            return self._export()
        if u.path == "/hub/web/stats" and method == "GET":
            from . import hubstats
            return self._send(200, hubstats.snapshot(), headers=sec)
        if u.path == "/hub/web/act" and method == "POST":
            b = json.loads(self._body() or b"{}")
            a = b.get("action")
            if a == "approve":
                self.server.log(f"[hub] Approved {approve(b.get('id'), by='the hub web page')} (web page)")
            elif a == "deny":
                self.server.log(f"[hub] Turned down {deny(b.get('id'), by='the hub web page')} (web page)")
            elif a == "open":
                open_for(b.get("minutes", 10))
            elif a == "remove":
                remove_member(b.get("id"))
            elif a == "logout":
                for part in (self.headers.get("Cookie") or "").split(";"):
                    k, _, v = part.strip().partition("=")
                    if k == "gshub":
                        _sessions.pop(v, None)
            else:
                return self._send(400, {"error": "unknown action"})
            return self._send(200, public_state(), headers=sec)
        return self._send(404, {"error": "not found"})

    def _export(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f'attachment; filename="{export_name()}"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            n = export_zip(self.wfile)
            self.server.log(f"[hub] Exported {n} save files")
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass                                       # the download was cancelled

    def _proxy(self, method, u, member):
        from . import settings as st
        body = self._body() if method in ("POST", "PUT", "PATCH") else None
        try:
            parsed = json.loads(body) if body else None
        except ValueError:
            return self._send(400, {"error": "the request body is not JSON"})
        why = check_proxy(method, u.path, parsed, member, storage_root=st.load().get("hub", {}).get("storage_root"))
        if why:
            self.server.log(f"[hub] Refused {method} {u.path} from {member['name']}: {why}")
            return self._send(403, {"error": why})
        if parsed is not None:
            body = json.dumps(parsed).encode()
        b, _ = bundled.instance_for_hub(st.load()).credentials()
        url = f"http://127.0.0.1:{b['port']}{u.path}" + (f"?{u.query}" if u.query else "")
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


def _hub_folder_path(fid):
    f = _hub_st().folder(fid) if fid else None
    if not f or not os.path.isdir(f.get("path") or ""):
        raise ValueError("the hub has no such save folder")
    return f["path"]


def _tls():
    from . import settings as st
    h = bundled.instance_for_hub(st.load()).home()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(os.path.join(h, "https-cert.pem"), os.path.join(h, "https-key.pem"))
    # Windows' own TLS (browsers and tools on Windows) drops TLS 1.3 connections when the server
    # sends session tickets right after the handshake, as Python does by default. Not needed here.
    ctx.num_tickets = 0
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
        from . import hubstats
        hubstats.start(log)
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
    """SaveFerry hubs on the home network: [{name, hub_id, host, port, version}]. A hub heard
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


def _call(host, port, path, body=None, headers=None, timeout=10, cert=None):
    req = urllib.request.Request(f"https://{host}:{port}{path}", method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers=dict({"Content-Type": "application/json"}, **(headers or {})))
    try:
        with pinning.urlopen(req, timeout, cert, _client_ctx()) as r:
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
    cert = pinning.fingerprint(host, port)              # remembered: later calls must match it
    hi = _call(host, port, "/hub/info", cert=cert)
    if hi.get("app") != "gamesync-hub":
        raise ValueError(f"{host} is not a SaveFerry hub")
    secret = secrets.token_urlsafe(24)
    r = _call(host, port, "/hub/join", {"name": name, "device_id": device_id, "secret": secret}, cert=cert)
    d = {"host": host, "port": port, "hub_id": hi["hub_id"], "hub_name": hi["name"], "cert": cert,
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
    r = _call(d["host"], d["port"], f"/hub/join/{d['request']}", headers={"X-Join-Secret": d["secret"]},
              cert=d.get("cert"))
    if r.get("status") == "approved" and r.get("key"):
        storage = r.get("storage_root") or ""
        s = st.load()
        srv = dict(s.get("server") or {})
        srv.update(url=f"https://{d['host']}:{d['port']}", api_key=r["key"], hub=d["hub_id"],
                   hub_name=d["hub_name"], hub_cert=d.get("cert"))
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


def member_call(s, path, body=None, timeout=10):
    """As an approved device: see or answer the hub's join queue."""
    srv = s.get("server") or {}
    if not srv.get("hub"):
        raise ValueError("this device is not connected to a SaveFerry hub")
    u = urllib.parse.urlsplit(srv["url"])
    return _call(u.hostname, u.port or JOIN_PORT, path, body, headers={"X-API-Key": srv["api_key"]},
                 cert=srv.get("hub_cert"), timeout=timeout)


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
    """saveferry hub [setup --storage DIR | off | list | approve ID | deny ID | open MIN | remove ID]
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
            raise SystemExit("Give the folder for the hub's saves: saveferry hub setup --storage /path/to/saves")
        root = os.path.abspath(os.path.expanduser(root))
        if not os.path.isdir(root):
            raise SystemExit(f"{root} is not a folder")
        s = st.load()
        st.update(hub=dict(s.get("hub") or {}, enabled=True, storage_root=root, name=args.name or "",
                           play_here=bool(args.play_here)),
                  syncthing_mode="builtin")
        print(f"This machine is now the SaveFerry hub; saves are kept in {root}.")
        print("Start (or restart) SaveFerry:  systemctl --user restart saveferry   (or: saveferry run --no-window)")
        print("Then devices on your home network find it by themselves; approve them with: saveferry hub")
        return
    if cmd == "password":
        pw = args.arg or secrets.token_urlsafe(9)
        set_password(pw)
        print(f"The hub's web page password is now: {pw}" if not args.arg else "Password set.")
        print(f"Open https://<this machine's address>:{JOIN_PORT}/ in a browser at home "
              "(the browser warns about the certificate once: it is the hub's own).")
        return
    if cmd == "off":
        s = st.load()
        st.update(hub=dict(s.get("hub") or {}, enabled=False))
        print("Hub mode is off. Restart SaveFerry for it to take effect.")
        return
    if cmd == "watch":
        return _watch()
    if cmd in ("approve", "deny", "remove") and not args.arg:
        raise SystemExit(f"which one? saveferry hub {cmd} ID   (see: saveferry hub list)")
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
        raise SystemExit("SaveFerry is not running on this machine (start it: saveferry run --no-window)")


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
    print("SaveFerry hub - devices asking to join. Commands: a ID (approve), d ID (turn down), "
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
