"""Tests for Client.txt parser, BuildPlanner .build reader, and PoB2 decoder."""

from __future__ import annotations

import base64
import json
import zlib

from poe2_companion.build_planner import decode_pob2_code, list_build_files, parse_build_file
from poe2_companion.client_log import parse_client_log

SAMPLE_CLIENT_TXT = """\
2026/12/21 20:00:01 12345 [INFO Client 100] Generating level 45 area "G1_town"
2026/12/21 20:05:11 12346 [INFO Client 100] : ExileHero (Master at Arms) is now level 47
2026/12/21 20:07:30 12347 [INFO Client 100] : ExileHero has been slain.
2026/12/21 20:10:00 12348 [INFO Client 100] @From TraderOne: Hi, I would like to buy your Greentusk
2026/12/21 20:12:45 12349 [INFO Client 100] : ExileHero (Master at Arms) is now level 48
"""

SAMPLE_POB_XML = """\
<PathOfBuilding2>
  <Build level="48" className="Duelist" ascendClassName="Master at Arms" />
  <Skills>
    <Skill label="Main" enabled="true">
      <Gem skillId="Eviscerate" nameSpec="Eviscerate" level="13" quality="0" enabled="true" />
    </Skill>
  </Skills>
  <Items>
    <Item id="1">Item Class: Helmets
Rarity: Rare
Skull Veil
Commander Greathelm
--------
Requirements:
Level: 44
--------
+93 to maximum Life
+39% to Fire Resistance
+30% to Cold Resistance
</Item>
    <Slot name="Helmet" itemId="1" />
  </Items>
</PathOfBuilding2>
"""


def test_parse_client_log(tmp_path):
    log_file = tmp_path / "Client.txt"
    log_file.write_text(SAMPLE_CLIENT_TXT, encoding="utf-8")

    summary = parse_client_log(log_file, character_name="ExileHero")
    assert len(summary["characters"]) == 1
    char = summary["characters"][0]
    assert char["level"] == 48
    assert char["ascendancy"] == "Master at Arms"
    assert char["deaths_in_tail"] == 1
    assert len(summary["recent_whispers"]) == 1
    assert summary["recent_areas"][0]["area_level"] == 45


def test_parse_build_file(tmp_path):
    build_file = tmp_path / "Demo.build"
    build_file.write_text(
        json.dumps(
            {
                "title": "Demo Swap",
                "author": "TheoryCrafter",
                "loadouts": [
                    {
                        "name": "Swap",
                        "ascendancy": "Duelist1",
                        "passives": [{"id": "n1", "weapon_set": "main"}, {"id": "n2", "weapon_set": "set2"}],
                        "skills": [{"id": "Eviscerate", "weapon_set": "set1", "supports": [{"id": "Momentum"}]}],
                        "items": [{"slot": "Weapon1", "name": "Demo Sword", "rarity": "Rare"}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    files = list_build_files(tmp_path)
    assert len(files) == 1
    parsed = parse_build_file(build_file)
    assert parsed["title"] == "Demo Swap"
    assert parsed["loadouts"][0]["passive_count"] == 2


def test_decode_pob2_share_code():
    compressed = zlib.compress(SAMPLE_POB_XML.encode("utf-8"))
    code = base64.urlsafe_b64encode(compressed).decode("ascii").rstrip("=")
    decoded = decode_pob2_code(code)
    assert decoded["build"]["level"] == 48
    assert decoded["build"]["ascendancy"] == "Master at Arms"
    assert decoded["skills"][0]["gems"][0]["name"] == "Eviscerate"
    assert decoded["equipped_slots"]["Helmet"]["stat_contributions"]["life"] == 93.0


def test_parse_maxroll_root_build_file(tmp_path):
    build_file = tmp_path / "MaxrollDemo.build"
    build_file.write_text(
        json.dumps(
            {
                "name": "Demo Maxroll Build",
                "author": "PlannerAuthor",
                "link": "https://maxroll.gg/poe2/planner/example",
                "description": "<s>{- Fast clear}",
                "ascendancy": "Duelist1",
                "passives": [{"id": "n1", "weapon_set": 1}, {"id": "n2", "weapon_set": 2}],
                "skills": [
                    {
                        "id": "Metadata/Items/Gem/SkillGemEviscerate",
                        "level_interval": [0, 100],
                        "support_skills": [{"id": "Metadata/Items/Gems/SupportGemMomentum"}],
                    }
                ],
                "inventory_slots": [
                    {
                        "inventory_id": "Weapon2",
                        "unique_name": "Greentusk",
                        "level_interval": [0, 100],
                        "additional_text": "<rgb(175, 96, 37)>{<b>{<m>{Greentusk}}}\r\n\r\n<b>{Priority}",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    parsed = parse_build_file(build_file)
    assert parsed["title"] == "Demo Maxroll Build"
    assert parsed["source"] == "https://maxroll.gg/poe2/planner/example"
    assert len(parsed["loadouts"]) == 1
    ld = parsed["loadouts"][0]
    assert ld["passive_count"] == 2
    assert ld["skills"][0]["supports"] == ["Metadata/Items/Gems/SupportGemMomentum"]
    assert ld["items"][0]["name"] == "Greentusk"
    assert ld["items"][0]["rarity"] == "Unique"
