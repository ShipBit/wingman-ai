"""Fast lookup of trade stats: exactly for copied item lines, fuzzily for typed text."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional

GROUP_RANK = {
    "pseudo": 0,
    "explicit": 1,
    "implicit": 2,
    "rune": 3,
    "desecrated": 4,
    "fractured": 5,
    "enchant": 6,
    "crafted": 7,
    "skill": 8,
    "sanctum": 9,
}

_MARKUP = re.compile(r"\[(?:[^\]|]*\|)?([^\]]*)\]")
_HASH = re.compile(r"[+-]?#")
_NUMBER = re.compile(r"[+-]?\d+(?:\.\d+)?")
_WORD = re.compile(r"[^\W_]+")


@dataclass(frozen=True)
class StatEntry:
    id: str
    text: str
    type: str


@dataclass(frozen=True)
class StatMatch:
    stat: StatEntry
    values: tuple[float, ...]
    negated: bool


def plain(text: str) -> str:
    """Strips trade-site markup: "[Resistances|Chaos Resistance]" -> "Chaos Resistance"."""
    return _MARKUP.sub(r"\1", text or "")


def _collapse(text: str) -> str:
    return " ".join(text.split())


def template(stat_text: str) -> str:
    """Template key of a stat text: lowercased, "#" for every number, no "(Local)"."""
    t = plain(stat_text).lower()
    t = _HASH.sub("#", t)
    t = t.replace(" (local)", "")
    return _collapse(t)


def words(text: str) -> list[str]:
    return _WORD.findall(text.lower().replace("#", " "))


def template_and_values(line: str) -> tuple[str, list[float]]:
    """An item line as a template plus the numbers it contained."""
    values: list[float] = []

    def take(match: re.Match) -> str:
        values.append(float(match.group(0)))
        return "#"

    key = _NUMBER.sub(take, line)
    return _collapse(key.lower()), values


def wants_local(category: Optional[str], text: str) -> bool:
    """Weapons use the "(Local)" variants for everything; armour only for its
    own defences (attack speed on gloves is global)."""
    if not category:
        return False
    if category.startswith("weapon"):
        return True
    if category.startswith("armour"):
        t = text.lower()
        return any(k in t for k in ("armour", "evasion", "energy shield", "ward", "block"))
    return False


def _is_local(stat: StatEntry) -> bool:
    return "(Local)" in stat.text


class StatIndex:
    def __init__(self, stats: Iterable[StatEntry]):
        self._by_template: dict[str, list[StatEntry]] = {}
        self._searchable: list[tuple[StatEntry, list[str], int]] = []
        for s in stats:
            self._by_template.setdefault(template(s.text), []).append(s)
            self._searchable.append((s, words(plain(s.text)), GROUP_RANK.get(s.type, 10)))

    # --- exact ---------------------------------------------------------------

    def match(self, line: str, group: str, prefer_local: bool) -> Optional[StatMatch]:
        """The trade stat for an item line such as "+52 to maximum Life"."""
        key, values = template_and_values(line)
        found = self._pick(key, group, prefer_local, values, negated=False)
        if found:
            return found
        # "10% reduced X" is listed as "#% increased X" with a negative value.
        for a, b in (("reduced", "increased"), ("less", "more"), ("increased", "reduced")):
            if a in key:
                found = self._pick(
                    key.replace(a, b), group, prefer_local, [-v for v in values], negated=True
                )
                if found:
                    return found
        return None

    def _pick(self, key, group, prefer_local, values, negated) -> Optional[StatMatch]:
        candidates = self._by_template.get(key) or []
        if not candidates:
            return None
        in_group = [c for c in candidates if c.type == group]
        pool = in_group or [c for c in candidates if c.type == "explicit"]
        if not pool:
            return None
        chosen = next((c for c in pool if _is_local(c) == prefer_local), pool[0])
        return StatMatch(stat=chosen, values=tuple(values), negated=negated)

    def exact(self, wording: str) -> list[StatEntry]:
        """Stats whose wording matches, ignoring numbers and "+"."""
        with_hashes, _ = template_and_values(plain(wording))
        found = self._by_template.get(template(with_hashes)) or []
        return sorted(found, key=lambda s: GROUP_RANK.get(s.type, 10))

    # --- fuzzy ---------------------------------------------------------------

    def search(
        self, query: str, limit: int = 12, groups: Optional[set[str]] = None
    ) -> list[StatEntry]:
        """Ranks stats for free text like "spell dam" or "cold res"."""
        tokens = words(query)
        if not tokens:
            return []
        scored: list[tuple[StatEntry, float]] = []
        for stat, stat_words, rank in self._searchable:
            if groups is not None and stat.type not in groups:
                continue
            score = 0.0
            ok = True
            for token in tokens:
                if token in stat_words:
                    score += 3
                elif any(w.startswith(token) for w in stat_words):
                    score += 2
                elif len(token) >= 4 and any(token in w for w in stat_words):
                    score += 1
                else:
                    ok = False
                    break
            if not ok:
                continue
            score -= len(stat_words) * 0.15
            score -= rank * 0.3
            if _is_local(stat):
                score -= 0.2
            scored.append((stat, score))
        scored.sort(key=lambda pair: -pair[1])
        out: list[StatEntry] = []
        seen: set[str] = set()
        for stat, _ in scored:
            if stat.id in seen:
                continue
            seen.add(stat.id)
            out.append(stat)
            if len(out) >= limit:
                break
        return out
