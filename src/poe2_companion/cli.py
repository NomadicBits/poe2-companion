"""Interactive CLI for Path of Exile 2 character, stash, log, and trade inspection."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import time
from pathlib import Path

from .build_planner import list_build_files, parse_build_file
from .cdp import (
    discover_cdp_endpoint,
    fetch_character_items_via_cdp,
    fetch_stash_via_cdp,
    inspect_poe_tabs_via_cdp,
    sync_all_via_cdp,
)
from .cdp_bridge import run_cdp_bridge
from .client_log import parse_client_log
from .config import discover_build_planner_dir, discover_client_log, load_config
from .ggg_api import GGGClient
from .item_parser import parse_item_text, parse_multiple_items
from .local_state import LocalStateStore, read_system_clipboard, summarize_character_gear
from .oauth import run_loopback_oauth_flow
from .trade2 import Trade2Client


def _cmd_status(_args: argparse.Namespace) -> int:
    cfg = load_config()
    store = LocalStateStore(cfg)
    tokens = GGGClient(cfg).token_store.load()
    out = {
        "cdp": discover_cdp_endpoint(),
        "client_id_configured": bool(cfg.client_id),
        "authenticated": tokens is not None,
        "default_account": cfg.default_account,
        "default_league": cfg.default_league,
        "client_log": str(discover_client_log(cfg.client_log_override) or ""),
        "build_planner_dir": str(discover_build_planner_dir(cfg.build_planner_dir_override) or ""),
        "characters": store.list_characters(),
        "stash_tabs": [
            {"tab_name": t["tab_name"], "item_count": t["item_count"]}
            for t in store.list_stashes()
        ],
    }
    print(json.dumps(out, indent=2))
    return 0


def _cmd_auth_login(args: argparse.Namespace) -> int:
    cfg = load_config()
    if not cfg.client_id:
        print(
            "Error: POE_CLIENT_ID is not set. Request an OAuth client_id from oauth@grindinggear.com first.",
            file=sys.stderr,
        )
        return 1
    res = run_loopback_oauth_flow(
        client_id=cfg.client_id,
        user_agent=cfg.user_agent,
        token_store=GGGClient(cfg).token_store,
        client_secret=cfg.client_secret,
        port=args.port,
    )
    print(json.dumps(res, indent=2))
    return 0


def _cmd_cdp_bridge(args: argparse.Namespace) -> int:
    asyncio.run(
        run_cdp_bridge(
            port=args.port,
            open_timeout=args.timeout,
            upstream_ws_url=args.upstream_ws,
        )
    )
    return 0


def _cmd_auth_status(_args: argparse.Namespace) -> int:
    cfg = load_config()
    tokens = GGGClient(cfg).token_store.load()
    if tokens is None:
        print(json.dumps({"authenticated": False, "client_id_configured": bool(cfg.client_id)}, indent=2))
        return 0
    print(
        json.dumps(
            {
                "authenticated": True,
                "username": tokens.username,
                "scope": tokens.scope,
                "expired": tokens.is_expired(),
                "token_path": str(cfg.token_path),
            },
            indent=2,
        )
    )
    return 0


def _cmd_cdp_status(_args: argparse.Namespace) -> int:
    print(json.dumps(discover_cdp_endpoint(), indent=2))
    return 0


def _cmd_cdp_tabs(_args: argparse.Namespace) -> int:
    res = asyncio.run(inspect_poe_tabs_via_cdp())
    print(json.dumps(res, indent=2))
    return 0


def _cmd_cdp_bridge(args: argparse.Namespace) -> int:
    asyncio.run(
        run_cdp_bridge(
            port=args.port,
            open_timeout=args.timeout,
            upstream_ws_url=args.upstream_ws,
        )
    )
    return 0


def _cmd_cdp_char(args: argparse.Namespace) -> int:
    cfg = load_config()
    account = args.account or cfg.default_account
    res = asyncio.run(
        fetch_character_items_via_cdp(
            args.name,
            account_name=account,
            realm=args.realm,
        )
    )
    summary = summarize_character_gear(res.get("equipment", {}), res_penalty=args.res_penalty)
    if res.get("equipment"):
        meta = res.get("character") or {}
        LocalStateStore(cfg).save_character_snapshot(
            args.name,
            res["equipment"],
            level=meta.get("level"),
            ascendancy=str(meta.get("class") or ""),
            league=str(meta.get("league") or ""),
        )
    print(json.dumps({"cdp_character": res, "gear_summary": summary}, indent=2))
    return 0


def _cmd_cdp_stash(args: argparse.Namespace) -> int:
    cfg = load_config()
    account = args.account or cfg.default_account
    league = args.league or cfg.default_league
    res = asyncio.run(
        fetch_stash_via_cdp(
            league,
            account_name=account,
            realm=args.realm,
            tab_index=args.tab_index,
        )
    )
    print(json.dumps(res, indent=2))
    return 0


def _cmd_cdp_bridge(args: argparse.Namespace) -> int:
    asyncio.run(
        run_cdp_bridge(
            port=args.port,
            open_timeout=args.timeout,
            upstream_ws_url=args.upstream_ws,
        )
    )
    return 0


def _cmd_cdp_sync(args: argparse.Namespace) -> int:
    cfg = load_config()
    account = args.account or cfg.default_account
    league = args.league or cfg.default_league
    res = asyncio.run(
        sync_all_via_cdp(
            character_name=args.character,
            account_name=account,
            league=league,
            realm=args.realm,
            tab_index=args.tab_index,
            open_timeout=args.timeout,
        )
    )
    char_items = res.get("character_items") or {}
    equipment = char_items.get("equipment") or {}
    if equipment and args.character:
        meta = char_items.get("character") or {}
        LocalStateStore(cfg).save_character_snapshot(
            args.character,
            equipment,
            level=meta.get("level"),
            ascendancy=str(meta.get("class") or ""),
            league=str(meta.get("league") or league),
        )
        res["gear_summary"] = summarize_character_gear(equipment, res_penalty=args.res_penalty)
    print(json.dumps(res, indent=2))
    return 0


def _cmd_cdp_bridge(args: argparse.Namespace) -> int:
    asyncio.run(
        run_cdp_bridge(
            port=args.port,
            open_timeout=args.timeout,
            upstream_ws_url=args.upstream_ws,
        )
    )
    return 0


def _cmd_watch_clipboard(args: argparse.Namespace) -> int:
    cfg = load_config()
    store = LocalStateStore(cfg)
    print(
        f"Watching clipboard for PoE2 Ctrl+C items -> character '{args.character}'"
        + (f" + stash '{args.stash}'" if args.stash else "")
        + ". Press Ctrl+C in terminal to stop."
    )
    last_hash = ""
    try:
        while True:
            try:
                text = read_system_clipboard()
            except RuntimeError as exc:
                print(f"Clipboard error: {exc}", file=sys.stderr)
                return 1
            if "Item Class:" in text and "--------" in text:
                digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
                if digest != last_hash:
                    last_hash = digest
                    try:
                        parsed = parse_item_text(text)
                        saved = store.save_character_items(args.character, [parsed])
                        slot = saved["assigned_slots"][0]
                        title = f"{parsed['name']} ({parsed['base_type']})".strip()
                        print(f"[CAPTURED -> {slot}] {title}")
                        if args.stash:
                            store.add_stash_items(args.stash, [parsed])
                    except ValueError:
                        pass
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nStopped clipboard watcher.")
        return 0


def _cmd_char_show(args: argparse.Namespace) -> int:
    cfg = load_config()
    store = LocalStateStore(cfg)
    doc = store.load_character(args.name)
    log_path = discover_client_log(cfg.client_log_override)
    if log_path:
        chars = parse_client_log(log_path, character_name=args.name).get("characters", [])
        if chars:
            doc["level"] = chars[0].get("level") or doc.get("level")
            doc["ascendancy"] = chars[0].get("ascendancy") or doc.get("ascendancy")
    summary = summarize_character_gear(doc.get("equipment", {}), res_penalty=args.res_penalty)
    print(json.dumps({"character": doc, "summary": summary}, indent=2))
    return 0


def _cmd_char_import(args: argparse.Namespace) -> int:
    cfg = load_config()
    store = LocalStateStore(cfg)
    if args.file:
        raw = Path(args.file).expanduser().read_text(encoding="utf-8")
    else:
        raw = sys.stdin.read()
    items = parse_multiple_items(raw)
    saved = store.save_character_items(args.name, items, slot_override=args.slot or "")
    summary = summarize_character_gear(saved["character"].get("equipment", {}), res_penalty=args.res_penalty)
    print(json.dumps({"imported_count": len(items), "assigned_slots": saved["assigned_slots"], "summary": summary}, indent=2))
    return 0


def _cmd_stash_scan(args: argparse.Namespace) -> int:
    cfg = load_config()
    account = args.account or cfg.default_account
    league = args.league or cfg.default_league
    if not account:
        print("Error: --account or POE2_DEFAULT_ACCOUNT is required.", file=sys.stderr)
        return 1
    client = Trade2Client(user_agent=cfg.user_agent)
    res = client.scan_account_public_stash(account, league, limit=args.limit)
    print(json.dumps(res, indent=2))
    return 0


def _cmd_cdp_bridge(args: argparse.Namespace) -> int:
    asyncio.run(
        run_cdp_bridge(
            port=args.port,
            open_timeout=args.timeout,
            upstream_ws_url=args.upstream_ws,
        )
    )
    return 0


def _cmd_log(args: argparse.Namespace) -> int:
    cfg = load_config()
    log_path = discover_client_log(cfg.client_log_override)
    if not log_path:
        print("Error: Could not find PoE2 Client.txt.", file=sys.stderr)
        return 1
    print(json.dumps(parse_client_log(log_path, character_name=args.character or ""), indent=2))
    return 0


def _cmd_builds(args: argparse.Namespace) -> int:
    cfg = load_config()
    planner_dir = discover_build_planner_dir(cfg.build_planner_dir_override)
    if not planner_dir:
        print("Error: Could not find PoE2 BuildPlanner directory.", file=sys.stderr)
        return 1
    files = list_build_files(planner_dir)
    if args.parse and files:
        parsed = [parse_build_file(Path(f["path"])) for f in files]
        print(json.dumps({"build_planner_dir": str(planner_dir), "guides": parsed}, indent=2))
    else:
        print(json.dumps({"build_planner_dir": str(planner_dir), "files": files}, indent=2))
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="poe2-app", description="Path of Exile 2 Companion CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_status = sub.add_parser("status", help="Show config, CDP, OAuth state, paths, and saved snapshots")
    p_status.set_defaults(func=_cmd_status)

    p_auth = sub.add_parser("auth", help="Manage official GGG OAuth 2.1 tokens")
    auth_sub = p_auth.add_subparsers(dest="auth_cmd", required=True)
    p_login = auth_sub.add_parser("login", help="Run loopback PKCE login flow")
    p_login.add_argument("--port", type=int, default=0)
    p_login.set_defaults(func=_cmd_auth_login)
    p_astatus = auth_sub.add_parser("status", help="Inspect stored OAuth token status")
    p_astatus.set_defaults(func=_cmd_auth_status)

    p_cdp = sub.add_parser("cdp", help="Attach to live Chrome remote debugging for pathofexile.com")
    cdp_sub = p_cdp.add_subparsers(dest="cdp_cmd", required=True)
    p_cdp_status = cdp_sub.add_parser("status", help="Discover active Chrome DevTools debugging endpoint")
    p_cdp_status.set_defaults(func=_cmd_cdp_status)
    p_cdp_tabs = cdp_sub.add_parser("tabs", help="Inspect open pathofexile.com tabs via Chrome CDP")
    p_cdp_tabs.set_defaults(func=_cmd_cdp_tabs)
    p_cdp_char = cdp_sub.add_parser("char", help="Fetch character equipment via Chrome CDP")
    p_cdp_char.add_argument("name", help="Character name")
    p_cdp_char.add_argument("--account", default="", help="Account#Tag override")
    p_cdp_char.add_argument("--realm", default="poe2")
    p_cdp_char.add_argument("--res-penalty", type=int, default=0)
    p_cdp_char.set_defaults(func=_cmd_cdp_char)
    p_cdp_stash = cdp_sub.add_parser("stash", help="Fetch stash tab items via Chrome CDP")
    p_cdp_stash.add_argument("--account", default="", help="Account#Tag override")
    p_cdp_stash.add_argument("--league", default="", help="League name")
    p_cdp_stash.add_argument("--realm", default="poe2")
    p_cdp_stash.add_argument("--tab-index", type=int, default=0)
    p_cdp_stash.set_defaults(func=_cmd_cdp_stash)
    p_cdp_sync = cdp_sub.add_parser("sync", help="Run single-connection full CDP sync (tabs, chars, gear, stash)")
    p_cdp_sync.add_argument("--character", default="", help="Character name to fetch items for")
    p_cdp_sync.add_argument("--account", default="", help="Account#Tag override")
    p_cdp_sync.add_argument("--league", default="", help="League name")
    p_cdp_sync.add_argument("--realm", default="poe2")
    p_cdp_sync.add_argument("--tab-index", type=int, default=0)
    p_cdp_sync.add_argument("--res-penalty", type=int, default=0)
    p_cdp_sync.add_argument("--timeout", type=float, default=90.0)
    p_cdp_sync.set_defaults(func=_cmd_cdp_sync)
    p_cdp_bridge = cdp_sub.add_parser("bridge", help="Run persistent local CDP multiplexer bridge (1-time Chrome Allow)")
    p_cdp_bridge.add_argument("--port", type=int, default=9223)
    p_cdp_bridge.add_argument("--timeout", type=float, default=300.0)
    p_cdp_bridge.add_argument("--upstream-ws", default="")
    p_cdp_bridge.set_defaults(func=_cmd_cdp_bridge)

    p_watch = sub.add_parser("watch-clipboard", help="Auto-capture PoE2 Ctrl+C items from clipboard")
    p_watch.add_argument("--character", required=True, help="Character name to update")
    p_watch.add_argument("--stash", default="", help="Optional local stash tab name")
    p_watch.add_argument("--interval", type=float, default=0.5, help="Poll interval seconds")
    p_watch.set_defaults(func=_cmd_watch_clipboard)

    p_char = sub.add_parser("char", help="Inspect or import character gear snapshots")
    char_sub = p_char.add_subparsers(dest="char_cmd", required=True)
    p_cshow = char_sub.add_parser("show", help="Show character gear and resistance deficits")
    p_cshow.add_argument("name", help="Character name")
    p_cshow.add_argument("--res-penalty", type=int, default=0)
    p_cshow.set_defaults(func=_cmd_char_show)
    p_cimp = char_sub.add_parser("import", help="Import Ctrl+C item blocks from --file or stdin")
    p_cimp.add_argument("name", help="Character name")
    p_cimp.add_argument("--file", default="", help="Text file with Ctrl+C item blocks (defaults to stdin)")
    p_cimp.add_argument("--slot", default="", help="Explicit slot override")
    p_cimp.add_argument("--res-penalty", type=int, default=0)
    p_cimp.set_defaults(func=_cmd_char_import)

    p_stash = sub.add_parser("stash", help="Scan public/Merchant stash tabs via Trade2")
    stash_sub = p_stash.add_subparsers(dest="stash_cmd", required=True)
    p_sscan = stash_sub.add_parser("scan", help="Scan public stash listings for an account")
    p_sscan.add_argument("--account", default="", help="Account#Tag")
    p_sscan.add_argument("--league", default="", help="League name")
    p_sscan.add_argument("--limit", type=int, default=50)
    p_sscan.set_defaults(func=_cmd_stash_scan)

    p_log = sub.add_parser("log", help="Parse PoE2 Client.txt for character level, deaths, and whispers")
    p_log.add_argument("--character", default="")
    p_log.set_defaults(func=_cmd_log)

    p_builds = sub.add_parser("builds", help="List BuildPlanner .build files")
    p_builds.add_argument("--parse", action="store_true", help="Also summarize loadouts/skills")
    p_builds.set_defaults(func=_cmd_builds)

    args = parser.parse_args()
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
