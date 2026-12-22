"""Persistent local character & stash snapshot storage and clipboard helpers."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

from .config import AppConfig

_SAFE_RE = re.compile(r"[^a-zA-Z0-9_.-]+")


def _safe_stem(name: str) -> str:
    cleaned = _SAFE_RE.sub("_", name.strip()).strip("._")
    return cleaned or "unnamed"


def _write_private_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def read_system_clipboard() -> str:
    """Read plain text from Wayland (`wl-paste`) or X11 (`xclip`) clipboard."""
    if shutil.which("wl-paste"):
        proc = subprocess.run(
            ["wl-paste", "--no-newline"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout
    if shutil.which("xclip"):
        proc = subprocess.run(
            ["xclip", "-selection", "clipboard", "-o"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout
    raise RuntimeError("No clipboard reader succeeded (checked wl-paste and xclip).")


def _auto_assign_ring_charm_slot(existing_slots: dict[str, Any], preferred: str) -> str:
    if preferred == "Ring1" and "Ring1" in existing_slots and "Ring2" not in existing_slots:
        return "Ring2"
    if preferred == "Charm1" and "Charm1" in existing_slots:
        if "Charm2" not in existing_slots:
            return "Charm2"
        if "Charm3" not in existing_slots:
            return "Charm3"
    return preferred


class LocalStateStore:
    """Manages local character equipment snapshots and offline stash captures."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def list_characters(self) -> list[dict[str, Any]]:
        if not self.config.characters_dir.is_dir():
            return []
        results: list[dict[str, Any]] = []
        for path in sorted(self.config.characters_dir.glob("*.json")):
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
                results.append(
                    {
                        "name": doc.get("name", path.stem),
                        "league": doc.get("league", ""),
                        "level": doc.get("level"),
                        "ascendancy": doc.get("ascendancy", ""),
                        "slots_filled": sorted(doc.get("equipment", {}).keys()),
                        "updated_at": doc.get("updated_at"),
                        "path": str(path),
                    }
                )
            except (OSError, ValueError):
                continue
        return results

    def load_character(self, name: str) -> dict[str, Any]:
        path = self.config.characters_dir / f"{_safe_stem(name)}.json"
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        return {
            "name": name,
            "league": self.config.default_league,
            "level": None,
            "ascendancy": "",
            "equipment": {},
            "updated_at": None,
        }

    def save_character_items(
        self,
        name: str,
        items: list[dict[str, Any]],
        *,
        slot_override: str = "",
        league: str = "",
    ) -> dict[str, Any]:
        doc = self.load_character(name)
        if league:
            doc["league"] = league
        equipment: dict[str, Any] = doc.setdefault("equipment", {})

        assigned: list[str] = []
        for item in items:
            slot = slot_override or item.get("inferred_slot") or "Inventory"
            if not slot_override:
                slot = _auto_assign_ring_charm_slot(equipment, slot)
            equipment[slot] = item
            assigned.append(slot)

        doc["updated_at"] = int(time.time())
        path = self.config.characters_dir / f"{_safe_stem(name)}.json"
        _write_private_json(path, doc)
        return {"character": doc, "assigned_slots": assigned, "path": str(path)}

    def save_character_snapshot(
        self,
        name: str,
        equipment: dict[str, Any],
        *,
        level: Optional[int] = None,
        ascendancy: str = "",
        league: str = "",
    ) -> dict[str, Any]:
        """Persist a full character equipment map (e.g. from Chrome CDP) in one write."""
        doc = self.load_character(name)
        if equipment:
            doc["equipment"] = equipment
        if level is not None:
            doc["level"] = level
        if ascendancy:
            doc["ascendancy"] = ascendancy
        if league:
            doc["league"] = league
        doc["updated_at"] = int(time.time())
        path = self.config.characters_dir / f"{_safe_stem(name)}.json"
        _write_private_json(path, doc)
        return {"character": doc, "path": str(path)}

    def list_stashes(self) -> list[dict[str, Any]]:
        if not self.config.stashes_dir.is_dir():
            return []
        tabs: list[dict[str, Any]] = []
        for path in sorted(self.config.stashes_dir.glob("*.json")):
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
                tabs.append(
                    {
                        "tab_name": doc.get("tab_name", path.stem),
                        "item_count": len(doc.get("items", [])),
                        "updated_at": doc.get("updated_at"),
                        "items": doc.get("items", []),
                    }
                )
            except (OSError, ValueError):
                continue
        return tabs

    def add_stash_items(self, tab_name: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        path = self.config.stashes_dir / f"{_safe_stem(tab_name)}.json"
        if path.is_file():
            doc = json.loads(path.read_text(encoding="utf-8"))
        else:
            doc = {"tab_name": tab_name, "items": [], "updated_at": None}

        existing = doc.setdefault("items", [])
        seen_raw = {it.get("raw_text") for it in existing if it.get("raw_text")}
        added = 0
        for item in items:
            raw = item.get("raw_text")
            if raw and raw in seen_raw:
                continue
            existing.append(item)
            if raw:
                seen_raw.add(raw)
            added += 1

        doc["updated_at"] = int(time.time())
        _write_private_json(path, doc)
        return {"tab_name": tab_name, "added": added, "total_items": len(existing), "path": str(path)}


def summarize_character_gear(equipment: dict[str, Any], res_penalty: int = 0) -> dict[str, Any]:
    """Compute total gear stats, resistance deficits to 75%, weapon pDPS, and missing slots."""
    totals: dict[str, float] = {
        "gear_life": 0.0,
        "gear_spirit": 0.0,
        "gear_str": 0.0,
        "gear_dex": 0.0,
        "gear_int": 0.0,
        "fire_res_from_gear": 0.0,
        "cold_res_from_gear": 0.0,
        "lightning_res_from_gear": 0.0,
        "chaos_res_from_gear": 0.0,
        "movement_speed_pct": 0.0,
        "plus_melee_skills": 0.0,
    }
    best_weapon_pdps = 0.0
    best_weapon_total_dps = 0.0
    core_slots = ["Weapon1", "BodyArmour", "Helmet", "Gloves", "Boots", "Belt", "Amulet", "Ring1", "Ring2"]
    missing_core_slots = [slot for slot in core_slots if slot not in equipment]

    for item in equipment.values():
        sc = item.get("stat_contributions", {})
        totals["gear_life"] += float(sc.get("life", 0.0))
        totals["gear_spirit"] += float(sc.get("spirit", 0.0))
        totals["gear_str"] += float(sc.get("str", 0.0))
        totals["gear_dex"] += float(sc.get("dex", 0.0))
        totals["gear_int"] += float(sc.get("int", 0.0))
        totals["fire_res_from_gear"] += float(sc.get("fire_res", 0.0))
        totals["cold_res_from_gear"] += float(sc.get("cold_res", 0.0))
        totals["lightning_res_from_gear"] += float(sc.get("lightning_res", 0.0))
        totals["chaos_res_from_gear"] += float(sc.get("chaos_res", 0.0))
        totals["movement_speed_pct"] += float(sc.get("movement_speed", 0.0))
        totals["plus_melee_skills"] += float(sc.get("plus_melee_skills", 0.0))

        pdps = item.get("pdps")
        if pdps:
            best_weapon_pdps = max(best_weapon_pdps, float(pdps))
        tdps = item.get("total_dps")
        if tdps:
            best_weapon_total_dps = max(best_weapon_total_dps, float(tdps))

    net_res = {
        "fire": round(totals["fire_res_from_gear"] - res_penalty, 1),
        "cold": round(totals["cold_res_from_gear"] - res_penalty, 1),
        "lightning": round(totals["lightning_res_from_gear"] - res_penalty, 1),
        "chaos": round(totals["chaos_res_from_gear"] - res_penalty, 1),
    }
    deficit_to_75 = {
        k: round(max(0.0, 75.0 - v), 1)
        for k, v in net_res.items()
        if k in ("fire", "cold", "lightning")
    }

    return {
        "totals": {k: round(v, 1) for k, v in totals.items()},
        "net_resistances_estimate": net_res,
        "res_penalty_applied": res_penalty,
        "deficit_to_75_cap": deficit_to_75,
        "best_weapon_pdps": round(best_weapon_pdps, 1),
        "best_weapon_total_dps": round(best_weapon_total_dps, 1),
        "missing_core_slots": missing_core_slots,
    }
