"""What the trade site tells us about the game's items and stats.

GGG serves it at /api/trade2/data/{stats,items,static,filters,leagues}. Core
keeps a copy for 6 hours in its app data, so parsing works offline too.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from services.poe2.stat_index import StatEntry, StatIndex

ENDPOINTS = ("stats", "items", "static", "filters", "leagues")
CACHE_SECONDS = 6 * 3600
CDN = "https://web.poecdn.com"


@dataclass(frozen=True)
class KnownItem:
    """A base type or unique item the trade site knows."""

    type: str
    """Base type, e.g. "Sapphire Ring"."""
    name: Optional[str]
    """Unique name, e.g. "Andvarius"."""
    category: str
    """Item group id, e.g. "accessory"."""

    @property
    def is_unique(self) -> bool:
        return self.name is not None

    @property
    def display(self) -> str:
        return f"{self.name} {self.type}" if self.name else self.type


@dataclass(frozen=True)
class FilterOption:
    id: Optional[str]
    text: str


@dataclass(frozen=True)
class League:
    id: str
    text: str


class TradeData:
    def __init__(
        self,
        stats: list[dict],
        items: list[dict],
        statics: list[dict],
        filters: list[dict],
        leagues: list[dict],
    ):
        self.stats: list[StatEntry] = [
            StatEntry(id=e["id"], text=e["text"], type=e.get("type", ""))
            for group in stats
            for e in group.get("entries", [])
        ]
        self.stats_by_id: dict[str, StatEntry] = {}
        for s in self.stats:
            self.stats_by_id.setdefault(s.id, s)
        self.group_labels = {g["id"]: g.get("label", g["id"]) for g in stats}

        known: list[KnownItem] = []
        seen: set[str] = set()
        for group in items:
            for e in group.get("entries", []):
                unique = bool((e.get("flags") or {}).get("unique"))
                item = KnownItem(
                    type=e["type"], name=e.get("name") if unique else None, category=group["id"]
                )
                if item.display not in seen:
                    seen.add(item.display)
                    known.append(item)
        self.items = known
        self._unique_names = {i.name.lower() for i in known if i.name}

        self.currencies: dict[str, dict] = {}
        for group in statics:
            for e in group.get("entries", []):
                self.currencies.setdefault(e["id"], e)

        all_filters = [f for g in filters for f in g.get("filters", [])]

        def options(filter_id: str) -> list[FilterOption]:
            f = next((f for f in all_filters if f.get("id") == filter_id), None)
            opts = ((f or {}).get("option") or {}).get("options") or []
            return [FilterOption(id=o.get("id"), text=o.get("text", "")) for o in opts]

        self.categories = [o for o in options("category") if o.id is not None]
        self.status_options = options("status")
        self.leagues = [League(id=l["id"], text=l.get("text", l["id"])) for l in leagues]
        self.stat_index = StatIndex(self.stats)

    def stat(self, stat_id: str) -> Optional[StatEntry]:
        return self.stats_by_id.get(stat_id)

    def is_unique_name(self, name: str) -> bool:
        return name.lower() in self._unique_names

    def category_text(self, category: Optional[str]) -> Optional[str]:
        if not category:
            return None
        return next((c.text for c in self.categories if c.id == category), None)

    def currency_name(self, currency: str) -> str:
        return (self.currencies.get(currency) or {}).get("text", currency)

    def currency_image_url(self, currency: str) -> Optional[str]:
        image = (self.currencies.get(currency) or {}).get("image")
        if not image:
            return None
        return image if image.startswith("http") else CDN + image

    @property
    def default_league(self) -> Optional[League]:
        """The current temporary softcore trade league."""
        for league in self.leagues:
            if not league.id.startswith("HC ") and league.id not in ("Standard", "Hardcore"):
                return league
        return self.leagues[0] if self.leagues else None

    @classmethod
    def from_blobs(cls, blobs: dict[str, Any]) -> "TradeData":
        """From the five endpoints' JSON (each {"result": [...]})."""

        def result(name: str) -> list:
            value = blobs[name]
            if isinstance(value, (bytes, str)):
                value = json.loads(value)
            return value.get("result", [])

        return cls(
            stats=result("stats"),
            items=result("items"),
            statics=result("static"),
            filters=result("filters"),
            leagues=result("leagues"),
        )


async def load(
    cache_dir: str,
    fetch: Callable[[str], Awaitable[bytes]],
    force_refresh: bool = False,
) -> TradeData:
    """Cached files younger than 6 hours, otherwise `fetch(name)`. Offline or
    blocked, an older copy is used."""
    os.makedirs(cache_dir, exist_ok=True)
    blobs: dict[str, bytes] = {}
    for name in ENDPOINTS:
        file = os.path.join(cache_dir, f"{name}.json")
        try:
            age = time.time() - os.path.getmtime(file)
        except OSError:
            age = float("inf")
        if not force_refresh and age < CACHE_SECONDS:
            try:
                with open(file, "rb") as f:
                    blobs[name] = f.read()
                continue
            except OSError:
                pass
        try:
            data = await fetch(name)
            json.loads(data)  # Never cache a broken answer.
            tmp = file + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, file)
            blobs[name] = data
        except Exception as error:
            try:
                with open(file, "rb") as f:
                    blobs[name] = f.read()
            except OSError:
                raise error from None
    return TradeData.from_blobs(blobs)
