"""Build gamesync/data/switch_titles.json.gz from blawar/titledb (MIT licence).

Maps a Switch application title ID (the save folder name) to its name and icon URL.
Run occasionally to pick up new games:   python tools/build_switch_titles.py
"""
import gzip
import json
import os
import urllib.request

SRC = "https://raw.githubusercontent.com/blawar/titledb/master/US.en.json"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "gamesync", "data", "switch_titles.json.gz")


def main():
    req = urllib.request.Request(SRC, headers={"User-Agent": "SaveFerry title list builder"})
    with urllib.request.urlopen(req, timeout=600) as r:
        data = json.load(r)
    titles = {}
    for item in data.values():
        tid, name = (item.get("id") or "").upper(), item.get("name")
        if len(tid) != 16 or not name or not tid.endswith("000"):
            continue                       # base applications only (not updates or DLC)
        name = " ".join(name.translate({0x2122: None, 0xAE: None, 0xA9: None}).split())
        icon = item.get("iconUrl") or ""
        old = titles.get(tid)
        # Several store listings can share one title ID; keep the plainest name.
        if old and (len(old[0]) <= len(name) or "Switch 2 Edition" in name):
            if not old[1] and icon:
                old[1] = icon
            continue
        titles[tid] = [name, icon or (old[1] if old else "")]
    blob = json.dumps({"source": "blawar/titledb (MIT)", "titles": titles},
                      ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with gzip.open(OUT, "wb", compresslevel=9) as fh:
        fh.write(blob)
    print(f"{len(titles)} titles -> {OUT} ({os.path.getsize(OUT) // 1024} KB)")


if __name__ == "__main__":
    main()
