"""Search strings for the game's own search field (NPC vendor window, stash).

The field takes a regular expression, at most 250 characters, and lights up
the items whose text matches (docs/poe2.md, Vendor regex):

- matching is case-insensitive and line by line over the item's text: the
  header ("Item Class: Boots", "Rarity: Rare", the base name), the properties
  ("Item Level: 64", "Requires: Level 45, 63 Str", "Sockets: S S", "Quality:
  +10%") and every mod line;
- `"a|b"` in quotes: any line matches a or b; quoted groups separated by
  spaces must all match (AND); `"!a|b"`: no line may match.

A stat becomes the shortest piece of its wording that no other line of the
corpus contains: every prefix, suffix and corrupted mod of the game
(data/game-data.json, numbers replaced by "#"), plus the header and property
lines and every base name. Pieces never span a number (rolls vary), may be
anchored with `^`/`$`, and use no other regex syntax. A minimum value turns
into a digit pattern in front of the piece: `^\\+?([3-9]\\d).*mov` (works for
the plain "+35%" and the advanced "+35(30-35)%" display alike; a number
matches as soon as its leading digits do, so the pattern only needs the
digits up to the stat's largest roll).
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

from services.poe2.stat_index import plain

LIMIT = 250
"""The game's search field takes 250 characters."""
_SAFE = re.compile(r"^[a-z ,:%'/]+$")
_RANGE = re.compile(r"\(-?\d+(?:\.\d+)?--?\d+(?:\.\d+)?\)")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_SIGNED = re.compile(r"[+-]#")
MAX_PIECE = 14

RARITIES = ("normal", "magic", "rare", "unique")

CATEGORY_CLASSES: dict[str, tuple[str, ...]] = {
    "accessory.amulet": ("Amulets",),
    "accessory.belt": ("Belts",),
    "accessory.ring": ("Rings",),
    "armour.boots": ("Boots",),
    "armour.buckler": ("Bucklers",),
    "armour.chest": ("Body Armours",),
    "armour.crestshield": ("Crest Shields",),
    "armour.focus": ("Foci",),
    "armour.gloves": ("Gloves",),
    "armour.helmet": ("Helmets",),
    "armour.quiver": ("Quivers",),
    "armour.shield": ("Crest Shields", "Tower Shields", "Targes", "Bucklers"),
    "armour.targe": ("Targes",),
    "armour.towershield": ("Tower Shields",),
    "weapon.bow": ("Bows",),
    "weapon.claw": ("Claws",),
    "weapon.crossbow": ("Crossbows",),
    "weapon.dagger": ("Daggers",),
    "weapon.flail": ("Flails",),
    "weapon.oneaxe": ("One Hand Axes",),
    "weapon.onemace": ("One Hand Maces",),
    "weapon.onesword": ("One Hand Swords",),
    "weapon.sceptre": ("Sceptres",),
    "weapon.spear": ("Spears",),
    "weapon.staff": ("Staves",),
    "weapon.talisman": ("Talismans",),
    "weapon.trap": ("Traps",),
    "weapon.twoaxe": ("Two Hand Axes",),
    "weapon.twomace": ("Two Hand Maces",),
    "weapon.twosword": ("Two Hand Swords",),
    "weapon.wand": ("Wands",),
    "weapon.warstaff": ("Quarterstaves",),
}

# Lines every item text has besides its mods (numbers as "#").
_PROPERTY_LINES = (
    "requires: level #",
    "requires: level #, # str",
    "requires: level #, # dex",
    "requires: level #, # int",
    "requires: level #, # str, # dex",
    "requires: level #, # str, # int",
    "requires: level #, # dex, # int",
    "level: #",
    "item level: #",
    "quality: #%",
    "armour: #",
    "evasion rating: #",
    "energy shield: #",
    "block chance: #%",
    "physical damage: #-#",
    "elemental damage: #-#",
    "fire damage: #-#",
    "cold damage: #-#",
    "lightning damage: #-#",
    "chaos damage: #-#",
    "critical hit chance: #%",
    "attacks per second: #",
    "reload time: #",
    "spirit: #",
    "charm slots: #",
    "stack size: #/#",
    "corrupted",
    "unidentified",
    "mirrored",
)
_SOCKET_LINES = tuple("sockets: " + " ".join(["s"] * n) for n in range(1, 7))


def generalize(text: str) -> str:
    """An item line as the corpus keeps it: plain, lower case, every number
    or range "#", no sign in front of it, no "(local)"."""
    t = plain(text).lower().replace(" (local)", "")
    t = _RANGE.sub("#", t)
    t = _NUMBER.sub("#", t)
    t = _SIGNED.sub("#", t)
    return " ".join(t.split())


def int_range(lo: int, hi: int) -> str:
    """A pattern for the whole numbers lo..hi, e.g. 65..99 -> "6[5-9]|[7-9]\\d"."""
    lo, hi = max(0, int(lo)), int(hi)
    if lo > hi:
        return ""

    def fill(value: int, nines: int) -> int:
        s = str(value)
        return int(s[:-nines] + "9" * nines) if nines < len(s) else int("9" * nines)

    stops = {hi}
    n = 1
    stop = fill(lo, n)
    while lo <= stop < hi:
        stops.add(stop)
        n += 1
        stop = fill(lo, n)
    zeros = 1
    stop = (hi + 1) - (hi + 1) % 10**zeros - 1
    while lo < stop <= hi:
        stops.add(stop)
        zeros += 1
        stop = (hi + 1) - (hi + 1) % 10**zeros - 1
    patterns = []
    start = lo
    for stop in sorted(stops):
        a, b = str(start), str(stop)
        if len(a) < len(b):  # cannot happen after the splits, but stay safe
            a = a.rjust(len(b), "0")
        piece = ""
        for x, y in zip(a, b):
            if x == y:
                piece += x
            elif x == "0" and y == "9":
                piece += "\\d"
            elif int(y) - int(x) == 1:
                piece += f"[{x}{y}]"
            else:
                piece += f"[{x}-{y}]"
        patterns.append((int(a[0]), int(b[0]), piece[_first_len(piece) :]))
        start = stop + 1
    merged: list[tuple[int, int, str]] = []
    for first, last, rest in patterns:
        if merged and merged[-1][2] == rest and merged[-1][1] + 1 == first:
            merged[-1] = (merged[-1][0], last, rest)
        else:
            merged.append((first, last, rest))
    return "|".join(_digit_class(a, b) + rest for a, b, rest in merged)


def _first_len(piece: str) -> int:
    """Length of the first token of a digit pattern ("7", "[23]", "[4-9]", "\\d")."""
    if piece.startswith("["):
        return piece.index("]") + 1
    if piece.startswith("\\"):
        return 2
    return 1


def _digit_class(a: int, b: int) -> str:
    if a == b:
        return str(a)
    if a == 0 and b == 9:
        return "\\d"
    if b - a == 1:
        return f"[{a}{b}]"
    return f"[{a}-{b}]"


class Corpus:
    """Every line an item in a vendor or stash can show, generalized."""

    def __init__(self, lines: Iterable[str], max_rolls: Optional[dict[str, float]] = None):
        self.lines: tuple[str, ...] = tuple(sorted({l for l in lines if l}))
        self.max_rolls = max_rolls or {}
        """Line -> the largest first number it can show."""
        self._cache: dict[tuple, Optional[list[str]]] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_game_data(cls, game) -> "Corpus":
        lines: list[str] = list(_PROPERTY_LINES) + list(_SOCKET_LINES)
        lines += [f"rarity: {r}" for r in RARITIES]
        rolls: dict[str, float] = {}
        for raw in game._mods.values():  # pylint: disable=protected-access
            text, kind = raw[0], raw[1]
            if kind not in ("p", "s", "c"):
                continue
            for line in plain(text).split("\n"):
                key = generalize(line)
                lines.append(key)
                numbers = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", line)]
                if numbers:
                    rolls[key] = max(rolls.get(key, 0), max(numbers))
        classes = {item_class for _, item_class in game.bases.values()}
        lines += [f"item class: {c.lower()}" for c in classes]
        lines += [name.lower() for name, _ in game.bases.values()]
        return cls(lines, rolls)

    def find(self, predicate: Callable[[str], bool]) -> list[str]:
        return [l for l in self.lines if predicate(l)]

    def pieces(self, targets: Iterable[str], lead: bool = False, min_len: int = 2) -> Optional[list[str]]:
        """The fewest, shortest pieces that together match every target line
        and no other line; None when a target has no such piece. With `lead`
        only lines that start with a number count as other lines: the caller
        puts a number pattern at the start (`^\\+?\\d.*piece`). `min_len` keeps
        header pieces long enough for lines the corpus lacks ("Grants Skill: …")."""
        wanted = tuple(sorted(set(targets)))
        if not wanted or (lead and not all(t.startswith("#") for t in wanted)):
            return None
        with self._lock:
            if (wanted, lead, min_len) in self._cache:
                return self._cache[(wanted, lead, min_len)]
        result = self._cover(wanted, lead, min_len)
        with self._lock:
            self._cache[(wanted, lead, min_len)] = result
        return result

    def _cover(self, wanted: tuple[str, ...], lead: bool, min_len: int) -> Optional[list[str]]:
        allowed = set(wanted)
        # All other lines in one string, each between newlines: "x" in it,
        # "\nx" for "^x", "x\n" for "x$" check them all at C speed.
        others = "\n" + "\n".join(
            l for l in self.lines if l not in allowed and (not lead or l.startswith("#"))
        ) + "\n"
        left = set(wanted)
        chosen: list[str] = []
        while left:
            best: Optional[tuple[int, int, str]] = None
            for target in sorted(left):
                for piece in self._candidates(target):
                    if (lead and piece.startswith("^")) or len(piece.strip("^$")) < min_len:
                        continue
                    if best is not None and len(piece) > best[1]:
                        break
                    if _as_text(piece) in others:
                        continue
                    covers = sum(1 for t in left if _matches(piece, t))
                    if best is None or (-covers, len(piece), piece) < (-best[0], best[1], best[2]):
                        best = (covers, len(piece), piece)
                    break  # the shortest valid piece of this target
            if best is None:
                return None
            chosen.append(best[2])
            left = {t for t in left if not _matches(best[2], t)}
        return chosen

    @staticmethod
    def _candidates(target: str) -> list[str]:
        """Pieces of the line without numbers or regex syntax, shortest first."""
        found: set[str] = set()
        for chunk_start, chunk in _chunks(target):
            for i in range(len(chunk)):
                for j in range(i + 2, min(len(chunk), i + MAX_PIECE) + 1):
                    piece = chunk[i:j]
                    if not _SAFE.match(piece) or not piece.strip():
                        continue
                    found.add(piece)
                    if chunk_start + i == 0:
                        found.add("^" + piece)
                    if chunk_start + j == len(target):
                        found.add(piece + "$")
            # Anchored at an end of the line, a piece may be longer: the
            # whole rest of "#% increased attack speed" tells it from
            # "#% increased attack speed while ...".
            if chunk_start + len(chunk) == len(target):
                found.update(
                    chunk[i:] + "$" for i in range(len(chunk)) if _SAFE.match(chunk[i:]) and chunk[i:].strip()
                )
            if chunk_start == 0:
                found.update(
                    "^" + chunk[:j] for j in range(2, len(chunk) + 1) if _SAFE.match(chunk[:j]) and chunk[:j].strip()
                )
        return sorted(found, key=lambda p: (len(p), p))

    def piece_before_number(self, targets: list[str]) -> Optional[str]:
        """The shortest end of the text in front of the first target's first
        number that no other line has in front of a number: for "item level:
        #" e.g. " level: ". None when the line has no such text."""
        target = targets[0]
        head = target.split("#", 1)[0]
        if not head or "#" not in target:
            return None
        others = [l for l in self.lines if l not in targets]
        for size in range(2, len(head) + 1):
            piece = head[-size:]
            if not _SAFE.match(piece):
                return None
            if not any(piece + "#" in l for l in others):
                return piece
        return None

    def top(self, targets: Iterable[str]) -> Optional[float]:
        values = [self.max_rolls[t] for t in targets if t in self.max_rolls]
        return max(values) if values else None


def _chunks(target: str) -> list[tuple[int, str]]:
    """The line's runs between numbers, with where they start."""
    out = []
    start = 0
    for part in target.split("#"):
        out.append((start, part))
        start += len(part) + 1
    return out


def _as_text(piece: str) -> str:
    """A piece as plain text in the newline-separated lines."""
    if piece.startswith("^"):
        piece = "\n" + piece[1:]
    if piece.endswith("$"):
        piece = piece[:-1] + "\n"
    return piece


def _matches(piece: str, line: str) -> bool:
    if piece.startswith("^") and piece.endswith("$") and len(piece) > 1:
        return line == piece[1:-1]
    if piece.startswith("^"):
        return line.startswith(piece[1:])
    if piece.endswith("$"):
        return line.endswith(piece[:-1])
    return piece in line


@dataclass
class Want:
    """One thing the user wants on an item."""

    label: str
    targets: list[str]
    """Corpus lines that count."""
    min: Optional[float] = None
    kind: str = "stat"
    """"stat", "class", "base", "rarity", "item_level", "max_level", "sockets"."""


@dataclass
class RegexPart:
    label: str
    fragment: str


@dataclass
class RegexResult:
    regex: str
    parts: list[RegexPart] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    """Wanted things left out: no unique wording, or over the limit."""

    @property
    def length(self) -> int:
        return len(self.regex)


LEAD = "^\\+?\\d.*"
"""A line that starts with a number (the sign is optional)."""


def any_of(fragments: list[str]) -> str:
    """Fragments as one alternation; those that only need the line to start
    with a number share that once: `^\\+?\\d.*(a|b)` instead of
    `^\\+?\\d.*a|^\\+?\\d.*b`."""
    led = [f[len(LEAD) :] for f in fragments if f.startswith(LEAD)]
    rest = [f for f in fragments if not f.startswith(LEAD)]
    if len(led) > 1:
        inner = [x[1:-1] if x.startswith("(") and x.endswith(")") and _balanced(x[1:-1]) else x for x in led]
        rest.append(LEAD + "(" + "|".join(dict.fromkeys(i for x in inner for i in x.split("|"))) + ")")
    elif led:
        rest.append(LEAD + led[0])
    return "|".join(rest)


def _balanced(text: str) -> bool:
    depth = 0
    for ch in text:
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if depth < 0:
            return False
    return depth == 0


def _alternatives(pieces: list[str]) -> str:
    return pieces[0] if len(pieces) == 1 else "(" + "|".join(pieces) + ")"


def _number_pattern(lo: float, top: Optional[float]) -> str:
    lo = int(lo + 0.999)
    hi = max(lo, int(top or 0))
    hi = 10 ** len(str(hi)) - 1
    pattern = int_range(lo, hi)
    return f"({pattern})" if "|" in pattern else pattern


class Generator:
    def __init__(self, corpus: Corpus):
        self.corpus = corpus

    def stat_fragment(self, want: Want, with_value: bool = True) -> Optional[str]:
        """The stat's pieces; with a minimum the number pattern in front
        (`^\\+?([3-9]\\d).*mov`); a line that must start with a number when that
        is shorter or the only way (`^\\+?\\d.*piece`)."""
        lead = self.corpus.pieces(want.targets, lead=True)
        if with_value and want.min and want.min > 0 and lead:
            number = _number_pattern(want.min, self.corpus.top(want.targets))
            return f"^\\+?{number}.*{_alternatives(lead)}"
        options = []
        anywhere = self.corpus.pieces(want.targets, min_len=3)
        if anywhere:
            options.append("|".join(anywhere))
        if lead:
            options.append(f"^\\+?\\d.*{_alternatives(lead)}")
        return min(options, key=len) if options else None

    def number_fragment(self, want: Want, above: bool = False) -> Optional[str]:
        """"item level: #" at least `min`; with `above` the levels over `min`
        (for an exclusion)."""
        if not want.targets or want.min is None:
            return None
        piece = self.corpus.piece_before_number(want.targets)
        if piece is None:
            return None
        lo = want.min + 1 if above else want.min
        return f"{piece}{_number_pattern(lo, 99)}"

    def build(self, wants: list[Want], mode: str = "any", limit: int = LIMIT) -> RegexResult:
        """Header filters (class, base, rarity, item level, sockets) each as
        their own AND group, the stats in one OR group ("any") or one group
        each ("all"); a maximum required level as an exclusion. Over the
        limit, value minimums go first, then the last stats."""
        dropped: list[str] = []
        fixed: list[tuple[str, list[RegexPart]]] = []
        by_kind: dict[str, list[RegexPart]] = {}
        for want in wants:
            if want.kind == "stat":
                continue
            if want.kind == "item_level":
                fragment = self.number_fragment(want)
            elif want.kind == "max_level":
                fragment = self.number_fragment(want, above=True)
            else:
                header = want.kind in ("class", "base", "rarity")
                pieces = self.corpus.pieces(want.targets, min_len=4 if header else 3)
                fragment = "|".join(pieces) if pieces else None
            if fragment is None:
                dropped.append(want.label)
                continue
            by_kind.setdefault(want.kind, []).append(RegexPart(want.label, fragment))
        for kind in ("class", "base", "rarity", "sockets", "item_level"):
            if kind in by_kind:
                fixed.append(("", by_kind[kind]))
        if "max_level" in by_kind:
            fixed.append(("!", by_kind["max_level"]))
        stats = [w for w in wants if w.kind == "stat"]
        with_values = {id(w): True for w in stats}

        def assemble() -> tuple[str, list[RegexPart], list[str]]:
            groups = [f'"{neg}' + "|".join(p.fragment for p in parts) + '"' for neg, parts in fixed]
            parts = [p for _, ps in fixed for p in ps]
            missing: list[str] = []
            stat_parts: list[RegexPart] = []
            for want in stats:
                fragment = self.stat_fragment(want, with_values[id(want)])
                if fragment is None:
                    missing.append(want.label)
                    continue
                stat_parts.append(RegexPart(want.label, fragment))
            if stat_parts:
                if mode == "all":
                    groups += [f'"{p.fragment}"' for p in stat_parts]
                else:
                    groups.append('"' + any_of([p.fragment for p in stat_parts]) + '"')
            return " ".join(groups), parts + stat_parts, missing

        regex, parts, missing = assemble()
        for want in reversed(stats):  # values first, the last ones first
            if len(regex) <= limit:
                break
            if want.min is not None and with_values[id(want)]:
                with_values[id(want)] = False
                regex, parts, missing = assemble()
        while len(regex) > limit and stats:
            gone = stats.pop()
            dropped.append(gone.label)
            regex, parts, missing = assemble()
        while len(regex) > limit and fixed:
            _, gone_parts = fixed.pop()
            dropped += [p.label for p in gone_parts]
            regex, parts, missing = assemble()
        return RegexResult(regex=regex, parts=parts, dropped=dropped + missing)


# --- wanted things from trade stats ----------------------------------------------

_ELEMENTS = ("fire", "cold", "lightning")
_ATTRIBUTES = ("strength", "dexterity", "intelligence")


def _res(line: str) -> bool:
    return line.startswith("#% to ") and "resistance" in line and "maximum" not in line


def stat_targets(corpus: Corpus, stat_id: str, text: str) -> list[str]:
    """The corpus lines a trade stat stands for. Pseudo totals take every
    line they add up (fire resistance also from "all Elemental Resistances")."""
    key = stat_id.split(".", 1)[-1].removeprefix("pseudo_")
    find = corpus.find
    if key == "total_life":
        return find(lambda l: l == "# to maximum life")
    if key == "total_mana":
        return find(lambda l: l == "# to maximum mana")
    if key == "increased_movement_speed":
        return find(lambda l: l == "#% increased movement speed")
    for element in _ELEMENTS:
        if key == f"total_{element}_resistance":
            return find(lambda l, e=element: _res(l) and (e in l or "all elemental" in l))
    if key == "total_chaos_resistance":
        return find(lambda l: _res(l) and "chaos" in l)
    if key == "total_all_elemental_resistances":
        return find(lambda l: l == "#% to all elemental resistances")
    if key == "total_elemental_resistance":
        return find(lambda l: _res(l) and any(e in l for e in _ELEMENTS + ("elemental",)))
    if key == "total_resistance":
        return find(_res)
    for attribute in _ATTRIBUTES:
        if key == f"total_{attribute}":
            return find(
                lambda l, a=attribute: l.startswith("# to ")
                and (a in l or "all attributes" in l)
                and not l.startswith("# to maximum")
            )
    if key == "total_all_attributes":
        return find(lambda l: l == "# to all attributes")
    if key == "total_attributes":
        return find(lambda l: l.startswith("# to ") and any(a in l for a in _ATTRIBUTES + ("all attributes",)))
    line = generalize(text.replace("total ", "") if stat_id.startswith("pseudo.") else text)
    if line in corpus.lines:
        return [line]
    return [line] if "#" in line else []


# --- wanted things from a request or the build -----------------------------------

ALL_WORDS = re.compile(r"\b(all of( them| these)?|every( one)?|each|both|all stats)\b", re.I)
BUILD_WORDS = re.compile(
    r"\b((what|anything|everything|things|stuff)( that)? my build (wants|needs|uses)|for my build|"
    r"my build('s)?( wants| needs)?|build)\b",
    re.I,
)
_SOCKETS = re.compile(r"\b(\d|one|two|three|four|five|six)[ -]?(sockets?|socketed|s)\b", re.I)
_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}


def take_sockets(text: str) -> tuple[Optional[int], str]:
    """"2 sockets", "three socket" -> 2/3 and the text without it."""
    match = _SOCKETS.search(text)
    if match is None or (match.group(2).lower() == "s" and not match.group(1).isdigit()):
        return None, text
    raw = match.group(1).lower()
    count = int(raw) if raw.isdigit() else _NUMBER_WORDS[raw]
    if match.group(2).lower() == "s" and count > 6:
        return None, text
    return count, text[: match.start()] + " " + text[match.end() :]


def sockets_want(corpus: Corpus, count: int) -> Want:
    """At least `count` sockets ("Sockets: S S")."""
    count = max(1, min(count, len(_SOCKET_LINES)))
    return Want(f"{count}+ sockets", list(_SOCKET_LINES[count - 1 :]), kind="sockets")


def class_want(category: str) -> Want:
    classes = CATEGORY_CLASSES.get(category)
    if classes is None:  # "armour" or "weapon": every class of the group
        classes = tuple(
            c for key, names in CATEGORY_CLASSES.items() if key.startswith(category + ".") for c in names
        )
    label = ", ".join(classes) if classes else category
    return Want(label, [f"item class: {c.lower()}" for c in dict.fromkeys(classes)], kind="class")


def _label(text: str, minimum: Optional[float]) -> str:
    label = plain(text).replace("+#", "#").replace(" total", "").strip()
    if minimum:
        value = int(minimum) if float(minimum).is_integer() else minimum
        label += f" {value}+"
    return label


def wants_from_spec(corpus: Corpus, spec) -> list[Want]:
    """Base, rarity, item level, maximum required level and stats of a
    parsed search (Poe2SearchSpec)."""
    wants: list[Want] = []
    if spec.type:
        wants.append(Want(spec.type, [spec.type.lower()], kind="base"))
    if spec.rarity in RARITIES:
        wants.append(Want(spec.rarity, [f"rarity: {spec.rarity}"], kind="rarity"))
    elif spec.rarity == "nonunique":
        wants.append(Want("not unique", [f"rarity: {r}" for r in RARITIES[:3]], kind="rarity"))
    for prop in spec.props:
        if not prop.enabled:
            continue
        if prop.key == "ilvl" and prop.min:
            wants.append(Want(f"item level {int(prop.min)}+", ["item level: #"], min=prop.min, kind="item_level"))
        elif prop.key == "lvl" and prop.max:
            wants.append(
                Want(
                    f"required level up to {int(prop.max)}",
                    corpus.find(lambda l: l.startswith("requires: level #")),
                    min=prop.max,
                    kind="max_level",
                )
            )
    for f in spec.stats:
        if f.importance is not None and f.importance.value == "off":
            continue
        targets = stat_targets(corpus, f.stat_id, f.text)
        if targets:
            wants.append(Want(_label(f.text, f.min), targets, min=f.min))
    return wants


def build_wants(corpus: Corpus, build, category: Optional[str]) -> list[Want]:
    """The build's key mods (must-haves) of one slot or of every slot, once
    each; a slot without key mods gives its first three wanted mods."""
    categories = [category] if category else list(dict.fromkeys(i.category for i in build.items if i.category))
    wants: list[Want] = []
    seen: set[str] = set()
    for cat in categories:
        key, rest = build.key_and_rest(cat)
        for mod in key or rest[:3]:
            if not mod.stat_id or mod.stat_id in seen:
                continue
            seen.add(mod.stat_id)
            targets = stat_targets(corpus, mod.stat_id, mod.stat_text or mod.display)
            if targets:
                wants.append(Want(_label(mod.stat_text or mod.display, None), targets))
    return wants
