"""Tests for Tier 0 Chrome DevTools Protocol (CDP) discovery, guardrails, and normalization."""

from __future__ import annotations

import asyncio
import json
import socket

import pytest
import websockets.asyncio.server

from poe2_companion.cdp import (
    CDPChallengeError,
    CDPClient,
    discover_cdp_endpoint,
    fetch_character_items_via_cdp,
    is_allowed_poe_url,
    normalize_character_window_item,
)
from poe2_companion.local_state import summarize_character_gear


def test_strict_poe_url_filter():
    assert is_allowed_poe_url("https://www.pathofexile.com/my-account")
    assert is_allowed_poe_url("https://pathofexile2.com/trade2")
    assert is_allowed_poe_url("https://www.pathofexile2.com/")
    assert not is_allowed_poe_url("https://google.com/")
    assert not is_allowed_poe_url("https://evil-pathofexile.com/")
    assert not is_allowed_poe_url("http://127.0.0.1:9222/")
    assert not is_allowed_poe_url("javascript:alert(1)")


def test_devtools_active_port_discovery(tmp_path, monkeypatch):
    # Isolate HOME and bridge port so live host Chrome/bridge doesn't interfere
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("POE2_CDP_BRIDGE_PORT", "9")

    # Find an unused closed port -> stale file must be ignored cleanly
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed_port = s.getsockname()[1]

    port_file = tmp_path / "DevToolsActivePort"
    port_file.write_text(f"{closed_port}\n/devtools/browser/stale\n", encoding="utf-8")
    monkeypatch.setenv("POE2_DEVTOOLS_ACTIVE_PORT_FILE", str(port_file))
    monkeypatch.setenv("POE2_CDP_HTTP_URL", "http://127.0.0.1:9/json/version")
    res = discover_cdp_endpoint()
    assert res["available"] is False

    # Open a real listening TCP socket -> discovery succeeds
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        open_port = srv.getsockname()[1]
        port_file.write_text(f"{open_port}\n/devtools/browser/live-id\n", encoding="utf-8")
        res = discover_cdp_endpoint()
        assert res["available"] is True
        assert res["mode"] == "devtools_active_port"
        assert res["ws_url"] == f"ws://127.0.0.1:{open_port}/devtools/browser/live-id"


def test_normalize_character_window_items():
    raw_sword = {
        "id": "w1",
        "inventoryId": "Weapon",
        "frameType": 2,
        "name": "Plague Gutter",
        "typeLine": "Arming Longsword",
        "ilvl": 52,
        "properties": [
            {"name": "Physical Damage", "values": [["135-281", 1]]},
            {"name": "Attacks per Second", "values": [["1.33", 1]]},
        ],
        "explicitMods": ["Leeches 6.37% of Physical Damage as Mana"],
    }
    raw_ring = {
        "id": "r1",
        "inventoryId": "Ring",
        "frameType": 2,
        "name": "Vortex Band",
        "typeLine": "Prismatic Ring",
        "ilvl": 46,
        "implicitMods": ["+10% to all Elemental Resistances"],
        "explicitMods": ["+75 to maximum Life", "+22% to Fire and Chaos Resistances"],
    }

    raw_flask_charm = {
        "id": "c1",
        "inventoryId": "Flask",
        "x": 2,
        "frameType": 1,
        "name": "",
        "typeLine": "Thawing Charm",
    }

    slot1, sword = normalize_character_window_item(raw_sword)
    slot2, ring = normalize_character_window_item(raw_ring)
    slot3, charm = normalize_character_window_item(raw_flask_charm)
    assert slot1 == "Weapon1"
    assert sword["pdps"] == 276.6
    assert slot2 == "Ring1"
    assert slot3 == "Charm1"
    assert charm["inferred_slot"] == "Charm1"
    assert ring["stat_contributions"]["life"] == 75.0
    assert ring["stat_contributions"]["fire_res"] == 32.0

    summary = summarize_character_gear({slot1: sword, slot2: ring}, res_penalty=0)
    assert summary["best_weapon_pdps"] == 276.6
    assert summary["totals"]["gear_life"] == 75.0


@pytest.mark.asyncio
async def test_mock_cdp_targets_challenge_and_character_fetch():
    challenge_mode = {"active": False}

    async def handler(ws):
        async for raw in ws:
            req = json.loads(raw)
            rid = req["id"]
            method = req["method"]
            params = req.get("params") or {}

            if method == "Target.getTargets":
                result = {
                    "targetInfos": [
                        {"targetId": "t-google", "type": "page", "url": "https://google.com", "title": "Google"},
                        {
                            "targetId": "t-poe2",
                            "type": "page",
                            "url": "https://pathofexile2.com/my-account/characters",
                            "title": "Characters - PoE2",
                        },
                        {
                            "targetId": "t-poe",
                            "type": "page",
                            "url": "https://www.pathofexile.com/my-account",
                            "title": "My Account",
                        },
                    ]
                }
            elif method == "Target.attachToTarget":
                result = {"sessionId": f"sess-{params['targetId']}"}
            elif method == "Runtime.evaluate":
                expr = params.get("expression", "")
                if "hasTurnstileIframe" in expr:
                    val = {
                        "title": "Just a moment..." if challenge_mode["active"] else "Path of Exile",
                        "href": "https://pathofexile2.com/my-account/characters",
                        "hasChallengeEl": challenge_mode["active"],
                        "hasTurnstileIframe": False,
                    }
                    result = {"result": {"type": "object", "value": val}}
                elif "location.origin" in expr and "document.readyState" in expr:
                    result = {
                        "result": {
                            "type": "object",
                            "value": {
                                "href": "https://pathofexile2.com/my-account/characters",
                                "origin": "https://pathofexile2.com",
                                "ready": "complete",
                            },
                        }
                    }
                elif "pinia._s.get('common.characters')" in expr and "loadCharacter" not in expr:
                    result = {"result": {"type": "boolean", "value": True}}
                elif "loadCharacter('zQ1U'" in expr:
                    detail = {
                        "id": "e4be41a2",
                        "name": "ExileHero",
                        "level": 50,
                        "class": "Master at Arms",
                        "league": "Standard",
                        "equipment": [
                            {
                                "id": "i1",
                                "inventoryId": "BodyArmour",
                                "frameType": 2,
                                "name": "Victory Cloak",
                                "typeLine": "Juggernaut Plate",
                                "explicitMods": ["+108 to maximum Life", "+30% to Fire Resistance"],
                            }
                        ],
                        "inventory": [
                            {
                                "id": "i2",
                                "inventoryId": "MainInventory",
                                "frameType": 5,
                                "name": "",
                                "typeLine": "Exalted Orb",
                            }
                        ],
                        "skills": [],
                        "jewels": [],
                        "passives": {},
                    }
                    result = {"result": {"type": "object", "value": detail}}
                else:
                    # Simulate same-origin /character-window/get-items response (realm=pc)
                    payload = {
                        "character": {"name": "ExileHero", "level": 49, "class": "Warden", "league": "Standard"},
                        "items": [
                            {
                                "id": "i1",
                                "inventoryId": "BodyArmour",
                                "frameType": 2,
                                "name": "Victory Cloak",
                                "typeLine": "Juggernaut Plate",
                                "explicitMods": ["+108 to maximum Life", "+30% to Fire Resistance"],
                            },
                            {
                                "id": "i2",
                                "inventoryId": "MainInventory",
                                "frameType": 5,
                                "name": "",
                                "typeLine": "Exalted Orb",
                            },
                        ],
                    }
                    result = {
                        "result": {
                            "type": "object",
                            "value": {"status": 200, "contentType": "application/json", "text": json.dumps(payload)},
                        }
                    }
            else:
                result = {}

            await ws.send(json.dumps({"id": rid, "result": result}))

    async with websockets.asyncio.server.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        ws_url = f"ws://127.0.0.1:{port}/devtools/browser/mock"

        # 1. Verify non-PoE tabs are filtered out
        async with CDPClient(ws_url) as client:
            targets = await client.list_poe_targets()
            assert [t["url"] for t in targets] == [
                "https://pathofexile2.com/my-account/characters",
                "https://www.pathofexile.com/my-account",
            ]

        # 2. Verify Turnstile detection stops cleanly
        challenge_mode["active"] = True
        with pytest.raises(CDPChallengeError):
            await fetch_character_items_via_cdp("ExileHero", ws_url=ws_url)

        # 3. Verify PoE2 Pinia character fetch + normalization
        challenge_mode["active"] = False
        res_poe2 = await fetch_character_items_via_cdp("ExileHero", account_name="exile#1234", realm="poe2", ws_url=ws_url)
        assert res_poe2["source"] == "cdp_poe2_spa"
        assert res_poe2["inventory_count"] == 1
        assert res_poe2["equipment"]["BodyArmour"]["stat_contributions"]["life"] == 108.0

        # 4. Verify PoE1 realm=pc legacy character-window fetch
        res_pc = await fetch_character_items_via_cdp("ExileHero", account_name="exile#1234", realm="pc", ws_url=ws_url)
        assert res_pc["source"] == "cdp"
        assert res_pc["inventory_count"] == 1
        assert res_pc["equipment"]["BodyArmour"]["stat_contributions"]["life"] == 108.0
