"""Zero-auth official Path of Exile 2 Trade2 API client (public stashes, merchant tabs, and upgrades)."""

from __future__ import annotations

import re
import urllib.parse
from collections import defaultdict
from typing import Any, Optional

import httpx

from .rate_limit import IntervalLimiter

TRADE2_BASE = "https://www.pathofexile.com/api/trade2"
TRADE2_WEB_BASE = "https://www.pathofexile.com/trade2/search/poe2"

_RANGE_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)")
_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")

# Verified PoE2 Trade2 stat filter IDs
STAT_IDS: dict[str, str] = {
    "life": "pseudo.pseudo_total_life",
    "total_ele_res": "pseudo.pseudo_total_elemental_resistance",
    "fire_res": "pseudo.pseudo_total_fire_resistance",
    "cold_res": "pseudo.pseudo_total_cold_resistance",
    "lightning_res": "pseudo.pseudo_total_lightning_resistance",
    "chaos_res": "pseudo.pseudo_total_chaos_resistance",
    "move_speed": "pseudo.pseudo_increased_movement_speed",
    "attack_speed": "explicit.stat_681332047",
    "plus_melee_skills": "explicit.stat_9187492",
}


def _extract_item_metrics(item: dict[str, Any]) -> dict[str, Any]:
    """Compute weapon pDPS/eDPS and extract clean mods from a Trade2 item object."""
    props: dict[str, str] = {}
    phys_avg = 0.0
    ele_avg = 0.0
    aps = 0.0
    for prop in item.get("properties", []):
        name = re.sub(r"\[(?:[^\]|]+\|)?([^\]]+)\]", r"\1", prop.get("name", ""))
        vals = prop.get("values") or []
        if not vals:
            continue
        val_str = str(vals[0][0])
        props[name] = val_str
        low_name = name.lower()
        if "physical damage" in low_name:
            if m := _RANGE_NUM_RE.search(val_str):
                phys_avg = (float(m.group(1)) + float(m.group(2))) / 2.0
        elif "elemental damage" in low_name or any(
            elem in low_name for elem in ("fire damage", "cold damage", "lightning damage")
        ):
            for a, b in _RANGE_NUM_RE.findall(val_str):
                ele_avg += (float(a) + float(b)) / 2.0
        elif "attacks per second" in low_name:
            if m := _NUM_RE.search(val_str):
                aps = float(m.group(1))

    pdps = round(phys_avg * aps, 1) if phys_avg and aps else None
    edps = round(ele_avg * aps, 1) if ele_avg and aps else 0.0
    total_dps = round((pdps or 0.0) + edps, 1) if aps and (phys_avg or ele_avg) else None

    mods: list[str] = []
    for mod in item.get("explicitMods", []) or []:
        if isinstance(mod, dict):
            desc = re.sub(r"\[(?:[^\]|]+\|)?([^\]]+)\]", r"\1", mod.get("description", ""))
            if desc:
                mods.append(desc)
        elif isinstance(mod, str):
            mods.append(mod)

    implicits: list[str] = []
    for mod in item.get("implicitMods", []) or []:
        if isinstance(mod, dict):
            desc = re.sub(r"\[(?:[^\]|]+\|)?([^\]]+)\]", r"\1", mod.get("description", ""))
            if desc:
                implicits.append(desc)
        elif isinstance(mod, str):
            implicits.append(mod)

    reqs: dict[str, Any] = {}
    for req in item.get("requirements", []) or []:
        rname = re.sub(r"\[(?:[^\]|]+\|)?([^\]]+)\]", r"\1", req.get("name", ""))
        rvals = req.get("values") or []
        if rname and rvals:
            reqs[rname.lower()] = rvals[0][0]

    return {
        "name": item.get("name", ""),
        "base_type": item.get("typeLine", ""),
        "ilvl": item.get("ilvl"),
        "rarity": item.get("rarity", ""),
        "corrupted": bool(item.get("corrupted", False)),
        "requirements": reqs,
        "properties": props,
        "pdps": pdps,
        "edps": edps if total_dps is not None else None,
        "total_dps": total_dps,
        "implicit_mods": implicits,
        "explicit_mods": mods,
    }


class Trade2Client:
    """Rate-limited client for GGG's public PoE2 Trade2 search and fetch endpoints."""

    def __init__(
        self,
        user_agent: str = "poe2-companion/0.1.0",
        post_interval: float = 2.8,
        get_interval: float = 0.5,
    ) -> None:
        self.user_agent = user_agent
        self._post_limiter = IntervalLimiter(post_interval)
        self._get_limiter = IntervalLimiter(get_interval)

    def list_leagues(self) -> list[dict[str, Any]]:
        """List active PoE2 trade leagues."""
        self._get_limiter.wait()
        resp = httpx.get(
            f"{TRADE2_BASE}/data/leagues",
            headers={"User-Agent": self.user_agent},
            timeout=10.0,
        )
        resp.raise_for_status()
        return resp.json().get("result", [])

    def _search(self, league: str, payload: dict[str, Any]) -> dict[str, Any]:
        self._post_limiter.wait()
        enc_league = urllib.parse.quote(league)
        resp = httpx.post(
            f"{TRADE2_BASE}/search/poe2/{enc_league}",
            json=payload,
            headers={
                "User-Agent": self.user_agent,
                "Content-Type": "application/json",
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        return resp.json()

    def _fetch_ids(self, item_ids: list[str], qid: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for idx in range(0, len(item_ids), 10):
            batch = item_ids[idx : idx + 10]
            self._get_limiter.wait()
            resp = httpx.get(
                f"{TRADE2_BASE}/fetch/{','.join(batch)}",
                params={"query": qid, "realm": "poe2"},
                headers={"User-Agent": self.user_agent},
                timeout=15.0,
            )
            resp.raise_for_status()
            items.extend(resp.json().get("result", []))
        return items

    @staticmethod
    def _normalize_listing(entry: dict[str, Any]) -> dict[str, Any]:
        listing = entry.get("listing", {})
        item = entry.get("item", {})
        stash = listing.get("stash", {}) or {}
        price = listing.get("price", {}) or {}
        metrics = _extract_item_metrics(item)
        return {
            "id": entry.get("id"),
            "seller": (listing.get("account") or {}).get("name", ""),
            "status": ((listing.get("account") or {}).get("online") or {}).get("league", ""),
            "method": listing.get("method", ""),
            "fee_gold": listing.get("fee"),
            "price": {
                "amount": price.get("amount"),
                "currency": price.get("currency"),
            }
            if price
            else None,
            "stash": {
                "name": stash.get("name", ""),
                "x": stash.get("x"),
                "y": stash.get("y"),
            }
            if stash
            else None,
            "whisper": listing.get("whisper", ""),
            **metrics,
        }

    def scan_account_public_stash(
        self,
        account_name: str,
        league: str,
        *,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Fetch public/Merchant stash tab listings for `account_name` grouped by tab name."""
        capped_limit = max(1, min(limit, 100))
        payload = {
            "query": {
                "status": {"option": "any"},
                "stats": [{"type": "and", "filters": []}],
                "filters": {
                    "trade_filters": {
                        "filters": {
                            "account": {"input": account_name},
                        }
                    }
                },
            },
            "sort": {"price": "asc"},
        }
        search_res = self._search(league, payload)
        qid = search_res.get("id", "")
        total = int(search_res.get("total", 0))
        result_ids = (search_res.get("result") or [])[:capped_limit]
        trade_url = f"{TRADE2_WEB_BASE}/{urllib.parse.quote(league)}/{qid}" if qid else ""

        fetched = self._fetch_ids(result_ids, qid) if result_ids and qid else []
        tabs: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for raw_entry in fetched:
            norm = self._normalize_listing(raw_entry)
            tab_name = (norm.get("stash") or {}).get("name") or "(Merchant / Unlisted Tab)"
            tabs[tab_name].append(norm)

        return {
            "account_name": account_name,
            "league": league,
            "total_listed": total,
            "fetched_count": len(fetched),
            "trade_url": trade_url,
            "tabs": [
                {"tab_name": tab, "item_count": len(items), "items": items}
                for tab, items in sorted(tabs.items())
            ],
        }

    def search_upgrades(
        self,
        league: str,
        *,
        status: str = "onlineleague",
        category: str = "",
        term: str = "",
        max_price_exalted: Optional[float] = None,
        max_level: Optional[int] = None,
        max_int: Optional[int] = None,
        max_str: Optional[int] = None,
        max_dex: Optional[int] = None,
        min_pdps: Optional[float] = None,
        min_dps: Optional[float] = None,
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
    ) -> dict[str, Any]:
        """Search PoE2 Trade2 listings with 0-Gold (onlineleague) or Instant Buyout filters."""
        stat_filters: list[dict[str, Any]] = []
        stat_map = {
            "life": min_life,
            "total_ele_res": min_total_ele_res,
            "fire_res": min_fire_res,
            "cold_res": min_cold_res,
            "lightning_res": min_lightning_res,
            "chaos_res": min_chaos_res,
            "move_speed": min_move_speed,
            "attack_speed": min_attack_speed,
            "plus_melee_skills": min_plus_melee_skills,
        }
        for key, min_val in stat_map.items():
            if min_val is not None:
                stat_filters.append({"id": STAT_IDS[key], "value": {"min": min_val}})

        filters: dict[str, Any] = {}
        if category:
            filters["type_filters"] = {"filters": {"category": {"option": category}}}

        equip_filters: dict[str, Any] = {}
        if min_pdps is not None:
            equip_filters["pdps"] = {"min": min_pdps}
        if min_dps is not None:
            equip_filters["dps"] = {"min": min_dps}
        if equip_filters:
            filters["equipment_filters"] = {"filters": equip_filters}

        req_filters: dict[str, Any] = {}
        if max_level is not None:
            req_filters["lvl"] = {"max": max_level}
        if max_int is not None:
            req_filters["int"] = {"max": max_int}
        if max_str is not None:
            req_filters["str"] = {"max": max_str}
        if max_dex is not None:
            req_filters["dex"] = {"max": max_dex}
        if req_filters:
            filters["req_filters"] = {"filters": req_filters}

        if max_price_exalted is not None:
            filters["trade_filters"] = {
                "filters": {"price": {"option": "exalted", "max": max_price_exalted}}
            }

        query: dict[str, Any] = {
            "status": {"option": status},
            "stats": [{"type": "and", "filters": stat_filters}],
            "filters": filters,
        }
        if term:
            query["term"] = term

        sort_dir = "desc" if sort_by in ("pdps", "dps") else "asc"
        payload = {"query": query, "sort": {sort_by: sort_dir}}

        search_res = self._search(league, payload)
        qid = search_res.get("id", "")
        total = int(search_res.get("total", 0))
        capped = max(1, min(limit, 10))
        result_ids = (search_res.get("result") or [])[:capped]
        fetched = self._fetch_ids(result_ids, qid) if result_ids and qid else []

        return {
            "league": league,
            "status_mode": status,
            "total": total,
            "trade_url": f"{TRADE2_WEB_BASE}/{urllib.parse.quote(league)}/{qid}" if qid else "",
            "listings": [self._normalize_listing(entry) for entry in fetched],
        }
