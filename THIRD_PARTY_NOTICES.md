# Third-party notices

SaveFerry itself is licensed under the Apache License 2.0 (`LICENSE`).

## Syncthing (bundled in release builds)

The Windows, Linux and Android releases include the official, unmodified Syncthing program
(currently **v2.2.0**), which SaveFerry runs in the background so nobody has to install it.

- License: Mozilla Public License 2.0, full text in `licenses/MPL-2.0-syncthing.txt` (also shipped
  with every release build).
- Source code for the exact version shipped:
  https://github.com/syncthing/syncthing/tree/v2.2.0 (release files:
  https://github.com/syncthing/syncthing/releases/tag/v2.2.0).
- The build downloads it from that release page and refuses any file whose SHA-256 differs from
  the values pinned in `tools/fetch_syncthing.py`, which come from Syncthing's signed
  `sha256sum.txt.asc`.
- Copyright: the Syncthing Authors.

## blawar/titledb

`gamesync/data/switch_titles.json.gz` is derived from [blawar/titledb](https://github.com/blawar/titledb)
(Switch title IDs, names and icon addresses), used under the MIT License:

```
MIT License

Copyright (c) 2019 Blake Warner

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Online data used at runtime (not bundled)

- [GameTDB](https://www.gametdb.com): title lists and cover art, downloaded and cached on the user's device.
- [libretro-thumbnails](https://github.com/libretro-thumbnails): box art, downloaded on demand.
- [Steam store search](https://store.steampowered.com), [Wikipedia](https://en.wikipedia.org) and, with the user's own API key,
  [SteamGridDB](https://www.steamgriddb.com): cover art, looked up on demand and cached for 30 days.

Cover art and titles belong to their respective owners. SaveFerry only displays them to the user on their own devices.

## Save converters (`gamesync/convert/`)

SaveFerry's converters are its own code. They follow save layouts and algorithms documented by
these projects, which we thank:

- **mymc** by Ross Ridge, public domain: PS2 memory card layout and its error-correcting code
  (`ps2.py`). https://github.com/ps2dev/mymc
- **mm-2ship-save-importer** by linkzenic, CC0 1.0: the Majora's Mask save layout and how
  2 Ship 2 Harkinian's JSON maps onto it (`zelda.py`). https://github.com/linkzenic/mm-2ship-save-importer
- **ZeldaSaveTool** by xoascf, OSL-3.0: used as a reference for the Ocarina of Time save layout
  and the Ship of Harkinian JSON keys; no code was copied. https://github.com/xoascf/ZeldaSaveTool
- **OpenGOAL (jak-project)**, ISC: the Jak save bank layout and checksum (`ps2.py`).
  https://github.com/open-goal/jak-project
- **mupen64plus-libretro-nx**: the RetroArch N64 `.srm` layout and how a fresh one is
  formatted (`n64.py`); used as a reference only. https://github.com/libretro/mupen64plus-libretro-nx
