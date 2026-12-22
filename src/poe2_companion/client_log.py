"""Parser for Path of Exile 2's local Client.txt telemetry log."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

_RE_LEVEL = re.compile(
    r"^(\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2})\s+.*?\[INFO Client \d+\]\s*:\s*(.+?)\s+\(([^)]+)\)\s+is now level\s+(\d+)\b"
)
_RE_DEATH = re.compile(
    r"^(\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2})\s+.*?\[INFO Client \d+\]\s*:\s*(.+?)\s+has been slain\."
)
_RE_WHISPER = re.compile(
    r"^(\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2})\s+.*?\[INFO Client \d+\]\s*(@(?:From|To)\s+.+)$"
)
_RE_AREA = re.compile(
    r'^(\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2})\s+.*?Generating level (\d+) area "([^"]+)"'
)


def tail_client_log(path: Path, tail_bytes: int = 350_000) -> list[str]:
    """Read the trailing `tail_bytes` of `Client.txt` efficiently."""
    with path.open("rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - tail_bytes))
        raw = fh.read().decode("utf-8", errors="replace")
    return raw.splitlines()


def parse_client_log(
    path: Path,
    *,
    character_name: str = "",
    tail_bytes: int = 500_000,
    max_whispers: int = 15,
) -> dict[str, Any]:
    """Extract characters (latest level & ascendancy), deaths, recent zones, and whispers."""
    lines = tail_client_log(path, tail_bytes=tail_bytes)
    chars: dict[str, dict[str, Any]] = {}
    whispers: list[dict[str, str]] = []
    areas: list[dict[str, Any]] = []

    target_lower = character_name.strip().lower()

    for line in lines:
        if m := _RE_LEVEL.match(line):
            ts, name, asc, lvl = m.group(1), m.group(2).strip(), m.group(3).strip(), int(m.group(4))
            entry = chars.setdefault(
                name,
                {"name": name, "ascendancy": asc, "level": lvl, "deaths_in_tail": 0, "last_seen": ts},
            )
            entry["ascendancy"] = asc
            entry["level"] = max(int(entry.get("level") or 0), lvl)
            entry["last_seen"] = ts
            continue

        if m := _RE_DEATH.match(line):
            ts, name = m.group(1), m.group(2).strip()
            entry = chars.setdefault(
                name,
                {"name": name, "ascendancy": "", "level": None, "deaths_in_tail": 0, "last_seen": ts},
            )
            entry["deaths_in_tail"] = int(entry.get("deaths_in_tail", 0)) + 1
            entry["last_seen"] = ts
            continue

        if m := _RE_WHISPER.match(line):
            whispers.append({"timestamp": m.group(1), "message": m.group(2).strip()})
            continue

        if m := _RE_AREA.match(line):
            areas.append({"timestamp": m.group(1), "area_level": int(m.group(2)), "area_id": m.group(3)})

    char_list = sorted(chars.values(), key=lambda c: c.get("last_seen") or "", reverse=True)
    if target_lower:
        char_list = [c for c in char_list if c["name"].lower() == target_lower]

    return {
        "log_path": str(path),
        "characters": char_list,
        "recent_areas": areas[-5:],
        "recent_whispers": whispers[-max(1, max_whispers) :],
    }
