"""A search spec (api.interface.Poe2SearchSpec) as the trade site's query body.

Stats with an importance rank the results by a weighted sum: the trade site's
stat group `type: "weight"`, sorted by "statgroup.0" (the index counts weight
groups only). Must-haves and stats with a minimum or maximum are required as
well, in an "and" group. Weights are divided by a top roll of the stat, so life
and attack speed count alike at the same importance.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Optional

from api.enums import Poe2Importance
from api.interface import Poe2PropFilter, Poe2SearchSpec, Poe2StatFilter

IMPORTANCE_FACTOR = {
    Poe2Importance.OFF: 0,
    Poe2Importance.LOW: 1,
    Poe2Importance.MID: 2,
    Poe2Importance.HIGH: 4,
    Poe2Importance.MUST: 4,
}

DEFENCE_ORDER = ("ar", "ev", "es", "ar_ev", "ar_es", "ev_es", "ar_ev_es")

SORT_OPTIONS: list[tuple[Optional[str], str]] = [
    (None, "Best match"),
    ("price", "Price (cheapest first)"),
    ("dps", "DPS"),
    ("pdps", "Physical DPS"),
    ("edps", "Elemental DPS"),
    ("ar", "Armour"),
    ("ev", "Evasion"),
    ("es", "Energy Shield"),
    ("spirit", "Spirit"),
    ("ilvl", "Item Level"),
]


@dataclass(frozen=True)
class PropDefinition:
    group: str
    key: str
    label: str
    aliases: tuple[str, ...]


# Keys and groups follow api/trade2/data/filters.
PROP_CATALOG: tuple[PropDefinition, ...] = (
    PropDefinition("type_filters", "ilvl", "Item Level", ("ilvl", "itemlevel")),
    PropDefinition("type_filters", "quality", "Item Quality", ("quality", "qual", "q")),
    PropDefinition("equipment_filters", "dps", "Damage per Second", ("dps",)),
    PropDefinition("equipment_filters", "pdps", "Physical DPS", ("pdps", "physdps")),
    PropDefinition("equipment_filters", "edps", "Elemental DPS", ("edps", "eledps")),
    PropDefinition("equipment_filters", "aps", "Attacks per Second", ("aps",)),
    PropDefinition("equipment_filters", "crit", "Critical Chance", ("crit",)),
    PropDefinition("equipment_filters", "ar", "Armour", ("ar", "arm", "armour", "armor")),
    PropDefinition("equipment_filters", "ev", "Evasion", ("ev", "eva", "evasion")),
    PropDefinition("equipment_filters", "es", "Energy Shield", ("es",)),
    PropDefinition("equipment_filters", "block", "Block", ("block",)),
    PropDefinition("equipment_filters", "spirit", "Spirit", ("spirit",)),
    PropDefinition("equipment_filters", "rune_sockets", "Augmentable Sockets", ("sockets", "runes")),
    PropDefinition("req_filters", "lvl", "Level", ("reqlvl", "req", "lvl", "level")),
    PropDefinition("misc_filters", "gem_level", "Gem Level", ("gemlvl", "gemlevel")),
    PropDefinition("misc_filters", "area_level", "Area Level", ("arealvl",)),
    PropDefinition("map_filters", "map_tier", "Waystone Tier", ("tier",)),
)


def prop_definition(alias: str) -> Optional[PropDefinition]:
    a = alias.lower()
    return next((d for d in PROP_CATALOG if a in d.aliases), None)


def prop_definition_by_key(key: str) -> Optional[PropDefinition]:
    return next((d for d in PROP_CATALOG if d.key == key), None)


# --- stat filters ---------------------------------------------------------------


def is_enabled(f: Poe2StatFilter) -> bool:
    return f.importance != Poe2Importance.OFF


def is_weighted(f: Poe2StatFilter) -> bool:
    """Has an importance level (counts in the weighted sum)."""
    return f.importance is not None and f.importance != Poe2Importance.OFF


def is_required(f: Poe2StatFilter) -> bool:
    """Must-haves, plain filters and anything with a minimum or maximum."""
    if not is_enabled(f):
        return False
    return (
        f.importance in (None, Poe2Importance.MUST) or f.min is not None or f.max is not None
    )


def _round_half_up(value: float, digits: int = 2) -> float:
    factor = 10**digits
    return math.floor(abs(value) * factor + 0.5) / factor * (1 if value >= 0 else -1)


def trade_weight(f: Poe2StatFilter) -> float:
    """The trade site's weight for the weighted-sum group."""
    factor = IMPORTANCE_FACTOR.get(f.importance or Poe2Importance.MUST, 4)
    scale = max(abs(f.scale if f.scale is not None else 100), 1)
    return _round_half_up(factor * 100 / scale)


def weighted(spec: Poe2SearchSpec) -> list[Poe2StatFilter]:
    return [f for f in spec.stats if is_weighted(f)]


def uses_weights(spec: Poe2SearchSpec) -> bool:
    return bool(weighted(spec)) and spec.min_matching is None


# --- props ----------------------------------------------------------------------


def prop_has_value(p: Poe2PropFilter) -> bool:
    return (
        p.min is not None or p.max is not None or p.option is not None or bool(p.input or "")
    )


def find_prop(spec: Poe2SearchSpec, group: str, key: str) -> Optional[Poe2PropFilter]:
    return next((p for p in spec.props if p.group == group and p.key == key), None)


def has_own_level(spec: Poe2SearchSpec) -> bool:
    return any(p.key == "lvl" and p.enabled and prop_has_value(p) for p in spec.props)


def is_empty(spec: Poe2SearchSpec) -> bool:
    return (
        spec.name is None
        and spec.type is None
        and spec.category is None
        and spec.rarity is None
        and not spec.stats
        and not spec.props
        and spec.price is None
    )


# --- request body ---------------------------------------------------------------


def _num(value: float) -> Any:
    """2.0 -> 2, so the body reads like the trade site's own."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _range(min_value: Optional[float], max_value: Optional[float]) -> dict:
    out: dict[str, Any] = {}
    if min_value is not None:
        out["min"] = _num(min_value)
    if max_value is not None:
        out["max"] = _num(max_value)
    return out


def request_body(spec: Poe2SearchSpec, max_level: Optional[int] = None) -> dict:
    """The JSON for POST /api/trade2/search. `max_level` applies unless the
    search has a level filter of its own."""
    spec = spec.model_copy(deep=True)
    if max_level is not None and not has_own_level(spec):
        spec.props = [p for p in spec.props if p.key != "lvl"]
        spec.props.append(
            Poe2PropFilter(group="req_filters", key="lvl", label="Level", max=float(max_level))
        )
    return _build(spec)


def _build(spec: Poe2SearchSpec) -> dict:
    query: dict[str, Any] = {"status": {"option": spec.status}}
    if spec.name:
        query["name"] = spec.name
    if spec.type:
        query["type"] = spec.type

    weights = uses_weights(spec)
    active = [f for f in spec.stats if is_enabled(f)]
    required = [f for f in active if is_required(f)] if weights else active
    and_filters = []
    for f in required:
        out: dict[str, Any] = {"id": f.stat_id, "disabled": False}
        value = _range(f.min, f.max)
        if value:
            out["value"] = value
        and_filters.append(out)
    group: dict[str, Any] = {
        "type": "and" if spec.min_matching is None else "count",
        "filters": and_filters,
    }
    if spec.min_matching is not None:
        group["value"] = {"min": spec.min_matching}
    groups: list[dict] = []
    if required or not weights:
        groups.append(group)
    if weights:
        groups.append(
            {
                "type": "weight",
                "filters": [
                    {"id": f.stat_id, "value": {"weight": _num(trade_weight(f))}, "disabled": False}
                    for f in weighted(spec)
                ],
            }
        )
    query["stats"] = groups

    filters: dict[str, dict[str, Any]] = {}

    def put(group_name: str, key: str, value: Any) -> None:
        filters.setdefault(group_name, {})[key] = value

    if spec.category:
        put("type_filters", "category", {"option": spec.category})
    if spec.defence:
        # Armour, evasion and energy shield present or absent, unless the
        # search sets that value itself.
        parts = set(spec.defence.split("_"))
        for key in ("ar", "ev", "es"):
            own = find_prop(spec, "equipment_filters", key)
            if own is not None and prop_has_value(own):
                continue
            put("equipment_filters", key, {"min": 1} if key in parts else {"max": 0})
    if spec.rarity:
        put("type_filters", "rarity", {"option": spec.rarity})
    for p in spec.props:
        if not (p.enabled and prop_has_value(p)):
            continue
        value = _range(p.min, p.max)
        if p.option is not None:
            value["option"] = p.option
        if p.input:
            value["input"] = p.input
        put(p.group, p.key, value)
    if spec.price and (spec.price.min is not None or spec.price.max is not None):
        value = _range(spec.price.min, spec.price.max)
        if spec.price.currency:
            value["option"] = spec.price.currency
        put("trade_filters", "price", value)
    if spec.indexed:
        put("trade_filters", "indexed", {"option": spec.indexed})
    if spec.corrupted is not None:
        put("misc_filters", "corrupted", {"option": "true" if spec.corrupted else "false"})
    if filters:
        query["filters"] = {
            name: {"filters": values, "disabled": False} for name, values in filters.items()
        }

    if spec.sort_by is None:
        sort = {"statgroup.0": "desc"} if weights else {"price": "asc"}
    elif spec.sort_by == "price":
        sort = {"price": "asc"}
    else:
        sort = {spec.sort_by: "desc"}
    return {"query": query, "sort": sort}


def clean_number(value: float) -> str:
    """"2" instead of "2.0", at most one decimal."""
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.1f}"


def summary(spec: Poe2SearchSpec, category_text: Optional[str] = None) -> str:
    """Short text for saved-search lists."""
    parts: list[str] = []
    if spec.name:
        parts.append(spec.name)
    if spec.type:
        parts.append(spec.type)
    if not spec.name and not spec.type and category_text:
        parts.append(category_text)
    active = [f for f in spec.stats if is_enabled(f)]
    if active:
        parts.append(f"{len(active)} Stats")
    if spec.price and spec.price.max is not None:
        parts.append(f"≤ {clean_number(spec.price.max)} {spec.price.currency or 'ex'}")
    return " · ".join(parts) if parts else "Everything"


STAT_SORT_PREFIX = "stat."
"""`sort_by` "stat.<stat id>" sorts by that stat, highest first (the trade
site's own sort key, e.g. "stat.pseudo.pseudo_total_life")."""


def stat_name(text: str) -> str:
    """"+# total maximum Life" -> "total maximum Life"."""
    return " ".join(re.sub(r"[+-]?#%?", " ", text).split())


def stat_phrase(f: Poe2StatFilter) -> str:
    """"total maximum Life 80+", "increased Attack Speed (high)"."""
    phrase = stat_name(f.text)
    if f.min is not None and f.max is not None:
        phrase += f" {clean_number(f.min)}–{clean_number(f.max)}"
    elif f.min is not None:
        phrase += f" {clean_number(f.min)}+"
    elif f.max is not None:
        phrase += f" ≤{clean_number(f.max)}"
    if is_weighted(f):
        phrase += f" ({f.importance.value})"
    return phrase


def price_phrase(spec: Poe2SearchSpec) -> Optional[str]:
    price = spec.price
    if price is None or (price.min is None and price.max is None):
        return None
    currency = price.currency or "exalted"
    if price.min is not None and price.max is not None:
        return f"{clean_number(price.min)}–{clean_number(price.max)} {currency}"
    if price.max is not None:
        return f"≤ {clean_number(price.max)} {currency}"
    return f"≥ {clean_number(price.min)} {currency}"


def describe(spec: Poe2SearchSpec, category_text: Optional[str] = None, max_stats: int = 3) -> str:
    """One line for the search history and the Wingman: "Ring · total
    maximum Life 80+ · ≤ 2 divine"."""
    parts: list[str] = []
    if spec.name:
        parts.append(spec.name)
    if spec.type and spec.type != spec.name:
        parts.append(spec.type)
    if not spec.name and not spec.type and (category_text or spec.category):
        parts.append(category_text or spec.category)
    if spec.rarity and spec.rarity != "unique":
        parts.append(spec.rarity)
    active = [f for f in spec.stats if is_enabled(f)]
    parts.extend(stat_phrase(f) for f in active[:max_stats])
    if len(active) > max_stats:
        parts.append(f"{len(active) - max_stats} more stats")
    price = price_phrase(spec)
    if price:
        parts.append(price)
    return " · ".join(parts) if parts else "Everything"


def sort_text(spec: Poe2SearchSpec, stat_text: Optional[str] = None) -> str:
    """How the results are sorted, in words. `stat_text` names a sort stat
    that is not among the search's stats."""
    key = spec.sort_by
    if key is None:
        return "best match" if uses_weights(spec) else "cheapest first"
    if key == "price":
        return "cheapest first"
    if key.startswith(STAT_SORT_PREFIX):
        stat_id = key[len(STAT_SORT_PREFIX) :]
        row = next((f for f in spec.stats if f.stat_id == stat_id), None)
        name = stat_name(row.text) if row else (stat_name(stat_text) if stat_text else stat_id)
        return f"highest {name} first"
    label = dict(SORT_OPTIONS).get(key, key)
    return f"highest {label} first"
