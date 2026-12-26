"""Persistent loopback Chrome Remote Debugging (CDP) multiplexer bridge.

Keeps ONE single upstream WebSocket connection to Chrome open so the user only
clicks Chrome's "Allow remote debugging?" prompt once per Chrome session, while
multiple CLI/MCP invocations multiplex over ws://127.0.0.1:<port>/devtools/browser.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

import websockets.asyncio.client
import websockets.asyncio.server
from websockets.datastructures import Headers
from websockets.http11 import Response
from websockets.protocol import State as WSState

from .cdp import discover_chrome_direct_endpoint, is_allowed_poe_url


def _is_ws_open(ws: Any) -> bool:
    return ws is not None and getattr(ws, "state", None) is WSState.OPEN


class CDPBridge:
    """Loopback-only CDP WebSocket multiplexer with PoE domain & cookie guardrails."""

    def __init__(
        self,
        *,
        port: int = 9223,
        open_timeout: float = 300.0,
        upstream_ws_url: str = "",
    ) -> None:
        self.port = port
        self.actual_port = port
        self.open_timeout = open_timeout
        self.upstream_ws_url = upstream_ws_url

        self.state: str = "disconnected"
        self.last_error: str = ""
        self.requests_proxied: int = 0

        self._server: Any = None
        self._upstream_ws: Any = None
        self._reader_task: Optional[asyncio.Task[None]] = None
        self._upstream_id_counter: int = 0
        self._upstream_lock = asyncio.Lock()

        self._clients: set[Any] = set()
        self._pending: dict[int, tuple[Any, Any, str]] = {}
        self._sessions: dict[str, Any] = {}

    @property
    def upstream_connected(self) -> bool:
        return _is_ws_open(self._upstream_ws)

    def health_payload(self) -> dict[str, Any]:
        return {
            "ok": True,
            "state": self.state,
            "upstream_connected": self.upstream_connected,
            "ws_url": f"ws://127.0.0.1:{self.actual_port}/devtools/browser",
            "active_clients": len(self._clients),
            "requests_proxied": self.requests_proxied,
            "last_error": self.last_error,
        }

    def _process_request(self, _connection: Any, request: Any) -> Optional[Response]:
        if getattr(request, "path", "") == "/health":
            body = json.dumps(self.health_payload()).encode("utf-8")
            return Response(
                200,
                "OK",
                Headers([("Content-Type", "application/json")]),
                body,
            )
        return None

    async def start_server(self) -> int:
        """Start the local loopback WebSocket/HTTP health server and return bound port."""
        self._server = await websockets.asyncio.server.serve(
            self._handle_client,
            "127.0.0.1",
            self.port,
            process_request=self._process_request,
            max_size=16 * 1024 * 1024,
        )
        sockets = getattr(self._server, "sockets", None) or []
        if sockets:
            self.actual_port = int(sockets[0].getsockname()[1])
        return self.actual_port

    async def connect_upstream(self) -> None:
        """Open the single persistent upstream WebSocket to Chrome."""
        target_ws = self.upstream_ws_url.strip()
        if not target_ws:
            info = discover_chrome_direct_endpoint()
            if not info.get("available"):
                self.state = "disconnected"
                self.last_error = str(info.get("how_to_enable", "Chrome remote debugging not found."))
                raise RuntimeError(self.last_error)
            target_ws = str(info["ws_url"])

        self.state = "waiting_for_chrome_allow"
        self.last_error = ""
        try:
            self._upstream_ws = await websockets.asyncio.client.connect(
                target_ws,
                max_size=16 * 1024 * 1024,
                ping_interval=20,
                ping_timeout=20,
                open_timeout=self.open_timeout,
            )
        except Exception as exc:
            self.state = "disconnected"
            self.last_error = str(exc)
            raise

        self.state = "connected"
        self._reader_task = asyncio.create_task(self._upstream_reader())

    async def _upstream_reader(self) -> None:
        try:
            async for raw in self._upstream_ws:
                msg = json.loads(raw)
                if "id" in msg:
                    up_id = msg["id"]
                    entry = self._pending.pop(up_id, None)
                    if entry is None:
                        continue
                    client_ws, client_id, method = entry
                    msg["id"] = client_id

                    if method == "Target.getTargets" and isinstance(msg.get("result"), dict):
                        infos = msg["result"].get("targetInfos")
                        if isinstance(infos, list):
                            msg["result"]["targetInfos"] = [
                                t for t in infos if is_allowed_poe_url(str(t.get("url", "")))
                            ]
                    elif method == "Target.attachToTarget" and isinstance(msg.get("result"), dict):
                        sid = msg["result"].get("sessionId")
                        if sid:
                            self._sessions[str(sid)] = client_ws

                    if _is_ws_open(client_ws):
                        await client_ws.send(json.dumps(msg))
                else:
                    sid = msg.get("sessionId")
                    if sid and str(sid) in self._sessions:
                        target_client = self._sessions[str(sid)]
                        if _is_ws_open(target_client):
                            await target_client.send(json.dumps(msg))
        except Exception as exc:
            self.last_error = str(exc)
        finally:
            self.state = "disconnected"
            self._upstream_ws = None

    async def _send_upstream(self, frame: dict[str, Any]) -> None:
        async with self._upstream_lock:
            if not self.upstream_connected:
                raise RuntimeError("Upstream Chrome WebSocket is not connected.")
            await self._upstream_ws.send(json.dumps(frame))

    async def _handle_client(self, client_ws: Any) -> None:
        self._clients.add(client_ws)
        try:
            async for raw in client_ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue

                client_id = msg.get("id")
                method = str(msg.get("method", ""))
                params = msg.get("params") or {}

                # Enforce strict security policy: block cookie/credential reads & non-PoE URLs.
                m_low = method.lower()
                if "getcookies" in m_low or "getallcookies" in m_low:
                    await client_ws.send(
                        json.dumps(
                            {
                                "id": client_id,
                                "error": {
                                    "code": -32001,
                                    "message": "Blocked by poe2-companion security policy",
                                },
                            }
                        )
                    )
                    continue

                if method in ("Target.createTarget", "Page.navigate"):
                    target_url = str(params.get("url", ""))
                    if not is_allowed_poe_url(target_url):
                        await client_ws.send(
                            json.dumps(
                                {
                                    "id": client_id,
                                    "error": {
                                        "code": -32001,
                                        "message": "Blocked by poe2-companion PoE-only domain policy",
                                    },
                                }
                            )
                        )
                        continue

                if not self.upstream_connected:
                    await client_ws.send(
                        json.dumps(
                            {
                                "id": client_id,
                                "error": {
                                    "code": -32002,
                                    "message": f"Bridge is not yet connected to Chrome (state={self.state})",
                                },
                            }
                        )
                    )
                    continue

                self._upstream_id_counter += 1
                up_id = self._upstream_id_counter
                self._pending[up_id] = (client_ws, client_id, method)
                msg["id"] = up_id
                try:
                    await self._send_upstream(msg)
                    self.requests_proxied += 1
                except Exception as exc:
                    self._pending.pop(up_id, None)
                    await client_ws.send(
                        json.dumps(
                            {
                                "id": client_id,
                                "error": {"code": -32002, "message": str(exc)},
                            }
                        )
                    )
        finally:
            self._clients.discard(client_ws)
            stale_ids = [uid for uid, (cws, _, _) in self._pending.items() if cws is client_ws]
            for uid in stale_ids:
                self._pending.pop(uid, None)

            owned_sids = [sid for sid, cws in self._sessions.items() if cws is client_ws]
            for sid in owned_sids:
                self._sessions.pop(sid, None)
                if self.upstream_connected:
                    self._upstream_id_counter += 1
                    try:
                        await self._send_upstream(
                            {
                                "id": self._upstream_id_counter,
                                "method": "Target.detachFromTarget",
                                "params": {"sessionId": sid},
                            }
                        )
                    except Exception:
                        pass

    async def wait_until_upstream_closes(self) -> None:
        if self._reader_task is not None:
            await self._reader_task

    async def close(self) -> None:
        if self._reader_task is not None and not self._reader_task.done():
            self._reader_task.cancel()
            try:
                await self._reader_task
            except BaseException:
                pass
        if self._upstream_ws is not None:
            try:
                await self._upstream_ws.close()
            except Exception:
                pass
            self._upstream_ws = None
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        self.state = "disconnected"


async def run_cdp_bridge(
    *,
    port: int = 9223,
    open_timeout: float = 300.0,
    upstream_ws_url: str = "",
) -> None:
    """Start the local CDP bridge, approve Chrome once, and serve until Chrome disconnects."""
    bridge = CDPBridge(port=port, open_timeout=open_timeout, upstream_ws_url=upstream_ws_url)
    await bridge.start_server()
    try:
        await bridge.connect_upstream()
        await bridge.wait_until_upstream_closes()
    finally:
        await bridge.close()
