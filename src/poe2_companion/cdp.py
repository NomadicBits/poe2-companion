"""Tier 0: Live Chrome Remote Debugging (CDP) provider for Path of Exile 2.

Security & compliance boundaries:
- Strictly restricts target discovery and attachment to official pathofexile.com /
  pathofexile2.com hosts; non-PoE tabs are ignored.
- Never reads or exports browser cookies, session tokens, or storage keys
  (only performs read-only same-origin fetches and DOM reads inside the tab).
- Checks for Cloudflare Turnstile / anti-bot gates and stops cleanly without
  attempting to click, wait out, or bypass challenges.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import urllib.parse
from pathlib import Path
from typing import Any, Optional

import httpx
import websockets.asyncio.client
from websockets.protocol import State as WSState

from .item_parser import compute_mod_contributions, infer_slot

ALLOWED_POE_HOSTS = frozenset(
    {
        "pathofexile.com",
        "www.pathofexile.com",
        "pathofexile2.com",
        "www.pathofexile2.com",
    }
)

_FRAME_RARITY: dict[int, str] = {
    0: "Normal",
    1: "Magic",
    2: "Rare",
    3: "Unique",
    4: "Gem",
    5: "Currency",
    6: "Divination Card",
    7: "Quest",
    8: "Prophecy",
    9: "Foil",
}

_INVENTORY_SLOT_MAP: dict[str, str] = {
    "weapon": "Weapon1",
    "offhand": "Offhand1",
    "weapon2": "Weapon2",
    "offhand2": "Offhand2",
    "weapon3": "Weapon3",
    "offhand3": "Offhand3",
    "helm": "Helmet",
    "bodyarmour": "BodyArmour",
    "gloves": "Gloves",
    "boots": "Boots",
    "belt": "Belt",
    "amulet": "Amulet",
    "ring": "Ring1",
    "ring2": "Ring2",
    "ring3": "Ring3",
    "trinket": "Trinket",
    "flask": "Flask1",
    "charm": "Charm1",
}

_RANGE_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)")
_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")


class CDPError(RuntimeError):
    """Raised on Chrome DevTools Protocol connection or evaluation errors."""


class CDPChallengeError(CDPError):
    """Raised when a Cloudflare Turnstile / anti-bot challenge is active on the page."""


def is_allowed_poe_url(url: str) -> bool:
    """Return True iff `url` points to an allowed official Path of Exile web host."""
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return (
        host == "pathofexile.com"
        or host.endswith(".pathofexile.com")
        or host == "pathofexile2.com"
        or host.endswith(".pathofexile2.com")
    )


def _can_connect_tcp(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _candidate_port_files() -> list[Path]:
    files: list[Path] = []
    env_file = os.environ.get("POE2_DEVTOOLS_ACTIVE_PORT_FILE", "").strip()
    if env_file:
        files.append(Path(env_file).expanduser())
    home = Path.home()
    files.extend(
        [
            home / ".var/app/com.google.Chrome/config/google-chrome/DevToolsActivePort",
            home / ".config/google-chrome/DevToolsActivePort",
            home / ".config/google-chrome-beta/DevToolsActivePort",
            home / ".config/chromium/DevToolsActivePort",
            home / ".var/app/org.chromium.Chromium/config/chromium/DevToolsActivePort",
            home / "Library/Application Support/Google/Chrome/DevToolsActivePort",
        ]
    )
    return files


def discover_chrome_direct_endpoint(override_ws: str = "", override_http: str = "") -> dict[str, Any]:
    """Discover Chrome's direct DevTools WebSocket URL via DevToolsActivePort or :9222."""
    ws_override = override_ws.strip() or os.environ.get("POE2_CDP_WS_URL", "").strip()
    if ws_override:
        return {"available": True, "mode": "ws_override", "ws_url": ws_override}

    for port_file in _candidate_port_files():
        if not port_file.is_file():
            continue
        try:
            lines = [ln.strip() for ln in port_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if not lines:
                continue
            port = int(lines[0])
            ws_path = lines[1] if len(lines) > 1 else "/devtools/browser"
            if not ws_path.startswith("/"):
                ws_path = f"/{ws_path}"
        except (OSError, ValueError):
            continue

        if _can_connect_tcp("127.0.0.1", port):
            return {
                "available": True,
                "mode": "devtools_active_port",
                "port": port,
                "ws_url": f"ws://127.0.0.1:{port}{ws_path}",
                "port_file": str(port_file),
            }

    http_url = (
        override_http.strip()
        or os.environ.get("POE2_CDP_HTTP_URL", "").strip()
        or "http://127.0.0.1:9222/json/version"
    )
    try:
        resp = httpx.get(http_url, timeout=0.8)
        if resp.status_code == 200:
            data = resp.json()
            ws_url = data.get("webSocketDebuggerUrl", "")
            if ws_url:
                return {
                    "available": True,
                    "mode": "http_9222",
                    "ws_url": ws_url,
                    "browser": data.get("Browser", ""),
                }
    except Exception:
        pass

    return {
        "available": False,
        "how_to_enable": (
            "Open chrome://inspect/#remote-debugging in Chrome and check "
            "'Allow remote debugging for this browser instance'."
        ),
    }


def discover_cdp_endpoint(override_ws: str = "", override_http: str = "") -> dict[str, Any]:
    """Discover an active Chrome CDP endpoint, preferring the persistent local bridge if connected."""
    if os.environ.get("POE2_CDP_DISABLE", "").strip().lower() in ("1", "true", "yes"):
        return {"available": False, "disabled": True}

    ws_override = override_ws.strip() or os.environ.get("POE2_CDP_WS_URL", "").strip()
    if ws_override:
        return {"available": True, "mode": "ws_override", "ws_url": ws_override}

    bridge_port = int(os.environ.get("POE2_CDP_BRIDGE_PORT", "9223"))
    try:
        resp = httpx.get(f"http://127.0.0.1:{bridge_port}/health", timeout=0.3)
        if resp.status_code == 200:
            data = resp.json()
            if data.get("ok") and data.get("upstream_connected") and data.get("ws_url"):
                return {
                    "available": True,
                    "mode": "cdp_bridge",
                    "ws_url": data["ws_url"],
                    "bridge_port": bridge_port,
                    "bridge_connected": True,
                }
    except Exception:
        pass

    return discover_chrome_direct_endpoint(override_ws=override_ws, override_http=override_http)


def _strip_markup(text: str) -> str:
    return re.sub(r"\[(?:[^\]|]+\|)?([^\]]+)\]", r"\1", text).strip()


def _extract_mod_strings(raw_mods: Any) -> list[str]:
    out: list[str] = []
    for entry in raw_mods or []:
        if isinstance(entry, str):
            out.append(_strip_markup(entry))
        elif isinstance(entry, dict):
            desc = entry.get("description", "")
            if desc:
                out.append(_strip_markup(str(desc)))
    return out


def normalize_character_window_item(raw_item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Normalize a GGG character-window / Trade-style item JSON into poe2-companion schema."""
    props: dict[str, str] = {}
    phys_avg = 0.0
    ele_avg = 0.0
    chaos_avg = 0.0
    aps = 0.0
    crit_chance: Optional[float] = None

    for prop in raw_item.get("properties") or []:
        pname = _strip_markup(str(prop.get("name", "")))
        vals = prop.get("values") or []
        if not pname or not vals:
            continue
        val_str = str(vals[0][0])
        props[pname] = val_str
        low = pname.lower()
        if "physical damage" in low:
            if m := _RANGE_NUM_RE.search(val_str):
                phys_avg = (float(m.group(1)) + float(m.group(2))) / 2.0
        elif "elemental damage" in low or any(
            k in low for k in ("fire damage", "cold damage", "lightning damage")
        ):
            for a, b in _RANGE_NUM_RE.findall(val_str):
                ele_avg += (float(a) + float(b)) / 2.0
        elif "chaos damage" in low:
            if m := _RANGE_NUM_RE.search(val_str):
                chaos_avg = (float(m.group(1)) + float(m.group(2))) / 2.0
        elif "attacks per second" in low:
            if m := _NUM_RE.search(val_str):
                aps = float(m.group(1))
        elif "critical" in low and "chance" in low:
            if m := _NUM_RE.search(val_str):
                crit_chance = float(m.group(1))

    pdps = round(phys_avg * aps, 1) if phys_avg and aps else None
    edps = round(ele_avg * aps, 1) if ele_avg and aps else 0.0
    cdps = round(chaos_avg * aps, 1) if chaos_avg and aps else 0.0
    total_dps = round((pdps or 0.0) + edps + cdps, 1) if aps and (phys_avg or ele_avg or chaos_avg) else None

    reqs: dict[str, int] = {}
    for req in raw_item.get("requirements") or []:
        rname = _strip_markup(str(req.get("name", ""))).lower().rstrip(".")
        rvals = req.get("values") or []
        if rname and rvals:
            if m := re.search(r"\d+", str(rvals[0][0])):
                reqs[rname] = int(m.group(0))

    implicit_mods = _extract_mod_strings(raw_item.get("implicitMods"))
    explicit_mods = _extract_mod_strings(raw_item.get("explicitMods"))
    fractured_mods = _extract_mod_strings(raw_item.get("fracturedMods"))
    enchant_mods = _extract_mod_strings(raw_item.get("enchantMods"))
    rune_mods = _extract_mod_strings(raw_item.get("runeMods"))
    crafted_mods = _extract_mod_strings(raw_item.get("craftedMods"))
    all_mods = implicit_mods + rune_mods + fractured_mods + enchant_mods + crafted_mods + explicit_mods
    contributions = compute_mod_contributions(all_mods)

    if "Spirit" in props and contributions["spirit"] == 0:
        if m := re.search(r"\d+", props["Spirit"]):
            contributions["spirit"] = float(m.group(0))

    inv_id = str(raw_item.get("inventoryId", "")).strip()
    base_type = str(raw_item.get("typeLine") or raw_item.get("baseType") or "").strip()
    inv_low = inv_id.lower()
    if inv_low == "flask":
        x_coord = raw_item.get("x")
        slot = {0: "Flask1", 1: "Flask2", 2: "Charm1", 3: "Charm2", 4: "Charm3"}.get(
            int(x_coord) if x_coord is not None else 0,
            "Flask1",
        )
    else:
        slot = _INVENTORY_SLOT_MAP.get(inv_low)
        if not slot:
            inferred = infer_slot(base_type)
            slot = inferred if inferred != "Inventory" else (inv_id or "Inventory")

    rarity = str(raw_item.get("rarity") or _FRAME_RARITY.get(int(raw_item.get("frameType", 0)), "Normal"))
    normalized: dict[str, Any] = {
        "id": raw_item.get("id"),
        "inventory_id": inv_id,
        "inferred_slot": slot,
        "rarity": rarity,
        "name": str(raw_item.get("name", "")).strip(),
        "base_type": base_type,
        "item_level": raw_item.get("ilvl"),
        "corrupted": bool(raw_item.get("corrupted", False)),
        "requirements": reqs,
        "properties": props,
        "pdps": pdps,
        "edps": edps if total_dps is not None else None,
        "total_dps": total_dps,
        "crit_chance": crit_chance,
        "aps": aps or None,
        "implicit_mods": implicit_mods,
        "rune_mods": rune_mods,
        "fractured_mods": fractured_mods,
        "enchant_mods": enchant_mods,
        "explicit_mods": explicit_mods,
        "stat_contributions": contributions,
        "x": raw_item.get("x"),
        "y": raw_item.get("y"),
    }
    return slot, normalized


class CDPClient:
    """Async WebSocket client multiplexing Chrome DevTools Protocol JSON-RPC calls."""

    def __init__(self, ws_url: str, open_timeout: float = 90.0) -> None:
        self.ws_url = ws_url
        self.open_timeout = open_timeout
        self._ws: Any = None
        self._next_id = 1
        self._lock = asyncio.Lock()

    def is_open(self) -> bool:
        return self._ws is not None and getattr(self._ws, "state", None) is WSState.OPEN

    async def connect(self) -> None:
        """Open the WebSocket connection if not already open."""
        if self.is_open():
            return
        try:
            self._ws = await websockets.asyncio.client.connect(
                self.ws_url,
                max_size=16 * 1024 * 1024,
                open_timeout=self.open_timeout,
            )
        except TimeoutError as exc:
            raise CDPError(
                "Timed out waiting for Chrome remote debugging approval. "
                "Click 'Allow' on Chrome's 'Allow remote debugging?' prompt."
            ) from exc

    async def close(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    async def __aenter__(self) -> "CDPClient":
        await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def call(
        self,
        method: str,
        params: Optional[dict[str, Any]] = None,
        *,
        session_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Send a CDP command and wait for the matching JSON-RPC reply."""
        async with self._lock:
            if not self.is_open():
                raise CDPError("CDPClient is not connected.")
            req_id = self._next_id
            self._next_id += 1
            frame: dict[str, Any] = {"id": req_id, "method": method}
            if params:
                frame["params"] = params
            if session_id:
                frame["sessionId"] = session_id

            await self._ws.send(json.dumps(frame))
            while True:
                raw = await self._ws.recv()
                msg = json.loads(raw)
                if msg.get("id") != req_id:
                    continue
                if "error" in msg:
                    err = msg["error"]
                    raise CDPError(f"CDP {method} error {err.get('code')}: {err.get('message')}")
                return msg.get("result", {})

    async def list_poe_targets(self) -> list[dict[str, Any]]:
        """List open Chrome page targets strictly filtered to allowed PoE hosts."""
        res = await self.call("Target.getTargets")
        targets: list[dict[str, Any]] = []
        for info in res.get("targetInfos", []):
            if info.get("type") != "page":
                continue
            url = info.get("url", "")
            if not is_allowed_poe_url(url):
                continue
            targets.append(
                {
                    "targetId": info.get("targetId"),
                    "title": info.get("title", ""),
                    "url": url,
                    "attached": bool(info.get("attached", False)),
                }
            )
        return targets

    async def attach_poe_tab(
        self,
        *,
        prefer_substr: str = "",
        create_if_missing: bool = False,
    ) -> tuple[str, dict[str, Any]]:
        """Attach to the best open PoE tab (or open /my-account if requested and missing)."""
        targets = await self.list_poe_targets()
        if not targets and create_if_missing:
            created = await self.call(
                "Target.createTarget",
                {"url": "https://www.pathofexile.com/my-account"},
            )
            tid = created.get("targetId")
            if not tid:
                raise CDPError("Failed to create www.pathofexile.com tab.")
            chosen = {"targetId": tid, "url": "https://www.pathofexile.com/my-account", "title": ""}
        elif not targets:
            raise CDPError("No open pathofexile.com tab found in Chrome.")
        else:
            def _score(t: dict[str, Any]) -> tuple[int, int, int]:
                url = t.get("url", "").lower()
                pref = 1 if (prefer_substr and prefer_substr.lower() in url) else 0
                is_www = 1 if "://www.pathofexile.com/" in url else 0
                not_trade = 1 if "/trade2/" not in url else 0
                return (pref, is_www, not_trade)

            chosen = max(targets, key=_score)

        res = await self.call(
            "Target.attachToTarget",
            {"targetId": chosen["targetId"], "flatten": True},
        )
        session_id = res.get("sessionId")
        if not session_id:
            raise CDPError(f"Target.attachToTarget returned no sessionId for {chosen['url']}")
        return session_id, chosen

    async def check_not_challenged(self, session_id: str) -> None:
        """Abort cleanly if the target tab is gated by Cloudflare Turnstile or an anti-bot challenge."""
        js = """(() => ({
            title: document.title || "",
            href: location.href || "",
            hasChallengeEl: !!document.querySelector('#challenge-running, #challenge-stage, .cf-turnstile'),
            hasTurnstileIframe: !!document.querySelector('iframe[src*="challenges.cloudflare.com"]')
        }))()"""
        res = await self.call(
            "Runtime.evaluate",
            {"expression": js, "returnByValue": True},
            session_id=session_id,
        )
        val = ((res.get("result") or {}).get("value")) or {}
        title = str(val.get("title", ""))
        if (
            title.strip().lower().startswith("just a moment")
            or val.get("hasChallengeEl")
            or val.get("hasTurnstileIframe")
        ):
            raise CDPChallengeError(
                f"Anti-bot / Cloudflare Turnstile gate active on {val.get('href', 'tab')}. "
                "Please view and complete it directly in Chrome, then retry."
            )

    async def eval_json(self, session_id: str, js_expr: str) -> Any:
        """Evaluate an async/sync JS expression returning JSON data inside an unchallenged PoE tab."""
        await self.check_not_challenged(session_id)
        res = await self.call(
            "Runtime.evaluate",
            {
                "expression": js_expr,
                "returnByValue": True,
                "awaitPromise": True,
            },
            session_id=session_id,
        )
        if "exceptionDetails" in res:
            details = res["exceptionDetails"]
            raise CDPError(f"Tab JS evaluation failed: {details.get('text', 'unknown error')}")
        return (res.get("result") or {}).get("value")


async def _wait_for_tab_ready(client: CDPClient, session_id: str, timeout: float = 12.0) -> None:
    """Wait until a newly opened/navigated tab has a valid origin and complete DOM."""
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        res = await client.call(
            "Runtime.evaluate",
            {
                "expression": (
                    "({href: location.href || '', origin: location.origin || '', "
                    "ready: document.readyState || ''})"
                ),
                "returnByValue": True,
            },
            session_id=session_id,
        )
        val = ((res.get("result") or {}).get("value")) or {}
        if (
            val.get("href")
            and val.get("href") != "about:blank"
            and val.get("origin")
            and val.get("origin") != "null"
            and val.get("ready") == "complete"
        ):
            return
        await asyncio.sleep(0.4)


async def _fetch_same_origin(
    client: CDPClient,
    session_id: str,
    url: str,
    *,
    method: str = "GET",
    form_data: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """Execute a read-only same-origin fetch inside the attached PoE Chrome tab."""
    await _wait_for_tab_ready(client, session_id, timeout=8.0)
    url_js = json.dumps(url)
    if form_data is not None and method.upper() == "POST":
        body_js = json.dumps(urllib.parse.urlencode(form_data))
        js = f"""(async () => {{
            const rawUrl = {url_js};
            const fullUrl = rawUrl.startsWith("/") ? (location.origin + rawUrl) : rawUrl;
            const r = await fetch(fullUrl, {{
                method: "POST",
                credentials: "same-origin",
                headers: {{"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"}},
                body: {body_js}
            }});
            const txt = await r.text();
            return {{status: r.status, contentType: r.headers.get("content-type") || "", text: txt}};
        }})()"""
    else:
        js = f"""(async () => {{
            const rawUrl = {url_js};
            const fullUrl = rawUrl.startsWith("/") ? (location.origin + rawUrl) : rawUrl;
            const r = await fetch(fullUrl, {{credentials: "same-origin"}});
            const txt = await r.text();
            return {{status: r.status, contentType: r.headers.get("content-type") || "", text: txt}};
        }})()"""
    res = await client.eval_json(session_id, js)
    if not isinstance(res, dict):
        raise CDPError("Unexpected non-dict fetch result from tab.")
    text = str(res.get("text", ""))
    parsed_json = None
    try:
        parsed_json = json.loads(text)
    except ValueError:
        pass
    return {
        "status": int(res.get("status", 0)),
        "content_type": str(res.get("contentType", "")),
        "json": parsed_json,
        "text_preview": "" if parsed_json is not None else text[:250],
    }


def _resolve_ws_url(ws_url: str = "") -> str:
    info = discover_cdp_endpoint(override_ws=ws_url)
    if not info.get("available"):
        raise CDPError(str(info.get("how_to_enable", "Chrome remote debugging is not active.")))
    return str(info["ws_url"])


_SHARED_CLIENTS: dict[tuple[str, int], CDPClient] = {}


async def get_shared_cdp_client(ws_url: str, open_timeout: float = 90.0) -> CDPClient:
    """Return a live shared CDPClient for `(ws_url, running_loop)` to avoid repeated prompts."""
    loop_id = id(asyncio.get_running_loop())
    key = (ws_url, loop_id)
    client = _SHARED_CLIENTS.get(key)
    if client is None or not client.is_open():
        if client is not None:
            await client.close()
        client = CDPClient(ws_url, open_timeout=open_timeout)
        await client.connect()
        _SHARED_CLIENTS[key] = client
    return client


async def _run_with_client(
    ws_url: str,
    coro_fn: Any,
    *,
    open_timeout: float = 90.0,
    reuse_connection: bool = False,
) -> Any:
    if reuse_connection:
        client = await get_shared_cdp_client(ws_url, open_timeout=open_timeout)
        try:
            return await coro_fn(client)
        except CDPError:
            raise
        except Exception:
            await client.close()
            raise
    async with CDPClient(ws_url, open_timeout=open_timeout) as client:
        return await coro_fn(client)


async def _inspect_tab_on_client(client: CDPClient) -> dict[str, Any]:
    targets = await client.list_poe_targets()
    if not targets:
        return {"targets": [], "attached_tab": None, "account_detected": None}
    session_id, chosen = await client.attach_poe_tab()
    dom_info = await client.eval_json(
        session_id,
        """(() => {
            const prof = document.querySelector('a[href*="/account/view-profile/"]');
            const profileHref = prof ? prof.getAttribute('href') : null;
            const resUrls = performance.getEntriesByType('resource')
                .map(e => e.name)
                .filter(u => u.includes('/api/') || u.includes('character-window'));
            const domChars = [...document.querySelectorAll('.character, [data-character], .characterName')]
                .map(el => (el.textContent || '').trim())
                .filter(Boolean)
                .slice(0, 15);
            const domItems = [...document.querySelectorAll('.itemName, .itemPopupContainer, .itemBox')]
                .map(el => (el.textContent || '').trim())
                .filter(Boolean)
                .slice(0, 20);
            return {
                title: document.title,
                href: location.href,
                profileHref: profileHref,
                observedApiUrls: [...new Set(resUrls)].slice(-25),
                domChars: domChars,
                domItemsPreview: domItems
            };
        })()""",
    )
    account = None
    if isinstance(dom_info, dict) and dom_info.get("profileHref"):
        tail = str(dom_info["profileHref"]).rstrip("/").split("/")[-1]
        account = urllib.parse.unquote(tail)
    return {
        "targets": targets,
        "attached_tab": chosen,
        "account_detected": account,
        "dom": dom_info,
    }


async def inspect_poe_tabs_via_cdp(
    ws_url: str = "",
    *,
    open_timeout: float = 90.0,
    reuse_connection: bool = False,
) -> dict[str, Any]:
    """Inspect open Path of Exile Chrome tabs, detected profile name, and observed API calls."""
    resolved = _resolve_ws_url(ws_url)
    return await _run_with_client(
        resolved,
        _inspect_tab_on_client,
        open_timeout=open_timeout,
        reuse_connection=reuse_connection,
    )


async def _ensure_www_session(
    client: CDPClient,
    session_id: str,
    chosen: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    """Ensure session is attached to www.pathofexile.com for /character-window/ same-origin fetches."""
    if "://www.pathofexile.com/" in chosen.get("url", "").lower():
        return session_id, chosen
    return await client.attach_poe_tab(prefer_substr="://www.pathofexile.com/", create_if_missing=True)


async def _attach_poe2_characters_tab(client: CDPClient) -> tuple[str, dict[str, Any]]:
    """Attach to a pathofexile2.com tab with the Vue/Pinia `common.characters` store ready."""
    targets = await client.list_poe_targets()
    poe2_targets = [t for t in targets if "pathofexile2.com" in t.get("url", "").lower()]
    if poe2_targets:
        chosen = max(
            poe2_targets,
            key=lambda t: (
                1 if "/my-account/characters" in t.get("url", "").lower() else 0,
                1 if "/my-account" in t.get("url", "").lower() else 0,
            ),
        )
        res = await client.call("Target.attachToTarget", {"targetId": chosen["targetId"], "flatten": True})
        session_id = res.get("sessionId")
        if not session_id:
            raise CDPError(f"Target.attachToTarget returned no sessionId for {chosen['url']}")
    else:
        created = await client.call(
            "Target.createTarget",
            {"url": "https://pathofexile2.com/my-account/characters"},
        )
        tid = created.get("targetId")
        if not tid:
            raise CDPError("Failed to create https://pathofexile2.com/my-account/characters tab.")
        chosen = {"targetId": tid, "url": "https://pathofexile2.com/my-account/characters", "title": ""}
        res = await client.call("Target.attachToTarget", {"targetId": tid, "flatten": True})
        session_id = res.get("sessionId")
        if not session_id:
            raise CDPError("Target.attachToTarget returned no sessionId for newly created PoE2 tab.")

    await _wait_for_tab_ready(client, session_id, timeout=12.0)
    await client.check_not_challenged(session_id)

    has_store = await client.eval_json(
        session_id,
        """(() => {
            const root = [...document.querySelectorAll('*')].find(el => el.__vue_app__);
            const pinia = root && root.__vue_app__?.config?.globalProperties?.$pinia;
            return !!(pinia && pinia._s && pinia._s.get('common.characters'));
        })()""",
    )
    if not has_store:
        if "/my-account/characters" not in chosen.get("url", "").lower():
            await client.call(
                "Page.navigate",
                {"url": "https://pathofexile2.com/my-account/characters"},
                session_id=session_id,
            )
            chosen["url"] = "https://pathofexile2.com/my-account/characters"
            await _wait_for_tab_ready(client, session_id, timeout=12.0)
        deadline = asyncio.get_running_loop().time() + 8.0
        while asyncio.get_running_loop().time() < deadline:
            await client.check_not_challenged(session_id)
            ready = await client.eval_json(
                session_id,
                """(() => {
                    const root = [...document.querySelectorAll('*')].find(el => el.__vue_app__);
                    const pinia = root && root.__vue_app__?.config?.globalProperties?.$pinia;
                    return !!(pinia && pinia._s && pinia._s.get('common.characters'));
                })()""",
            )
            if ready:
                break
            await asyncio.sleep(0.4)
    return session_id, chosen


async def _fetch_poe2_spa_characters(client: CDPClient) -> dict[str, Any]:
    """Read/load PoE2 characters via pathofexile2.com's Pinia `common.characters` store."""
    session_id, chosen = await _attach_poe2_characters_tab(client)
    chars = await client.eval_json(
        session_id,
        """(async () => {
            const root = [...document.querySelectorAll('*')].find(el => el.__vue_app__);
            const pinia = root && root.__vue_app__?.config?.globalProperties?.$pinia;
            const store = pinia && pinia._s && pinia._s.get('common.characters');
            if (!store) return null;
            if (!Array.isArray(store.currentCharacters) || store.currentCharacters.length === 0) {
                await store.loadCurrentCharacters('7ijg');
            }
            return JSON.parse(JSON.stringify(store.currentCharacters || []));
        })()""",
    )
    if chars is None:
        raise CDPError(f"Pinia 'common.characters' store not available on {chosen['url']}")
    return {
        "source": "cdp_poe2_spa",
        "tab_url": chosen["url"],
        "endpoint_used": "pinia:common.characters/loadCurrentCharacters",
        "characters": chars,
    }


async def _fetch_poe2_spa_character_detail(client: CDPClient, character_name: str) -> dict[str, Any]:
    """Load full PoE2 character payload (equipment, inventory, skills, jewels, passives) via Pinia store."""
    session_id, chosen = await _attach_poe2_characters_tab(client)
    detail = await client.eval_json(
        session_id,
        f"""(async () => {{
            const root = [...document.querySelectorAll('*')].find(el => el.__vue_app__);
            const pinia = root && root.__vue_app__?.config?.globalProperties?.$pinia;
            const store = pinia && pinia._s && pinia._s.get('common.characters');
            if (!store) return {{error: "Pinia store 'common.characters' unavailable"}};
            if (!Array.isArray(store.currentCharacters) || store.currentCharacters.length === 0) {{
                await store.loadCurrentCharacters('7ijg');
            }}
            const targetName = {json.dumps(character_name)}.toLowerCase();
            const match = (store.currentCharacters || []).find(
                c => (c.name || '').toLowerCase() === targetName
            );
            if (!match) {{
                return {{
                    error: "Character not found in PoE2 character list",
                    available: (store.currentCharacters || []).map(c => c.name)
                }};
            }}
            const full = await store.loadCharacter('zQ1U', match.id);
            return JSON.parse(JSON.stringify(full));
        }})()""",
    )
    if not isinstance(detail, dict):
        raise CDPError("Unexpected non-dict payload from PoE2 Pinia store.")
    if "error" in detail:
        avail = detail.get("available")
        suffix = f" (available: {avail})" if avail else ""
        raise CDPError(f"{detail['error']}{suffix}")

    equipment, extra_inv = _assign_normalized_items(detail.get("equipment") or [])
    bag_items = [normalize_character_window_item(it)[1] for it in (detail.get("inventory") or [])]
    bag_items.extend(extra_inv)

    return {
        "source": "cdp_poe2_spa",
        "tab_url": chosen["url"],
        "endpoint_used": f"pinia:common.characters/loadCharacter({detail.get('id', '')})",
        "character": {
            "id": detail.get("id"),
            "name": detail.get("name") or character_name,
            "level": detail.get("level"),
            "class": detail.get("class"),
            "league": detail.get("league"),
            "realm": detail.get("realm") or "poe2",
        },
        "equipment": equipment,
        "inventory_items": bag_items,
        "inventory_count": len(bag_items),
        "skills": detail.get("skills") or [],
        "jewels": detail.get("jewels") or [],
        "passives": detail.get("passives") or {},
    }


async def _fetch_characters_on_client(
    client: CDPClient,
    *,
    account_name: str = "",
    realm: str = "poe2",
) -> dict[str, Any]:
    spa_error: Optional[str] = None
    if realm == "poe2":
        try:
            spa_res = await _fetch_poe2_spa_characters(client)
            if spa_res.get("characters"):
                return spa_res
        except Exception as exc:
            spa_error = str(exc)

    session_id, chosen = await client.attach_poe_tab(
        prefer_substr="://www.pathofexile.com/",
        create_if_missing=True,
    )
    await _wait_for_tab_ready(client, session_id, timeout=12.0)
    attempts: list[dict[str, Any]] = []

    async def _try_origin(sess: str, tab: dict[str, Any]) -> Optional[dict[str, Any]]:
        form = {"realm": realm}
        if account_name:
            form["accountName"] = account_name
        qs_with_acct = {"realm": realm}
        if account_name:
            qs_with_acct["accountName"] = account_name
        candidates = [
            ("POST", "/character-window/get-characters", form),
            ("GET", f"/character-window/get-characters?{urllib.parse.urlencode(qs_with_acct)}", None),
            ("GET", f"/character-window/get-characters?{urllib.parse.urlencode({'realm': realm})}", None),
        ]
        for method, path, body in candidates:
            res = await _fetch_same_origin(client, sess, path, method=method, form_data=body)
            attempts.append(
                {
                    "origin": tab.get("url"),
                    "method": method,
                    "path": path,
                    "status": res["status"],
                    "content_type": res["content_type"],
                }
            )
            payload = res["json"]
            if res["status"] == 200 and isinstance(payload, list):
                return {
                    "source": "cdp",
                    "tab_url": tab["url"],
                    "endpoint_used": f"{method} {path}",
                    "characters": payload,
                }
            if res["status"] == 200 and isinstance(payload, dict) and isinstance(payload.get("characters"), list):
                return {
                    "source": "cdp",
                    "tab_url": tab["url"],
                    "endpoint_used": f"{method} {path}",
                    "characters": payload["characters"],
                }
        return None

    found = await _try_origin(session_id, chosen)
    if found is None and "://www.pathofexile.com/" not in chosen.get("url", "").lower():
        created = await client.call(
            "Target.createTarget",
            {"url": "https://www.pathofexile.com/my-account"},
        )
        tid = created.get("targetId")
        if tid:
            www_res = await client.call("Target.attachToTarget", {"targetId": tid, "flatten": True})
            www_sess = www_res.get("sessionId")
            if www_sess:
                await _wait_for_tab_ready(client, www_sess, timeout=12.0)
                found = await _try_origin(
                    www_sess,
                    {"targetId": tid, "url": "https://www.pathofexile.com/my-account"},
                )
    if found is not None:
        return found
    out: dict[str, Any] = {
        "source": "cdp",
        "tab_url": chosen["url"],
        "characters": [],
        "attempts": attempts,
    }
    if spa_error:
        out["poe2_spa_error"] = spa_error
    return out


async def fetch_characters_via_cdp(
    account_name: str = "",
    realm: str = "poe2",
    ws_url: str = "",
    *,
    open_timeout: float = 90.0,
    reuse_connection: bool = False,
) -> dict[str, Any]:
    """Fetch character list via Chrome's active pathofexile.com session."""
    resolved = _resolve_ws_url(ws_url)
    return await _run_with_client(
        resolved,
        lambda client: _fetch_characters_on_client(client, account_name=account_name, realm=realm),
        open_timeout=open_timeout,
        reuse_connection=reuse_connection,
    )


def _assign_normalized_items(raw_items: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    equipment: dict[str, dict[str, Any]] = {}
    inventory: list[dict[str, Any]] = []
    for raw in raw_items:
        inv_id = str(raw.get("inventoryId", "")).strip()
        slot, item = normalize_character_window_item(raw)
        if inv_id.lower() in ("maininventory", "inventory"):
            inventory.append(item)
            continue
        if slot == "Ring1" and "Ring1" in equipment and "Ring2" not in equipment:
            slot = "Ring2"
        elif slot == "Charm1" and "Charm1" in equipment:
            slot = "Charm2" if "Charm2" not in equipment else "Charm3"
        elif slot == "Flask1" and "Flask1" in equipment:
            slot = "Flask2"
        equipment[slot] = item
    return equipment, inventory


async def _fetch_character_items_on_client(
    client: CDPClient,
    character_name: str,
    *,
    account_name: str = "",
    realm: str = "poe2",
) -> dict[str, Any]:
    if realm == "poe2":
        return await _fetch_poe2_spa_character_detail(client, character_name)

    session_id, chosen = await client.attach_poe_tab(
        prefer_substr="://www.pathofexile.com/",
        create_if_missing=True,
    )
    await _wait_for_tab_ready(client, session_id, timeout=12.0)
    attempts: list[dict[str, Any]] = []
    form_base = {"character": character_name, "realm": realm}
    candidates: list[tuple[str, str, Optional[dict[str, str]]]] = [
        ("POST", "/character-window/get-items", {**form_base, **({"accountName": account_name} if account_name else {})}),
        ("POST", "/character-window/get-items", form_base),
        ("GET", f"/character-window/get-items?{urllib.parse.urlencode({**form_base, **({'accountName': account_name} if account_name else {})})}", None),
        ("GET", f"/character-window/get-items?{urllib.parse.urlencode(form_base)}", None),
    ]

    for method, path, body in candidates:
        res = await _fetch_same_origin(client, session_id, path, method=method, form_data=body)
        attempts.append({"method": method, "path": path, "status": res["status"]})
        payload = res["json"]
        if res["status"] == 200 and isinstance(payload, dict) and "items" in payload:
            equipment, inventory = _assign_normalized_items(payload.get("items") or [])
            return {
                "source": "cdp",
                "tab_url": chosen["url"],
                "endpoint_used": f"{method} {path}",
                "character": payload.get("character") or {"name": character_name},
                "equipment": equipment,
                "inventory_items": inventory,
                "inventory_count": len(inventory),
            }

    raise CDPError(
        f"Could not fetch items for '{character_name}' via Chrome tab ({chosen['url']}). "
        f"Attempts: {attempts}"
    )


async def fetch_character_items_via_cdp(
    character_name: str,
    account_name: str = "",
    realm: str = "poe2",
    ws_url: str = "",
    *,
    open_timeout: float = 90.0,
    reuse_connection: bool = False,
) -> dict[str, Any]:
    """Fetch equipped items and inventory for `character_name` inside Chrome's pathofexile.com session."""
    resolved = _resolve_ws_url(ws_url)
    return await _run_with_client(
        resolved,
        lambda client: _fetch_character_items_on_client(
            client, character_name, account_name=account_name, realm=realm
        ),
        open_timeout=open_timeout,
        reuse_connection=reuse_connection,
    )


async def _fetch_stash_on_client(
    client: CDPClient,
    league: str,
    *,
    account_name: str = "",
    realm: str = "poe2",
    tab_index: int = 0,
) -> dict[str, Any]:
    if realm == "poe2":
        return {
            "source": "cdp",
            "poe2_web_stash_supported": False,
            "tabs": [],
            "items": [],
            "note": (
                "GGG has not added a PoE2 web stash viewer to pathofexile2.com yet; "
                "use Trade2 public/Merchant tab scanning (poe2-app stash scan / get_stash) "
                "or Ctrl+C clipboard capture."
            ),
        }

    session_id, chosen = await client.attach_poe_tab(
        prefer_substr="://www.pathofexile.com/",
        create_if_missing=True,
    )
    await _wait_for_tab_ready(client, session_id, timeout=12.0)
    attempts: list[dict[str, Any]] = []
    params_with_acct: dict[str, Any] = {
        "realm": realm,
        "league": league,
        "tabs": 1,
        "tabIndex": tab_index,
    }
    if account_name:
        params_with_acct["accountName"] = account_name

    candidates = [
        f"/character-window/get-stash-items?{urllib.parse.urlencode(params_with_acct)}",
        f"/character-window/get-stash-items?{urllib.parse.urlencode({'realm': realm, 'league': league, 'tabs': 1, 'tabIndex': tab_index})}",
    ]
    for path in candidates:
        res = await _fetch_same_origin(client, session_id, path, method="GET")
        attempts.append({"method": "GET", "path": path, "status": res["status"]})
        payload = res["json"]
        if res["status"] == 200 and isinstance(payload, dict) and (
            "items" in payload or "tabs" in payload
        ):
            norm_items = [normalize_character_window_item(it)[1] for it in (payload.get("items") or [])]
            return {
                "source": "cdp",
                "tab_url": chosen["url"],
                "endpoint_used": f"GET {path}",
                "tab_index": tab_index,
                "num_tabs": payload.get("numTabs"),
                "tabs": payload.get("tabs") or [],
                "items": norm_items,
            }

    raise CDPError(
        f"Could not fetch stash tab {tab_index} ({league}) via Chrome tab ({chosen['url']}). "
        f"Attempts: {attempts}"
    )


async def fetch_stash_via_cdp(
    league: str,
    account_name: str = "",
    realm: str = "poe2",
    tab_index: int = 0,
    ws_url: str = "",
    *,
    open_timeout: float = 90.0,
    reuse_connection: bool = False,
) -> dict[str, Any]:
    """Fetch stash tab metadata and items via Chrome's active pathofexile.com session."""
    resolved = _resolve_ws_url(ws_url)
    return await _run_with_client(
        resolved,
        lambda client: _fetch_stash_on_client(
            client, league, account_name=account_name, realm=realm, tab_index=tab_index
        ),
        open_timeout=open_timeout,
        reuse_connection=reuse_connection,
    )


async def sync_all_via_cdp(
    character_name: str = "",
    account_name: str = "",
    league: str = "",
    realm: str = "poe2",
    tab_index: int = 0,
    ws_url: str = "",
    open_timeout: float = 90.0,
    reuse_connection: bool = False,
) -> dict[str, Any]:
    """Run tab inspection, character list, character items, and stash fetch over ONE CDP connection."""
    resolved = _resolve_ws_url(ws_url)

    async def _run_sync(client: CDPClient) -> dict[str, Any]:
        tabs_info = await _inspect_tab_on_client(client)
        effective_account = account_name.strip() or str(tabs_info.get("account_detected") or "")

        chars_info: dict[str, Any] = {}
        try:
            chars_info = await _fetch_characters_on_client(
                client, account_name=effective_account, realm=realm
            )
            if not chars_info.get("characters") and realm == "poe2":
                pc_diag = await _fetch_characters_on_client(
                    client, account_name=effective_account, realm="pc"
                )
                chars_info["pc_diagnostic_count"] = len(pc_diag.get("characters") or [])
        except Exception as exc:
            chars_info = {"error": str(exc)}

        char_items: Optional[dict[str, Any]] = None
        char_error: Optional[str] = None
        if character_name.strip():
            try:
                char_items = await _fetch_character_items_on_client(
                    client,
                    character_name.strip(),
                    account_name=effective_account,
                    realm=realm,
                )
            except Exception as exc:
                char_error = str(exc)

        stash_info: Optional[dict[str, Any]] = None
        stash_error: Optional[str] = None
        if league.strip():
            try:
                stash_info = await _fetch_stash_on_client(
                    client,
                    league.strip(),
                    account_name=effective_account,
                    realm=realm,
                    tab_index=tab_index,
                )
            except Exception as exc:
                stash_error = str(exc)

        out: dict[str, Any] = {
            "account": effective_account,
            "realm": realm,
            "tabs": tabs_info,
            "characters": chars_info,
            "character_items": char_items,
            "stash": stash_info,
        }
        if char_error:
            out["character_error"] = char_error
        if stash_error:
            out["stash_error"] = stash_error
        return out

    return await _run_with_client(
        resolved,
        _run_sync,
        open_timeout=open_timeout,
        reuse_connection=reuse_connection,
    )
