# poe2-companion

**Path of Exile 2** companion CLI (`poe2-app`) and **MCP Server** (`poe2-mcp`) enabling AI agents to inspect **Character**, **Stash**, **Client Telemetry**, **Build Guides**, and **Trade2 Upgrade** data.

---

## Architecture (4 Providers)
Grinding Gear Games currently requires manual developer application approval (`oauth@grindinggear.com`) for official OAuth 2.1 PoE2 character endpoints (`/character/poe2`), and official `/stash/` OAuth endpoints are still largely restricted to PoE1. **`poe2-companion` works immediately today** and upgrades automatically when Chrome Remote Debugging or OAuth is enabled:

0. **Tier 0 — Live Chrome Remote Debugging (`cdp.py`) *(Fastest, Zero-Restart!)***:
   - Open **`chrome://inspect/#remote-debugging`** in Chrome (v144+) and check **"Allow remote debugging for this browser instance"** — no browser restart or extension required.
   - Auto-discovers `DevToolsActivePort` (including Flatpak Chrome) or `127.0.0.1:9222`.
   - Strictly filters to `pathofexile.com` / `pathofexile2.com` tabs, never reads cookies/tokens, stops cleanly if a Cloudflare Turnstile gate is active, and runs read-only same-origin character/stash queries directly inside your logged-in session.
1. **Tier 1 — Official GGG OAuth 2.1 PKCE (`oauth.py`, `ggg_api.py`)**:
   - Full Authorization Code + PKCE (`S256`) loopback flow with dynamic `X-Rate-Limit-*` backoff and `0600` token persistence.
   - Pulls `/profile`, `/character/poe2`, `/character/poe2/<name>`, and `/stash/...` whenever `POE_CLIENT_ID` is configured.
   - If `/stash/poe2/...` returns `404`/`400` from GGG, gracefully falls back to Tier 2 & Tier 3 with an explicit note.
2. **Tier 2 — Zero-Auth PoE2 Trade2 Indexer (`trade2.py`)**:
   - Scans your **Public Stash Tabs & Merchant Tabs** via GGG's official `/api/trade2/` seller-account filter (`get_stash`), grouped by stash tab name and `(x, y)` coordinates, including Gold Merchant fees and prices.
   - Searches **0-Gold Direct Whisper** (`onlineleague`) or **Instant Buyout** (`securable`) upgrades filtered by `pDPS`, `Life`, `Resistances`, `Attack Speed`, `+Melee Skills`, and attribute/level caps (`search_trade_upgrades`).
3. **Tier 3 — Zero-Auth Local State, `Ctrl+C` Clipboard Watcher, PoB2 & `Client.txt` (`item_parser.py`, `local_state.py`, `client_log.py`, `build_planner.py`)**:
   - Auto-discovers PoE2's `Client.txt` to track live character levels, ascendancies, death counts, and trade whispers (`get_client_log_summary`).
   - Parses in-game **`Ctrl+C` item blocks** (single, batch, or live clipboard capture via `poe2-app watch-clipboard` / `capture_clipboard_item` / `import_character_items`), computing weapon `pDPS`/`eDPS`, armor, Spirit, attributes, and exact **`75%` Elemental Resistance deficits**.
   - Decodes **Path of Building 2** share codes / XML exports (`import_pob2_build`) and reads in-game **`BuildPlanner/*.build`** files (`list_build_guides`, `get_build_guide`).

---

## Installation

```bash
git clone https://github.com/NomadicBits/poe2-companion.git
cd poe2-companion
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

Optional symlinks onto your `PATH`:

```bash
ln -sf "$PWD/.venv/bin/poe2-mcp" ~/.local/bin/poe2-mcp
ln -sf "$PWD/.venv/bin/poe2-app" ~/.local/bin/poe2-app
```

---

## MCP Server Configuration (`mcp_config.json`)

Add `poe2-companion` to your Antigravity (`~/.gemini/config/mcp_config.json`), Claude Desktop, or OpenCode MCP configuration:

```json
{
  "mcpServers": {
    "poe2-companion": {
      "command": "/path/to/poe2-companion/.venv/bin/poe2-mcp",
      "args": [],
      "env": {
        "POE2_DEFAULT_ACCOUNT": "exile#1234",
        "POE2_DEFAULT_LEAGUE": "Conquerors of Wraeclast"
      }
    }
  }
}
```

### Exposed MCP Tools
| Tool | Purpose |
| :--- | :--- |
| `get_status` | Chrome CDP availability, OAuth state, defaults, detected `Client.txt` / `BuildPlanner`, and snapshots |
| `inspect_chrome_poe_tabs` | Inspect open `pathofexile.com` tabs, detected account name, and recent API endpoints via CDP |
| `start_oauth_login` | Run loopback OAuth 2.1 PKCE login when `POE_CLIENT_ID` is configured |
| `list_characters` | Merge Chrome CDP, GGG OAuth, `Client.txt` detected characters, and saved local snapshots |
| `get_character` | Return full equipment (CDP -> OAuth -> local), live level/deaths, weapon pDPS, and resistance deficits |
| `import_character_items` | Parse one or more PoE2 `Ctrl+C` item blocks into a character snapshot |
| `capture_clipboard_item` | Read Wayland/X11 clipboard (`wl-paste` / `xclip`), parse PoE2 item, and save to character or stash tab |
| `import_pob2_build` | Decode a PoB2 share code or XML string and optionally save equipped items to a character |
| `get_stash` | Pull stash items from Chrome CDP, OAuth (when enabled), public/Merchant Trade2 tabs, and local captures |
| `get_client_log_summary` | Inspect recent character level-ups, deaths, zones, and trade whispers from `Client.txt` |
| `list_build_guides` / `get_build_guide` | Inspect `.build` files in the PoE2 `BuildPlanner` folder |
| `search_trade_upgrades` | Find `0-Gold Direct Whisper` (`onlineleague`) or `Instant Buyout` (`securable`) upgrades |

---

## CLI Quickstart (`poe2-app`)

```bash
# Check environment, Chrome CDP status, paths, and saved snapshots
poe2-app status

# Inspect open pathofexile.com tabs or fetch gear/stash via Chrome Remote Debugging
poe2-app cdp status
poe2-app cdp tabs
poe2-app cdp char ExileHero --account "exile#1234"
poe2-app cdp stash --account "exile#1234" --league "Conquerors of Wraeclast"

# Auto-capture equipped items as you press Ctrl+C over items in PoE2
poe2-app watch-clipboard --character ExileHero

# Show parsed character gear stats & resistance deficits
poe2-app char show ExileHero --res-penalty 0

# Import multi-item Ctrl+C dump from a text file
poe2-app char import ExileHero --file ./my_gear.txt

# Scan your public stash tabs & Merchant tabs via Trade2 (no auth required)
poe2-app stash scan --account "exile#1234" --league "Conquerors of Wraeclast"

# Tail Client.txt for character level, deaths, and trade whispers
poe2-app log --character ExileHero

# List in-game BuildPlanner .build files
poe2-app builds

# Run official OAuth 2.1 PKCE login (once you have a POE_CLIENT_ID)
POE_CLIENT_ID=your_client_id POE_CONTACT=you@example.com poe2-app auth login
```

---

## Registering a Personal GGG OAuth `client_id`
When Grinding Gear Games is accepting new developer applications on [pathofexile.com/developer/docs](https://www.pathofexile.com/developer/docs), email **`oauth@grindinggear.com`** with a request like:

> **Subject:** OAuth Application Registration Request: `poe2-companion` (Public PKCE Client)
>
> Hello GGG API Team,
>
> I would like to register a personal open-source Path of Exile 2 desktop/CLI companion tool (`poe2-companion`) for AI-assisted build & gear inspection.
> - **Application Name:** `poe2-companion`
> - **Client Type:** Public Client (OAuth 2.1 Authorization Code with PKCE `S256`)
> - **Redirect URI:** `http://127.0.0.1/callback` (loopback port)
> - **Requested Scopes:** `account:profile account:characters account:stashes`
> - **Repository:** `https://github.com/NomadicBits/poe2-companion`
> - **Contact Email:** `<your-email>`

Once issued, set:
```bash
export POE_CLIENT_ID="<assigned-client-id>"
export POE_CONTACT="<your-email>"
```
and run `poe2-app auth login`.

---

## Testing

```bash
.venv/bin/pytest -v
```
