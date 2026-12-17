# AGENTS.md

Guidance for AI coding agents and contributors working on SaveFerry.

## What this project is

SaveFerry is a background app that configures **Syncthing** so game saves sync automatically between a user's
devices and an always-on Syncthing server. It must work for **anyone** using Syncthing, on any drive layout:
never hard-code a particular user's paths, IP addresses, device names, folder IDs or NAS layout. Anything
household-specific is discovered at runtime or stored in the user's own settings / synced catalog.

## Layout

| Path | What it is |
|---|---|
| `gamesync/paths.py` | OS detection, path tokens (`%APPDATA%`, `%XDG_DATA%`, `%SDCARD%`…), UTC time helpers, FAT/exFAT detection |
| `gamesync/builtin_catalog.json` | Built-in emulator/port entries and families. Each entry: `platforms` rules per OS, `ignore`, `meta` (save reader + system + game) |
| `gamesync/detect.py` | Rule engine: finds save folders, scans drives for portable installs, expands families. `find` rules recognise a folder by its shape: on Android across storage, on desktop inside all-in-one setups' save folders (`DISTRO_ROOTS`). Followed links resolve to the real folder; installed Android apps whose `Android/data` can't be read are reported as locked |
| `gamesync/catalog.py` | Loads built-in + custom entries + `site.json` overrides from the synced catalog folder |
| `gamesync/syncthing.py` | Syncthing REST client and local-instance discovery |
| `gamesync/engine.py` | Plan (what to change) and Applier (does it): adoption, server folders, join with "newest wins" |
| `gamesync/conflicts.py` | Resolves `.sync-conflict-` copies: newest kept, other archived, nothing deleted |
| `gamesync/meta.py` | Game library: ROM and save scanning, ID readers, title/cover providers, merging, Fix match |
| `gamesync/links.py` | Shared saves between apps on one device: links come from the library's grouping (same game, same region), newest wins, converted when formats differ, every write read back and checked. Xbox 360 recompilations (meta `x360`: title + file) link as plain copies with save containers Xenia already made |
| `gamesync/convert/` | Save converters. Each format converts to a common raw form and back; nothing is written unless the source passes its game's checks, the round trip is exact and the result passes the checks again. `n64.py` (chips, RetroArch .srm), `zelda.py` (OoT/MM slots, SoH/2Ship JSON), `ps2.py` (PS2 memory cards, Jak banks), `sm64.py` (Super Mario 64 cartridge order vs Ghostship's little-endian default.sav; the byte order is read from each file's save markers), `nds.py` (DS raw .sav vs DraStic/DeSmuME .dsv footer; paired per folder by links._ds_pairs), `sf64.py` (Star Fox 64 cartridge vs Starship's PC-order medal values and checksum), `structs.py` (one schema reads and writes a layout) |
| `gamesync/bundled.py` | The built-in Syncthing: runs hidden, reachable only by SaveFerry (127.0.0.1, random API key, web page locked), restarted if it stops, stopped through its API. `resolve_mode` keeps a separate Syncthing (SyncTrayzor, normal install, Syncthing-Fork) when there is one and remembers the choice. `Instance`: a hub that also plays games runs two (`DEVICE` and `HUB_WITH_GAMES`, see `instance_for_hub`) |
| `gamesync/drive.py` | SaveFerry drives syncing: save folders stay paused (no Syncthing rescans or watcher); SaveFerry converts while paused, then opens short sync windows when a save has finished changing, the moment the server holds a save from another device (its event stream), and every 15 minutes as a safety check |
| `gamesync/hub.py` | Hub mode: this machine's built-in Syncthing keeps every device's saves. LAN discovery (UDP 21089), join queue and approval, per-device keys swapped for the real API key in a pass-through (HTTPS 8766; stop/restart/config reads blocked), device-side join (`start_join`/`poll_join`), `saveferry hub` CLI/TUI, a password-protected web page on the same port, member pruning, and Docker storage detection |
| `gamesync/hubstats.py` | The hub's live numbers and activity list, read from its own Syncthing (connections, completion, folder status, event stream); shown in the app's Hub view and the hub's web page |
| `gamesync/cleanup.py` | SaveFerry owns Syncthing: each device reports the folders it uses; folders no SaveFerry device uses are removed (files never touched); `prune_devices` forgets Syncthing devices no longer part of the setup |
| `gamesync/safety.py` | Progress protection: saves arriving while their game is open (kept, user warned), mass deletes held until the user confirms, History (Syncthing `.stversions` here and on the hub, link/conflict/arrival archives) with one-click restore, archive trimming |
| `gamesync/pin.py` | The hub's certificate is remembered at join and every later connection must present it |
| `gamesync/autostart.py` | Start at sign-in on Linux (systemd user service, else XDG autostart); Windows uses a Startup shortcut |
| `gamesync/agent.py` | Background loop + local web server (127.0.0.1) + API used by the UI |
| `gamesync/ui/index.html` | The whole UI: one file, no build step, no external assets |
| `gamesync/android_main.py`, `android/` | Android app: Chaquopy runs the same Python engine; a WebView shows the same UI |
| `gamesync_app.py` | Entry point for the PyInstaller Windows and Linux builds |
| `tools/fetch_syncthing.py` | Fetches the Syncthing that releases embed (official builds; Android: Syncthing-Fork's build of the same version) and refuses any file whose SHA-256 differs from the pinned value |
| `tools/saveferry.service` | systemd user service shipped in the Linux release |
| `tests/` | Offline unit tests (`python -m unittest discover -s tests`) |
| `tools/live_selftest.py` | Live end-to-end test against a real Syncthing + server (creates and removes a throwaway folder) |
| `tools/build_switch_titles.py` | Rebuilds `gamesync/data/switch_titles.json.gz` from blawar/titledb |

## Rules that protect users' saves

1. **Never delete save data.** Replace only after archiving (zip backup, `.stversions`, conflict archive,
   `linked/` archive). Removing a Syncthing folder must never delete its files.
2. **Newest wins, in UTC.** Compare POSIX timestamps; never trust files dated more than a day in the future;
   correct for measured clock skew; treat FAT/exFAT times with suspicion.
3. **Snapshot before Syncthing sees a folder.** Joining a folder can overwrite local files immediately.
4. **Read-only by default.** `plan` and scans change nothing; changes happen in `Applier` or on an explicit
   user action (or Automatic mode, which the user turns on).
5. **Metadata must never break syncing.** Library/cover code runs in the background and catches its own errors.
6. **Fail soft, fall back.** Every metadata/cover source is optional; offline means "use the cache".

7. **Checksums gate every conversion.** A damaged source is never used, a converted save must pass
   its game's own checksums, and every write is read back and compared. Never add a converter
   without an exact round-trip test on synthetic data.
8. **No games or real saves in the repository.** Tests build their own fake data.

## Conventions

- **Naming:** the app is **SaveFerry** (formerly GameSync) in everything people see. Internal identifiers keep
  the old name on purpose, because installed copies and synced folders depend on them: the Python package
  `gamesync`, the Android application ID `app.gamesync` and its `GameSyncService`, the `X-GameSync` /
  `X-GameSync-Hub` headers, `gamesync-hub` in hub discovery, `GAMESYNC_*` environment variables, Syncthing
  folder IDs and the `GameSyncServer` device label. `paths.OLD_APP_NAME` moves the old data folder on first start.
- **Python standard library only** (it runs unmodified in the Windows exe, on Linux, and inside Android via
  Chaquopy). No new dependencies without a strong reason.
- **Python 3.10+.** Keep functions small; comments explain *why*.
- **UI:** plain HTML/CSS/JS in `index.html`. Every POST needs the `X-GameSync: 1` header; the server only
  answers on 127.0.0.1 and checks the Host header.
- **Catalog entries:** add to `builtin_catalog.json` with a `source` field saying how the path was verified.
  Mark unconfirmed paths `"unverified": true` (they only match folders that already exist). Give every entry a
  `meta` block (`reader`, `system`, and `game` for single-game ports).
- **Per-user folders never travel.** Where an emulator keeps saves per user/profile/account, pick each device's
  own (a `*` in the path plus a `match` regex, `prefer`, or the account mirror in `links.ensure_accounts`); never
  put a profile ID in a synced path.
- **Linux packaging is automatic.** `detect.linux_variants` tries every Linux rule in Flatpak, Snap and AppImage
  homes and every Windows rule in Wine/Proton prefixes, so entries need no per-package rules.
- **Every user's layout is different.** Don't rely on one person's folders: put exact paths first, then
  rules that read the emulator's own settings (`config`), then `find` rules that recognise the save folder
  by its shape wherever it is (Android: top of each storage drive, two levels down, and every
  `Android/data/*/files`), with `near` files proving which app made it. Add a test tree for new layouts in
  `tests/test_android.py`.
- **User-visible text:** short, plain language; say what happens to the user's files.
- **Licensing:** SaveFerry is Apache-2.0. Syncthing (MPL-2.0) is embedded unmodified; keep
  `licenses/MPL-2.0-syncthing.txt`, `NOTICE` and the Syncthing section of `THIRD_PARTY_NOTICES.md` current
  (version and source link) whenever the bundled version changes.
- **Secrets:** never commit API keys, Syncthing keys, signing keys or personal paths. The Android signing key
  lives outside the repo and in GitHub secrets.

## Testing

```
python -m unittest discover -s tests      # must pass before every push (CI runs it)
python -m gamesync plan                   # read-only check against the real Syncthings
python tools/live_selftest.py             # end-to-end join test; needs a configured server
```

Tests must not use the network: set `meta.ONLINE = False` in tests that build the library.

## Releases

Every push to `main` (documentation-only changes excepted) runs `.github/workflows/release.yml`: tests on Windows and Linux → Windows exe and Linux tar.gz (x86_64,
arm64) via PyInstaller, and the Android APK (Gradle + Chaquopy), each embedding Syncthing → GitHub release
`v<VERSION>.<run number>`. To update Syncthing, change the version and every SHA-256 in
`tools/fetch_syncthing.py` (from the release's signed `sha256sum.txt.asc`) and `bundled.VERSION`. Bump `VERSION` for a new minor version. The APK
is signed with the release key from the `ANDROID_*` secrets so updates install over older versions.
