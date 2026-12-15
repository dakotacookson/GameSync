# GameSync

**Automatic game-save sync between all your devices, with Syncthing built in.**

GameSync runs on each of your devices. It finds emulator and PC-port saves on every drive, keeps one copy of
each save on your always-on machine (a NAS, home server or VM), and keeps every device's copy in step,
converting between apps that store the same game differently. You never create folders, pick folder IDs, or
remember which emulator a device uses.

Syncthing does the file transfer, and it is **built into GameSync**: nothing else to install, no Syncthing
window to manage. If you already use Syncthing (SyncTrayzor, a normal install, or Syncthing-Fork on Android),
GameSync uses yours instead.

| | |
|---|---|
| **Windows** | `GameSync-<version>-windows.exe`, Syncthing built in |
| **Linux** (desktop, Steam Deck, servers) | `GameSync-<version>-linux-x86_64.tar.gz` / `-linux-arm64.tar.gz`, Syncthing built in |
| **Android** | `GameSync-<version>-android.apk` (uses Syncthing-Fork for now; built-in coming) |

## Features

### Saves sync without setup
- **Finds saves by itself.** A built-in catalog covers emulators from NES to Switch, PS3 and Xbox 360, plus PC
  ports and recompilations (Ship of Harkinian, OpenGOAL, N64 recompilations, Dusk and more). It searches every
  drive, Steam libraries and installed programs, including portable installs.
- **Only sets up what each device has.** No Xbox emulator on your phone means no Xbox folder there. Each device
  uses its own paths; the server keeps one copy per game or system.
- **Adopts what you already have.** Existing Syncthing folders are reused (same folder IDs, nothing uploaded
  twice) and fixed: versioning turned on, wrong paths moved, duplicate folders removed. It also warns when two
  devices sync the same folder at different levels.
- **Add anything it misses.** Pick a folder in the app; GameSync turns it into a rule that works on every
  device and shares it through the server, so your other devices pick it up too.

### The newest save always wins
- A device joining an existing folder gets the server's copy, except for files it has that are newer.
- Times are compared in UTC, so time zones never matter. A device whose clock is wrong is detected and
  corrected for, future-dated files never count as newest, and FAT/exFAT drives (which store local time) are
  flagged.
- **Nothing is lost.** A zip backup is made before any folder changes, file versioning is on everywhere, and
  conflict copies are archived and restorable from the app, never deleted.

### Your game library
- Every game across your devices (ROMs in your game folders, saves and PC ports) with titles, IDs and box art.
- IDs are read from the files themselves: GameCube/Wii disc IDs, N64/DS/GBA header codes, PS2/PSP serials from
  inside the ISO, PS3/PSP `PARAM.SFO`, Switch and 3DS title IDs.
- **Copies of one game are merged.** Banjo-Kazooie as an N64 ROM, a RetroArch save and the PC recompilation is
  one game with three copies.
- **Covers from several sources, each a fallback for the last:** GameTDB, the Nintendo eShop, libretro
  thumbnails, SteamGridDB (optional free API key), Steam and Wikipedia. ROM hacks with no art of their own
  borrow the original game's cover.
- **Fix match:** search again, enter a title, ID or cover yourself, or mark something as not a game. Fixes sync
  to every device.

### Shared saves
When two apps use the same save format (Dusk and Dolphin both write `01-GZ2E-gczelda2.gci`), one click keeps a
single save for both: the newest copy is copied to the others and the replaced copy is archived.

Ports and emulators holding the same game in the same region are linked by themselves, converting where the
formats differ. Every conversion must pass the game's own checksums first:
- Ocarina of Time and Majora's Mask: Ship of Harkinian / 2 Ship 2 Harkinian / Zelda64Recompiled and N64 saves
  (RetroArch, plain chip files), slot by slot.
- Super Mario 64: Ghostship's `default.sav` stores the save in PC byte order; it is converted to and from
  cartridge order, and each file's byte order is read from its own save markers.
- Mario Kart 64 (SpaghettiKart) and Banjo-Kazooie (Banjo Recompiled) already use cartridge order: plain copies.
- Jak 1-3 and X: OpenGOAL and PCSX2 memory cards. Unleashed Recompiled and Xenia: the same `SYS-DATA` file.

New ports are found without catalog entries: any `*Recompiled` N64 recompilation, any `*Recomp` Xbox 360
recompilation, OpenGOAL games, and libultraship ports (a `.o2r` archive beside the program, saving to a `Save`
folder or to `default.sav`).

## Install

1. Download the latest build from [Releases](../../releases). One file per platform; Syncthing is inside it.
   - **Windows:** run `GameSync-<version>-windows.exe`. Windows SmartScreen may warn because the app is not
     code-signed yet: choose *More info → Run anyway*. Settings → *Start with Windows* keeps it running.
   - **Linux** (x86_64 or arm64; Ubuntu 20.04, Debian 11 or newer): unpack the `.tar.gz` and run `./gamesync run` (opens the app in your browser), or
     `./gamesync run --no-window` on a machine without a screen. `gamesync.service` in the archive starts it
     at boot with systemd (see the comments inside it).
   - **Android:** install the APK. Allow "manage all files" and "run in the background" when asked.
2. Set up one always-on computer as the **hub** (below). Every other device finds it on your home network by
   itself and asks to join; approve it once. (An always-on Syncthing you already run, such as one on a NAS,
   still works: enter its address and API key in Settings → *Sync server* instead.)
3. Review what GameSync found and click **Apply**, or turn on *Automatic mode*.

### The hub

The hub is a Windows or Linux computer that stays on and keeps everyone's saves; devices join it through an
approval queue.

```sh
gamesync hub setup --storage /path/to/saves    # on a machine with a Syncthing in Docker, --storage is found by itself
systemctl --user enable --now gamesync         # or: gamesync run --no-window
loginctl enable-linger "$USER"                 # keep it running when you are logged out
gamesync hub                                   # see who asks to join; approve or turn them down
```

On Windows: Settings → *Hub* → *Make this computer the hub*. Tick *This computer also plays games* if it
does: its own saves then keep syncing, through the hub (`gamesync hub setup --play-here` on Linux). Such a hub
runs two built-in Syncthings, the hub's and the computer's own, which talk to each other over 127.0.0.1.

- Devices on the home network find the hub by a broadcast (UDP 21089) and ask to join (TCP 8766, HTTPS).
  Syncthing itself syncs on TCP/UDP 22000. Open these three in the hub's firewall.
- Approve a device in `gamesync hub` on the hub, in GameSync on any device that already joined
  (Settings → *Hub*), or on the hub's web page: run `gamesync hub password` once, then open
  `https://<hub address>:8766/` in a browser at home (it warns once about the hub's own certificate).
  `gamesync hub open 10` approves everyone who asks in the next 10 minutes.
- Devices that are removed, and old Syncthing identities left over from before (an old server, a
  device's previous Syncthing), are forgotten automatically. No file is touched.
- Each approved device gets its own key. The hub's Syncthing never listens on the network, and its own
  API key never leaves the hub; `gamesync hub remove ID` shuts one device out without touching the others.
- `gamesync hub list | approve ID | deny ID | open MIN | remove ID | password [NEW] | off` do the same
  without the screen.

**Already using Syncthing?** Keep it. With *Settings → Syncthing → Automatic* (the default) GameSync uses the
Syncthing a device already has and starts its built-in one only where there is none. You can force either
choice per device.

## How it works

GameSync drives Syncthing through its API on each device and on the always-on machine. Every game or system
gets one Syncthing folder whose ID is the same everywhere, while each device points it at its own local path.
GameSync decides when anything moves: folders stay paused, and GameSync opens a short sync window once a save
has finished changing (after converting it for the other apps) or the moment another device's save reaches
the always-on machine. The catalog, fixes and links live in a small synced folder (`gs-catalog`).

The built-in Syncthing runs hidden and is reachable only by GameSync on that device: it listens on
`127.0.0.1`, its API key is generated and kept by GameSync, and it has no web page (its interface is replaced
by a one-line note, and its login is a random one nobody is shown).

## Run from source

```
python -m gamesync run          # app window + background sync
python -m gamesync scan         # what was found on this device
python -m gamesync plan         # what would change (read-only)
python -m unittest discover -s tests
```

Python 3.10+, standard library only. Settings, backups and logs are in `%APPDATA%\GameSync` (Windows) or
`~/.config/GameSync` (Linux).

## Releases

Every push to `main` is tested, built for Windows, Linux and Android, and published as release
`v<VERSION>.<build number>` (for example `v0.3.12`). The build embeds the official Syncthing release pinned in
`tools/fetch_syncthing.py` and refuses it unless its SHA-256 matches. Change the `VERSION` file for a new minor
version. See [AGENTS.md](AGENTS.md) for the project layout and conventions.

## License

GameSync is licensed under the [Apache License 2.0](LICENSE). Release builds include the unmodified
[Syncthing](https://syncthing.net) program, licensed under the [Mozilla Public License 2.0](licenses/MPL-2.0-syncthing.txt);
its source code is at [github.com/syncthing/syncthing](https://github.com/syncthing/syncthing). GameSync is
not affiliated with or endorsed by the Syncthing project. See [NOTICE](NOTICE) and
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Data sources

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Titles and box art belong to their owners and are only
shown to you on your own devices.
