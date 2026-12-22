"""Parser and stat aggregator for Path of Exile 2 Ctrl+C and PoB2 item blocks."""

from __future__ import annotations

import re
from typing import Any

_SECTION_SEP = re.compile(r"\r?\n--------\r?\n")
_MULTI_SEP = re.compile(r"\r?\n={4,}\r?\n|\r?\n\s*\r?\n(?=Item Class:)")

_RE_RANGE = re.compile(r"(\d+)\s*-\s*(\d+)")
_RE_NUM = re.compile(r"[-+]?\d+(?:\.\d+)?")
_RE_INT = re.compile(r"\d+")

_SLOT_BY_CLASS: dict[str, str] = {
    "two hand swords": "Weapon1",
    "two hand axes": "Weapon1",
    "two hand maces": "Weapon1",
    "quarterstaves": "Weapon1",
    "staves": "Weapon1",
    "bows": "Weapon1",
    "crossbows": "Weapon1",
    "one hand swords": "Weapon2",
    "one hand axes": "Weapon2",
    "one hand maces": "Weapon2",
    "daggers": "Weapon2",
    "claws": "Weapon2",
    "spears": "Weapon1",
    "wands": "Weapon1",
    "sceptres": "Offhand1",
    "shields": "Offhand1",
    "bucklers": "Offhand1",
    "quivers": "Offhand1",
    "focuses": "Offhand1",
    "foci": "Offhand1",
    "talismans": "Weapon3",
    "body armours": "BodyArmour",
    "helmets": "Helmet",
    "gloves": "Gloves",
    "boots": "Boots",
    "belts": "Belt",
    "amulets": "Amulet",
    "rings": "Ring1",
    "charms": "Charm1",
    "life flasks": "Flask1",
    "mana flasks": "Flask2",
    "jewels": "Jewel",
}


def infer_slot(item_class: str) -> str:
    """Infer a default equipment slot name from PoE2's `Item Class:` line."""
    return _SLOT_BY_CLASS.get(item_class.strip().lower(), "Inventory")


def _clean_tag(line: str) -> tuple[str, str]:
    """Strip PoE2 `(implicit)` / `(enchant)` / `(rune)` / `(fractured)` suffixes."""
    m = re.search(r"\s*\((implicit|enchant|rune|fractured|desecrated)\)\s*$", line, re.I)
    if not m:
        return line.strip(), "explicit"
    return line[: m.start()].strip(), m.group(1).lower()


def _parse_damage_ranges(line: str) -> list[tuple[float, float]]:
    return [(float(a), float(b)) for a, b in _RE_RANGE.findall(line)]


def compute_mod_contributions(mods: list[str]) -> dict[str, float]:
    """Extract key defensive, life, spirit, resistance, and attribute totals from mod lines."""
    totals: dict[str, float] = {
        "life": 0.0,
        "spirit": 0.0,
        "str": 0.0,
        "dex": 0.0,
        "int": 0.0,
        "fire_res": 0.0,
        "cold_res": 0.0,
        "lightning_res": 0.0,
        "chaos_res": 0.0,
        "movement_speed": 0.0,
        "plus_melee_skills": 0.0,
        "attack_speed_pct": 0.0,
    }

    for raw_line in mods:
        line, _ = _clean_tag(raw_line)
        low = line.lower()

        if m := re.match(r"^\+?(\d+)\s+to maximum life$", low):
            totals["life"] += float(m.group(1))
            continue
        if m := re.match(r"^\+?(\d+)\s+to spirit$", low):
            totals["spirit"] += float(m.group(1))
            continue
        if m := re.match(r"^(\d+)% increased movement speed$", low):
            totals["movement_speed"] += float(m.group(1))
            continue
        if m := re.match(r"^\+?(\d+) to level of all melee skills$", low):
            totals["plus_melee_skills"] += float(m.group(1))
            continue
        if m := re.match(r"^(\d+)% increased attack speed$", low):
            totals["attack_speed_pct"] += float(m.group(1))
            continue

        # Single / dual / all attributes
        if m := re.match(r"^\+?(\d+)\s+to all attributes$", low):
            val = float(m.group(1))
            totals["str"] += val
            totals["dex"] += val
            totals["int"] += val
            continue
        if m := re.match(r"^\+?(\d+)\s+to (.+)$", low):
            val = float(m.group(1))
            rest = m.group(2)
            if "resistance" in rest:
                if "all elemental resistances" in rest:
                    totals["fire_res"] += val
                    totals["cold_res"] += val
                    totals["lightning_res"] += val
                else:
                    if "fire" in rest:
                        totals["fire_res"] += val
                    if "cold" in rest:
                        totals["cold_res"] += val
                    if "lightning" in rest:
                        totals["lightning_res"] += val
                    if "chaos" in rest:
                        totals["chaos_res"] += val
                continue
            if any(attr in rest for attr in ("strength", "dexterity", "intelligence")):
                if "strength" in rest:
                    totals["str"] += val
                if "dexterity" in rest:
                    totals["dex"] += val
                if "intelligence" in rest:
                    totals["int"] += val
                continue

        # PoE2 resistance mods without leading 'to' or formatted with '%' first
        if m := re.match(r"^([+-]?\d+)% to (.+?) resistances?$", low):
            val = float(m.group(1))
            rest = m.group(2)
            if "all elemental" in rest:
                totals["fire_res"] += val
                totals["cold_res"] += val
                totals["lightning_res"] += val
            else:
                if "fire" in rest:
                    totals["fire_res"] += val
                if "cold" in rest:
                    totals["cold_res"] += val
                if "lightning" in rest:
                    totals["lightning_res"] += val
                if "chaos" in rest:
                    totals["chaos_res"] += val

    return {k: round(v, 2) for k, v in totals.items()}


def parse_item_text(raw_text: str) -> dict[str, Any]:
    """Parse a single Path of Exile 2 Ctrl+C or PoB2 item text block into structured JSON."""
    text = raw_text.strip()
    if not text:
        raise ValueError("Empty item text.")

    sections = [s.strip() for s in _SECTION_SEP.split(text) if s.strip()]
    header_lines = [ln.strip() for ln in sections[0].splitlines() if ln.strip()]

    item_class = ""
    rarity = "Normal"
    header_rest: list[str] = []
    for ln in header_lines:
        if ln.startswith("Item Class:"):
            item_class = ln.split(":", 1)[1].strip()
        elif ln.startswith("Rarity:"):
            rarity = ln.split(":", 1)[1].strip()
        else:
            header_rest.append(ln)

    if len(header_rest) >= 2:
        name = header_rest[0]
        base_type = header_rest[1]
    elif len(header_rest) == 1:
        name = header_rest[0]
        base_type = header_rest[0]
    else:
        name = ""
        base_type = ""

    props: dict[str, Any] = {}
    requirements: dict[str, int] = {}
    item_level: int | None = None
    sockets: str = ""
    corrupted = False
    implicit_mods: list[str] = []
    rune_mods: list[str] = []
    fractured_mods: list[str] = []
    enchant_mods: list[str] = []
    explicit_mods: list[str] = []
    flavour_or_notes: list[str] = []

    phys_dmg: tuple[float, float] | None = None
    ele_dmg_ranges: list[tuple[float, float]] = []
    chaos_dmg: tuple[float, float] | None = None
    aps: float | None = None
    crit_chance: float | None = None

    for sec in sections[1:]:
        lines = [ln.strip() for ln in sec.splitlines() if ln.strip()]
        if not lines:
            continue

        if lines[0].startswith("Requirements:"):
            for req_ln in lines[1:]:
                if ":" in req_ln:
                    k, v = req_ln.split(":", 1)
                    if m := _RE_INT.search(v):
                        requirements[k.strip().lower().rstrip(".")] = int(m.group(0))
            continue

        if len(lines) == 1 and lines[0].startswith("Item Level:"):
            if m := _RE_INT.search(lines[0]):
                item_level = int(m.group(0))
            continue

        if len(lines) == 1 and lines[0].startswith("Sockets:"):
            sockets = lines[0].split(":", 1)[1].strip()
            continue

        if len(lines) == 1 and lines[0] == "Corrupted":
            corrupted = True
            continue

        # Check if this section is a property block (contains Property: Value lines)
        prop_lines = 0
        for ln in lines:
            if ":" in ln and any(
                ln.startswith(prefix)
                for prefix in (
                    "Quality:",
                    "Physical Damage:",
                    "Elemental Damage:",
                    "Cold Damage:",
                    "Fire Damage:",
                    "Lightning Damage:",
                    "Chaos Damage:",
                    "Critical Hit Chance:",
                    "Attacks per Second:",
                    "Armour:",
                    "Evasion Rating:",
                    "Energy Shield:",
                    "Spirit:",
                    "Block chance:",
                    "Weapon Range:",
                    "Reload Time:",
                    "Charm Slots:",
                )
            ):
                prop_lines += 1

        if prop_lines > 0:
            for ln in lines:
                if ":" not in ln:
                    continue
                k, v = [p.strip() for p in ln.split(":", 1)]
                props[k] = v
                if k == "Physical Damage":
                    ranges = _parse_damage_ranges(v)
                    if ranges:
                        phys_dmg = ranges[0]
                elif k in ("Elemental Damage", "Fire Damage", "Cold Damage", "Lightning Damage"):
                    ele_dmg_ranges.extend(_parse_damage_ranges(v))
                elif k == "Chaos Damage":
                    ranges = _parse_damage_ranges(v)
                    if ranges:
                        chaos_dmg = ranges[0]
                elif k == "Attacks per Second":
                    if m := _RE_NUM.search(v):
                        aps = float(m.group(0))
                elif k == "Critical Hit Chance":
                    if m := _RE_NUM.search(v):
                        crit_chance = float(m.group(0))
            continue

        # Otherwise treat section as mod lines (or flavour text if all explicit already seen and quoted)
        if any(re.search(r"\((implicit|enchant|rune|fractured|desecrated)\)$", ln, re.I) for ln in lines):
            for ln in lines:
                cleaned, kind = _clean_tag(ln)
                if kind == "implicit":
                    implicit_mods.append(cleaned)
                elif kind == "rune":
                    rune_mods.append(cleaned)
                elif kind == "fractured":
                    fractured_mods.append(cleaned)
                elif kind in ("enchant", "desecrated"):
                    enchant_mods.append(cleaned)
                else:
                    explicit_mods.append(cleaned)
            continue

        if explicit_mods and all(not _RE_INT.search(ln) for ln in lines):
            flavour_or_notes.extend(lines)
        else:
            explicit_mods.extend(lines)

    pdps = round(((phys_dmg[0] + phys_dmg[1]) / 2.0) * aps, 1) if phys_dmg and aps else None
    edps = (
        round(sum(((a + b) / 2.0) for a, b in ele_dmg_ranges) * aps, 1)
        if ele_dmg_ranges and aps
        else 0.0
    )
    cdps = round(((chaos_dmg[0] + chaos_dmg[1]) / 2.0) * aps, 1) if chaos_dmg and aps else 0.0
    total_dps = round((pdps or 0.0) + edps + cdps, 1) if aps else None

    all_stat_mods = implicit_mods + rune_mods + fractured_mods + enchant_mods + explicit_mods
    contributions = compute_mod_contributions(all_stat_mods)
    # Include implicit/property spirit if present on Sceptre/Amulet/Chest
    if "Spirit" in props and contributions["spirit"] == 0:
        if m := _RE_INT.search(props["Spirit"]):
            contributions["spirit"] = float(m.group(0))

    parsed: dict[str, Any] = {
        "item_class": item_class,
        "inferred_slot": infer_slot(item_class),
        "rarity": rarity,
        "name": name,
        "base_type": base_type,
        "item_level": item_level,
        "sockets": sockets,
        "corrupted": corrupted,
        "requirements": requirements,
        "properties": props,
        "pdps": pdps,
        "edps": edps if total_dps is not None else None,
        "total_dps": total_dps,
        "crit_chance": crit_chance,
        "aps": aps,
        "implicit_mods": implicit_mods,
        "rune_mods": rune_mods,
        "fractured_mods": fractured_mods,
        "enchant_mods": enchant_mods,
        "explicit_mods": explicit_mods,
        "stat_contributions": contributions,
        "raw_text": text,
    }
    if flavour_or_notes:
        parsed["notes"] = flavour_or_notes
    return parsed


def parse_multiple_items(raw_text: str) -> list[dict[str, Any]]:
    """Parse one or more PoE2 Ctrl+C item blocks separated by blank lines before `Item Class:` or `====`."""
    blocks = [b.strip() for b in _MULTI_SEP.split(raw_text.strip()) if b.strip()]
    return [parse_item_text(block) for block in blocks]
