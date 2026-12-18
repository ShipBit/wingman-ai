"""The game's mods, bases, gems, uniques and classes as build imports need them.

A bundled extract of the RePoE PoE2 dump (data/game-data.json, written by
scripts/poe2_game_data.py; data © Grinding Gear Games, RePoE MIT). Build
guides name mods by the game's ids ("IncreasedLife4"); this turns them into
item lines with numbers, which the trade site's stat index then matches.
"""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass
from typing import Optional

from services.poe2.stat_index import plain

DATA_FILE = os.path.join(os.path.dirname(__file__), "data", "game-data.json")
KIND_NAMES = {"p": "prefix", "s": "suffix", "u": "unique", "i": "implicit", "c": "corrupted"}
_RANGE = re.compile(r"\((-?\d+(?:\.\d+)?)-(-?\d+(?:\.\d+)?)\)")

_lock = threading.Lock()
_loaded: Optional["GameData"] = None


@dataclass(frozen=True)
class ModLine:
    """One line of a mod, e.g. "+52 to maximum Life"."""

    text: str
    """With numbers: the item's own values, or the low ends of the ranges."""
    display: str
    """As a guide shows it: the item's values, or the ranges "+(40-59) to …"."""
    low: Optional[float]
    high: Optional[float]


@dataclass(frozen=True)
class Mod:
    id: str
    text: str
    kind: str
    """"prefix", "suffix", "unique", "implicit" or "corrupted"."""
    tier: int
    """In-game tier, 1 = best; 0 when the mod has none."""
    stats: tuple[tuple[str, Optional[float], Optional[float]], ...]

    @property
    def tier_label(self) -> Optional[str]:
        """"P1", "S3": the tier as guides write it. None for other kinds."""
        if self.kind not in ("prefix", "suffix"):
            return None
        return self.kind[0].upper() + (str(self.tier) if self.tier else "")

    def lines(self, values: Optional[dict[str, float]] = None) -> list[ModLine]:
        """The mod's lines. `values` (stat id -> value, Maxroll) fills in the
        item's own rolls; without them each range stands for its low end."""
        # Every stat with a range takes the next "(a-b)" of the text, in order.
        ranged = [s for s in self.stats if s[1] != s[2]]
        out: list[ModLine] = []
        n = 0
        for raw in plain(self.text).split("\n"):
            slots: list[tuple[float, float, Optional[float]]] = []
            for match in _RANGE.finditer(raw):
                a, b = float(match.group(1)), float(match.group(2))
                stat = ranged[n] if n < len(ranged) else None
                n += 1
                lo, hi = min(a, b), max(a, b)
                value = None
                if values is not None and stat is not None and stat[0] in values:
                    value = _as_shown(abs(values[stat[0]]), stat, lo, hi)
                slots.append((lo, hi, value))

            def render(show_range: bool) -> str:
                it = iter(slots)

                def sub(_match: re.Match) -> str:
                    lo, hi, value = next(it)
                    if value is not None:
                        return _number(value)
                    return f"({_number(lo)}-{_number(hi)})" if show_range else _number(lo)

                return _RANGE.sub(sub, raw)

            out.append(
                ModLine(
                    text=render(False),
                    display=render(True),
                    low=sum(s[0] for s in slots) / len(slots) if slots else None,
                    high=sum(s[1] for s in slots) / len(slots) if slots else None,
                )
            )
        return out


def _as_shown(value: float, stat: tuple, lo: float, hi: float) -> float:
    """A stat's raw value as the text shows it: some stats count in
    hundredths ("permyriad": 732 is shown as 7.32%)."""
    if stat[1] is None or stat[2] is None:
        return value
    a, b = sorted((abs(stat[1]), abs(stat[2])))
    if b == a or (a == lo and b == hi):
        return value
    return round(lo + (value - a) * (hi - lo) / (b - a), 2)


def _number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


class GameData:
    def __init__(self, raw: dict):
        self._mods: dict[str, list] = raw.get("mods") or {}
        self.bases: dict[str, tuple[str, str]] = {
            k: (v[0], v[1]) for k, v in (raw.get("bases") or {}).items()
        }
        self.base_class_by_name: dict[str, str] = {}
        for name, item_class in self.bases.values():
            self.base_class_by_name.setdefault(name, item_class)
        self.gems: dict[str, str] = raw.get("gems") or {}
        self.gems_by_slug: dict[str, str] = {slug(name): name for name in self.gems.values()}
        self.uniques: dict[str, str] = raw.get("uniques") or {}
        self.classes: dict[str, str] = raw.get("classes") or {}
        self.ascendancies: dict[str, tuple[str, Optional[str]]] = {
            k: (v[0], v[1]) for k, v in (raw.get("ascendancies") or {}).items()
        }

    def mod(self, mod_id: str) -> Optional[Mod]:
        raw = self._mods.get(mod_id)
        if raw is None:
            return None
        text, kind, tier, stats = raw
        return Mod(
            id=mod_id,
            text=text,
            kind=KIND_NAMES.get(kind, kind),
            tier=tier,
            stats=tuple((s[0], s[1], s[2]) for s in stats),
        )

    def gem_name(self, gem: str) -> str:
        """A gem's name from its metadata path or Mobalytics slug; a readable
        guess from the slug when unknown."""
        if gem in self.gems:
            return self.gems[gem]
        if gem in self.gems_by_slug:
            return self.gems_by_slug[gem]
        tail = gem.rsplit("/", 1)[-1]
        for prefix in ("SkillGem", "SupportGem"):
            if tail.startswith(prefix):
                tail = tail[len(prefix) :]
        if "-" in tail:
            return " ".join(w.upper() if w in ("ii", "iii") else w.capitalize() for w in tail.split("-"))
        return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", tail)

    def class_name(self, character: Optional[str]) -> Optional[str]:
        if not character:
            return None
        return self.classes.get(character) or self.classes.get(character.rsplit("/", 1)[-1])

    def ascendancy(self, ascendancy_id: Optional[str]) -> tuple[Optional[str], Optional[str]]:
        """(ascendancy name, class name) for an id like "Warrior1"."""
        if not ascendancy_id or ascendancy_id not in self.ascendancies:
            return None, None
        return self.ascendancies[ascendancy_id]


def slug(name: str) -> str:
    """"Prolonged Duration II" -> "prolonged-duration-ii" (Mobalytics' slugs)."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower().replace("'", "")).strip("-")


def bundled() -> GameData:
    """Loaded once, on the first build import."""
    global _loaded
    with _lock:
        if _loaded is None:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                _loaded = GameData(json.load(f))
        return _loaded
