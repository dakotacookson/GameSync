# GameSync

**Automatic game-save sync for anyone who uses [Syncthing](https://syncthing.net).**

GameSync runs on each of your devices and does the Syncthing setup for you. It finds emulator and PC-port
saves on every drive, creates matching folders on your always-on Syncthing server (a NAS, home server or VM),
and keeps every device's copy in step. You never create folders, pick folder IDs, or remember which emulator a
device uses.

| | |
|---|---|
| **Windows** | Ready: `GameSync-<version>-windows.exe` |
| **Android** | Early builds: `GameSync-<version>-android.apk` (needs Syncthing-Fork) |
| **Linux / Steam Deck** | Runs from source today; packaged build planned |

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

## Install

1. You need Syncthing on each device and one always-on Syncthing (the **server**) that keeps the saves.
2. Download the latest build from [Releases](../../releases).
   - **Windows:** run `GameSync-<version>-windows.exe`. Windows SmartScreen may warn because the app is not
     code-signed yet: choose *More info → Run anyway*. Settings → *Start with Windows* keeps it running.
   - **Android:** install [Syncthing-Fork](https://github.com/Catfriend1/syncthing-android), then the APK.
     Allow "manage all files" when asked, and enter Syncthing-Fork's address and API key in
     Settings → *This device's Syncthing*.
3. On first start, enter the server's Syncthing address and API key (server web page → Actions → Settings →
   General).
4. Review what GameSync found and click **Apply**, or turn on *Automatic mode*.

## How it works

GameSync never replaces Syncthing: it drives Syncthing's REST API on each device and on the server. Every game
or system gets one Syncthing folder whose ID is the same everywhere, while each device points it at its own
local path. The catalog (built-in entries plus anything users add), fixes and links live in a small synced
folder (`gs-catalog`), which is how a change made on one device reaches the others. If you stop using GameSync,
Syncthing keeps syncing exactly as configured.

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

Every push to `main` is tested, built for Windows and Android, and published as release
`v<VERSION>.<build number>` (for example `v0.3.12`). Change the `VERSION` file for a new minor version.
See [AGENTS.md](AGENTS.md) for the project layout and conventions.

## Data sources

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Titles and box art belong to their owners and are only
shown to you on your own devices.
