<p align="center"><img src="assets/saveferry.svg" width="112" alt="SaveFerry's ship logo"></p>

<h1 align="center">SaveFerry</h1>

<p align="center"><b>Your game saves, ferried between your PC, handheld, phone and Steam Deck, with almost no setup.</b></p>

<p align="center"><sub>Formerly GameSync. Updating from it is automatic: settings, backups and the link to your hub move over on first start.</sub></p>

Install SaveFerry on an always-on computer (a NAS, home server, VM or spare PC) and on every device you play on.
That's the setup. Each device finds its own emulators, PC ports and saves, works out what they are, and keeps
them in step with every other device. It also keeps one game in step between two apps on the same device,
converting between save formats where needed.

You never create sync folders, pick save locations, copy folder IDs or remember which emulator a device uses.

| Platform | Download | Notes |
|---|---|---|
| **Windows** | `SaveFerry-<version>-windows.exe` | One file, Syncthing built in |
| **Linux** (desktop, Steam Deck, servers) | `SaveFerry-<version>-linux-x86_64.tar.gz` / `-linux-arm64.tar.gz` | Syncthing built in; Ubuntu 20.04, Debian 11 or newer |
| **Android** | `SaveFerry-<version>-android.apk` | Syncthing built in |

Get them from [Releases](../../releases).

### What it looks like

| | |
|---|---|
| ![Overview: everything in sync](docs/screenshots/pc-overview.png) | ![Hub: every device online and up to date](docs/screenshots/pc-hub.png) |
| **Overview** on a Windows PC: everything in sync | **Hub**: every device, how far along it is, saves arriving live |
| ![Games and systems with the folder found for each](docs/screenshots/pc-games.png) | ![Activity: conflicts resolved, nothing lost](docs/screenshots/pc-activity.png) |
| **Games & systems**: what was found and where | **Activity**: conflicts resolved, older copies archived |
| ![The same app on a Windows handheld](docs/screenshots/legion-overview.png) | ![The same app on an Android handheld](docs/screenshots/android-games.png) |
| The same app on a **Windows handheld** | ...and on an **Android handheld** |

*Device names, user names and addresses in these screenshots are placeholders.*

---

## Setup in two steps

1. **Pick one always-on computer as the hub.** It keeps everyone's saves.
   - Windows: open SaveFerry → Settings → *Hub* → *Make this computer the hub* and choose a storage folder.
   - Linux: `saveferry hub setup --storage /path/to/saves`, then `systemctl --user enable --now saveferry`
     (see [The hub](#the-hub)).
2. **Install SaveFerry on each device you play on.** It finds the hub on your home network and asks to join.
   You approve it once on the hub's web page, or from any device that already joined.

Each device then scans, sets itself up and starts syncing. Review what it found and click **Apply**, or turn
on *Automatic mode* so it never asks again.

---

## How it finds everything

Every device runs the same scan, with no settings to fill in. It looks four ways, from the cheapest to the
most thorough:

```mermaid
flowchart LR
    look["Look: known locations, the app's settings,<br/>drive and program search, patterns"] --> found{Found?}
    found -- no --> none["Locked by Android: explains the fix<br/>or add it once with Add"]
    found -- yes --> pick["Pick: emulator's own user profile,<br/>then a folder set up for the app,<br/>then the newest save activity"]
    pick --> cloud{"In OneDrive,<br/>Dropbox, iCloud?"}
    cloud -- yes --> move[Asks you to move it]
    cloud -- no --> ok([Synced through the hub])
```

1. **Known locations.** A built-in catalog says where each emulator and port keeps its saves on each OS, for
   example `Documents\Xenia\content`, `~/.config/retroarch/saves` or `/storage/emulated/0/RetroArch/saves`. If the
   folder is there, the app is installed.
2. **The app's own settings.** If you moved an app's save folder, its config file says where it went (for
   example RetroArch's `savefile_directory`), and SaveFerry follows it.
3. **A search of your drives.** It checks every drive, Steam libraries and installed programs for known
   program files (`xenia.exe`, `dolphin.exe`, `Spaghettify.exe`…) and takes the save folder relative to where
   each one sits. That's how portable installs like `D:\Games\RetroArch` are found. On Android it looks for
   folders shaped like an app's saves at the top of each storage drive and in `Android/data`, and checks for a
   file proving which app made them.
4. **Patterns for apps it has never heard of:**
   - any `…Recompiled` folder is an N64 recompilation (Zelda64Recompiled, BanjoRecompiled…);
   - any `…Recomp` folder is an Xbox 360 recompilation (UnleashedRecomp…);
   - OpenGOAL lists its own Jak games;
   - a Harbour Masters / libultraship port is any program with a `.o2r` archive beside it, saving to a `Save`
     folder or to `default.sav`.

**All-in-one setups** keep every emulator's saves in their own folder: Batocera (`/userdata/saves`), RetroBat
(`saves` beside `retrobat.exe`), RetroDECK (`retrodeck/saves`) and EmuDeck (`Emulation/saves`, whose folders are
links). Inside those, save folders are recognised by their own shape (a memory-card folder holding `Mcd001.ps2`,
a Switch `nand/user/save` tree, `PSP/SAVEDATA`…), and links are followed to the real folder so nothing is synced
twice. Launchers such as ES-DE, Daijisho, Pegasus, Cocoon and Beacon keep no saves of their own: they start your
emulators, which SaveFerry finds as usual.

**Android:** apps that keep saves in their private `Android/data` folder can't be read by other apps on
Android 11 and newer (some handhelds allow it anyway). SaveFerry shows these as *Locked by Android* and explains
how to point the app at a normal folder instead of calling them missing.

Anything still missed can be added once in the app (*Add*): pick the folder, and SaveFerry turns it into a rule
that also works on your other devices and shares it with them. Nobody adds the same thing twice.

### What's covered

| System | Apps |
|---|---|
| Many retro systems | RetroArch (NES, SNES, GB/GBA, Genesis, N64, PlayStation and more) |
| NES / SNES / GB | FCEUX, Mesen, Snes9x |
| Nintendo 64 | Project64, Mupen64Plus, simple64 |
| DS / 3DS | melonDS, DraStic, DeSmuME / Azahar, Citra, Lime3DS |
| GameCube / Wii / Wii U | Dolphin (memory cards per region) / Dolphin / Cemu |
| Switch and Switch 2 | Eden, Citron and every yuzu-style fork (found by its save layout under any folder name), Ryujinx/Ryubing, Peanuts Native |
| PlayStation 1–4, PSP, Vita | DuckStation, PCSX2 and ARMSX2/NetherSX2 on Android, RPCS3 (and Android PS3 emulators using its layout), shadPS4, PPSSPP, Vita3K |
| Dreamcast / Saturn / arcade | Flycast, Redream, Mednafen, Yaba Sanshiro, MAME |
| Xbox 360 | Xenia |
| PC ports and recompilations | Ship of Harkinian, 2 Ship 2 Harkinian, SpaghettiKart, Ghostship, sm64coopdx, Dusk, Triforce, Unleashed Recompiled, every Xbox 360 `…Recomp`, OpenGOAL (Jak 1–3, X), every N64 recompilation, Harbour Masters ports, Starship, Marathon Recompiled, Pokémon Infinite Fusion |
| Other | ScummVM |

**However each app is installed.** Every rule also covers the app's other forms on Linux and the Steam Deck: the
Flatpak and Snap versions, portable AppImages (an `X.AppImage.home` folder), and Windows apps run through Wine,
Proton, Bottles, Lutris or Heroic (found inside each prefix, including Steam's `compatdata`).

**Whatever profile each device uses.** Emulators that keep saves per user or profile get the right one on every
device, so profile IDs never travel: Switch emulators (the profiles in the emulator's own list, never the empty
all-zero one), Xenia Canary (each device's profile, never the shared `0000000000000000` folder), RPCS3 (user
`00000001`, `00000002`…) and Vita3K (user `00`, `01`…). Cemu keeps the account inside each game's folder, so each
device copies the newest save from the accounts your other devices play on into its own; an account none of
your devices plays on, such as another person's on the same computer, is never touched.

---

## How it normalizes: one identity, any path

A path means nothing on another machine: `D:\Games\RetroArch\saves`, `~/.config/retroarch/saves` and
`/storage/emulated/0/RetroArch/saves` are the same thing. So SaveFerry gives every save location an
**identity**:

- **Per app or system:** "RetroArch", "Switch saves", "Ship of Harkinian". Each identity has one folder ID that
  is the same everywhere and one folder on the hub. Each device points that ID at its own local path, wherever
  it is.
- **Per game:** the library reads IDs from the files themselves:
  - N64, DS and GBA header codes;
  - GameCube and Wii disc IDs;
  - PS2 and PSP serials from inside the ISO, and PS3/PSP `PARAM.SFO`;
  - Switch and 3DS title IDs.

  Banjo-Kazooie as an N64 ROM, a RetroArch save and the PC recompilation is recognized as one game with three
  copies.
- **Region comes from the file name or the game code.** A US save and a European save are different games
  for syncing purposes and never mix.

The same Switch save on three different people's kinds of setup, all landing in one place:

```mermaid
flowchart LR
    subgraph pc [Windows PC, portable Citron on D:]
        p1["D:\Games\Citron\…\user\save\…<br/>\<b>profile A</b>\0100F2C0115B6000"]
    end
    subgraph deck [Steam Deck, Flatpak yuzu fork]
        d1["~/.var/app/…/nand/user/save/…<br/>/<b>profile B</b>/0100F2C0115B6000"]
    end
    subgraph phone [Android handheld, two apps]
        a1["Citron: Android/data/…/save/…<br/>/<b>profile C</b>/0100F2C0115B6000"]
        a2["Peanuts Native:<br/>Switch/0100F2C0115B6000"]
        a1 <-- "same game on one device:<br/>newest copy wins" --> a2
    end
    hub[("Hub<br/>Switch saves<br/><b>0100F2C0115B6000</b>/slot_00…")]
    p1 <-- "folder ID gs-switch" --> hub
    d1 <-- "folder ID gs-switch" --> hub
    a1 <-- "folder ID gs-switch" --> hub
```

Each device works out its own folder: its own drive, user name, install type and its emulator's own user
profile (read from the emulator's user list, so leftover or empty profiles are never used). Only what is
*inside* that folder is synced, so the profile ID, the user name and the drive letter never travel. Every
device compares times in UTC, so a wrong time zone never picks the wrong save.

How a save moves, whoever and wherever you are:

```mermaid
sequenceDiagram
    participant G as Game on device A
    participant A as SaveFerry on A
    participant H as Hub
    participant B as SaveFerry on device B
    participant E as Emulators on B
    G->>A: writes a save
    A->>A: waits until the save stops changing,<br/>merges it with A's other emulators of that system
    A->>H: sends only the changed files
    H-->>B: "I have something new for you"
    B->>H: pulls it, stays open until the hub confirms B has everything
    B->>B: newer than B's copy (UTC)? keep it,<br/>archive the older one (nothing is deleted)
    B->>E: copies or converts it to each emulator of that system,<br/>checked by checksum before it is written
```

## What happens on each device

| Situation | What SaveFerry does |
|---|---|
| Nobody has this app's saves yet | This device fills the hub's copy. |
| The hub already has saves | The device joins: the hub's copy wins, except for files this device has that are newer. A zip backup is made first. |
| The app is installed but has never saved | It gets the saves ahead of time, so your progress is there the first time you start it. |
| The app isn't on this device | Nothing is set up: no Xbox emulator on your phone means no Xbox folder there. |
| You already use Syncthing | Your folders and folder IDs are reused and fixed, never duplicated or uploaded twice. |

## One game, several apps

Plain Syncthing only knows files, not games. When two apps on one device hold the same game in the same
region, SaveFerry keeps them in step, and the normal sync then carries that save to your other devices.

- **Same save format:** the newest copy is copied across.

  | Game | Apps |
  |---|---|
  | Twilight Princess and other GameCube games | Dusk ↔ Dolphin |
  | Banjo-Kazooie | Banjo Recompiled ↔ RetroArch / plain N64 saves |
  | Mario Kart 64 | SpaghettiKart ↔ RetroArch / plain N64 saves |
  | Any game with battery saves | The same game under two ROM names or two RetroArch cores, or in RetroArch and a standalone emulator (same file type and size only) |
  | Sonic Unleashed | Unleashed Recompiled ↔ Xenia (the same `SYS-DATA` file) |
  | Sonic the Hedgehog (2006) | Marathon Recompiled ↔ Xenia (the same `SonicNextSaveData.bin`) |
  | Switch games | Peanuts Native ↔ Switch emulators (by title ID) |

- **Different formats:** the save is converted.

  | Game | Apps | How |
  |---|---|---|
  | Ocarina of Time | Ship of Harkinian ↔ N64 saves (RetroArch, plain chip files) | Slot by slot |
  | Majora's Mask | 2 Ship 2 Harkinian / Zelda64Recompiled ↔ N64 saves | Slot by slot |
  | Super Mario 64 | Ghostship / sm64coopdx ↔ N64 saves | Ghostship stores the save in PC byte order, sm64coopdx in cartridge order; the order is read from each file's own save markers |
  | Any DS game | melonDS `.sav` ↔ DraStic `.dsv` in one save folder | DraStic's 122-byte footer is kept; an empty file never wins, and a copy dated in the future is left alone until you save again |
  | Star Fox 64 | Starship ↔ N64 saves | Starship stores its medal values and checksum in PC byte order; the checksum also tells which order a file is in |
  | Jak 1–3, X | OpenGOAL ↔ PCSX2 memory cards | The game's save bank inside the card |

**Every conversion is checksum-gated.** The source must pass the game's own checks, converting it back must
give the identical file, and the result must pass the checks again after it is written. Otherwise nothing is
written. Different games never link, even when the names are close: Triforce (the Switch 2 Ocarina remake)
is never linked with the N64 game.

---

## The newest save always wins, and nothing is lost

- Times are compared in UTC, so time zones never matter. A device with a wrong clock is detected and corrected
  for, files dated in the future never count as newest, and FAT/exFAT drives (which store local time) are
  flagged.
- Several emulators for one system on a device (Citron, yuzu and Eden are all Switch) are one save pool: every
  game from every one of them is merged, the newest save of each game wins (the others archived first), and the
  merged pool is what syncs with the hub and comes back to every emulator. Ryujinx stores saves by save index
  rather than game ID and is not merged yet.
- Save folders inside a cloud-sync folder (OneDrive, Dropbox, Google Drive, iCloud Drive, Nextcloud, pCloud, MEGA,
  Box) are never synced: two sync tools on the same files fight. SaveFerry shows "In a cloud folder: move it"
  and says how to move that app's saves out (Xenia: its portable mode).
- If Windows' Controlled folder access blocks a write, the join stops within a minute and says which programs to
  allow. On Windows the built-in Syncthing runs from one fixed path, so allowing it (and the firewall) sticks.
- SaveFerry decides when anything moves. Save folders stay paused, and SaveFerry opens a short sync window once a
  save has finished changing (never mid-save), the moment another device's save reaches the hub, and every 15
  minutes as a safety check.
- A zip backup is made before any folder changes, file versioning is on everywhere, and conflict copies are
  archived and restorable from the app, never deleted. When several files of one save conflict (a Switch slot),
  the whole save is taken from the same device, never half from each.
- **A save that arrives while its game is open** is kept aside, and the app says to restart the game: the game
  still has the older save loaded, and its next save would replace the new one.
- **A folder that suddenly loses most of its saves** (an emulator reinstalled, its data cleared) is held back
  instead of deleting those saves on every device. The app asks: *Bring them back* or *Delete them everywhere*.
- **History** (Activity page) lists every older copy kept for a game folder, on this device and on the hub, and
  puts any of them back in one click. What it replaces is kept too.
- Copies between apps on one device wait until the save has finished writing, and a copy that fails part-way is
  undone, so a save is never left half old and half new. Archived copies are trimmed after 90 days, always
  keeping the latest three.

## What SaveFerry does that Syncthing alone can't

| Syncthing alone | SaveFerry |
|---|---|
| You create every folder on every device by hand and match the IDs | Found and created automatically, with the same IDs everywhere |
| You have to know where every emulator keeps saves on every OS | The catalog, config files, drive search and patterns know |
| One mismatched folder ID silently splits a save in two | IDs come from the identity, so they can't mismatch |
| Conflicts leave `.sync-conflict` files to sort out yourself | Newest wins by UTC time; the other copy is archived |
| It syncs whenever files change, even in the middle of a save | Syncs once a save has finished changing |
| It can't share one game between two apps, or convert formats | Links and checksum-gated conversions |
| You add each device by copying device IDs around | Devices find the hub on your network; you click approve |
| Wiping an app's data deletes those saves on every device | Mass deletions are held until you confirm |
| Older versions sit in hidden `.stversions` folders | History lists them, here and on the hub, and restores in one click |
| A separate app to install and configure on every device | Built in and hidden; one app per device |

## Where you might still need to step in

- **RetroArch saves are named after the ROM file.** Two names for the same game in the same region are kept in
  step automatically, but a ROM SaveFerry can't identify (no recognisable title or ID) only syncs under its own
  name.
- **An app SaveFerry has never heard of,** that matches no pattern and saves somewhere unusual, needs one *Add*.
  It then works on all your devices.
- **Save locations not yet confirmed on a real install** are only used if the folder already exists, so
  SaveFerry never creates folders on a guess.
- **Linking between apps** works for the games listed above. Every other game still syncs between devices,
  app by app.

---

## Your game library

- Every game across your devices (ROMs in your game folders, saves and PC ports), with titles, IDs and box art.
- **Covers from several sources, each a fallback for the last:** GameTDB, the Nintendo eShop, libretro
  thumbnails, SteamGridDB (optional free API key), Steam and Wikipedia. ROM hacks with no art of their own
  borrow the original game's cover.
- **Fix match:** search again, enter a title, ID or cover yourself, or mark something as not a game. Fixes
  sync to every device.

---

## Install details

- **Windows:** run `SaveFerry-<version>-windows.exe`. SmartScreen may warn because the app isn't code-signed
  yet: choose *More info → Run anyway*. Settings → *Start with Windows* keeps it running. A new version shows
  a notice with *Update now*: SaveFerry downloads it, swaps itself and restarts.
- **Linux:** unpack the `.tar.gz` and run `./saveferry run` (it opens the app in your browser), or
  `./saveferry run --no-window` on a machine without a screen. Settings → *Start when you sign in* sets it up
  (a systemd user service, so it also runs in the Steam Deck's Game Mode); on a server, `saveferry.service` in
  the archive starts it at boot (see the comments inside it). *Update now* works here too.
- **Android:** install the APK, and allow "manage all files" and "run in the background" when asked. A new
  version shows a notice with a download link.

### The hub

The hub is a Windows or Linux computer that stays on and keeps everyone's saves. Devices join it through an
approval queue.

```sh
saveferry hub setup --storage /path/to/saves    # on a machine with a Syncthing in Docker, --storage is found by itself
systemctl --user enable --now saveferry         # or: saveferry run --no-window
loginctl enable-linger "$USER"                 # keep it running when you are logged out
saveferry hub                                   # see who asks to join; approve or turn them down
```

- **Watching it live:** the app's *Hub* page (on the hub and on every device that joined) and the hub's web page
  show who is online, how far each device has synced, what is arriving right now, and every folder the hub
  keeps, with its size and last change.
- **Exporting every save:** *Export all saves* on the app's Hub page (Windows and Linux) or on the hub's web
  page downloads one `.zip` with a folder per synced folder, straight from the hub. Syncthing's own files and
  the version history are left out.
- **Approving devices:** in `saveferry hub` on the hub, in SaveFerry on any device that already joined
  (Settings → *Hub*), or on the hub's web page. For the web page, run `saveferry hub password` once, then open
  `https://<hub address>:8766/` in a browser at home (it warns once about the hub's own certificate).
  `saveferry hub open 10` approves everyone who asks in the next 10 minutes.
- **A hub that also plays games:** tick *This computer also plays games* (`saveferry hub setup --play-here` on
  Linux). Its own saves then sync through the hub like any other device. It runs two built-in Syncthings, the
  hub's and the computer's own, which talk over 127.0.0.1.
- **Firewall:** devices find the hub by a broadcast (UDP 21089) and ask to join over HTTPS (TCP 8766).
  Syncthing syncs on TCP/UDP 22000. Open these three on the hub.
- **Security:** each approved device gets its own key, and `saveferry hub remove ID` shuts one device out
  without touching the others. The hub's Syncthing never listens on the network, and its API key never leaves
  the hub. Devices can't stop the hub or read its settings, and can only set up save folders inside the hub's
  storage folder, shared with approved devices. Each device remembers the hub's certificate when it joins and
  refuses any other computer answering at the hub's address.
- **Cleanup:** removed devices, and old Syncthing identities left over from before (an old server, a device's
  previous Syncthing), are forgotten automatically. No file is touched.
- **Without the screen:** `saveferry hub list | approve ID | deny ID | open MIN | remove ID | password [NEW] | off`.

### Already using Syncthing?

Keep it. With Settings → *Syncthing* → *Automatic* (the default), SaveFerry uses the Syncthing a device already
has and starts its built-in one only where there is none. You can force either choice per device. An
always-on Syncthing you already run, such as one on a NAS, also works as the server: enter its address and API
key in Settings → *Sync server*.

The built-in Syncthing runs hidden and only SaveFerry on that device can reach it. It listens on `127.0.0.1`,
its API key is generated and kept by SaveFerry, and it has no web page.

---

## For developers

```
python -m gamesync run          # app window + background sync
python -m gamesync scan         # what was found on this device
python -m gamesync plan         # what would change (read-only)
python -m unittest discover -s tests
```

Python 3.10+, standard library only (the Python package is still named `gamesync`, so `python -m gamesync`).
Settings, backups and logs are in `%APPDATA%\SaveFerry` (Windows) or `~/.config/SaveFerry` (Linux); a
`GameSync` folder from before the rename is moved there on first start. `tools/make_icons.py` (needs Pillow)
redraws the ship icon from the same shapes as `assets/saveferry.svg`. See [AGENTS.md](AGENTS.md) for the project layout, the rules that protect users'
saves, and how to add an app to the catalog.

Every push to `main` is tested, built for Windows, Linux and Android, and published as release
`v<VERSION>.<build number>` (for example `v0.3.41`). The build embeds the official Syncthing release pinned
in `tools/fetch_syncthing.py` and refuses it unless its SHA-256 matches.

## License

SaveFerry is licensed under the [Apache License 2.0](LICENSE). Release builds include the unmodified
[Syncthing](https://syncthing.net) program, licensed under the [Mozilla Public License 2.0](licenses/MPL-2.0-syncthing.txt);
its source code is at [github.com/syncthing/syncthing](https://github.com/syncthing/syncthing). SaveFerry is not
affiliated with or endorsed by the Syncthing project. See [NOTICE](NOTICE) and
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Titles and box art belong to their owners and are only shown to you on your own devices. Data sources are
listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). SaveFerry contains no games, ROMs or saves.
