"""Configuration and local Path of Exile 2 path discovery."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass(slots=True)
class AppConfig:
    """Runtime configuration resolved from environment variables."""

    client_id: str
    client_secret: str
    contact: str
    user_agent: str
    default_account: str
    default_league: str
    state_dir: Path
    client_log_override: str
    build_planner_dir_override: str

    @property
    def token_path(self) -> Path:
        return self.state_dir / "oauth_tokens.json"

    @property
    def characters_dir(self) -> Path:
        return self.state_dir / "characters"

    @property
    def stashes_dir(self) -> Path:
        return self.state_dir / "stashes"


def load_config() -> AppConfig:
    """Load configuration from environment variables with safe XDG defaults."""
    client_id = os.environ.get("POE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("POE_CLIENT_SECRET", "").strip()
    contact = os.environ.get("POE_CONTACT", "").strip()
    explicit_ua = os.environ.get("POE_USER_AGENT", "").strip()

    if explicit_ua:
        user_agent = explicit_ua
    elif client_id and contact:
        user_agent = f"OAuth {client_id}/0.1.0 (contact: {contact})"
    elif client_id:
        user_agent = f"OAuth {client_id}/0.1.0"
    else:
        user_agent = "poe2-companion/0.1.0"

    default_state = Path.home() / ".local" / "state" / "poe2-companion"
    state_dir = Path(os.environ.get("POE2_STATE_DIR", str(default_state))).expanduser()

    return AppConfig(
        client_id=client_id,
        client_secret=client_secret,
        contact=contact,
        user_agent=user_agent,
        default_account=os.environ.get("POE2_DEFAULT_ACCOUNT", "").strip(),
        default_league=os.environ.get("POE2_DEFAULT_LEAGUE", "Conquerors of Wraeclast").strip()
        or "Conquerors of Wraeclast",
        state_dir=state_dir,
        client_log_override=os.environ.get("POE2_CLIENT_LOG", "").strip(),
        build_planner_dir_override=os.environ.get("POE2_BUILD_PLANNER_DIR", "").strip(),
    )


def discover_client_log(override: str = "") -> Optional[Path]:
    """Locate Path of Exile 2's Client.txt across common Steam/Proton Linux paths."""
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override).expanduser())

    home = Path.home()
    candidates.extend(
        [
            home / ".local/share/Steam/steamapps/common/Path of Exile 2/logs/Client.txt",
            home
            / ".var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps/common/Path of Exile 2/logs/Client.txt",
            home / ".steam/steam/steamapps/common/Path of Exile 2/logs/Client.txt",
        ]
    )

    for path in candidates:
        if path.is_file():
            return path
    return None


def discover_build_planner_dir(override: str = "") -> Optional[Path]:
    """Locate the in-game PoE2 BuildPlanner directory in Steam/Proton or Documents."""
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override).expanduser())

    home = Path.home()
    rel = "pfx/drive_c/users/steamuser/Documents/My Games/Path of Exile 2/BuildPlanner"
    candidates.extend(
        [
            home / f".local/share/Steam/steamapps/compatdata/2694490/{rel}",
            home / f".var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps/compatdata/2694490/{rel}",
            home / f".steam/steam/steamapps/compatdata/2694490/{rel}",
            home / "Documents/My Games/Path of Exile 2/BuildPlanner",
        ]
    )

    for path in candidates:
        if path.is_dir():
            return path
    return None
