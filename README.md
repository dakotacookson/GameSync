# GameSync

Automatic game-save sync for anyone who uses [Syncthing](https://syncthing.net).

GameSync runs in the background on each of your devices (Windows, Android, Linux coming) and does the
Syncthing setup for you. It finds emulator and PC-port saves on every drive, creates matching folders on
your always-on Syncthing server (a NAS, home server or VM), and keeps every device's copy in step. You
never create folders, pick folder IDs or remember which emulator a device uses.

## How it works

- **Finds saves by itself.** A built-in catalog covers emulators from NES to Switch, PS3 and Xbox 360,
  plus native ports (Ship of Harkinian, OpenGOAL, N64 recompilations and more). It searches every drive,
  Steam libraries and installed programs, including portable installs.
- **Only sets up what each device has.** No Xbox emulator on your phone means no Xbox folder there.
  Each device uses its own paths; the server keeps one copy per game or system.
- **Adopts what you already have.** Existing Syncthing folders are reused (same folder IDs, no
  re-upload) and fixed: versioning turned on, wrong paths moved, duplicates removed.
- **Newest save wins.** A device joining an existing folder gets the server copy, except files it has
  that are newer. Times are compared in UTC; a device with a wrong clock is corrected for.
- **Nothing is lost.** A zip backup is made before any folder changes, file versioning is on everywhere,
  and conflict copies are archived (restorable from the app), never deleted.
- **Your whole game library.** Every game across your devices (ROMs in your game folders, saves,
  PC ports) with official titles, IDs read from the files and box art. Copies of the same game on
  different systems or apps are merged: Banjo-Kazooie as an N64 ROM, a RetroArch save and the PC
  recompilation is one game. Wrong match? "Fix match" searches again or lets you type it in; the fix
  syncs to every device.
- **Shared saves.** When two apps use the same save format (Dusk and Dolphin both write
  `01-GZ2E-gczelda2.gci`), one click keeps a single save for both: the newest copy wins and the
  replaced copy is archived.
- **Add anything it misses.** Pick a folder in the app; GameSync turns it into a rule that works on every
  device and shares it through the server.

## Install

Download the latest build from [Releases](../../releases):

- **Windows:** `GameSync-<version>-windows.exe`. Run it; the app window opens. Settings → Start with
  Windows keeps it running in the background.
- **Android:** `GameSync-<version>-android.apk`. Needs [Syncthing-Fork](https://github.com/Catfriend1/syncthing-android).
  Allow "manage all files" when asked, then enter Syncthing-Fork's address and API key in Settings.

On first start, enter your server's Syncthing address and API key (server web page → Actions →
Settings → General).

## Run from source

```
python -m gamesync run          # app window + background sync
python -m gamesync scan         # what was found on this device
python -m gamesync plan         # what would change (read-only)
python -m unittest discover -s tests
```

Python 3.10+ with only the standard library.

## Data sources

Titles and covers come from [GameTDB](https://www.gametdb.com) and
[libretro-thumbnails](https://github.com/libretro-thumbnails). Switch title IDs come from
[blawar/titledb](https://github.com/blawar/titledb) (MIT), packed into
`gamesync/data/switch_titles.json.gz` by `tools/build_switch_titles.py`.

## Releases

Every push to `main` is tested, built for Windows and Android, and published as release
`v<VERSION>.<build number>`. Change the `VERSION` file for a new minor version.
