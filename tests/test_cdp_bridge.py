"""Tests for the persistent local CDPBridge multiplexer and security guardrails."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import websockets.asyncio.server

from poe2_companion.cdp import CDPClient, CDPError, discover_cdp_endpoint
from poe2_companion.cdp_bridge import CDPBridge


@pytest.mark.asyncio
async def test_cdp_bridge_multiplexing_and_guardrails(monkeypatch):
    connect_count = {"n": 0}
    detached_sessions: list[str] = []

    async def mock_chrome_handler(ws):
        connect_count["n"] += 1
        async for raw in ws:
            req = json.loads(raw)
            rid = req["id"]
            method = req["method"]
            params = req.get("params") or {}

            if method == "Target.getTargets":
                result = {
                    "targetInfos": [
                        {"targetId": "t1", "type": "page", "url": "https://google.com", "title": "Google"},
                        {
                            "targetId": "t2",
                            "type": "page",
                            "url": "https://pathofexile2.com/my-account/characters",
                            "title": "Characters",
                        },
                    ]
                }
            elif method == "Target.attachToTarget":
                result = {"sessionId": "sess-poe2-1"}
            elif method == "Target.detachFromTarget":
                detached_sessions.append(params.get("sessionId", ""))
                result = {}
            else:
                result = {}

            await ws.send(json.dumps({"id": rid, "result": result}))

    async with websockets.asyncio.server.serve(mock_chrome_handler, "127.0.0.1", 0) as upstream_srv:
        up_port = upstream_srv.sockets[0].getsockname()[1]
        upstream_ws = f"ws://127.0.0.1:{up_port}/devtools/browser/mock"

        bridge = CDPBridge(port=0, open_timeout=5.0, upstream_ws_url=upstream_ws)
        bridge_port = await bridge.start_server()
        try:
            await bridge.connect_upstream()
            assert connect_count["n"] == 1

            # Verify /health endpoint and discover_cdp_endpoint() bridge preference
            async with httpx.AsyncClient() as http:
                resp = await http.get(f"http://127.0.0.1:{bridge_port}/health", timeout=2.0)
            assert resp.status_code == 200
            health = resp.json()
            assert health["ok"] is True
            assert health["upstream_connected"] is True

            monkeypatch.setenv("POE2_CDP_BRIDGE_PORT", str(bridge_port))
            disc = await asyncio.to_thread(discover_cdp_endpoint)
            assert disc["available"] is True
            assert disc["mode"] == "cdp_bridge"
            assert disc["ws_url"] == f"ws://127.0.0.1:{bridge_port}/devtools/browser"

            # Sequential Client 1: list_poe_targets + attach + blocked calls
            async with CDPClient(disc["ws_url"], open_timeout=5.0) as c1:
                targets = await c1.list_poe_targets()
                assert [t["url"] for t in targets] == ["https://pathofexile2.com/my-account/characters"]
                sess, _ = await c1.attach_poe_tab()
                assert sess == "sess-poe2-1"

                with pytest.raises(CDPError, match="security policy"):
                    await c1.call("Network.getCookies")

                with pytest.raises(CDPError, match="domain policy"):
                    await c1.call("Target.createTarget", {"url": "https://google.com"})

            # Give bridge a moment to detach c1's session
            await asyncio.sleep(0.05)
            assert "sess-poe2-1" in detached_sessions

            # Sequential Client 2: succeeds with zero new upstream Chrome connections!
            async with CDPClient(disc["ws_url"], open_timeout=5.0) as c2:
                targets2 = await c2.list_poe_targets()
                assert len(targets2) == 1

            assert connect_count["n"] == 1
        finally:
            await bridge.close()
