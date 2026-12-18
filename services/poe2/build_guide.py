"""A build guide's gear: per slot the item and the mods the build wants.

The client opens the guide in a hidden webview (Mobalytics sits behind
Cloudflare), lets the item tooltips render and posts the page's text. This
module parses that text, the fallback; the page's JSON, Maxroll planners and
Path of Building codes are read by services/poe2/build_sources.py into the
same profile. Nothing here fetches anything.
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

from api.interface import (
    Poe2BuildCheck,
    Poe2BuildItem,
    Poe2BuildMod,
    Poe2BuildPassives,
    Poe2BuildProfile,
    Poe2BuildSkill,
    Poe2BuildStage,
    Poe2SearchSpec,
    Poe2StatFilter,
)
from api.enums import Poe2BuildSource, Poe2Importance
from services.poe2.item_parser import CLASS_TO_CATEGORY, PSEUDO_FOR, ParsedItem, explicit_key
from services.poe2.stat_index import plain, wants_local
from services.poe2.trade_data import TradeData

AFFIX_KINDS = {"prefix", "suffix", "explicit"}
EXTRA_CLASSES = {"Life Flasks", "Mana Flasks", "Charms", "Jewels", "Relics", "Quivers"}
_STOP_LINES = {"Skill Gems", "Passive Tree", "Remove Ads", "Jewels"}
_STAT_HEADINGS = {"Defences", "Simulated survivability", "Recovery", "Character"}
_STAT_VALUE_WORDS = {"Str", "Dex", "Int", "Endurance", "Frenzy", "Power"}
_TIER = re.compile(r"([PS]\d{1,2})$")
_ROLL_RANGE = re.compile(r"\((-?\d+(?:\.\d+)?)-(-?\d+(?:\.\d+)?)\)")


def short_label(text: str) -> str:
    """"+#% total Elemental Resistance" -> "total Elemental Resistance %"."""
    t = text
    percent = False
    if t.startswith("+#%") or t.startswith("#%"):
        percent = True
        t = t.replace("+#%", "").replace("#%", "")
    t = t.replace("+#", "").replace("#", "…")
    t = " ".join(t.split())
    return t + " %" if percent else t


@dataclass
class BuildMod:
    display: str
    tier: Optional[str] = None
    stat_id: Optional[str] = None
    stat_text: Optional[str] = None
    low: Optional[float] = None
    key: Optional[bool] = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    mod_id: Optional[str] = None
    kind: Optional[str] = None
    high: Optional[float] = None

    @property
    def is_affix(self) -> bool:
        if self.kind is not None:
            return self.kind in AFFIX_KINDS
        return self.tier is not None

    @property
    def name(self) -> str:
        """Short name without numbers: "increased Physical Damage"."""
        t = short_label(self.stat_text or self.display)
        for old in ("… to … ", "… ", " (Local)", " %", "total to ", "total "):
            t = t.replace(old, "")
        return t.strip()

    def is_key(self, category: Optional[str]) -> bool:
        if self.key is not None:
            return self.key
        return is_key_by_default(self.stat_text or self.display, category)


def is_key_by_default(text: str, category: Optional[str]) -> bool:
    """Damage mods on weapons, movement speed on boots, life elsewhere."""
    t = text.lower()
    c = category or ""
    if c.startswith("weapon"):
        return (
            "increased physical damage" in t
            or (t.startswith("adds") and "damage" in t)
            or "increased attack speed" in t
            or "increased spell damage" in t
            or "increased cast speed" in t
        )
    if c == "armour.boots" and "movement speed" in t:
        return True
    if c == "armour.gloves" and "attack speed" in t:
        return True
    if c.startswith("armour") and "resistance" in t:
        return True
    return "total maximum life" in t or "to maximum life" in t


@dataclass
class BuildItem:
    name: str
    item_class: str
    category: Optional[str]
    unique_name: Optional[str]
    mods: list[BuildMod]
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    slot: Optional[str] = None
    base: Optional[str] = None
    rarity: Optional[str] = None
    item_level: Optional[int] = None
    requirements: list[str] = field(default_factory=list)
    trade_query: Optional[dict] = None


@dataclass
class BuildProfile:
    url: str
    title: str
    items: list[BuildItem]
    stats: list[str] = field(default_factory=list)
    fetched: float = field(default_factory=time.time)
    source: Poe2BuildSource = Poe2BuildSource.TEXT
    class_name: Optional[str] = None
    ascendancy: Optional[str] = None
    level: Optional[int] = None
    skills: list[Poe2BuildSkill] = field(default_factory=list)
    passives: Optional[Poe2BuildPassives] = None
    stages: list[Poe2BuildStage] = field(default_factory=list)
    stage: Optional[str] = None

    def items_for(self, category: Optional[str]) -> list[BuildItem]:
        """All build items of a slot (two rings -> both), most specific first."""
        if not category:
            return []
        exact = [i for i in self.items if i.category == category]
        if exact:
            return exact
        # Same family still helps (a "flask.life" guide for a copied
        # "flask.mana"), but never across weapon types.
        family = category.split(".")[0]
        if family == "weapon":
            return []
        return [i for i in self.items if (i.category or "").startswith(family + ".")]

    def wanted_stats(self, category: Optional[str]) -> list[BuildMod]:
        """Wanted affix stats of a slot, merged over all its items."""
        seen: set[str] = set()
        out: list[BuildMod] = []
        for item in self.items_for(category):
            for m in item.mods:
                if m.is_affix and m.stat_id and m.stat_id not in seen:
                    seen.add(m.stat_id)
                    out.append(m)
        return out

    def key_and_rest(self, category: Optional[str]) -> tuple[list[BuildMod], list[BuildMod]]:
        wanted = self.wanted_stats(category)
        return (
            [m for m in wanted if m.is_key(category)],
            [m for m in wanted if not m.is_key(category)],
        )

    def set_key(self, item_id: str, mod_id: str, on: bool) -> bool:
        """Must-have on or off, for the same stat in every item of the slot."""
        item = next((i for i in self.items if i.id == item_id), None)
        mod = next((m for m in item.mods if m.id == mod_id), None) if item else None
        if mod is None:
            return False
        for other in self.items:
            if other.category != item.category:
                continue
            for m in other.mods:
                if m.stat_id == mod.stat_id:
                    m.key = on
        return True

    def summary_for_ai(self) -> str:
        """Compact text for the model: character totals, then one line per slot."""
        lines = []
        who = " ".join(x for x in (self.ascendancy or self.class_name, f"level {self.level}" if self.level else None) if x)
        if who:
            lines.append(f"Character: {who}")
        if self.skills:
            lines.append(
                "Skills: "
                + "; ".join(
                    s.name + (f" ({', '.join(s.supports)})" if s.supports else "") for s in self.skills[:8]
                )
            )
        if self.stats:
            lines.append("Character totals: " + ", ".join(self.stats))
        for item in self.items:
            affixes = [m for m in item.mods if m.is_affix]
            key = [m.name for m in affixes if m.is_key(item.category)]
            rest = [m.name for m in affixes if not m.is_key(item.category)]
            lines.append(
                f"{item.item_class}: must have {', '.join(key) or '-'}; nice to have {', '.join(rest)}"
            )
        return "\n".join(lines)

    # --- API / storage ----------------------------------------------------------------

    def to_api(self) -> Poe2BuildProfile:
        return Poe2BuildProfile(
            url=self.url,
            title=self.title,
            stats=list(self.stats),
            fetched=self.fetched,
            source=self.source,
            class_name=self.class_name,
            ascendancy=self.ascendancy,
            level=self.level,
            skills=list(self.skills),
            passives=self.passives,
            stages=list(self.stages),
            stage=self.stage,
            items=[
                Poe2BuildItem(
                    id=i.id,
                    name=i.name,
                    item_class=i.item_class,
                    category=i.category,
                    unique_name=i.unique_name,
                    mods=[
                        Poe2BuildMod(
                            id=m.id,
                            display=m.display,
                            tier=m.tier,
                            stat_id=m.stat_id,
                            stat_text=m.stat_text,
                            low=m.low,
                            key=m.key,
                            name=m.name,
                            is_key=m.is_key(i.category),
                            mod_id=m.mod_id,
                            kind=m.kind,
                            high=m.high,
                        )
                        for m in i.mods
                    ],
                    slot=i.slot,
                    base=i.base,
                    rarity=i.rarity,
                    item_level=i.item_level,
                    requirements=list(i.requirements),
                    trade_query=i.trade_query,
                )
                for i in self.items
            ],
        )

    @classmethod
    def from_api(cls, p: Poe2BuildProfile) -> "BuildProfile":
        return cls(
            url=p.url,
            title=p.title,
            stats=list(p.stats),
            fetched=p.fetched,
            source=p.source,
            class_name=p.class_name,
            ascendancy=p.ascendancy,
            level=p.level,
            skills=list(p.skills),
            passives=p.passives,
            stages=list(p.stages),
            stage=p.stage,
            items=[
                BuildItem(
                    id=i.id,
                    name=i.name,
                    item_class=i.item_class,
                    category=i.category,
                    unique_name=i.unique_name,
                    mods=[
                        BuildMod(
                            id=m.id,
                            display=m.display,
                            tier=m.tier,
                            stat_id=m.stat_id,
                            stat_text=m.stat_text,
                            low=m.low,
                            key=m.key,
                            mod_id=m.mod_id,
                            kind=m.kind,
                            high=m.high,
                        )
                        for m in i.mods
                    ],
                    slot=i.slot,
                    base=i.base,
                    rarity=i.rarity,
                    item_level=i.item_level,
                    requirements=list(i.requirements),
                    trade_query=i.trade_query,
                )
                for i in p.items
            ],
        )


# --- parsing ---------------------------------------------------------------------


def _lines(text: str) -> list[str]:
    return [l.strip() for l in text.splitlines() if l.strip()]


def is_item_class(line: str) -> bool:
    return line in CLASS_TO_CATEGORY or line in EXTRA_CLASSES


def parse_stats(text: str) -> list[str]:
    """"Attributes: Str 194 Dex 89 Int 60", "Life: 2,985", ... from the guide's
    stats panel."""
    lines = _lines(text)
    try:
        start = lines.index("Attributes")
    except ValueError:
        return []
    end = next(
        (i for i in range(start, len(lines)) if lines[i] in ("Skill damage", "Table of Contents")),
        None,
    )
    if end is None:
        return []
    out: list[str] = []
    current: Optional[str] = None
    values: list[str] = []

    def flush() -> None:
        nonlocal current, values
        if current and values:
            out.append(f"{current}: {' '.join(values)}")
        current, values = None, []

    for line in lines[start:end]:
        first = line[:1]
        is_value = (first.isdigit() or first in ("+", "/", "-")) or line in _STAT_VALUE_WORDS
        if is_value:
            values.append(line)
        elif line not in _STAT_HEADINGS:
            flush()
            current = line
    flush()
    for i, s in enumerate(out):
        if s.startswith("Resistances"):
            out[i] = s.replace(" / ", "/")
            break
    return out


def parse(text: str, data: TradeData) -> list[BuildItem]:
    """Parses the rendered text of a Mobalytics character or build page."""
    lines = _lines(text)
    starts = [
        i
        for i in range(len(lines) - 1)
        if is_item_class(lines[i + 1]) and not is_item_class(lines[i]) and not lines[i].endswith(":")
    ]
    items: list[BuildItem] = []
    for n, start in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else min(len(lines), start + 40)
        name = lines[start]
        item_class = lines[start + 1]
        category = CLASS_TO_CATEGORY.get(item_class)
        mods: list[BuildMod] = []
        i = start + 2
        while i < end:
            line = lines[i]
            if line.endswith(":"):  # "Armour:" and its value line
                i += 2
                continue
            if line.startswith("Requires") or ": " in line:
                i += 1
                continue
            if is_item_class(line) or line in _STOP_LINES:
                break
            mods.append(mod_from_line(line, data, wants_local(category, line)))
            i += 1
        unique = name if any(k.is_unique and k.name == name for k in data.items) else None
        if not mods and unique is None:
            continue
        items.append(
            BuildItem(name=name, item_class=item_class, category=category, unique_name=unique, mods=mods)
        )
    return items


def mod_from_line(raw: str, data: TradeData, prefer_local: bool) -> BuildMod:
    line = raw
    tier: Optional[str] = None
    m = _TIER.search(line)
    if m and line[: m.start()][-1:] != " ":
        tier = m.group(1)
        line = line[: m.start()]
    # "(40-49)%" -> "40%" for matching; remember the low ends.
    lows: list[float] = []

    def low_end(match: re.Match) -> str:
        lows.append(float(match.group(1)))
        return match.group(1)

    flat = _ROLL_RANGE.sub(low_end, line)
    group = "implicit" if tier is None else "explicit"
    stat_id, stat_text, values = match_line(flat, data, prefer_local, group, affix=tier is not None)
    if not lows:
        lows = values
    low = sum(lows) / len(lows) if lows else None
    return BuildMod(display=line, tier=tier, stat_id=stat_id, stat_text=stat_text, low=low)


def match_line(
    flat: str, data: TradeData, prefer_local: bool, group: str, affix: bool
) -> tuple[Optional[str], Optional[str], list[float]]:
    """The trade stat of a mod line with numbers ("+52 to maximum Life"):
    its id, its plain wording and the numbers. Affixes use the pseudo totals
    (life, resistances, attributes) like the trade site's own pseudo mode."""
    match = data.stat_index.match(flat, group, prefer_local) or data.stat_index.match(
        flat, "explicit", prefer_local
    )
    if not match:
        return None, None, []
    sid = PSEUDO_FOR.get(explicit_key(match.stat.id), match.stat.id) if affix else match.stat.id
    entry = data.stat(sid)
    stat_text = plain(entry.text) if entry else plain(match.stat.text)
    return sid, stat_text, list(match.values)


# --- build -> search ----------------------------------------------------------------


def upgrade_spec(
    items: list[BuildItem], key: list[BuildMod], rest: list[BuildMod], status: str
) -> Poe2SearchSpec:
    """Upgrade search for a slot: the must-have mods high, the others medium,
    no minimums (weights do the ranking)."""
    spec = Poe2SearchSpec(status=status)
    if items:
        first = items[0]
        if first.unique_name:
            spec.name, spec.rarity = first.unique_name, "unique"
            return spec
        spec.category = first.category
    spec.rarity = "nonunique"
    for mods, importance in ((key, Poe2Importance.HIGH), (rest, Poe2Importance.MID)):
        for m in mods:
            if m.stat_id and m.stat_text:
                spec.stats.append(
                    Poe2StatFilter(stat_id=m.stat_id, text=m.stat_text, importance=importance)
                )
    if (spec.category or "").startswith("weapon"):
        spec.sort_by = "dps"
    return spec


def item_stat_ids(item: ParsedItem) -> set[str]:
    ids: set[str] = set()
    for m in item.mods:
        if m.match is None:
            continue
        sid = m.match.stat.id
        key = explicit_key(sid)
        ids.update(x for x in (sid, key, PSEUDO_FOR.get(key)) if x)
    return ids


def check(item: ParsedItem, wanted: list[BuildMod], category: Optional[str]) -> list[Poe2BuildCheck]:
    """Which of the build's wanted mods an item has."""
    have = item_stat_ids(item)
    return [
        Poe2BuildCheck(
            name=m.name,
            stat_id=m.stat_id,
            key=m.is_key(category),
            has=bool(m.stat_id and m.stat_id in have),
        )
        for m in wanted
    ]
