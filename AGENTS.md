# `poe2-companion` Developer Guide

## Overview
`poe2-companion` provides an MCP server (`poe2-mcp`) and CLI (`poe2-app`) for inspecting Path of Exile 2 character gear, stash tabs, build plans, client telemetry, and live Trade2 listings across a 3-tier provider stack:
1. **Tier 1 (`oauth.py`, `ggg_api.py`)**: Official GGG OAuth 2.1 (PKCE `S256`) + `api.pathofexile.com` endpoints.
2. **Tier 2 (`trade2.py`)**: Zero-auth official `/api/trade2/` seller-account public stash/Merchant Tab scanner and trade upgrade searcher.
3. **Tier 3 (`item_parser.py`, `local_state.py`, `client_log.py`, `build_planner.py`)**: Zero-auth PoE2 `Ctrl+C` item parser, persistent local snapshots, PoB2/BuildPlanner `.build` readers, and Steam/Proton `Client.txt` telemetry.

## Conventions & Commands
- Python `>=3.11` with `src/` layout, type hints, docstrings, and zero hardcoded paths or personal identifiers.
- Run tests: `.venv/bin/pytest -v`
- Never commit tokens, cookies, internal IPs, hostnames, or personal account identifiers. Pre-commit hook `.githooks/pre-commit` enforces public repo hygiene.
