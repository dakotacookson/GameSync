# Coverage plan: emulators, recompilations and ports to support

## Done since this plan was written

- Android: apps whose saves are in a private `Android/data` folder Android won't open are shown as *Locked by
  Android* with guidance (the app lists installed apps for this). Shape rules for ARMSX2/NetherSX2 memory
  cards, Android PS3 emulators (RPCS3 layout), Vita3K and Cemu.
- All-in-one setups: Batocera, RetroBat, RetroDECK and EmuDeck save folders are searched by shape; links are
  followed to the real folder, and two entries reaching one real folder sync it once.
- Switch: yuzu-style forks are found by their save layout under any folder name; Ryujinx/Ryubing added (only
  when it has real saves).
- New systems: Flycast (VMU files only, never the BIOS), Redream, Mednafen, Yaba Sanshiro, MAME.
- Ports: sm64coopdx (cartridge order, linked through the Mario 64 converter, US), more N64 recompilation names.
- Linking: battery saves of the same game and region under two ROM names, two RetroArch cores, or RetroArch and a
  standalone emulator are kept in step (same file type and size only).

Also done (v0.3.47): Starship ↔ N64 Star Fox 64 (converter; Starship's medal values and checksum are in PC
byte order, the checksum's fixed 0x95 byte tells the order), and Marathon Recompiled ↔ Xenia (matched by its own
save file name, SonicNextSaveData.bin, so no title ID is needed).

### What can't be done now, and why

| Item | Why not |
|---|---|
| Opening locked `Android/data` folders (Shizuku) | Even if SaveFerry could read them through Shizuku, its built-in Syncthing still could not, so it would need a copy-through design (mirror into a shared folder and back). That can only be built and tested on a stock Android 11+ device; the AYN Thor already allows access. SaveFerry shows these apps as *Locked by Android* with the fix instead. |
| xemu (original Xbox) | Its saves live inside one multi-gigabyte disk image (`xbox_hdd.qcow2`) that xemu keeps open while running. Syncing it whole is slow and risks a half-written image; syncing per game needs a reader for the Xbox file system inside the image. |
| Confirming paths marked unverified | Needs real installs; they only match folders that already exist until then. |

Out of scope for now (by decision): PC game saves (the Ludusavi manifest) and Windows handheld PCs (tested later on real installs).

---

## The original audit (v0.3.41)

Status at v0.3.41 (December 2026). This plan comes from an audit of the catalog and code, plus a survey of
what is current on Windows, Linux (including the Steam Deck) and Android. Items marked **verify** come from
secondary sources and need a real install or the project's own source before they go in the catalog as
confirmed.

## 1. Where the project stands

| | Windows | Linux | Android |
|---|---|---|---|
| Catalog entries with rules (of 31) | 30 | 26 (10 only unconfirmed) | 15 (3 only unconfirmed) |
| Families (found without an entry) | N64 recomps, Xbox 360 recomps, OpenGOAL, libultraship | the same | libultraship |
| Linking/conversion | OoT, MM, SM64, Jak, GameCube cards, Switch titles, same-format N64 ports, Xbox 360 recomps | the same | the same engine |

**Strong:** finding saves by four methods, game identity from file contents, region separation,
checksum-gated converters with round-trip tests, hub mode with approval, and 100 offline tests.

**Gaps and risks, most important first:**

1. **Android's `Android/data` lock.** Since Android 11, "all files access" no longer opens other apps'
   `Android/data` folders. It works on the AYN Thor (its firmware allows it), but on stock Android 13+ phones
   and many handhelds those folders will be unreadable. Affected: Citron/Eden Switch saves, Peanuts, the
   default NetherSX2/ARMSX2 location, Redream, Lemuroid, and the Ghostship and SoH Android builds.
   - Detect it: report "this app's saves are locked by Android" instead of "not installed".
   - Use Shizuku where available (it can read and write `Android/data` on 11–16).
   - Otherwise, tell the user how to point the emulator's storage at a shared folder. Many emulators offer
     this (Cemu, ARMSX2, M64Plus FZ, PPSSPP, Citron's Pathfinder save location), and SaveFerry then finds it
     there.
2. **Steam Deck front-end layouts.** These layouts aren't covered yet:
   - RetroDECK keeps every emulator's saves under `~/retrodeck/saves/<system>/` (per-system folders since
     0.5.0b), or under `<SD card>/retrodeck/saves`.
   - EmuDeck's `Emulation/saves/<emulator>` folders are **symlinks** to each emulator's real folder (for
     example the RetroArch Flatpak). SaveFerry must resolve symlinks and never sync one save folder twice
     through two paths.
3. **Unconfirmed rules.** These rules can't be confirmed on real installs yet:
   - Switch: 15 of 28.
   - GameCube EUR: 7 of 8.
   - Mupen64Plus: 4 of 4.
   - Mesen: 3 of 4.
   
   They only match folders that already exist, so they're safe. But each one we confirm turns "found if it's
   there" into "set up ahead of time".
4. **Emulator churn.** After the February 2026 takedowns, Switch emulators keep forking and renaming
   (Ryubing in maintenance, Sudachi inactive, Eden and Citron active). Name-based rules go stale, so the Switch
   entry should recognize the save layout itself (`nand/user/save/0000000000000000/<user>/<title id>`) under
   any folder name, as the Android `find` rules already do.
5. **RetroArch naming.** Saves are named after the ROM file, except newer Flycast cores, which name them by
   game ID. Per-core subfolders (`saves/Mupen64Plus-Next/…`) are handled by linking, but ROM names that differ
   between devices still split a game. Planned fix: match RetroArch saves by the ROM's own ID (the library
   already reads it) instead of the file name, when the ROM is on that device.

## 2. Emulators to add

### Tier 1: popular, missing, and likely on users' devices

| System | App | Platforms | Notes |
|---|---|---|---|
| Switch | Ryujinx / Ryubing | Win, Linux, Android | Different layout from yuzu forks (`bis/user/save/<id>`); still widely installed |
| Switch 2 | Hokkaido (Android) | Android | **verify** save layout |
| PS2 | ARMSX2 (successor to NetherSX2/AetherSX2) | Android | Memory cards in `memcards/` under its chosen data folder; same `.ps2` format as PCSX2, so it joins the `ps2` entry |
| PS3 | ARMSX3, RPCSX, aPS3e | Android | Same `dev_hdd0/home/<user>/savedata` layout as RPCS3; **verify** each |
| Xbox 360 | XenDroid, aX360e, Xenia Edge | Android, Windows | XenDroid is rebased on Xenia Edge, so likely the same `content/` layout; **verify** |
| Xbox | xemu | Win, Linux, Android (hakuX) | Saves live in the HDD image: needs a reader before sync (whole image as one file to start) |
| Dreamcast | Flycast, Redream | all | VMU files; Flycast standalone and libretro differ |
| Saturn | Yaba Sanshiro, Mednafen/Beetle | all | Backup RAM files |
| Vita | Vita3K | Android | Missing on Android; `ux0/user/00/savedata` like desktop; **verify** the Android root |
| Wii U | Cemu | Android | User-chosen data folder → `mlc01/usr/save` |
| GBA / GB | mGBA, Pizza Boy, My Boy! | all / Android | Plain `.sav` |
| Arcade | MAME, FBNeo | all | NVRAM/hiscore; low priority |
| DOS | DOSBox Staging | Win, Linux | Saves are inside each game's folder: needs per-game rules; low priority |

### Tier 2: front ends that move saves

| Front end | Where saves go | Plan |
|---|---|---|
| RetroDECK | `~/retrodeck/saves/<system>/` | One rule set: each system folder maps to the matching SaveFerry identity |
| EmuDeck | `Emulation/saves/*` symlinks → real emulator folders | Follow the links; never sync both paths |
| ES-DE, Daijisho, Beacon | Don't store saves (they launch standalone emulators) | Nothing to do |
| Lemuroid | `Android/data/…/files/saves` | Locked by Android (see 1.1); libretro-style names |
| Argosy (RomM client) | Its own built-in cores | **verify**; may conflict with RomM's own sync |

## 3. Recompilations and ports to add

Most new ports are already found by the families, so named entries are only needed for ports that save
somewhere unusual, or whose save can be linked to an emulator.

| Project | Base | Status | Save | Plan |
|---|---|---|---|---|
| N64Recomp ports (Star Fox 64, Goemon, Dinosaur Planet, Blast Corps, Bomberman 64/Hero, Harvest Moon 64, Quest 64, Snowboard Kids 2, DK64, Perfect Dark, Turok 2, GoldenEye, Mario Party…) | N64Recomp | Many released in 2026 | `<app data>/<Name>Recompiled/saves/*.bin`, cartridge order | Found by the family. Linking already works by chip size, game and region. Add names to `names` so titles read well |
| Starship (Star Fox 64) | libultraship | Released | `default.sav` beside the program | Found by the family now. **verify** byte order before linking (as with Ghostship) |
| sm64coopdx / sm64ex | SM64 decomp | Active | `%APPDATA%/sm64ex-coop`, `~/.local/share/sm64ex-coop`; **verify** current name | Named entry; check its byte order, then link through the sm64 converter |
| Perfect Dark (decomp port) | decomp | Active | **verify** | Entry, then EEPROM link |
| Marathon Recompiled (Sonic '06) | XenonRecomp | 1.0 in Nov 2026 | `<app data>/MarathonRecomp/save` like Unleashed; **verify** | Found by the x360recomp family. Add `x360` (title ID **verify**) to link with Xenia |
| PS2Recomp ports (God of War, God Hand, Ace Combat 5…) | PS2Recomp | Early; source-only tool | **verify** per port | Watch; likely memory-card style, so the PS2 card reader may link them |
| Dusklight / Dusk (Twilight Princess) | decomp + libultraship (GameCube) | Released May 2026 | GCI card | Confirm whether "Dusklight" is Dusk renamed; Harbour Masters' GameCube work (Courage Reborn) should use the same card format |
| RSDK decomps (Sonic 1/2/CD/Mania) | RSDK | Mature | Per-game folders | Named entries; Android builds exist |
| SoH / 2Ship Android forks | libultraship | Several forks | Varies by fork (`SOH/` at storage root or `Android/data/<pkg>/files`) | Android `find` rules by shape (already done for SoH and 2Ship); Android/data forks hit 1.1 |
| Pokémon Infinite Fusion | RPG Maker (mkxp) | Active | `%APPDATA%/infinitefusion`; Linux/Android **verify** | Add Linux (Wine/mkxp-z) and Android (JoiPlay) paths |
| PC games | — | — | — | Import the Ludusavi manifest (PCGamingWiki-based save locations for thousands of PC games) as an optional catalog source |

## 4. Converters to add, by value

1. **Starship ↔ N64 Star Fox 64 EEPROM.** Same libultraship `default.sav` as Ghostship, so check whether its
   fields are reversed too.
2. **sm64coopdx / sm64ex ↔ cartridge.** Reuse the sm64 converter once their file layout is confirmed.
3. **Perfect Dark port ↔ N64.**
4. **RetroArch saves matched by ROM ID** (section 1.5): not a converter, but it removes the biggest remaining
   manual step.
5. **xemu HDD image reader.** Lets Xbox saves sync per game instead of as one large image.

Every converter needs the game's own checksum, an exact round trip and a test on made-up data (AGENTS.md rule
7).

## 5. Ideas from other save-sync tools

| Tool | What to borrow |
|---|---|
| RomM / Argosy | Compare by hash first, time second ("one timeline per slot, newest wins") to skip copies of identical files |
| EmuSync | Shows each device's mapping of one save point; SaveFerry's library could show "this game, on these devices, at these paths" |
| Ludusavi | Its manifest for PC games (see section 3) |

## 6. Phases

1. **Android reach.** Detect locked `Android/data` folders, add Shizuku support, and add guided "move the
   save folder" steps. Add ARMSX2, Vita3K, Cemu and XenDroid for Android.
2. **Steam Deck.** RetroDECK per-system folders, EmuDeck symlinks, and Flatpak paths for every desktop
   emulator still missing them.
3. **Switch by layout, not name.** Recognize yuzu-style and Ryujinx-style layouts under any folder name, and
   add Ryujinx/Ryubing.
4. **New systems.** Dreamcast, Saturn, GBA standalones, xemu (whole image first).
5. **Ports and links.** Add the N64Recomp names, Starship and sm64coopdx byte-order checks plus links,
   Marathon ↔ Xenia, and RSDK.
6. **RetroArch by ROM ID** and the optional Ludusavi PC-game manifest.

Confirm each new rule on a real install where possible; otherwise mark it `unverified` so it only matches
folders that already exist.

## Sources

- Android emulators 2026: [Android Authority](https://www.androidauthority.com/best-new-emulators-for-android-in-2026-3738319/), [HeldGames](https://heldgames.com/guides/best-emulators-android-handhelds), [Joey's Retro Handhelds](https://joeysretrohandhelds.com/guides/recommended-android-emulators)
- N64 recompilations: [readonlymemo list](https://readonlymemo.com/decompilation-projects-and-n64-recompiled-list/), [HeldGames N64 Recompiled list](https://heldgames.com/guides/n64-recompiled-games-list), [Recompedia](https://recompedia.com/), [recompsoftware N64](https://recompsoftware.com/platforms/nintendo-64/)
- Other ports: [PCPortDB](https://pcportdb.com/archive), [Ship of Harkinian (Wikipedia)](https://en.wikipedia.org/wiki/Ship_of_Harkinian), [Emulation King PC ports](https://emulationking.com/pc-ports/)
- Xbox 360 / PS2 recomps: [Marathon Recompiled releases](https://github.com/sonicnext-dev/MarathonRecomp/releases), [PCGamingWiki: Marathon Recompiled](https://www.pcgamingwiki.com/wiki/Marathon_Recompiled), [PS2Recomp (Time Extension)](https://www.timeextension.com/news/2026/01/native-pc-ports-of-ps2-games-could-be-on-the-way-thanks-to-new-recompilation-experiment), [recompsoftware PS2Recomp](https://recompsoftware.com/p/ps2recomp/)
- Steam Deck: [RetroDECK folders](https://retrodeck.readthedocs.io/en/latest/wiki_management/retrodeck-folders/), [RetroDECK 0.5.0b](https://retrodeck.readthedocs.io/en/latest/wiki_rd_versions/version_0.5.0b/0.5.0b/), [EmuDeck RetroArch](https://emudeck.github.io/emulators/steamos/retroarch), [RetroDECK xemu guide](https://retrodeck.readthedocs.io/en/latest/wiki_emulator_guides/xemu/xemu-guide/)
- Switch forks: [Android Authority on the takedowns](https://www.androidauthority.com/nintendo-switch-emulator-github-dmca-3640722/), [Citron Pathfinder](https://www.androidauthority.com/citron-pathfinder-update-3637142/)
- Android save locations: [Joey's save-file locations](https://joeysretrohandhelds.com/guides/where-to-find-save-files-for-every-emulator-and-custom-firmware/), [NetherSX2 guide](https://www.joeysretrohandhelds.com/guides/nethersx2-setup-guide/), [ES-DE Android](https://repo.retrodeck.net/Xargon/ES-DE/src/branch/main/ANDROID.md), [Ship of Harkinian Android](https://github.com/Waterdish/Shipwright-Android)
- Dreamcast: [libretro Flycast docs](https://docs.libretro.com/library/flycast/), [LaunchBox Flycast naming change](https://feedback.launchbox-app.com/p/launchbox-save-management-no-longer-recognizes-flycast-saves-after-recent)
- sm64coopdx save folder: [sm64coopdx docs](https://bytes.keithhacks.cyou/etc/sm64coopdx/src/commit/657c3a812f9aab5f16cbbf5dcb59e8e23c17e132/docs/lua/lua.md)
- Other tools: [RomM save sync](https://danielcopper.github.io/decky-romm-sync/user-guide/save-sync/), [EmuSync](https://alternativeto.net/software/emusync/about), [Ludusavi](https://alternativeto.net/software/ludusavi)
