"""End-to-end MCP stdio protocol & tool execution tests for poe2-companion."""

from __future__ import annotations

import json
import os
import sys

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

SAMPLE_GLOVES = """Item Class: Gloves
Rarity: Rare
Maelstrom Paw
Fine Bracers
--------
Evasion Rating: 553
--------
Requirements:
Level: 45
--------
+90 to maximum Life
+2 to Level of all Melee Skills
+25% to Cold Resistance
+15% to Lightning Resistance
"""


@pytest.mark.asyncio
async def test_mcp_stdio_handshake_and_tools(tmp_path):
    env = dict(os.environ)
    env["HOME"] = str(tmp_path)
    env["POE2_CDP_DISABLE"] = "1"
    env["POE2_STATE_DIR"] = str(tmp_path)
    env["POE2_DEFAULT_ACCOUNT"] = "exile#1234"
    env["POE2_DEFAULT_LEAGUE"] = "Standard"

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "poe2_companion.mcp_server", "--transport", "stdio"],
        env=env,
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools_res = await session.list_tools()
            tool_names = {t.name for t in tools_res.tools}
            assert {
                "get_status",
                "inspect_chrome_poe_tabs",
                "get_character",
                "get_stash",
                "import_character_items",
                "capture_clipboard_item",
                "search_trade_upgrades",
            }.issubset(tool_names)

            status_res = await session.call_tool("get_status", {})
            status_json = json.loads(status_res.content[0].text)
            assert status_json["ok"] is True
            assert status_json["defaults"]["account"] == "exile#1234"

            imp_res = await session.call_tool(
                "import_character_items",
                {"character_name": "ExileHero", "raw_items_text": SAMPLE_GLOVES},
            )
            imp_json = json.loads(imp_res.content[0].text)
            assert imp_json["ok"] is True
            assert imp_json["assigned_slots"] == ["Gloves"]
            assert imp_json["gear_summary"]["totals"]["gear_life"] == 90.0
            assert imp_json["gear_summary"]["totals"]["plus_melee_skills"] == 2.0

            char_res = await session.call_tool("get_character", {"character_name": "ExileHero"})
            char_json = json.loads(char_res.content[0].text)
            assert char_json["ok"] is True
            assert "Gloves" in char_json["local_character"]["equipment"]
