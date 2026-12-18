"""Quick-typed English trade shorthand -> search spec.

"ring life 80 res 2 div", "2h sword ias double phys lvl52 sort by dps".

Recognised at each position, in this order: unique and base names, item
categories, sorting, mod shorthand (poe2wiki "Community shorthand"), item
level / required level / waystone tier, stat shortcuts, item properties,
rarity and listing words, numbers (attached to the stat before or after them),
prices ("2 div", "50ex", "<3d"), and finally free text, matched fuzzily against
every trade stat.

Parsed onto an existing search (`base`) the same words change it: the
Wingman refines the search on screen with "most life first" (sort by that
stat), "cheapest first", "under 2 div", "any price", "life is a must",
"cold res important", "remove mana" or "life 100" (a new minimum).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from api.enums import Poe2Importance
from api.interface import Poe2PriceFilter, Poe2PropFilter, Poe2SearchSpec, Poe2StatFilter
from services.poe2.search_spec import STAT_SORT_PREFIX, prop_definition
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

_SORT_BEST = object()
"""Sort by best match (spec.sort_by None)."""
SORT_WORDS: dict[str, object] = {
    "dps": "dps", "pdps": "pdps", "edps": "edps", "ar": "ar", "armour": "ar", "armor": "ar",
    "ev": "ev", "eva": "ev", "evasion": "ev", "es": "es", "spirit": "spirit", "ilvl": "ilvl",
    "price": "price", "cheapest": "price", "score": _SORT_BEST, "weight": _SORT_BEST,
    "weights": _SORT_BEST, "match": _SORT_BEST,
}  # fmt: skip
SORT_LEADS = ("by", "highest", "most", "best", "top", "biggest", "largest")
"""Words before a sort key or a stat: "highest dps", "most life first"."""

IMPORTANCE_WORDS = {
    "must": Poe2Importance.MUST, "required": Poe2Importance.MUST, "mandatory": Poe2Importance.MUST,
    "important": Poe2Importance.HIGH, "high": Poe2Importance.HIGH, "priority": Poe2Importance.HIGH,
    "mid": Poe2Importance.MID, "medium": Poe2Importance.MID,
    "low": Poe2Importance.LOW, "minor": Poe2Importance.LOW, "optional": Poe2Importance.LOW,
}  # fmt: skip
IMPORTANCE_PAIRS = {
    "more important": Poe2Importance.HIGH, "very important": Poe2Importance.HIGH,
    "less important": Poe2Importance.LOW, "not important": Poe2Importance.LOW,
    "nice to": Poe2Importance.LOW,
}  # fmt: skip
REMOVE_WORDS = ("remove", "drop", "without", "ignore", "exclude", "no", "forget")
"""Before a stat: take it out of the search."""
FILLER = {
    "is", "a", "an", "the", "first", "have", "has", "make", "set", "please", "very", "also",
    "it", "them", "should", "be", "to", "and", "with", "only", "add", "plus",
}  # fmt: skip
"""Skipped between other words (not inside a free-text phrase)."""
_NO_PRICE = re.compile(
    r"\b(?:any price|no price(?: limit| cap)?|no max(?:imum)? price|without (?:a )?price(?: limit| cap)?"
    r"|remove (?:the )?price(?: limit| cap)?)\b"
)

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
    r"(?:(<|≤|max|under|below|up to|at most|less than|cheaper than|unter|bis|>|≥|min|over|above|at least|more than|ab)\s*)?"
    r"(\d+(?:\.\d+)?)\s*(divines?|divs?|exalted|exalts?|exa|ex|chaos)\b"
    r"|(?:(<|≤|>|≥)\s*)?\b(\d+(?:\.\d+)?)(d|e|c)\b"
)
_ILVL = re.compile(r"i(\d{1,2})")
_LEVEL = re.compile(r"(?:lvl|level|lv)(\d{1,3})")
_TIER = re.compile(r"t(\d{1,2})")
_LEVEL_LIKE = re.compile(r"(?:lvl|level|lv|i|t)\d{1,3}")
_FLOAT = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")
WORDING_PREFIX = "wording:"


def _weighted(spec: Poe2SearchSpec) -> bool:
    return any(f.importance not in (None, Poe2Importance.OFF) for f in spec.stats)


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
        """`base`: the search to change (it is copied, not changed). Its
        values are overwritten by new ones ("life 100" over "life 80")."""
        spec = base.model_copy(deep=True) if base else Poe2SearchSpec()
        unrecognized: list[str] = []
        lowered = re.sub(r"(\d),(\d)", r"\1.\2", text.lower())
        lowered = re.sub(r"[.!?]+(\s|$)", r"\1", lowered)
        if _NO_PRICE.search(lowered):
            spec.price = None
            lowered = _NO_PRICE.sub(" ", lowered)
        # Prices first, so "50 chaos" doesn't become chaos resistance.
        lowered = self._extract_price(lowered, spec)
        tokens = [t.strip(",;") for t in lowered.split()]
        tokens = [t for t in tokens if t]

        state = {"last": None, "pending": None, "recent": None, "modifier": None, "sort_row": None}
        """last: the row a number attaches to; pending: a number waiting for
        its row; recent: (stat row id, its last token's index) for words
        after it ("life is a must"); modifier: an importance or "remove"
        waiting for the next stat; sort_row: the stat row to sort by."""
        filled: set[tuple[str, bool]] = set()
        """(row id, is_max) given a value in this text: a second number
        does not overwrite it, but a value of the base search is replaced."""
        removed: set[str] = set()
        free_words: list[str] = []

        def find(kind: str, row_id: str):
            rows = spec.stats if kind == "stat" else spec.props
            return next((r for r in rows if r.id == row_id), None)

        def apply(value: float, is_max: bool, target) -> bool:
            row = find(*target)
            if row is None or (row.id, is_max) in filled:
                return False
            if is_max:
                row.max = value
            else:
                row.min = value
            filled.add((row.id, is_max))
            return True

        def attach(target, end: Optional[int] = None) -> None:
            if state["pending"] is not None:
                value, is_max = state["pending"]
                apply(value, is_max, target)
                state["pending"] = None
            state["last"] = target
            if target[0] == "stat":
                state["recent"] = (target[1], i if end is None else end)
                modifier, state["modifier"] = state["modifier"], None
                if modifier is not None:
                    modify(target[1], modifier)

        def modify(row_id: str, modifier) -> None:
            if modifier == "remove":
                removed.add(row_id)
                return
            row = find("stat", row_id)
            if row is not None:
                row.importance = modifier
                removed.discard(row_id)

        def importance_word(value) -> None:
            """After a stat ("life is a must") it changes that stat, else the next one."""
            recent = state["recent"]
            if recent and all(t in FILLER for t in tokens[recent[1] + 1 : i]):
                modify(recent[0], value)
            else:
                state["modifier"] = value

        def sort_target(j: int) -> Optional[tuple[object, int]]:
            """The sort key at token j: (sort key, None for best match, or
            ("stat", stat id) / ("wording", text), tokens used)."""
            if j >= len(tokens):
                return None
            if tokens[j] in SORT_LEADS and tokens[j] not in ("by", "best"):
                found = sort_target(j + 1)  # "sort by highest life"
                return (found[0], found[1] + 1) if found else None
            tok_j = tokens[j]
            pair_j = f"{tok_j} {tokens[j + 1]}" if j + 1 < len(tokens) else None
            if pair_j in ("best match", "best matches"):
                return _SORT_BEST, 2
            if pair_j and (pair_j in STAT_ALIASES or pair_j.replace("resistance", "res") in STAT_ALIASES):
                return ("stat", STAT_ALIASES.get(pair_j) or STAT_ALIASES[pair_j.replace("resistance", "res")]), 2
            if pair_j and pair_j in WORDING_ALIASES:
                return ("wording", WORDING_ALIASES[pair_j]), 2
            if tok_j in SORT_WORDS:
                return SORT_WORDS[tok_j], 1
            if tok_j in STAT_ALIASES:
                return ("stat", STAT_ALIASES[tok_j]), 1
            if tok_j in WORDING_ALIASES:
                return ("wording", WORDING_ALIASES[tok_j]), 1
            return None

        def set_sort(key, end: int) -> None:
            if key is _SORT_BEST:
                spec.sort_by = None
            elif isinstance(key, tuple):
                kind, value = key
                if kind == "stat":
                    add_stat(value, end)
                else:
                    add_wording(value, end)
                state["sort_row"] = state["last"][1]
                return
            else:
                spec.sort_by = key
            state["sort_row"] = None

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
                existing = next((s for s in spec.stats if s.stat_id == found[0].id), None)
                if existing:
                    attach(("stat", existing.id), i - 1)
                    return
                f = Poe2StatFilter(stat_id=found[0].id, text=plain(found[0].text))
                spec.stats.append(f)
                attach(("stat", f.id), i - 1)
            else:
                unrecognized.append(phrase)

        def add_stat(stat_id: str, end: Optional[int] = None) -> None:
            existing = next((s for s in spec.stats if s.stat_id == stat_id), None)
            if existing:
                if existing.importance == Poe2Importance.OFF:
                    existing.importance = None if not _weighted(spec) else Poe2Importance.MID
                attach(("stat", existing.id), end)
                return
            entry = self.data.stat(stat_id)
            f = Poe2StatFilter(stat_id=stat_id, text=plain(entry.text) if entry else stat_id)
            if "number_of_empty" in stat_id:
                f.min = 1
            spec.stats.append(f)
            attach(("stat", f.id), end)

        def set_level(value: float) -> None:
            spec.props = [p for p in spec.props if p.key != "lvl"]
            spec.props.append(
                Poe2PropFilter(group="req_filters", key="lvl", label="Level", max=value)
            )

        def add_wording(wording: str, end: Optional[int] = None) -> None:
            f = Poe2StatFilter(stat_id=WORDING_PREFIX + wording, text=wording)
            spec.stats.append(f)
            attach(("stat", f.id), end)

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

            # 1a. Changes to a search: filler, importance, removing stats.
            if tok in FILLER and not free_words:
                i += 1
                continue
            if pair in IMPORTANCE_PAIRS:
                flush_free()
                importance_word(IMPORTANCE_PAIRS[pair])
                i += 2
                continue
            if tok in IMPORTANCE_WORDS and not (tok == "high" and pair and pair.split(" ")[1] in SORT_WORDS):
                flush_free()
                importance_word(IMPORTANCE_WORDS[tok])
                i += 1
                continue
            if pair in ("no corrupted", "not corrupted", "without corrupted"):
                flush_free()
                spec.corrupted = False
                i += 2
                continue
            if tok in REMOVE_WORDS:
                flush_free()
                state["modifier"] = "remove"
                i += 1
                continue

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

            # 3a0. "sort by dps", "by dps", "highest dps", "most life first",
            # "cheapest", "best match".
            lead = None
            if pair in ("best match", "best matches"):
                lead = 0
            elif tok in ("sort", "sorted", "order", "ordered") and pair is not None and pair.endswith(" by"):
                lead = 2
            elif tok in SORT_LEADS:
                lead = 1
            target = sort_target(i + lead) if lead is not None else None
            if target and not (lead == 1 and tok != "by" and target[0] == "price"):
                flush_free()
                key, used = target
                end = i + lead + used
                set_sort(key, end - 1)
                i = end + (1 if end < len(tokens) and tokens[end] == "first" else 0)
                continue
            if tok == "cheapest" or pair in ("lowest price", "low price", "cheap first", "price first"):
                flush_free()
                spec.sort_by = "price"
                state["sort_row"] = None
                i += 1 if tok == "cheapest" else 2
                continue

            # 3a. Mod shorthand ("ias", "double phys", "flat phys", "cast speed").
            if pair and pair in MULTI_WORDING_ALIASES:
                flush_free()
                for w in MULTI_WORDING_ALIASES[pair]:
                    add_wording(w, i + 1)
                i += 2
                continue
            if pair and pair in WORDING_ALIASES:
                flush_free()
                add_wording(WORDING_ALIASES[pair], i + 1)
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
                    add_stat(stat_id, i + 1)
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
                last = state["last"]
                if last is not None and apply(value, is_max, last):
                    if state["recent"] and state["recent"][0] == last[1]:
                        state["recent"] = (last[1], i)
                    state["last"] = None
                else:
                    state["pending"] = (value, is_max)
                i += 1
                continue

            # 7. Everything else is free text for the fuzzy stat search.
            free_words.append(tok)
            i += 1
        flush_free()

        sort_row = find("stat", state["sort_row"]) if state["sort_row"] else None
        removed_rows = [find("stat", r) for r in removed]
        self._resolve_wordings(spec)
        if sort_row is not None and not sort_row.stat_id.startswith(WORDING_PREFIX):
            spec.sort_by = STAT_SORT_PREFIX + sort_row.stat_id
        gone = {r.stat_id for r in removed_rows if r is not None}
        if gone:
            spec.stats = [f for f in spec.stats if f.stat_id not in gone]
            if spec.sort_by and spec.sort_by[len(STAT_SORT_PREFIX) :] in gone:
                spec.sort_by = None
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
        if _LEVEL_LIKE.fullmatch(nxt) or nxt in ("sort", "by", "highest", "most", "cheapest"):
            return False
        if nxt in FILLER or nxt in IMPORTANCE_WORDS or nxt in REMOVE_WORDS:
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
        if op in (">", "≥", "min", "over", "above", "at least", "more than", "ab"):
            price.min = float(amount_text)
        else:
            price.max = float(amount_text)
        price.currency = currency
        spec.price = price
        return text[: m.start()] + " " + text[m.end() :]
