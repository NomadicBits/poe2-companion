"""Readers for PoE2 in-game BuildPlanner (.build JSON) files and PoB2 share codes."""

from __future__ import annotations

import base64
import json
import re
import xml.etree.ElementTree as ET
import zlib
from collections import Counter
from pathlib import Path
from typing import Any

from .item_parser import parse_item_text

_MAXROLL_TAG_RE = re.compile(r"</?(?:rgb\([^)]*\)|b|i|s|m)\{?|\}+")


def _strip_maxroll_markup(text: str) -> str:
    return _MAXROLL_TAG_RE.sub("", text).strip()


def _parse_loadout(ld: dict[str, Any], fallback_name: str = "") -> dict[str, Any]:
    passives = ld.get("passives") or []
    ws_counts = Counter(p.get("weapon_set", "main") for p in passives if isinstance(p, dict))

    skills_out: list[dict[str, Any]] = []
    for sk in ld.get("skills") or []:
        if not isinstance(sk, dict):
            continue
        raw_supports = sk.get("supports") or sk.get("support_skills") or []
        supports = [sup.get("id") for sup in raw_supports if isinstance(sup, dict)]
        skills_out.append(
            {
                "id": sk.get("id"),
                "weapon_set": sk.get("weapon_set"),
                "level_interval": sk.get("level_interval"),
                "supports": supports,
            }
        )

    items_out: list[dict[str, Any]] = []
    raw_items = ld.get("items") or ld.get("inventory_slots") or []
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        item_name = it.get("unique_name") or it.get("name")
        add_text = it.get("additional_text") or ""
        first_line = ""
        if add_text:
            first_line = _strip_maxroll_markup(add_text.splitlines()[0])
            if not item_name:
                item_name = first_line
        items_out.append(
            {
                "slot": it.get("slot") or it.get("inventory_id"),
                "name": item_name,
                "base_type": it.get("base_type") or it.get("type") or (first_line if it.get("unique_name") else None),
                "rarity": "Unique" if it.get("unique_name") else it.get("rarity"),
                "level_interval": it.get("level_interval"),
                "mods": it.get("mods") or it.get("explicit_mods") or [],
            }
        )

    return {
        "name": ld.get("name") or fallback_name,
        "ascendancy": ld.get("ascendancy"),
        "passive_count": len(passives),
        "passive_weapon_sets": dict(ws_counts),
        "skills": skills_out,
        "items": items_out,
    }


def list_build_files(planner_dir: Path) -> list[dict[str, Any]]:
    """List `.build` files inside the PoE2 BuildPlanner directory."""
    if not planner_dir.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for path in sorted(planner_dir.glob("*.build")):
        stat = path.stat()
        entries.append(
            {
                "filename": path.name,
                "path": str(path),
                "size_bytes": stat.st_size,
                "modified_at": int(stat.st_mtime),
            }
        )
    return entries


def parse_build_file(path: Path) -> dict[str, Any]:
    """Parse a PoB2 or Maxroll `.build` JSON guide into a concise agent summary."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    title = raw.get("title") or raw.get("name") or path.stem
    loadouts = raw.get("loadouts") or []
    if loadouts:
        parsed_loadouts = [_parse_loadout(ld) for ld in loadouts if isinstance(ld, dict)]
    elif any(k in raw for k in ("passives", "skills", "inventory_slots")):
        parsed_loadouts = [_parse_loadout(raw, fallback_name=str(title))]
    else:
        parsed_loadouts = []

    raw_notes = raw.get("notes") or raw.get("description") or ""
    return {
        "filename": path.name,
        "path": str(path),
        "title": title,
        "author": raw.get("author", ""),
        "source": raw.get("source") or raw.get("link") or "",
        "notes": _strip_maxroll_markup(str(raw_notes)) if raw.get("description") and not raw.get("notes") else raw_notes,
        "loadouts": parsed_loadouts,
    }


def decode_pob2_code(code_or_xml: str) -> dict[str, Any]:
    """Decode a Path of Building 2 share code (base64url+zlib) or raw XML export."""
    payload = code_or_xml.strip()
    if not payload:
        raise ValueError("Empty PoB2 code or XML string.")

    if payload.startswith("<"):
        xml_text = payload
    else:
        padded = payload + "=" * (-len(payload) % 4)
        compressed = base64.urlsafe_b64decode(padded.encode("ascii"))
        xml_text = zlib.decompress(compressed).decode("utf-8", errors="replace")

    root = ET.fromstring(xml_text)
    build_el = root.find("Build")
    build_info: dict[str, Any] = {}
    if build_el is not None:
        build_info = {
            "level": int(build_el.attrib["level"]) if build_el.attrib.get("level", "").isdigit() else None,
            "class_name": build_el.attrib.get("className", ""),
            "ascendancy": build_el.attrib.get("ascendClassName", ""),
            "bandit": build_el.attrib.get("bandit", ""),
            "main_socket_group": build_el.attrib.get("mainSocketGroup"),
        }

    skills: list[dict[str, Any]] = []
    skills_el = root.find("Skills")
    if skills_el is not None:
        for grp in skills_el.findall(".//Skill"):
            gems = [
                {
                    "name": gem.attrib.get("nameSpec") or gem.attrib.get("skillId", ""),
                    "level": gem.attrib.get("level"),
                    "quality": gem.attrib.get("quality"),
                    "enabled": gem.attrib.get("enabled", "true") == "true",
                }
                for gem in grp.findall("Gem")
            ]
            if gems:
                skills.append(
                    {
                        "label": grp.attrib.get("label", ""),
                        "slot": grp.attrib.get("slot", ""),
                        "enabled": grp.attrib.get("enabled", "true") == "true",
                        "gems": gems,
                    }
                )

    raw_items: dict[str, dict[str, Any]] = {}
    slot_map: dict[str, dict[str, Any]] = {}
    items_el = root.find("Items")
    if items_el is not None:
        for item_el in items_el.findall("Item"):
            item_id = item_el.attrib.get("id", "")
            raw_block = (item_el.text or "").strip()
            if not item_id or not raw_block:
                continue
            try:
                raw_items[item_id] = parse_item_text(raw_block)
            except ValueError:
                raw_items[item_id] = {"raw_text": raw_block}

        for slot_el in items_el.findall(".//Slot"):
            slot_name = slot_el.attrib.get("name", "")
            item_id = slot_el.attrib.get("itemId", "")
            if slot_name and item_id in raw_items:
                slot_map[slot_name.replace(" ", "")] = raw_items[item_id]

    return {
        "build": build_info,
        "skills": skills,
        "equipped_slots": slot_map,
        "all_items_count": len(raw_items),
    }
