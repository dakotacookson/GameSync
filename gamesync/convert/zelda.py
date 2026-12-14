"""Ocarina of Time and Majora's Mask: N64 save slots <-> Ship of Harkinian / 2 Ship 2 Harkinian JSON.

The N64 layouts follow the decompilations (OoT: as documented by ZeldaSaveTool by xoascf, OSL-3.0,
used as a reference only; MM: as packed by mm-2ship-save-importer by linkzenic, CC0). Field names
are the ports' own JSON keys, so one description reads and writes both sides.

A port keeps one slot per file (SoH file1.sav, 2Ship file1.json); an N64 save holds every slot.
The common "raw" form of one slot is the N64 bytes of every field the port also keeps; the
port's extra data (D-pad items, extra button slots, ...) stays in the port's file, and bytes only
the N64 save has stay in the N64 save.
"""
import json
import struct

from . import structs as S

# --------------------------------------------------------------------------- Ocarina of Time

OOT_EQUIPS = [("buttonItems", "u8", 4), ("cButtonSlots", "u8", 3), ("_pad", "raw", 1), ("equipment", "u16")]
OOT_VEC3I = [("x", "s32"), ("y", "s32"), ("z", "s32")]
OOT_FW = [("pos", OOT_VEC3I), ("yaw", "s32"), ("playerParams", "s32"), ("entranceIndex", "s32"),
          ("roomIndex", "s32"), ("set", "s32"), ("tempSwchFlags", "s32"), ("tempCollectFlags", "s32")]
OOT_NOTE = [("noteIdx", "u8"), ("unk_01", "u8"), ("unk_02", "u16"), ("volume", "u8"), ("vibrato", "u8"),
            ("tone", "u8"), ("semitone", "u8")]
OOT_SCENE = [("chest", "u32"), ("swch", "u32"), ("clear", "u32"), ("collect", "u32"), ("unk", "u32"),
             ("rooms", "u32"), ("floors", "u32")]
OOT_SAVE = [
    ("entranceIndex", "s32"), ("linkAge", "s32"), ("cutsceneIndex", "s32"), ("dayTime", "u16"),
    ("_pad0E", "raw", 2), ("nightFlag", "s32"), ("totalDays", "s32"), ("bgsDayCount", "s32"),
    # SavePlayerData
    ("_newf", "raw", 6), ("deaths", "u16"), ("playerName", "u8", 8), ("n64ddFlag", "s16"),
    ("healthCapacity", "s16"), ("health", "s16"), ("magicLevel", "s8"), ("magic", "s8"), ("rupees", "s16"),
    ("swordHealth", "u16"), ("naviTimer", "u16"), ("isMagicAcquired", "u8"), ("_unk3B", "raw", 1),
    ("isDoubleMagicAcquired", "u8"), ("isDoubleDefenseAcquired", "u8"), ("bgsFlag", "u8"),
    ("ocarinaGameRoundNum", "u8"), ("childEquips", OOT_EQUIPS), ("adultEquips", OOT_EQUIPS),
    ("unk_54", "u32"), ("_unk58", "raw", 0x0E), ("savedSceneNum", "s16"),
    # rest of SaveInfo
    ("equips", OOT_EQUIPS), ("_pad56", "raw", 2),
    ("inventory", [("items", "u8", 24), ("ammo", "s8", 16), ("equipment", "u16"), ("_pad2A", "raw", 2),
                   ("upgrades", "u32"), ("questItems", "u32"), ("dungeonItems", "u8", 20),
                   ("dungeonKeys", "s8", 19), ("defenseHearts", "s8"), ("gsTokens", "s16")]),
    ("_padB6", "raw", 2), ("sceneFlags", OOT_SCENE, 124), ("fw", OOT_FW), ("_unkE8C", "raw", 0x10),
    ("gsFlags", "s32", 6), ("_unkEB4", "raw", 4), ("highScores", "s32", 7), ("eventChkInf", "u16", 14),
    ("itemGetInf", "u16", 4), ("infTable", "u16", 30), ("_unkF34", "raw", 4), ("worldMapAreaData", "u32"),
    ("_unkF3C", "raw", 4), ("scarecrowLongSongSet", "u8"), ("scarecrowLongSong", OOT_NOTE, 108),
    ("_unk12A1", "raw", 0x24), ("scarecrowSpawnSongSet", "u8"), ("scarecrowSpawnSong", OOT_NOTE, 16),
    ("_unk1346", "raw", 2), ("horseData", [("scene", "s16"), ("pos", [("x", "s16"), ("y", "s16"), ("z", "s16")]),
                                           ("angle", "s16")]),
    ("_checksum", "raw", 2),
]
OOT_SLOT_SIZE = S.size_of(OOT_SAVE)
assert OOT_SLOT_SIZE == 0x1354, hex(OOT_SLOT_SIZE)
OOT_SLOTS = {1: (0x20, 0x3D10), 2: (0x1470, 0x5160), 3: (0x28C0, 0x65B0)}
OOT_NEWF = b"ZELDAZ"
OOT_HEADER = bytes([0, 0, 0, 0x98, 0x09, 0x10, 0x21]) + b"ZELDA"
OOT_TEMPLATE = S.unpack(OOT_SAVE, bytes(OOT_SLOT_SIZE))

# Player names: US cartridges use their own letter codes; PAL cartridges and SoH use 0-65.
NTSC_LATIN, NTSC_DASH, NTSC_DOT = 161, 228, 234


def _name_to_pal(name):
    out = []
    for b in name:
        if b == NTSC_DASH:
            b = 63
        elif b == NTSC_DOT:
            b = 64
        elif b >= 10 + NTSC_LATIN:
            b -= NTSC_LATIN
        out.append(b)
    return out


def _name_to_ntsc(name):
    out = []
    for b in name:
        if b == 63:
            b = NTSC_DASH
        elif b == 64:
            b = NTSC_DOT
        elif 9 < b <= 65:
            b += NTSC_LATIN
        out.append(b)
    return out


def _oot_checksum(slot):
    return sum(struct.unpack_from(">%dH" % 0x9A9, slot, 0)) & 0xFFFF


def _oot_slot_bytes(chip, slot):
    """The slot's bytes from a big-endian SRAM image (the backup copy if the main one is bad).
    None for an empty slot; a slot holding a save whose checksums all fail is damaged: refused."""
    seen = False
    for off in OOT_SLOTS[slot]:
        b = chip[off:off + OOT_SLOT_SIZE]
        if b[0x1C:0x22] == OOT_NEWF:
            seen = True
            if _oot_checksum(b) == struct.unpack_from(">H", b, 0x1352)[0]:
                return b
    if seen:
        raise ValueError(f"Ocarina of Time slot {slot} fails its checksum (damaged save)")
    return None


def oot_check(chip):
    """Every save in an SRAM image passes its checksum (raises otherwise)."""
    for slot in OOT_SLOTS:
        _oot_slot_bytes(chip, slot)


def oot_raw_from_chip(chip, slot, region):
    """One slot as the common form (names in SoH's letter codes), or b'' for an empty slot."""
    if len(chip) != 0x8000:
        raise ValueError("not an Ocarina of Time SRAM save")
    b = _oot_slot_bytes(chip, slot)
    if b is None:
        return b""
    vals = S.unpack(OOT_SAVE, b)
    if region == "us":
        vals["playerName"] = _name_to_pal(vals["playerName"])
    return S.pack(OOT_SAVE, vals)


def oot_chip_with(chip, slot, raw, region):
    """A copy of the SRAM image with one slot replaced (and its backup), checksum fixed."""
    chip = bytearray(chip if chip and len(chip) == 0x8000 else _oot_fresh())
    if not raw:
        return bytes(chip)                        # an empty slot never overwrites a save
    vals = S.unpack(OOT_SAVE, raw)
    if region == "us":
        vals["playerName"] = _name_to_ntsc(vals["playerName"])
    main, backup = OOT_SLOTS[slot]
    base = _oot_slot_bytes(chip, slot) or bytes(OOT_SLOT_SIZE)
    new = bytearray(S.pack(OOT_SAVE, vals, base))
    new[0x1C:0x22] = OOT_NEWF
    struct.pack_into(">H", new, 0x1352, _oot_checksum(new))
    chip[main:main + OOT_SLOT_SIZE] = new
    chip[backup:backup + OOT_SLOT_SIZE] = new
    return bytes(chip)


def _oot_fresh():
    chip = bytearray(0x8000)
    chip[0:len(OOT_HEADER)] = OOT_HEADER
    return chip


def soh_raw(data):
    """Ship of Harkinian's JSON save as the common form."""
    doc = json.loads(data)
    sections = doc.get("sections") or {}
    if any(k.lower().startswith("rand") and (v or {}).get("data") for k, v in sections.items()):
        raise ValueError("a randomizer save: its progress has no N64 equivalent")
    base = sections["base"]["data"]
    if base.get("isMasterQuest"):
        raise ValueError("a Master Quest save: it does not belong in the original game's save")
    vals = S.subset(base, OOT_TEMPLATE)
    return S.pack(OOT_SAVE, _fill(vals, OOT_TEMPLATE))


def soh_with(raw, existing):
    if existing is None:
        raise ValueError("Ship of Harkinian has no save in this slot to update yet")
    doc = json.loads(existing)
    if not raw:
        return existing
    S.merge_json(doc["sections"]["base"]["data"], S.unpack(OOT_SAVE, raw))
    return _dump_like(doc, existing)


# --------------------------------------------------------------------------- Majora's Mask

MM_EQUIPS = [("buttonItems", "u8", (4, 4)), ("cButtonSlots", "u8", (4, 4)), ("equipment", "u16")]
MM_SCENE = [("chest", "u32"), ("switch0", "u32"), ("switch1", "u32"), ("clearedRoom", "u32"),
            ("collectible", "u32"), ("unk_14", "u32"), ("rooms", "u32")]
MM_SAVE = [
    ("entrance", "s32"), ("equippedMask", "u8"), ("isFirstCycle", "u8"), ("unk_06", "u8"), ("linkAge", "u8"),
    ("cutsceneIndex", "s32"), ("time", "u16"), ("owlSaveLocation", "u16"), ("isNight", "s32"),
    ("timeSpeedOffset", "s32"), ("day", "s32"), ("eventDayCount", "s32"), ("playerForm", "u8"),
    ("snowheadCleared", "u8"), ("hasTatl", "u8"), ("_isOwlSave", "raw", 1),
    ("saveInfo", [
        ("playerData", [
            ("_newf", "raw", 6), ("threeDayResetCount", "u16"), ("playerName", "u8", 8),
            ("healthCapacity", "s16"), ("health", "s16"), ("magicLevel", "s8"), ("magic", "s8"),
            ("rupees", "s16"), ("swordHealth", "u16"), ("tatlTimer", "u16"), ("isMagicAcquired", "u8"),
            ("isDoubleMagicAcquired", "u8"), ("doubleDefense", "u8"), ("unk_1F", "u8"), ("unk_20", "u8"),
            ("_pad21", "raw", 1), ("owlActivationFlags", "u16"), ("unk_24", "u8"), ("_pad25", "raw", 1),
            ("savedSceneId", "s16")]),
        ("equips", MM_EQUIPS), ("_pad4C", "raw", 2),
        ("inventory", [
            ("items", "u8", 48), ("ammo", "s8", 24), ("upgrades", "u32"), ("questItems", "u32"),
            ("dungeonItems", "u8", 10), ("dungeonKeys", "s8", 9), ("defenseHearts", "s8"),
            ("strayFairies", "s8", 10), ("dekuPlaygroundPlayerName", "u8", (3, 8)), ("_padinv", "raw", 2)]),
        ("permanentSceneFlags", MM_SCENE, 120), ("unk_DF4", "u8", 0x54),
        ("dekuPlaygroundHighScores", "u32", 3), ("pictoFlags0", "u32"), ("pictoFlags1", "u32"),
        ("unk_E5C", "u32"), ("unk_E60", "u32"), ("unk_E64", "u32", 7), ("scenesVisible", "u32", 7),
        ("skullTokenCount", "u32"), ("unk_EA0", "u32"), ("unk_EA4", "u32"), ("unk_EA8", "u32", 2),
        ("stolenItems", "u32"), ("unk_EB4", "u32"), ("highScores", "u32", 7), ("weekEventReg", "u8", 100),
        ("regionsVisited", "u32"), ("worldMapCloudVisibility", "u32"), ("unk_F40", "u8"),
        ("scarecrowSpawnSongSet", "u8"), ("scarecrowSpawnSong", "u8", 128), ("bombersCaughtNum", "s8"),
        ("bombersCaughtOrder", "s8", 5), ("lotteryCodes", "s8", (3, 3)), ("spiderHouseMaskOrder", "s8", 6),
        ("bomberCode", "s8", 5),
        ("horseData", [("sceneId", "s16"), ("pos", [("x", "s16"), ("y", "s16"), ("z", "s16")]), ("yaw", "s16")]),
        ("_checksum", "raw", 2)]),
]
MM_SAVE_SIZE = S.size_of(MM_SAVE)
assert MM_SAVE_SIZE == 0x100C, hex(MM_SAVE_SIZE)
MM_OWL = [
    ("save", MM_SAVE), ("eventInf", "u8", 8), ("unk_1014", "u8"), ("bButtonStatus", "u8"), ("jinxTimer", "u16"),
    ("rupeeAccumulator", "s16"), ("bottleTimerStates", "u8", 6), ("bottleTimerStartOsTimes", "u64", 6),
    ("bottleTimerTimeLimits", "u64", 6), ("bottleTimerCurTimes", "u64", 6),
    ("bottleTimerPausedOsTimes", "u64", 6), ("pictoPhotoI5", "u8", 11200),
]
MM_OWL_SIZE = 0x3CA0                              # the owl save context, up to fileNum
MM_OWL += [("_rest", "raw", MM_OWL_SIZE - S.size_of(MM_OWL))]
MM_NORMAL = {1: (0x0000, 0x2000), 2: (0x4000, 0x6000)}
MM_OWLS = {1: (0x8000, 0xC000), 2: (0x10000, 0x14000)}
MM_NEWF = b"ZELDA3"
MM_CHK = 0x100A
MM_SAVE_TEMPLATE = S.unpack(MM_SAVE, bytes(MM_SAVE_SIZE))
MM_OWL_TEMPLATE = S.unpack(MM_OWL, bytes(MM_OWL_SIZE))


def _mm_checksum(b):
    b = bytearray(b)
    b[MM_CHK:MM_CHK + 2] = b"\0\0"
    return sum(b) & 0xFFFF


def _mm_valid(b, size):
    return b[0x24:0x2A] == MM_NEWF and _mm_checksum(b[:size]) == struct.unpack_from(">H", b, MM_CHK)[0]


def _mm_read(chip, offsets, size):
    seen = False
    for off in offsets:
        b = chip[off:off + size]
        if b[0x24:0x2A] == MM_NEWF:
            seen = True
            if _mm_valid(b, size):
                return b
    if seen:
        raise ValueError(f"Majora's Mask save at {offsets[0]:#x} fails its checksum (damaged save)")
    return None


def mm_check(chip):
    """Every save in a flash image passes its checksum (raises otherwise)."""
    for slot in MM_NORMAL:
        _mm_read(chip, MM_NORMAL[slot], MM_SAVE_SIZE)
        _mm_read(chip, MM_OWLS[slot], MM_OWL_SIZE)


def mm_raw_from_chip(chip, slot):
    """One file's normal save + owl save (common form); an empty part is all zeros."""
    if len(chip) != 0x20000:
        raise ValueError("not a Majora's Mask flash save")
    normal = _mm_read(chip, MM_NORMAL[slot], MM_SAVE_SIZE)
    owl = _mm_read(chip, MM_OWLS[slot], MM_OWL_SIZE)
    if normal is None and owl is None:
        return b""
    return (S.canonical(MM_SAVE, normal) if normal else bytes(MM_SAVE_SIZE)) + \
        (S.canonical(MM_OWL, owl) if owl else bytes(MM_OWL_SIZE))


def mm_chip_with(chip, slot, raw):
    chip = bytearray(chip if chip and len(chip) == 0x20000 else b"\xff" * 0x20000)
    if not raw:
        return bytes(chip)
    normal, owl = raw[:MM_SAVE_SIZE], raw[MM_SAVE_SIZE:]
    for part, offsets, schema, size, is_owl in ((normal, MM_NORMAL[slot], MM_SAVE, MM_SAVE_SIZE, 0),
                                                 (owl, MM_OWLS[slot], MM_OWL, MM_OWL_SIZE, 1)):
        if not any(part):
            if is_owl:                            # no owl save any more: clear the stale one
                for off in offsets:
                    chip[off:off + size] = bytes(size)
            continue
        old = _mm_read(chip, offsets, size)
        new = bytearray(S.pack(schema, S.unpack(schema, part), old or bytes(size)))
        new[0x24:0x2A] = MM_NEWF
        if old is None:
            new[0x23] = is_owl                    # a new save; an existing one keeps its own byte
        struct.pack_into(">H", new, MM_CHK, _mm_checksum(new))
        for off in offsets:
            chip[off:off + size] = new
    return bytes(chip)


def ship_raw(data):
    """2 Ship 2 Harkinian's JSON save as the common form."""
    doc = json.loads(data)
    if doc.get("type") != "2S2H_SAVE":
        raise ValueError("not a 2 Ship 2 Harkinian save")
    if doc.get("version") not in (5,):
        raise ValueError(f"2Ship save version {doc.get('version')} has not been checked yet")
    normal = doc["newCycleSave"]["save"]
    owl = doc.get("owlSave") or {}
    has_owl = (owl.get("save") or {}).get("saveInfo", {}).get("playerData", {}).get("newf") == list(MM_NEWF)
    n = S.pack(MM_SAVE, _fill(S.subset(normal, MM_SAVE_TEMPLATE), MM_SAVE_TEMPLATE))
    o = S.pack(MM_OWL, _fill(S.subset(owl, MM_OWL_TEMPLATE), MM_OWL_TEMPLATE)) if has_owl else bytes(MM_OWL_SIZE)
    return n + o


def ship_with(raw, existing):
    if existing is None:
        raise ValueError("2 Ship 2 Harkinian has no save in this slot to update yet")
    doc = json.loads(existing)
    if not raw:
        return existing
    normal, owl = raw[:MM_SAVE_SIZE], raw[MM_SAVE_SIZE:]
    S.merge_json(doc["newCycleSave"]["save"], S.unpack(MM_SAVE, normal))
    if any(owl):
        doc.setdefault("owlSave", {})
        S.merge_json(doc["owlSave"], S.unpack(MM_OWL, owl))
        doc["owlSave"]["save"]["saveInfo"]["playerData"]["newf"] = list(MM_NEWF)
        doc["owlSave"]["save"]["isOwlSave"] = 1
    elif isinstance((doc.get("owlSave") or {}).get("save"), dict):
        doc["owlSave"]["save"]["saveInfo"]["playerData"]["newf"] = [0] * 6
    return _dump_like(doc, existing)


# --------------------------------------------------------------------------- helpers

def _fill(vals, template):
    """Missing JSON values (None) fall back to the template's zeros."""
    if isinstance(template, dict):
        vals = vals if isinstance(vals, dict) else {}
        return {k: _fill(vals.get(k), t) for k, t in template.items()}
    if isinstance(template, list):
        vals = vals if isinstance(vals, list) else []
        return [_fill(vals[i] if i < len(vals) else None, t) for i, t in enumerate(template)]
    return template if vals is None else vals


def _dump_like(doc, original):
    """Write JSON the way the port did (indentation, key order kept from its own file)."""
    text = original.decode("utf-8") if isinstance(original, bytes) else original
    indent = 4
    for line in text.splitlines()[1:3]:
        stripped = len(line) - len(line.lstrip(" "))
        if stripped:
            indent = stripped
            break
    out = json.dumps(doc, indent=indent, ensure_ascii=False)
    if text.endswith("\n"):
        out += "\n"
    return out.encode("utf-8")


def json_equal(a, b):
    try:
        return json.loads(a) == json.loads(b)
    except ValueError:
        return a == b


# --------------------------------------------------------------------------- new slot files
# A port's file for a slot it has never used is made from one of its own files for another slot,
# so the layout and versions are ones that port wrote itself. Everything that belongs to that
# other file is emptied first: the save itself, and the port's own extras (stats, trackers,
# randomizer data, d-pad items). Then the save is written in like any update.

def _blank_like(v, key=""):
    if isinstance(v, dict):
        return {k: _blank_like(x, k) for k, x in v.items()}
    if isinstance(v, list):
        return [_blank_like(x, key) for x in v]
    if isinstance(v, bool):
        return False
    if isinstance(v, (int, float)):
        return 0
    if isinstance(v, str):
        return v if key.startswith("buildVersion") else ""
    return v


def soh_blank(template):
    doc = json.loads(template)
    if (doc.get("sections") or {}).get("base") is None:
        raise ValueError("that Ship of Harkinian file has no save section to copy the layout from")
    for name, sec in doc["sections"].items():
        if isinstance(sec, dict) and "data" in sec:
            lang = sec["data"].get("filenameLanguage") if name == "base" else None
            sec["data"] = _blank_like(sec["data"])
            if lang is not None:
                sec["data"]["filenameLanguage"] = lang       # the player's language setting
    return _dump_like(doc, template)


def ship_blank(template):
    doc = json.loads(template)
    if doc.get("version") != 5 or "newCycleSave" not in doc:
        raise ValueError("that 2 Ship 2 Harkinian file is not a version it can be made from")
    save = doc["newCycleSave"]["save"]
    info = save.get("shipSaveInfo")
    doc["newCycleSave"]["save"] = _blank_like(save)
    if isinstance(info, dict):                               # 2 Ship's own "nothing" values
        blank = json.loads(json.dumps(info))
        for k in ("dpadEquips",):
            if k in blank:
                blank[k] = {kk: [[255] * len(row) for row in vv] for kk, vv in blank[k].items()}
        if "pauseSaveEntrance" in blank:
            blank["pauseSaveEntrance"] = -1
        doc["newCycleSave"]["save"]["shipSaveInfo"] = blank
    if isinstance(doc.get("owlSave"), dict):
        doc["owlSave"] = _blank_like(doc["owlSave"])
    return _dump_like(doc, template)
