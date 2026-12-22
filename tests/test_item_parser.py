"""Tests for PoE2 Ctrl+C item parser and character gear summarization."""

from __future__ import annotations

from poe2_companion.config import load_config
from poe2_companion.item_parser import parse_item_text, parse_multiple_items
from poe2_companion.local_state import LocalStateStore, summarize_character_gear

SAMPLE_SWORD = """Item Class: Two Hand Swords
Rarity: Rare
Plague Gutter
Arming Longsword
--------
Quality: +20% (augmented)
Physical Damage: 135-281 (augmented)
Lightning Damage: 1-74 (augmented)
Critical Hit Chance: 5.00%
Attacks per Second: 1.33 (augmented)
--------
Requirements:
Level: 48
Str: 82
Dex: 58
--------
Sockets: S S
--------
Item Level: 52
--------
85% increased Physical Damage
Adds 6 to 12 Physical Damage
Adds 1 to 74 Lightning Damage
11% increased Attack Speed
Leeches 6.37% of Physical Damage as Mana
"""

SAMPLE_CHEST = """Item Class: Body Armours
Rarity: Rare
Victory Cloak
Juggernaut Plate
--------
Armour: 521 (augmented)
--------
Requirements:
Level: 45
Str: 95
--------
Item Level: 50
--------
+108 to maximum Life
+36 to Spirit
+24% to Fire Resistance
+26% to Cold Resistance
+20% to Lightning Resistance
"""

SAMPLE_RING = """Item Class: Rings
Rarity: Rare
Vortex Band
Prismatic Ring
--------
Requirements:
Level: 40
--------
Item Level: 46
--------
+10% to all Elemental Resistances (implicit)
--------
+75 to maximum Life
+18 to Dexterity
+22% to Fire and Chaos Resistances
"""

SAMPLE_UNIQUE = """Item Class: One Hand Swords
Rarity: Unique
Greentusk
Sanctuary Sword
--------
Physical Damage: 32-60
Critical Hit Chance: 5.00%
Attacks per Second: 1.54 (augmented)
--------
Requirements:
Level: 38
Str: 45
Dex: 55
--------
14% increased Attack Speed
+18 to Dexterity
"""


def test_parse_2h_sword_dps():
    parsed = parse_item_text(SAMPLE_SWORD)
    assert parsed["inferred_slot"] == "Weapon1"
    assert parsed["pdps"] == 276.6
    assert parsed["edps"] == 49.9
    assert parsed["total_dps"] == 326.5
    assert parsed["requirements"] == {"level": 48, "str": 82, "dex": 58}


def test_parse_multiple_items_and_summarize(tmp_path, monkeypatch):
    monkeypatch.setenv("POE2_STATE_DIR", str(tmp_path))
    cfg = load_config()
    store = LocalStateStore(cfg)

    batch = "\n\n".join([SAMPLE_SWORD, SAMPLE_CHEST, SAMPLE_RING, SAMPLE_UNIQUE])
    items = parse_multiple_items(batch)
    assert len(items) == 4

    res = store.save_character_items("ExileHero", items)
    assert set(res["assigned_slots"]) == {"Weapon1", "BodyArmour", "Ring1", "Weapon2"}

    summary = summarize_character_gear(res["character"]["equipment"], res_penalty=20)
    assert summary["totals"]["gear_life"] == 183.0
    assert summary["totals"]["gear_spirit"] == 36.0
    assert summary["totals"]["gear_dex"] == 36.0
    assert summary["totals"]["fire_res_from_gear"] == 56.0
    assert summary["totals"]["cold_res_from_gear"] == 36.0
    assert summary["totals"]["lightning_res_from_gear"] == 30.0
    assert summary["totals"]["chaos_res_from_gear"] == 22.0
    assert summary["net_resistances_estimate"]["fire"] == 36.0
    assert summary["deficit_to_75_cap"]["fire"] == 39.0
    assert summary["best_weapon_pdps"] == 276.6
    assert "Boots" in summary["missing_core_slots"]
