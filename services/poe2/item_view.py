"""A trade listing as Poe2ItemView: everything needed to draw it like the in-game
tooltip. Bookmarks store the view, so they still show after the listing is gone."""

from __future__ import annotations

from typing import Any, Optional

from api.interface import Poe2ItemView, Poe2ModLine, Poe2ModSection
from services.poe2.stat_index import plain

# Tooltip order.
MOD_SECTIONS = (
    ("enchant", "enchantMods"),
    ("rune", "runeMods"),
    ("implicit", "implicitMods"),
    ("fractured", "fracturedMods"),
    ("explicit", "explicitMods"),
    ("desecrated", "desecratedMods"),
    ("mutated", "mutatedMods"),
    ("crafted", "craftedMods"),
)


def _mod(raw: Any) -> Poe2ModLine:
    """Mods come as plain strings or as objects with tier information."""
    if isinstance(raw, str):
        return Poe2ModLine(text=plain(raw))
    tier = next((m.get("tier") for m in raw.get("mods") or [] if m.get("tier")), None)
    return Poe2ModLine(text=plain(raw.get("description", "")), tier=tier, hash=raw.get("hash"))


def property_text(prop: dict) -> str:
    """{"name": "Armour", "values": [["120", 1]]} -> "Armour: 120"."""
    values = [
        pair[0]
        for pair in prop.get("values") or []
        if isinstance(pair, list) and pair and isinstance(pair[0], str)
    ]
    name = plain(prop.get("name", ""))
    if not values:
        return name
    if "{0}" in name:
        for i, v in enumerate(values):
            name = name.replace("{" + str(i) + "}", v)
        return name
    return f"{name}: {', '.join(values)}" if name else ", ".join(values)


def score(item: dict) -> Optional[float]:
    """The weighted-sum score of a weighted search ("Sum: 412" in pseudoMods)."""
    for raw in item.get("pseudoMods") or []:
        mod = _mod(raw)
        if (mod.hash or "").startswith("statgroup") or mod.text.startswith("Sum:"):
            try:
                return float(mod.text.replace("Sum:", "").strip())
            except ValueError:
                return None
    return None


def display_name(item: dict) -> str:
    name, type_line = plain(item.get("name", "")), plain(item.get("typeLine", ""))
    return f"{name} {type_line}" if name else type_line


def from_listing(listing: dict, league: Optional[str] = None) -> Poe2ItemView:
    item = listing.get("item") or {}
    info = listing.get("listing") or {}
    account = info.get("account") or {}
    price = info.get("price") or {}
    extended = item.get("extended") or {}
    requirements = item.get("requirements") or []
    sections = []
    for kind, key in MOD_SECTIONS:
        mods = item.get(key) or []
        if mods:
            sections.append(Poe2ModSection(kind=kind, lines=[_mod(m) for m in mods]))
    instant = info.get("hideout_token") is not None
    return Poe2ItemView(
        id=listing.get("id", ""),
        name=plain(item.get("name", "")),
        type_line=plain(item.get("typeLine", "")),
        rarity=item.get("rarity"),
        frame_type=item.get("frameType"),
        icon=item.get("icon"),
        width=item.get("w"),
        height=item.get("h"),
        item_level=item.get("ilvl"),
        properties=[property_text(p) for p in item.get("properties") or []],
        requirements=(
            "Requires " + ", ".join(property_text(r) for r in requirements) if requirements else None
        ),
        sections=sections,
        corrupted=bool(item.get("corrupted")),
        note=item.get("note"),
        dps=extended.get("dps"),
        pdps=extended.get("pdps"),
        edps=extended.get("edps"),
        score=score(item),
        price_amount=price.get("amount"),
        price_currency=price.get("currency"),
        seller=account.get("lastCharacterName") or account.get("name") or "",
        indexed=info.get("indexed"),
        online=account.get("online") is not None or instant,
        instant_buyout=instant,
        whisper=info.get("whisper"),
        league=league,
    )
