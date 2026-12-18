"""Quick-typed English trade shorthand -> search spec.

"ring life 80 res 2 div", "2h sword ias double phys lvl52 sort by dps".

Recognised at each position, in this order: unique and base names, item
categories, sorting, mod shorthand (poe2wiki "Community shorthand"), item
level / required level / waystone tier, stat shortcuts, item properties,
rarity and listing words, numbers (attached to the stat before or after them),
prices ("2 div", "50ex", "<3d"), and finally free text, matched fuzzily against
every trade stat.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from api.interface import Poe2PriceFilter, Poe2PropFilter, Poe2SearchSpec, Poe2StatFilter
from services.poe2.search_spec import prop_definition
from services.poe2.stat_index import plain, wants_local
from services.poe2.trade_data import KnownItem, TradeData

CATEGORY_ALIASES = {
    "ring": "accessory.ring", "rings": "accessory.ring",
    "amu": "accessory.amulet", "ammy": "accessory.amulet", "amulet": "accessory.amulet",
    "belt": "accessory.belt",
    "helm": "armour.helmet", "helmet": "armour.helmet", "helmets": "armour.helmet",
    "chest": "armour.chest", "body": "armour.chest", "bodyarmour": "armour.chest",
    "gloves": "armour.gloves",
    "boots": "armour.boots",
    "shield": "armour.shield",
    "focus": "armour.focus",
    "quiver": "armour.quiver",
    "buckler": "armour.buckler",
    "bow": "weapon.bow",
    "crossbow": "weapon.crossbow", "xbow": "weapon.crossbow",
    "wand": "weapon.wand",
    "sceptre": "weapon.sceptre", "scepter": "weapon.sceptre",
    "staff": "weapon.staff",
    "quarterstaff": "weapon.warstaff", "qstaff": "weapon.warstaff",
    "spear": "weapon.spear",
    "flail": "weapon.flail",
    "claw": "weapon.claw",
    "dagger": "weapon.dagger",
    "talisman": "weapon.talisman",
    "mace": "weapon.onemace",
    "sword": "weapon.onesword",
    "axe": "weapon.oneaxe",
    "weapon": "weapon",
    "jewel": "jewel", "jewels": "jewel",
    "charm": "flask.charm", "charms": "flask.charm",
    "flask": "flask",
    "waystone": "map.waystone", "waystones": "map.waystone", "map": "map.waystone",
    "tablet": "map.tablet", "tablets": "map.tablet",
    "rune": "currency.rune",
    "omen": "currency.omen",
    "gem": "gem", "support": "gem.supportgem",
}  # fmt: skip

TWO_WORD_CATEGORIES = {
    "body armour": "armour.chest", "body armor": "armour.chest",
    "life flask": "flask.life", "mana flask": "flask.mana",
    "2h mace": "weapon.twomace", "two hand mace": "weapon.twomace", "2h sword": "weapon.twosword",
    "2h axe": "weapon.twoaxe", "tower shield": "armour.towershield",
    "soul core": "currency.soulcore", "skill gem": "gem.activegem", "support gem": "gem.supportgem",
    "meta gem": "gem.metagem",
}  # fmt: skip

STAT_ALIASES = {
    "life": "pseudo.pseudo_total_life", "hp": "pseudo.pseudo_total_life",
    "mana": "pseudo.pseudo_total_mana",
    "res": "pseudo.pseudo_total_elemental_resistance", "resi": "pseudo.pseudo_total_elemental_resistance",
    "resist": "pseudo.pseudo_total_elemental_resistance", "resistance": "pseudo.pseudo_total_elemental_resistance",
    "eleres": "pseudo.pseudo_total_elemental_resistance", "ele res": "pseudo.pseudo_total_elemental_resistance",
    "elemental res": "pseudo.pseudo_total_elemental_resistance", "total res": "pseudo.pseudo_total_resistance",
    "allres": "pseudo.pseudo_total_all_elemental_resistances",
    "all res": "pseudo.pseudo_total_all_elemental_resistances",
    "fire": "pseudo.pseudo_total_fire_resistance",
    "fire res": "pseudo.pseudo_total_fire_resistance",
    "cold": "pseudo.pseudo_total_cold_resistance",
    "cold res": "pseudo.pseudo_total_cold_resistance",
    "light": "pseudo.pseudo_total_lightning_resistance", "lightning": "pseudo.pseudo_total_lightning_resistance",
    "light res": "pseudo.pseudo_total_lightning_resistance", "lightning res": "pseudo.pseudo_total_lightning_resistance",
    "chaos": "pseudo.pseudo_total_chaos_resistance", "chaos res": "pseudo.pseudo_total_chaos_resistance",
    "str": "pseudo.pseudo_total_strength", "strength": "pseudo.pseudo_total_strength",
    "dex": "pseudo.pseudo_total_dexterity", "dexterity": "pseudo.pseudo_total_dexterity",
    "int": "pseudo.pseudo_total_intelligence", "intelligence": "pseudo.pseudo_total_intelligence",
    "attr": "pseudo.pseudo_total_attributes", "attributes": "pseudo.pseudo_total_attributes",
    "attribute": "pseudo.pseudo_total_attributes",
    "all attr": "pseudo.pseudo_total_all_attributes",
    "ms": "pseudo.pseudo_increased_movement_speed", "movespeed": "pseudo.pseudo_increased_movement_speed",
    "movement": "pseudo.pseudo_increased_movement_speed",
    "movement speed": "pseudo.pseudo_increased_movement_speed",
    "open prefix": "pseudo.pseudo_number_of_empty_prefix_mods",
    "open suffix": "pseudo.pseudo_number_of_empty_suffix_mods",
}  # fmt: skip

# Resolved against the real stat list once the category is known, so weapons
# get the local variants.
WORDING_ALIASES = {
    "ias": "#% increased Attack Speed", "attack speed": "#% increased Attack Speed",
    "ipd": "#% increased Physical Damage", "%phys": "#% increased Physical Damage",
    "flat phys": "Adds # to # Physical Damage",
    "iir": "#% increased Rarity of Items found", "rarity": "#% increased Rarity of Items found",
    "cast speed": "#% increased Cast Speed", "csd": "#% increased Cast Speed",
    "crit multi": "#% increased Critical Damage Bonus", "crit dmg": "#% increased Critical Damage Bonus",
    "crit damage": "#% increased Critical Damage Bonus",
    "spell dmg": "#% increased Spell Damage", "spell damage": "#% increased Spell Damage",
    "minion lvl": "# to Level of all Minion Skills", "minion level": "# to Level of all Minion Skills",
    "minion skills": "# to Level of all Minion Skills",
    "accuracy": "# to Accuracy Rating", "acc": "# to Accuracy Rating",
    "life regen": "# Life Regeneration per second", "mana regen": "#% increased Mana Regeneration Rate",
    "life leech": "Leeches #% of Physical Attack Damage as Life",
    "stun": "#% increased Stun Buildup",
}  # fmt: skip

MULTI_WORDING_ALIASES = {
    "double phys": ["#% increased Physical Damage", "Adds # to # Physical Damage"],
    "dual phys": ["#% increased Physical Damage", "Adds # to # Physical Damage"],
    "hybrid phys": ["#% increased Physical Damage", "# to Accuracy Rating"],
}

_SORT_NONE = object()
SORT_WORDS: dict[str, object] = {
    "dps": "dps", "pdps": "pdps", "edps": "edps", "ar": "ar", "armour": "ar", "armor": "ar",
    "ev": "ev", "eva": "ev", "evasion": "ev", "es": "es", "spirit": "spirit", "ilvl": "ilvl",
    "price": _SORT_NONE, "cheapest": _SORT_NONE,
}  # fmt: skip

SHORTHAND = {
    "dmg": "damage", "phys": "physical", "ele": "elemental", "atk": "attack", "regen": "regeneration",
    "inc": "increased", "proj": "projectile", "aoe": "area", "dur": "duration", "lvl": "level",
    "crit": "critical", "multi": "damage bonus", "res": "resistance", "str": "strength", "dex": "dexterity",
    "int": "intelligence", "ms": "movement speed", "cd": "cooldown", "cdr": "cooldown recovery",
}  # fmt: skip

CURRENCY_ALIASES = {
    "div": "divine", "divs": "divine", "divine": "divine", "divines": "divine", "d": "divine",
    "ex": "exalted", "exa": "exalted", "exalt": "exalted", "exalts": "exalted", "exalted": "exalted",
    "e": "exalted",
    "chaos": "chaos", "c": "chaos",
}  # fmt: skip

RARITY_WORDS = {
    "unique": "unique", "uniques": "unique", "rare": "rare", "rares": "rare",
    "magic": "magic", "normal": "normal", "nonunique": "nonunique",
}  # fmt: skip

_PRICE = re.compile(
    r"(?:(<|≤|max|under|unter|bis|>|≥|min|ab)\s*)?(\d+(?:\.\d+)?)\s*(divines?|divs?|exalted|exalts?|exa|ex|chaos)\b"
    r"|(?:(<|≤|>|≥)\s*)?\b(\d+(?:\.\d+)?)(d|e|c)\b"
)
_ILVL = re.compile(r"i(\d{1,2})")
_LEVEL = re.compile(r"(?:lvl|level|lv)(\d{1,3})")
_TIER = re.compile(r"t(\d{1,2})")
_LEVEL_LIKE = re.compile(r"(?:lvl|level|lv|i|t)\d{1,3}")
_FLOAT = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")
WORDING_PREFIX = "wording:"


def expand_shorthand(phrase: str) -> str:
    return " ".join(SHORTHAND.get(w, w) for w in phrase.split(" "))


def number(token: str) -> Optional[tuple[float, bool]]:
    """("<3" -> (3, is_max=True)), ("+30%" -> (30, False)), else None."""
    t = token
    is_max = False
    if t[:1] in ("<", "≤"):
        is_max = True
        t = t[1:]
    if t[:1] in (">", "≥"):
        t = t[1:]
    t = t.strip("+%")
    if not _FLOAT.fullmatch(t):
        return None
    return float(t), is_max


@dataclass
class ParseResult:
    spec: Poe2SearchSpec
    unrecognized: list[str] = field(default_factory=list)


class QueryParser:
    def __init__(self, data: TradeData):
        self.data = data
        by_phrase: dict[str, KnownItem] = {}
        longest = 1
        for item in data.items:
            keys = [item.name, item.display] if item.is_unique else [item.type]
            for key in keys:
                k = key.lower()
                existing = by_phrase.get(k)
                if existing is None or (not existing.is_unique and item.is_unique):
                    by_phrase[k] = item
                longest = max(longest, len(k.split(" ")))
        self._items = by_phrase
        self._max_item_words = min(longest, 7)

    def known_item(self, name: str) -> Optional[KnownItem]:
        return self._items.get(name.lower().strip())

    # --- parsing -----------------------------------------------------------------

    def parse(self, text: str, base: Optional[Poe2SearchSpec] = None) -> ParseResult:
        spec = base.model_copy(deep=True) if base else Poe2SearchSpec()
        unrecognized: list[str] = []
        lowered = re.sub(r"(\d),(\d)", r"\1.\2", text.lower())
        # Prices first, so "50 chaos" doesn't become chaos resistance.
        lowered = self._extract_price(lowered, spec)
        tokens = [t.strip(",;") for t in lowered.split()]
        tokens = [t for t in tokens if t]

        state = {"last": None, "pending": None}
        free_words: list[str] = []

        def find(kind: str, row_id: str):
            rows = spec.stats if kind == "stat" else spec.props
            return next((r for r in rows if r.id == row_id), None)

        def apply(value: float, is_max: bool, target) -> bool:
            row = find(*target)
            if row is None:
                return False
            if is_max:
                if row.max is not None:
                    return False
                row.max = value
            else:
                if row.min is not None:
                    return False
                row.min = value
            return True

        def attach(target) -> None:
            if state["pending"] is not None:
                value, is_max = state["pending"]
                apply(value, is_max, target)
                state["pending"] = None
            state["last"] = target

        def flush_free() -> None:
            if not free_words:
                return
            phrase = expand_shorthand(" ".join(free_words))
            free_words.clear()
            cat = next((c for c in self.data.categories if c.text.lower() == phrase), None)
            if cat and cat.id:
                spec.category = cat.id
                return
            found = self.data.stat_index.search(phrase, limit=1)
            if found:
                f = Poe2StatFilter(stat_id=found[0].id, text=plain(found[0].text))
                spec.stats.append(f)
                attach(("stat", f.id))
            else:
                unrecognized.append(phrase)

        def add_stat(stat_id: str) -> None:
            existing = next((s for s in spec.stats if s.stat_id == stat_id), None)
            if existing:
                attach(("stat", existing.id))
                return
            entry = self.data.stat(stat_id)
            f = Poe2StatFilter(stat_id=stat_id, text=plain(entry.text) if entry else stat_id)
            if "number_of_empty" in stat_id:
                f.min = 1
            spec.stats.append(f)
            attach(("stat", f.id))

        def set_level(value: float) -> None:
            spec.props = [p for p in spec.props if p.key != "lvl"]
            spec.props.append(
                Poe2PropFilter(group="req_filters", key="lvl", label="Level", max=value)
            )

        def add_wording(wording: str) -> None:
            f = Poe2StatFilter(stat_id=WORDING_PREFIX + wording, text=wording)
            spec.stats.append(f)
            attach(("stat", f.id))

        i = 0
        while i < len(tokens):
            # 1. Unique or base names (longest phrase wins).
            item_match = self._match_item(tokens, i)
            if item_match:
                item, used = item_match
                flush_free()
                if item.is_unique:
                    spec.name, spec.type, spec.rarity = item.name, item.type, "unique"
                else:
                    spec.type = item.type
                i += used
                continue
            tok = tokens[i]
            pair = f"{tok} {tokens[i + 1]}" if i + 1 < len(tokens) else None

            # 2. Categories.
            if pair and pair in TWO_WORD_CATEGORIES:
                flush_free()
                spec.category = TWO_WORD_CATEGORIES[pair]
                i += 2
                continue
            if tok in CATEGORY_ALIASES:
                flush_free()
                spec.category = CATEGORY_ALIASES[tok]
                i += 1
                continue

            # 3a0. "sort by dps", "by dps", "highest dps", "cheapest".
            if (
                tok in ("sort", "sorted")
                and pair is not None
                and pair.endswith(" by")
                and i + 2 < len(tokens)
                and tokens[i + 2] in SORT_WORDS
            ):
                flush_free()
                key = SORT_WORDS[tokens[i + 2]]
                spec.sort_by = None if key is _SORT_NONE else key
                i += 3
                continue
            if (
                tok in ("by", "highest", "best", "most")
                and i + 1 < len(tokens)
                and SORT_WORDS.get(tokens[i + 1], _SORT_NONE) is not _SORT_NONE
            ):
                flush_free()
                spec.sort_by = SORT_WORDS[tokens[i + 1]]
                i += 2
                continue
            if tok == "cheapest":
                flush_free()
                spec.sort_by = None
                i += 1
                continue

            # 3a. Mod shorthand ("ias", "double phys", "flat phys", "cast speed").
            if pair and pair in MULTI_WORDING_ALIASES:
                flush_free()
                for w in MULTI_WORDING_ALIASES[pair]:
                    add_wording(w)
                i += 2
                continue
            if pair and pair in WORDING_ALIASES:
                flush_free()
                add_wording(WORDING_ALIASES[pair])
                i += 2
                continue
            if tok in WORDING_ALIASES and not self._continues_phrase(tokens, i):
                flush_free()
                add_wording(WORDING_ALIASES[tok])
                i += 1
                continue

            # 3b. "i83" = item level 83, "t15" = waystone tier 15.
            m = _ILVL.fullmatch(tok)
            if m:
                flush_free()
                spec.props = [p for p in spec.props if p.key != "ilvl"]
                spec.props.append(
                    Poe2PropFilter(
                        group="type_filters", key="ilvl", label="Item Level", min=float(m.group(1))
                    )
                )
                i += 1
                continue
            # "lvl52" / "lvl 52" / "level 52": wearable at that level.
            m = _LEVEL.fullmatch(tok)
            if m:
                flush_free()
                set_level(float(m.group(1)))
                i += 1
                continue
            if tok in ("lvl", "level", "lv") and i + 1 < len(tokens) and number(tokens[i + 1]):
                flush_free()
                set_level(number(tokens[i + 1])[0])
                i += 2
                continue
            m = _TIER.fullmatch(tok)
            if m:
                flush_free()
                spec.props = [p for p in spec.props if p.key != "map_tier"]
                spec.props.append(
                    Poe2PropFilter(
                        group="map_filters",
                        key="map_tier",
                        label="Waystone Tier",
                        min=float(m.group(1)),
                    )
                )
                if spec.category is None:
                    spec.category = "map.waystone"
                i += 1
                continue

            # 3. Stat shortcuts.
            if pair:
                stat_id = STAT_ALIASES.get(pair) or STAT_ALIASES.get(
                    pair.replace("resistance", "res")
                )
                if stat_id:
                    flush_free()
                    add_stat(stat_id)
                    i += 2
                    continue
            if tok in STAT_ALIASES and not self._continues_phrase(tokens, i):
                flush_free()
                add_stat(STAT_ALIASES[tok])
                i += 1
                continue

            # 4. Item properties.
            definition = prop_definition(tok)
            if definition:
                flush_free()
                existing = next((p for p in spec.props if p.key == definition.key), None)
                if existing:
                    attach(("prop", existing.id))
                else:
                    p = Poe2PropFilter(
                        group=definition.group, key=definition.key, label=definition.label
                    )
                    spec.props.append(p)
                    attach(("prop", p.id))
                i += 1
                continue

            # 5. Rarity and listing words.
            if tok in RARITY_WORDS:
                flush_free()
                spec.rarity = RARITY_WORDS[tok]
                i += 1
                continue
            if tok == "online":
                flush_free()
                spec.status = "online"
                i += 1
                continue
            if tok in ("instant", "buyout"):
                flush_free()
                spec.status = "securable"
                i += 1
                continue
            if tok in ("corrupted", "uncorrupted"):
                flush_free()
                spec.corrupted = tok == "corrupted"
                i += 1
                continue

            # 6. Numbers.
            parsed = number(tok)
            if parsed:
                flush_free()
                value, is_max = parsed
                if state["last"] is not None and apply(value, is_max, state["last"]):
                    state["last"] = None
                else:
                    state["pending"] = (value, is_max)
                i += 1
                continue

            # 7. Everything else is free text for the fuzzy stat search.
            free_words.append(tok)
            i += 1
        flush_free()

        self._resolve_wordings(spec)
        self._crit_off_weapons(spec)

        # Energy shield, armour and evasion on armour pieces are base values, not mods.
        if (spec.category or "").startswith("armour"):
            es = next(
                (s for s in spec.stats if s.stat_id == "pseudo.pseudo_total_energy_shield"), None
            )
            if es:
                spec.stats.remove(es)
                spec.props.append(
                    Poe2PropFilter(
                        group="equipment_filters",
                        key="es",
                        label="Energy Shield",
                        min=es.min,
                        max=es.max,
                    )
                )
        return ParseResult(spec=spec, unrecognized=unrecognized)

    def _resolve_wordings(self, spec: Poe2SearchSpec) -> None:
        """Shorthand wordings -> real stats, now that the category is known."""
        for f in spec.stats:
            if not f.stat_id.startswith(WORDING_PREFIX):
                continue
            wording = f.stat_id[len(WORDING_PREFIX) :]
            local = wants_local(spec.category, wording)
            pool = [e for e in self.data.stat_index.exact(wording) if e.type == "explicit"]
            if not pool:
                pool = [
                    e
                    for e in self.data.stat_index.exact(wording + " to Attacks")
                    if e.type == "explicit"
                ]
            chosen = next((e for e in pool if ("(Local)" in e.text) == local), None) or (
                pool[0] if pool else None
            )
            if chosen:
                f.stat_id = chosen.id
                f.text = plain(chosen.text)
        spec.stats = [f for f in spec.stats if not f.stat_id.startswith(WORDING_PREFIX)]

    def _crit_off_weapons(self, spec: Poe2SearchSpec) -> None:
        """"crit" on anything but a weapon means the mod, not the base crit chance."""
        if (spec.category or "").startswith("weapon"):
            return
        prop = next((p for p in spec.props if p.key == "crit"), None)
        if prop is None:
            return
        entry = next(
            (
                e
                for e in self.data.stat_index.exact("#% increased Critical Hit Chance")
                if e.type == "explicit" and "Local" not in e.text
            ),
            None,
        )
        if entry is None:
            return
        spec.props.remove(prop)
        spec.stats.append(
            Poe2StatFilter(stat_id=entry.id, text=plain(entry.text), min=prop.min, max=prop.max)
        )

    def _continues_phrase(self, tokens: list[str], i: int) -> bool:
        """True when the next word is unknown, so "fire damage" stays one phrase
        instead of becoming "fire resistance" plus "damage"."""
        if i + 1 >= len(tokens):
            return False
        nxt = tokens[i + 1]
        if number(nxt):
            return False
        if nxt in STAT_ALIASES or nxt in CATEGORY_ALIASES or nxt in RARITY_WORDS:
            return False
        if nxt in WORDING_ALIASES:
            return False
        if i + 2 < len(tokens):
            next_pair = f"{nxt} {tokens[i + 2]}"
            if (
                next_pair in MULTI_WORDING_ALIASES
                or next_pair in WORDING_ALIASES
                or next_pair in TWO_WORD_CATEGORIES
                or next_pair in STAT_ALIASES
            ):
                return False
        if _LEVEL_LIKE.fullmatch(nxt) or nxt in ("sort", "by", "highest", "cheapest"):
            return False
        if prop_definition(nxt):
            return False
        if nxt in ("res", "resistance", "online", "instant", "corrupted"):
            return False
        if self._match_item(tokens, i + 1):
            return False
        return True

    def _match_item(self, tokens: list[str], start: int) -> Optional[tuple[KnownItem, int]]:
        max_len = min(self._max_item_words, len(tokens) - start)
        for length in range(max_len, 0, -1):
            phrase = " ".join(tokens[start : start + length])
            if len(phrase) < 4:
                continue
            # Single words like "ring" or "life" mean the category or stat.
            if length == 1 and (
                phrase in CATEGORY_ALIASES
                or phrase in STAT_ALIASES
                or phrase in RARITY_WORDS
                or prop_definition(phrase)
            ):
                continue
            item = self._items.get(phrase)
            if item:
                return item, length
        return None

    @staticmethod
    def _extract_price(text: str, spec: Poe2SearchSpec) -> str:
        """Removes "2 div", "50ex", "<3d", "max 1.5 divine" and stores the price."""
        m = _PRICE.search(text)
        if not m:
            return text
        op = m.group(1) or m.group(4)
        amount_text = m.group(2) or m.group(5)
        currency_text = m.group(3) or m.group(6)
        currency = CURRENCY_ALIASES.get(currency_text or "")
        if not amount_text or not currency:
            return text
        price = spec.price or Poe2PriceFilter()
        if op in (">", "≥", "min", "ab"):
            price.min = float(amount_text)
        else:
            price.max = float(amount_text)
        price.currency = currency
        spec.price = price
        return text[: m.start()] + " " + text[m.end() :]
