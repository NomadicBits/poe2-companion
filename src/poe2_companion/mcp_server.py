"""Path of Exile 2 Companion MCP Server (`poe2-mcp`)."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from typing import Any, Literal, Optional

from mcp.server.mcpserver import MCPServer

from . import __version__
from .build_planner import decode_pob2_code, list_build_files, parse_build_file
from .cdp import (
    discover_cdp_endpoint,
    fetch_character_items_via_cdp,
    fetch_characters_via_cdp,
    fetch_stash_via_cdp,
    inspect_poe_tabs_via_cdp,
)
from .client_log import parse_client_log
from .config import (
    AppConfig,
    discover_build_planner_dir,
    discover_client_log,
    load_config,
)
from .ggg_api import GGGAPIError, GGGClient, fetch_public_character_window
from .item_parser import parse_item_text, parse_multiple_items
from .local_state import LocalStateStore, read_system_clipboard, summarize_character_gear
from .oauth import run_loopback_oauth_flow
from .trade2 import Trade2Client

mcp = MCPServer("poe2-companion")


@dataclass(slots=True)
class _Services:
    config: AppConfig
    store: LocalStateStore
    ggg: GGGClient
    trade2: Trade2Client


def _services() -> _Services:
    cfg = load_config()
    return _Services(
        config=cfg,
        store=LocalStateStore(cfg),
        ggg=GGGClient(cfg),
        trade2=Trade2Client(user_agent=cfg.user_agent),
    )


def _ok(payload: dict[str, Any]) -> str:
    return json.dumps({"ok": True, **payload}, indent=2)


def _err(message: str, **extra: Any) -> str:
    return json.dumps({"ok": False, "error": message, **extra}, indent=2)


@mcp.tool()
def get_status() -> str:
    """Return poe2-companion configuration, Chrome CDP status, OAuth status, PoE2 paths, and local snapshots."""
    svc = _services()
    tokens = svc.ggg.token_store.load()
    log_path = discover_client_log(svc.config.client_log_override)
    planner_dir = discover_build_planner_dir(svc.config.build_planner_dir_override)

    return _ok(
        {
            "version": __version__,
            "cdp": discover_cdp_endpoint(),
            "oauth": {
                "client_id_configured": bool(svc.config.client_id),
                "authenticated": tokens is not None,
                "username": tokens.username if tokens else "",
                "scope": tokens.scope if tokens else "",
                "token_expired": tokens.is_expired() if tokens else None,
            },
            "defaults": {
                "account": svc.config.default_account,
                "league": svc.config.default_league,
                "state_dir": str(svc.config.state_dir),
            },
            "paths": {
                "client_log": str(log_path) if log_path else None,
                "build_planner_dir": str(planner_dir) if planner_dir else None,
            },
            "local_snapshots": {
                "characters": svc.store.list_characters(),
                "stash_tabs": [
                    {"tab_name": t["tab_name"], "item_count": t["item_count"]}
                    for t in svc.store.list_stashes()
                ],
            },
        }
    )


@mcp.tool()
async def inspect_chrome_poe_tabs() -> str:
    """Inspect open pathofexile.com Chrome tabs, detected account name, and recent PoE API URLs via CDP."""
    cdp_info = discover_cdp_endpoint()
    if not cdp_info.get("available"):
        return _err(
            "Chrome remote debugging endpoint not available.",
            cdp=cdp_info,
        )
    try:
        details = await inspect_poe_tabs_via_cdp(
            ws_url=str(cdp_info["ws_url"]),
            reuse_connection=True,
        )
        return _ok({"cdp": cdp_info, **details})
    except Exception as exc:
        return _err(f"Chrome CDP inspection failed: {exc}", cdp=cdp_info)


@mcp.tool()
def start_oauth_login(port: int = 0) -> str:
    """Run local OAuth 2.1 PKCE login if POE_CLIENT_ID is set, otherwise explain setup & zero-auth tools."""
    svc = _services()
    if not svc.config.client_id:
        return _err(
            "POE_CLIENT_ID is not configured. GGG currently requires manual application registration via oauth@grindinggear.com.",
            how_to_register=(
                "Enable Chrome Remote Debugging (chrome://inspect/#remote-debugging) for instant Tier 0 access, "
                "or set POE_CLIENT_ID and POE_CONTACT once approved by GGG."
            ),
            zero_auth_tools=[
                "inspect_chrome_poe_tabs",
                "list_characters",
                "get_character",
                "import_character_items",
                "capture_clipboard_item",
                "import_pob2_build",
                "get_stash",
                "get_client_log_summary",
                "list_build_guides",
                "search_trade_upgrades",
            ],
        )
    try:
        res = run_loopback_oauth_flow(
            client_id=svc.config.client_id,
            user_agent=svc.config.user_agent,
            token_store=svc.ggg.token_store,
            client_secret=svc.config.client_secret,
            port=port,
        )
        return _ok(res)
    except Exception as exc:
        return _err(f"OAuth login failed: {exc}")


@mcp.tool()
async def list_characters(account_name: str = "", realm: str = "poe2") -> str:
    """List characters from Chrome CDP (Tier 0), GGG OAuth (Tier 1), Client.txt telemetry, and local snapshots."""
    svc = _services()
    target_account = account_name.strip() or svc.config.default_account

    cdp_chars: list[dict[str, Any]] = []
    cdp_meta: Optional[dict[str, Any]] = None
    cdp_error: Optional[str] = None
    cdp_info = discover_cdp_endpoint()
    if cdp_info.get("available"):
        try:
            res = await fetch_characters_via_cdp(
                account_name=target_account,
                realm=realm,
                ws_url=str(cdp_info["ws_url"]),
                reuse_connection=True,
            )
            cdp_chars = res.get("characters", [])
            cdp_meta = {
                "tab_url": res.get("tab_url"),
                "endpoint_used": res.get("endpoint_used"),
                "attempts": res.get("attempts"),
            }
        except Exception as exc:
            cdp_error = str(exc)

    oauth_chars: list[dict[str, Any]] = []
    oauth_error: Optional[str] = None
    if svc.ggg.token_store.load() is not None:
        try:
            res = svc.ggg.list_characters(realm=realm)
            oauth_chars = res.get("characters", [])
        except GGGAPIError as exc:
            oauth_error = str(exc)

    log_chars: list[dict[str, Any]] = []
    log_path = discover_client_log(svc.config.client_log_override)
    if log_path is not None:
        log_chars = parse_client_log(log_path).get("characters", [])

    local_chars = svc.store.list_characters()

    legacy_diag: Optional[dict[str, Any]] = None
    if target_account and not oauth_chars and not cdp_chars and realm == "pc":
        legacy_diag = fetch_public_character_window(target_account, realm="pc")

    payload: dict[str, Any] = {
        "realm": realm,
        "account_name": target_account,
        "cdp_available": bool(cdp_info.get("available")),
        "cdp_characters": cdp_chars,
        "oauth_characters": oauth_chars,
        "client_log_characters": log_chars,
        "local_snapshots": local_chars,
    }
    if cdp_meta:
        payload["cdp_meta"] = cdp_meta
    if cdp_error:
        payload["cdp_error"] = cdp_error
    if oauth_error:
        payload["oauth_error"] = oauth_error
    if legacy_diag is not None:
        payload["legacy_character_window"] = legacy_diag
    return _ok(payload)


@mcp.tool()
async def get_character(
    character_name: str,
    account_name: str = "",
    realm: str = "poe2",
    res_penalty: int = 0,
) -> str:
    """Return character gear (Chrome CDP -> OAuth -> local snapshot), Client.txt telemetry, and stat summary."""
    svc = _services()
    target_account = account_name.strip() or svc.config.default_account

    cdp_result: Optional[dict[str, Any]] = None
    cdp_error: Optional[str] = None
    cdp_info = discover_cdp_endpoint()
    if cdp_info.get("available"):
        try:
            cdp_result = await fetch_character_items_via_cdp(
                character_name=character_name,
                account_name=target_account,
                realm=realm,
                ws_url=str(cdp_info["ws_url"]),
                reuse_connection=True,
            )
            raw_meta = cdp_result.get("character") or {}
            if cdp_result.get("equipment"):
                svc.store.save_character_snapshot(
                    character_name,
                    cdp_result["equipment"],
                    level=raw_meta.get("level"),
                    ascendancy=str(raw_meta.get("class") or ""),
                    league=str(raw_meta.get("league") or ""),
                )
        except Exception as exc:
            cdp_error = str(exc)

    oauth_char: Optional[dict[str, Any]] = None
    oauth_error: Optional[str] = None
    if svc.ggg.token_store.load() is not None:
        try:
            oauth_char = svc.ggg.get_character(character_name, realm=realm).get("character")
        except GGGAPIError as exc:
            oauth_error = str(exc)

    local_doc = svc.store.load_character(character_name)
    log_entry: Optional[dict[str, Any]] = None
    log_path = discover_client_log(svc.config.client_log_override)
    if log_path is not None:
        matches = parse_client_log(log_path, character_name=character_name).get("characters", [])
        if matches:
            log_entry = matches[0]
            if not local_doc.get("level") and log_entry.get("level"):
                local_doc["level"] = log_entry["level"]
            if not local_doc.get("ascendancy") and log_entry.get("ascendancy"):
                local_doc["ascendancy"] = log_entry["ascendancy"]

    equipment = (cdp_result or {}).get("equipment") or local_doc.get("equipment", {})
    gear_summary = summarize_character_gear(equipment, res_penalty=res_penalty)

    payload: dict[str, Any] = {
        "character_name": character_name,
        "account_name": target_account,
        "realm": realm,
        "cdp_available": bool(cdp_info.get("available")),
        "cdp_character": cdp_result,
        "oauth_character": oauth_char,
        "local_character": local_doc,
        "client_log_telemetry": log_entry,
        "gear_summary": gear_summary,
    }
    if cdp_error:
        payload["cdp_error"] = cdp_error
    if oauth_error:
        payload["oauth_error"] = oauth_error
    if not cdp_result and not oauth_char and not equipment:
        payload["tip"] = (
            "Enable Chrome remote debugging (chrome://inspect/#remote-debugging) with a pathofexile.com tab open, "
            "or press Ctrl+C over items in PoE2 and use import_character_items() / capture_clipboard_item()."
        )
    return _ok(payload)


@mcp.tool()
def import_character_items(
    character_name: str,
    raw_items_text: str,
    slot: str = "",
    res_penalty: int = 0,
) -> str:
    """Parse one or multiple PoE2 Ctrl+C item blocks into a character snapshot and summarize stats."""
    svc = _services()
    try:
        items = parse_multiple_items(raw_items_text)
    except ValueError as exc:
        return _err(str(exc))

    saved = svc.store.save_character_items(character_name, items, slot_override=slot.strip())
    summary = summarize_character_gear(saved["character"].get("equipment", {}), res_penalty=res_penalty)
    return _ok(
        {
            "character_name": character_name,
            "assigned_slots": saved["assigned_slots"],
            "imported_count": len(items),
            "gear_summary": summary,
            "snapshot_path": saved["path"],
        }
    )


@mcp.tool()
def capture_clipboard_item(
    character_name: str = "",
    stash_tab: str = "",
    slot: str = "",
) -> str:
    """Read current Wayland/X11 clipboard, parse the PoE2 item block, and save to character or stash."""
    svc = _services()
    try:
        raw_text = read_system_clipboard()
        parsed = parse_item_text(raw_text)
    except Exception as exc:
        return _err(f"Clipboard capture failed: {exc}")

    saved_info: dict[str, Any] = {}
    if character_name.strip():
        res = svc.store.save_character_items(
            character_name.strip(), [parsed], slot_override=slot.strip()
        )
        saved_info["character"] = {
            "name": character_name.strip(),
            "assigned_slots": res["assigned_slots"],
        }
    if stash_tab.strip():
        res = svc.store.add_stash_items(stash_tab.strip(), [parsed])
        saved_info["stash"] = res

    return _ok({"item": parsed, "saved": saved_info})


@mcp.tool()
def import_pob2_build(code_or_xml: str, save_as_character: str = "") -> str:
    """Decode a Path of Building 2 share code or XML export and optionally save gear to local state."""
    svc = _services()
    try:
        decoded = decode_pob2_code(code_or_xml)
    except Exception as exc:
        return _err(f"Failed to decode PoB2 payload: {exc}")

    saved_path: Optional[str] = None
    if save_as_character.strip():
        equipped = decoded.get("equipped_slots", {})
        if equipped:
            build_meta = decoded.get("build") or {}
            saved_path = svc.store.save_character_snapshot(
                save_as_character.strip(),
                equipped,
                level=build_meta.get("level"),
                ascendancy=str(build_meta.get("ascendancy") or ""),
            )["path"]

    return _ok({"pob2": decoded, "saved_character_path": saved_path})


@mcp.tool()
async def get_stash(
    account_name: str = "",
    league: str = "",
    stash_id: str = "",
    tab_index: int = 0,
    include_local: bool = True,
    limit: int = 50,
) -> str:
    """Pull stash tabs from Chrome CDP (Tier 0), GGG OAuth (Tier 1), Trade2 Public/Merchant Stash, and local captures."""
    svc = _services()
    target_account = account_name.strip() or svc.config.default_account
    target_league = league.strip() or svc.config.default_league

    cdp_stash: Optional[dict[str, Any]] = None
    cdp_error: Optional[str] = None
    cdp_info = discover_cdp_endpoint()
    if cdp_info.get("available"):
        try:
            cdp_stash = await fetch_stash_via_cdp(
                target_league,
                account_name=target_account,
                realm="poe2",
                tab_index=tab_index,
                ws_url=str(cdp_info["ws_url"]),
                reuse_connection=True,
            )
        except Exception as exc:
            cdp_error = str(exc)

    oauth_stashes: Optional[Any] = None
    oauth_stash_note: Optional[str] = None
    if svc.ggg.token_store.load() is not None:
        try:
            if stash_id.strip():
                oauth_stashes = svc.ggg.get_stash(target_league, stash_id.strip(), realm="poe2")
            else:
                oauth_stashes = svc.ggg.list_stashes(target_league, realm="poe2")
        except GGGAPIError as exc:
            oauth_stash_note = (
                f"OAuth stash call returned {exc}; GGG currently marks OAuth /stash/ endpoints PoE1-only "
                "and falls back to Chrome CDP, Public/Merchant Trade2 stash scanning, and local captures."
            )

    public_trade_stash: Optional[dict[str, Any]] = None
    trade_error: Optional[str] = None
    if target_account:
        try:
            public_trade_stash = svc.trade2.scan_account_public_stash(
                target_account, target_league, limit=limit
            )
        except Exception as exc:
            trade_error = str(exc)

    local_stashes = svc.store.list_stashes() if include_local else []

    payload: dict[str, Any] = {
        "account_name": target_account,
        "league": target_league,
        "cdp_available": bool(cdp_info.get("available")),
        "cdp_stash": cdp_stash,
        "oauth_stashes": oauth_stashes,
        "public_merchant_stash": public_trade_stash,
        "local_stash_tabs": local_stashes,
    }
    if cdp_error:
        payload["cdp_error"] = cdp_error
    if oauth_stash_note:
        payload["oauth_stash_note"] = oauth_stash_note
    if trade_error:
        payload["public_stash_error"] = trade_error
    return _ok(payload)


@mcp.tool()
def get_client_log_summary(character_name: str = "", max_whispers: int = 15) -> str:
    """Inspect PoE2 Client.txt for character level, ascendancy, deaths, zones, and trade whispers."""
    svc = _services()
    log_path = discover_client_log(svc.config.client_log_override)
    if log_path is None:
        return _err("Could not locate PoE2 Client.txt. Set POE2_CLIENT_LOG env var.")
    return _ok(parse_client_log(log_path, character_name=character_name, max_whispers=max_whispers))


@mcp.tool()
def list_build_guides() -> str:
    """List `.build` files installed in the local PoE2 BuildPlanner directory."""
    svc = _services()
    planner_dir = discover_build_planner_dir(svc.config.build_planner_dir_override)
    if planner_dir is None:
        return _err("Could not locate PoE2 BuildPlanner directory. Set POE2_BUILD_PLANNER_DIR.")
    return _ok({"build_planner_dir": str(planner_dir), "files": list_build_files(planner_dir)})


@mcp.tool()
def get_build_guide(filename: str) -> str:
    """Parse a `.build` file from the local PoE2 BuildPlanner directory."""
    svc = _services()
    planner_dir = discover_build_planner_dir(svc.config.build_planner_dir_override)
    if planner_dir is None:
        return _err("Could not locate PoE2 BuildPlanner directory. Set POE2_BUILD_PLANNER_DIR.")
    candidate = (planner_dir / filename).resolve()
    if planner_dir.resolve() not in candidate.parents or not candidate.is_file():
        return _err(f"Build guide not found inside BuildPlanner directory: {filename}")
    try:
        return _ok({"guide": parse_build_file(candidate)})
    except Exception as exc:
        return _err(f"Failed to parse build guide: {exc}")


@mcp.tool()
def search_trade_upgrades(
    league: str = "",
    status: Literal["onlineleague", "securable", "any"] = "onlineleague",
    category: str = "",
    term: str = "",
    max_price_exalted: Optional[float] = None,
    max_level: Optional[int] = None,
    max_int: Optional[int] = None,
    min_pdps: Optional[float] = None,
    min_life: Optional[float] = None,
    min_total_ele_res: Optional[float] = None,
    min_fire_res: Optional[float] = None,
    min_cold_res: Optional[float] = None,
    min_lightning_res: Optional[float] = None,
    min_chaos_res: Optional[float] = None,
    min_move_speed: Optional[float] = None,
    min_attack_speed: Optional[float] = None,
    min_plus_melee_skills: Optional[float] = None,
    sort_by: str = "price",
    limit: int = 8,
) -> str:
    """Search PoE2 Trade2 listings (`onlineleague` = 0-Gold direct whisper, `securable` = Instant Buyout)."""
    svc = _services()
    target_league = league.strip() or svc.config.default_league
    try:
        res = svc.trade2.search_upgrades(
            target_league,
            status=status,
            category=category,
            term=term,
            max_price_exalted=max_price_exalted,
            max_level=max_level,
            max_int=max_int,
            min_pdps=min_pdps,
            min_life=min_life,
            min_total_ele_res=min_total_ele_res,
            min_fire_res=min_fire_res,
            min_cold_res=min_cold_res,
            min_lightning_res=min_lightning_res,
            min_chaos_res=min_chaos_res,
            min_move_speed=min_move_speed,
            min_attack_speed=min_attack_speed,
            min_plus_melee_skills=min_plus_melee_skills,
            sort_by=sort_by,
            limit=limit,
        )
        return _ok(res)
    except Exception as exc:
        return _err(f"Trade2 search failed: {exc}")


def main() -> None:
    """CLI entrypoint for launching the poe2-companion MCP server."""
    parser = argparse.ArgumentParser(description="Path of Exile 2 Companion MCP Server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="MCP transport mechanism (default: stdio)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind host (streamable-http only)")
    parser.add_argument("--port", type=int, default=8766, help="HTTP bind port (streamable-http only)")
    args = parser.parse_args()

    if args.transport == "streamable-http":
        mcp.run(transport="streamable-http", host=args.host, port=args.port)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
