"""Command line:  python -m gamesync <command>

  setup  --server-url URL --server-key KEY [--storage-root /storage] [--device-name NAME]
  scan                 show what this device has (no Syncthing needed)
  plan                 show what would change (read-only)
  apply [--only a,b]   make the changes (asks first unless --yes)
  run                  start the background agent and its window
  hub [setup --storage DIR [--play-here] | off | list | approve ID | deny ID | open MIN |
       remove ID | password [NEW]]
                       make this machine the hub, and approve devices that ask to join
"""
import argparse
import sys

from . import catalog, core, detect, settings as settings_mod


def cmd_setup(a):
    s = settings_mod.load()
    if a.server_url:
        s["server"]["url"] = a.server_url
    if a.server_key:
        s["server"]["api_key"] = a.server_key
    if a.storage_root:
        s["server"]["storage_root"] = a.storage_root
    if a.device_name:
        s["device_name"] = a.device_name
    settings_mod.save(s)
    print("Saved", settings_mod.path())


def cmd_scan(a):
    entries, families = catalog.load()
    s = settings_mod.load()
    roots = detect.default_library_roots() + [(r, 4) for r in s.get("library_roots", [])]
    idx = detect.ExeIndex(roots, wanted=detect.wanted_names(entries, families))
    det = [(e, detect.detect_entry(e, idx)) for e in entries]
    claimed = [d["path"] for _, d in det if d["path"]]
    det += [(e, detect.detect_entry(e, idx)) for e in
            detect.expand_families(families, entries, idx, claimed_paths=claimed)]
    site = catalog.load_site()
    for e, d in det:
        if d["state"] == "absent" and not a.all:
            continue
        e2 = (catalog.apply_site([e], site) or [e])[0]
        fam = f" [{e['family']}]" if e.get("family") else ""
        print(f"{e2['id']:22} {d['state']:9} {d['path'] or ''}{fam}")
        print(f"{'':22} folder {e2['folder_id']} -> NAS {e2['server_dir']}  via {d['via']}")
    absent = sum(1 for _, d in det if d["state"] == "absent")
    print(f"\n{len(det) - absent} found on this device, {absent} catalog entries not present here.")


def print_plan(p):
    for a in p["global"]:
        print(f"* {a['text']}")
    for r in p["results"]:
        if r["status"] in ("not on this device", "skipped on this device"):
            continue
        mark = "OK " if not r["actions"] else ">> "
        print(f"\n{mark}{r['name']}  [{r['id']} / {r['folder_id']}]")
        print(f"    {r['detect']['path']}")
        for act in r["actions"]:
            print(f"    - {act['text']}")
        for n in r["notes"]:
            print(f"    note: {n}")


def cmd_plan(a):
    print_plan(core.build_plan())


def cmd_apply(a):
    p = core.build_plan()
    only = set(a.only.split(",")) if a.only else None
    print_plan(p)
    if not a.yes:
        if input("\nApply these changes? [y/N] ").strip().lower() != "y":
            print("Nothing changed.")
            return
    print(core.apply_plan(p, only))


def cmd_run(a):
    from . import agent
    agent.main(open_window_now=not a.no_window)


def cmd_hub(a):
    from . import hub
    hub.cli(a)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="saveferry")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("setup")
    p.add_argument("--server-url"); p.add_argument("--server-key")
    p.add_argument("--storage-root"); p.add_argument("--device-name")
    p = sub.add_parser("scan"); p.add_argument("--all", action="store_true")
    sub.add_parser("plan")
    p = sub.add_parser("apply"); p.add_argument("--only"); p.add_argument("--yes", action="store_true")
    p = sub.add_parser("run"); p.add_argument("--no-window", action="store_true")
    p = sub.add_parser("hub", help="be the hub; approve devices")
    p.add_argument("action", nargs="?", choices=["setup", "off", "list", "approve", "deny", "open", "remove", "password"])
    p.add_argument("arg", nargs="?")
    p.add_argument("--storage"); p.add_argument("--name")
    p.add_argument("--container-path", default="/storage")
    p.add_argument("--play-here", action="store_true",
                   help="this computer also plays games: its own saves sync through the hub too")
    a = ap.parse_args(argv)
    {"setup": cmd_setup, "scan": cmd_scan, "plan": cmd_plan, "apply": cmd_apply, "run": cmd_run,
     "hub": cmd_hub}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
