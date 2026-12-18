"""An item copied in game (Ctrl/Cmd+C, plain or advanced copy) -> parsed item ->
a search for similar items."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Optional

from api.enums import Poe2Importance
from api.interface import (
    Poe2ParsedItem,
    Poe2ParsedMod,
    Poe2PropFilter,
    Poe2SearchSpec,
    Poe2StatFilter,
)
from services.poe2.search_spec import prop_definition_by_key
from services.poe2.stat_index import StatMatch, plain, wants_local
from services.poe2.trade_data import TradeData

SEPARATOR = "--------"

# Item class as the game shows it -> trade category.
CLASS_TO_CATEGORY = {
    "Rings": "accessory.ring", "Amulets": "accessory.amulet", "Belts": "accessory.belt",
    "Helmets": "armour.helmet", "Body Armours": "armour.chest", "Gloves": "armour.gloves",
    "Boots": "armour.boots", "Quivers": "armour.quiver", "Shields": "armour.shield",
    "Foci": "armour.focus", "Bucklers": "armour.buckler",
    "Bows": "weapon.bow", "Crossbows": "weapon.crossbow", "Wands": "weapon.wand",
    "Sceptres": "weapon.sceptre", "Staves": "weapon.staff", "Quarterstaves": "weapon.warstaff",
    "Spears": "weapon.spear", "Flails": "weapon.flail", "Claws": "weapon.claw",
    "Daggers": "weapon.dagger", "Talismans": "weapon.talisman",
    "One Hand Maces": "weapon.onemace", "Two Hand Maces": "weapon.twomace",
    "One Hand Swords": "weapon.onesword", "Two Hand Swords": "weapon.twosword",
    "One Hand Axes": "weapon.oneaxe", "Two Hand Axes": "weapon.twoaxe",
    "Jewels": "jewel", "Charms": "flask.charm", "Life Flasks": "flask.life", "Mana Flasks": "flask.mana",
    "Waystones": "map.waystone", "Tablet": "map.tablet", "Tablets": "map.tablet",
    "Skill Gems": "gem.activegem", "Support Gems": "gem.supportgem", "Meta Gems": "gem.metagem",
    "Omen": "currency.omen", "Augment": "currency.socketable", "Socketable": "currency.socketable",
}  # fmt: skip

# Resistances, attributes and life are searched as pseudo totals, like the
# trade site's "pseudo" mode.
PSEUDO_FOR = {
    "explicit.stat_3372524247": "pseudo.pseudo_total_fire_resistance",
    "explicit.stat_4220027924": "pseudo.pseudo_total_cold_resistance",
    "explicit.stat_1671376347": "pseudo.pseudo_total_lightning_resistance",
    "explicit.stat_2923486259": "pseudo.pseudo_total_chaos_resistance",
    "explicit.stat_2901986750": "pseudo.pseudo_total_all_elemental_resistances",
    "explicit.stat_3299347043": "pseudo.pseudo_total_life",
    "explicit.stat_1050105434": "pseudo.pseudo_total_mana",
    "explicit.stat_4080418644": "pseudo.pseudo_total_strength",
    "explicit.stat_3261801346": "pseudo.pseudo_total_dexterity",
    "explicit.stat_328541901": "pseudo.pseudo_total_intelligence",
    "explicit.stat_1379411836": "pseudo.pseudo_total_all_attributes",
}

_SUFFIX_GROUPS = (
    (" (implicit)", "implicit"),
    (" (rune)", "rune"),
    (" (augment)", "rune"),
    (" (enchant)", "enchant"),
    (" (desecrated)", "desecrated"),
    (" (fractured)", "fractured"),
    (" (crafted)", "crafted"),
)

_PROPERTY_PREFIXES = (
    "Requires", "Item Level", "Quality", "Armour", "Evasion Rating", "Energy Shield", "Block chance",
    "Physical Damage", "Elemental Damage", "Fire Damage", "Cold Damage", "Lightning Damage",
    "Chaos Damage", "Critical Hit Chance", "Attacks per Second", "Reload Time", "Spirit",
    "Stack Size", "Level", "Sockets", "Charm Slots", "Map Tier", "Waystone Tier", "Note:",
    "Limited to", "Radius", "Lasts", "Consumes", "Currently has", "Cost", "Cast Time", "Uses",
    "Recovers", "Grants Skill", "Experience", "Mana Cost",
)  # fmt: skip

_RANGE_IN_LINE = re.compile(r"(\d+(?:\.\d+)?)\([^)]*\)")
_DAMAGE_RANGE = re.compile(r"(\d+)\s*[-–]\s*(\d+)")
_FIRST_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_FIRST_INT = re.compile(r"\d+")
_REQUIRES_LEVEL = re.compile(r"Level (\d+)")


@dataclass
class ItemMod:
    line: str
    group: str
    match: Optional[StatMatch]


@dataclass
class ParsedItem:
    item_class: str
    rarity: str
    """Normal, Magic, Rare, Unique, Currency, Gem, ..."""
    base_type: str
    raw: str
    name: Optional[str] = None
    item_level: Optional[int] = None
    quality: Optional[int] = None
    gem_level: Optional[int] = None
    corrupted: bool = False
    unidentified: bool = False
    physical_avg: float = 0.0
    elemental_avg: float = 0.0
    attacks_per_second: Optional[float] = None
    armour: Optional[float] = None
    evasion: Optional[float] = None
    energy_shield: Optional[float] = None
    spirit: Optional[float] = None
    required_level: Optional[int] = None
    mods: list[ItemMod] = field(default_factory=list)
    category: Optional[str] = None

    @property
    def physical_dps(self) -> Optional[float]:
        if self.attacks_per_second is None:
            return None
        v = self.physical_avg * self.attacks_per_second
        return v if v > 0 else None

    @property
    def elemental_dps(self) -> Optional[float]:
        if self.attacks_per_second is None:
            return None
        v = self.elemental_avg * self.attacks_per_second
        return v if v > 0 else None

    @property
    def total_dps(self) -> Optional[float]:
        t = (self.physical_dps or 0) + (self.elemental_dps or 0)
        return t if t > 0 else None

    @property
    def title(self) -> str:
        return " ".join(p for p in (self.name, self.base_type) if p)

    @property
    def defence(self) -> Optional[str]:
        """Defence types of an armour piece from its armour/evasion/energy shield."""
        if not (self.category or "").startswith("armour."):
            return None
        parts = [
            key
            for key, value in (("ar", self.armour), ("ev", self.evasion), ("es", self.energy_shield))
            if (value or 0) > 0
        ]
        return "_".join(parts) or None

    def to_api(self) -> Poe2ParsedItem:
        return Poe2ParsedItem(
            item_class=self.item_class,
            rarity=self.rarity,
            name=self.name,
            base_type=self.base_type,
            category=self.category,
            item_level=self.item_level,
            quality=self.quality,
            gem_level=self.gem_level,
            required_level=self.required_level,
            corrupted=self.corrupted,
            unidentified=self.unidentified,
            physical_dps=self.physical_dps,
            elemental_dps=self.elemental_dps,
            total_dps=self.total_dps,
            armour=self.armour,
            evasion=self.evasion,
            energy_shield=self.energy_shield,
            spirit=self.spirit,
            mods=[
                Poe2ParsedMod(
                    line=m.line,
                    group=m.group,
                    stat_id=m.match.stat.id if m.match else None,
                    values=list(m.match.values) if m.match else [],
                )
                for m in self.mods
            ],
        )


def looks_like_item(text: str) -> bool:
    return text.startswith("Item Class:") or ("Rarity:" in text and SEPARATOR in text)


def parse(text: str, data: TradeData) -> Optional[ParsedItem]:
    normalized = text.replace("\r\n", "\n")
    if not looks_like_item(normalized):
        return None
    sections = [
        [line.strip() for line in chunk.split("\n") if line.strip()]
        for chunk in normalized.split(f"\n{SEPARATOR}\n")
    ]
    if not sections:
        return None
    item_class = ""
    rarity = ""
    name_lines: list[str] = []
    for line in sections[0]:
        if line.startswith("Item Class: "):
            item_class = line[len("Item Class: ") :]
        elif line.startswith("Rarity: "):
            rarity = line[len("Rarity: ") :]
        else:
            name_lines.append(line)
    if not name_lines:
        return None

    item = ParsedItem(item_class=item_class, rarity=rarity, base_type=name_lines[-1], raw=text)
    if len(name_lines) >= 2:
        item.name, item.base_type = name_lines[0], name_lines[1]
    elif rarity == "Magic":
        item.base_type = _magic_base(name_lines[0], data) or name_lines[0]
    # A "Unique" the trade site doesn't know is a misread rare.
    if rarity == "Unique" and item.name and not data.is_unique_name(item.name):
        item.rarity = "Rare"
    item.category = CLASS_TO_CATEGORY.get(item_class)

    for section in sections[1:]:
        advanced_group: Optional[str] = None
        for line in section:
            if line.startswith("Item Level: "):
                item.item_level = _int(line[len("Item Level: ") :])
                continue
            if line.startswith("Quality: "):
                item.quality = _first_int(line)
                continue
            if line.startswith("Level: ") and rarity == "Gem":
                item.gem_level = _first_int(line)
                continue
            if line == "Corrupted":
                item.corrupted = True
                continue
            if line == "Unidentified" or line.startswith("Unidentified ("):
                item.unidentified = True
                continue
            if line.startswith("{"):
                # Advanced copy header: { Prefix Modifier "Hale" (Tier: 3) — Life }
                advanced_group = _group_from_advanced_header(line)
                continue
            if parse_property(line, item):
                continue
            if _is_property_line(line):
                continue
            group = advanced_group or "explicit"
            body = strip_ranges(line)
            for suffix, g in _SUFFIX_GROUPS:
                if body.endswith(suffix):
                    body = body[: -len(suffix)]
                    group = g
            local = wants_local(item.category, body)
            match = data.stat_index.match(body, group, local)
            if match is None:
                continue
            item.mods.append(ItemMod(line=body, group=group, match=match))
    return item


def parse_property(raw: str, item: ParsedItem) -> bool:
    """Damage, attack speed, defences, requirements. True when the line was one."""
    line = raw.replace(" (augmented)", "").replace(" (unmet)", "")
    if ":" not in line:
        return False
    key, value = line.split(":", 1)
    key, value = key.strip(), value.strip()

    def number() -> Optional[float]:
        m = _FIRST_NUMBER.search(value)
        return float(m.group(0)) if m else None

    def ranges_average() -> float:
        return sum((float(a) + float(b)) / 2 for a, b in _DAMAGE_RANGE.findall(value))

    if key == "Physical Damage":
        item.physical_avg = ranges_average()
    elif key in ("Elemental Damage", "Fire Damage", "Cold Damage", "Lightning Damage", "Chaos Damage"):
        item.elemental_avg += ranges_average()
    elif key == "Attacks per Second":
        item.attacks_per_second = number()
    elif key == "Armour":
        item.armour = number()
    elif key == "Evasion Rating":
        item.evasion = number()
    elif key == "Energy Shield":
        item.energy_shield = number()
    elif key == "Spirit":
        item.spirit = number()
    elif key == "Requires":
        m = _REQUIRES_LEVEL.search(value)
        if m:
            item.required_level = int(m.group(1))
    elif key == "Level" and item.rarity != "Gem":
        # Older layout: "Requires:" on its own line, then "Level: 45".
        n = number()
        item.required_level = int(n) if n is not None else None
    else:
        return False
    return True


def _is_property_line(line: str) -> bool:
    if line.endswith(" (augmented)"):
        return True
    return any(
        line.startswith(p + ":") or (line.startswith(p + " ") and ":" in line)
        for p in _PROPERTY_PREFIXES
    )


def strip_ranges(line: str) -> str:
    """"+52(40-60) to maximum Life" -> "+52 to maximum Life"."""
    return _RANGE_IN_LINE.sub(r"\1", line)


def _group_from_advanced_header(line: str) -> str:
    l = line.lower()
    for word, group in (
        ("implicit", "implicit"),
        ("desecrated", "desecrated"),
        ("fractured", "fractured"),
        ("crafted", "crafted"),
        ("enchant", "enchant"),
    ):
        if word in l:
            return group
    if "rune" in l or "augment" in l:
        return "rune"
    return "explicit"


def _int(text: str) -> Optional[int]:
    try:
        return int(text.strip())
    except ValueError:
        return None


def _first_int(line: str) -> Optional[int]:
    m = _FIRST_INT.search(line)
    return int(m.group(0)) if m else None


def _magic_base(line: str, data: TradeData) -> Optional[str]:
    """Magic items carry affixes in their name; find the known base inside it."""
    best: Optional[str] = None
    for item in data.items:
        if not item.is_unique and item.type in line and (best is None or len(item.type) > len(best)):
            best = item.type
    return best


def explicit_key(stat_id: str) -> str:
    """"implicit.stat_1" -> "explicit.stat_1"."""
    return "explicit." + stat_id.split(".", 1)[-1]


# --- item -> search ---------------------------------------------------------------


def similar_spec(
    item: ParsedItem, data: TradeData, status: str, tolerance: float = 0.9, use_base_type: bool = False
) -> Poe2SearchSpec:
    """A search for items like this one: same slot, its mods as minimums
    (tolerance x value), its DPS or defences, implicits off."""
    spec = Poe2SearchSpec(status=status)
    if item.rarity == "Unique":
        spec.name, spec.type, spec.rarity = item.name, item.base_type, "unique"
        return spec
    if item.rarity == "Gem":
        spec.type = item.base_type
        if item.gem_level is not None:
            spec.props.append(
                Poe2PropFilter(
                    group="misc_filters", key="gem_level", label="Gem Level", min=float(item.gem_level)
                )
            )
        return spec
    if item.category is None or item.rarity not in ("Normal", "Magic", "Rare"):
        # Currency, fragments and the like: search by name.
        spec.type = item.base_type
        return spec

    if use_base_type or item.rarity == "Normal":
        spec.type = item.base_type
    else:
        spec.category = item.category
    spec.rarity = "nonunique"

    # Same pseudo stat adds up (e.g. implicit + explicit cold res).
    merged: dict[str, Poe2StatFilter] = {}
    for mod in item.mods:
        m = mod.match
        if m is None:
            continue
        value = sum(m.values) / len(m.values) if m.values else None
        mapped = PSEUDO_FOR.get(explicit_key(m.stat.id), m.stat.id)
        entry = data.stat(mapped)
        text = plain(entry.text) if entry else plain(m.stat.text)
        if mapped in merged:
            if value is not None:
                merged[mapped].item_value = (merged[mapped].item_value or 0) + value
        else:
            merged[mapped] = Poe2StatFilter(stat_id=mapped, text=text, item_value=value)
    for f in merged.values():
        if f.item_value is not None and f.item_value > 0:
            f.min = float(math.floor(f.item_value * tolerance))
        # Implicits are usually fixed by the base: keep them visible but off.
        if f.stat_id.startswith("implicit."):
            f.importance = Poe2Importance.OFF
        spec.stats.append(f)

    def prop(key: str, value: Optional[float], enabled: bool = True) -> None:
        definition = prop_definition_by_key(key)
        if value is None or value <= 0 or definition is None:
            return
        spec.props.append(
            Poe2PropFilter(
                group=definition.group,
                key=key,
                label=definition.label,
                min=float(math.floor(value * tolerance)),
                enabled=enabled,
            )
        )

    if (item.category or "").startswith("weapon"):
        prop("dps", item.total_dps)
        prop("pdps", item.physical_dps, enabled=False)
        prop("edps", item.elemental_dps, enabled=False)
    if (item.category or "").startswith("armour"):
        prop("ar", item.armour)
        prop("ev", item.evasion)
        prop("es", item.energy_shield)
    prop("spirit", item.spirit)
    if item.item_level is not None:
        spec.props.append(
            Poe2PropFilter(
                group="type_filters",
                key="ilvl",
                label="Item Level",
                min=float(item.item_level),
                enabled=False,
            )
        )
    return spec
