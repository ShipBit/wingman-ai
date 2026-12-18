"""Build guides from structured sources, into the same BuildProfile the text
parser makes (build_guide.py): Mobalytics' page JSON, Maxroll planners and
Path of Building export codes. Parsing only; fetching is in build_import.py.

Mods arrive as the game's mod ids ("IncreasedLife4", Mobalytics and Maxroll)
or as item lines (Path of Building). Both become item lines with numbers
(game_data.py) that the trade site's stat index matches, like copied items.
"""

from __future__ import annotations

import base64
import json
import re
import zlib
from typing import Any, Iterable, Optional
from xml.etree import ElementTree

from api.enums import Poe2BuildSource
from api.interface import Poe2BuildPassives, Poe2BuildSkill, Poe2BuildStage, Poe2PassiveNode
from services.poe2.build_guide import AFFIX_KINDS, BuildItem, BuildMod, BuildProfile, match_line
from services.poe2.game_data import GameData, slug
from services.poe2.item_parser import CLASS_TO_CATEGORY
from services.poe2.stat_index import template_and_values, wants_local
from services.poe2.trade_data import TradeData

MAX_POB_XML = 20 * 1024 * 1024

CATEGORY_FOR_CLASS = {
    **CLASS_TO_CATEGORY,
    "Tower Shields": "armour.towershield",
    "Targes": "armour.targe",
    "Crest Shields": "armour.crestshield",
    "Traps": "weapon.trap",
}
_SPECIAL_CLASS_SLUGS = {"lifeflask": "Life Flasks", "manaflask": "Mana Flasks", "utilityflask": "Charms"}
_STAT_GROUP = {"implicit": "implicit", "enchant": "enchant", "rune": "rune"}

MOBALYTICS_SLOTS = {
    "helmet": "helmet", "body": "body", "gloves": "gloves", "boots": "boots", "amulet": "amulet",
    "leftRing": "ring1", "rightRing": "ring2", "extraRing": "ring3", "belt": "belt",
    "flask1": "flask1", "flask2": "flask2", "charm1": "charm1", "charm2": "charm2", "charm3": "charm3",
    "charm4": "charm4", "charm5": "charm5", "charm6": "charm6",
}  # fmt: skip
MAXROLL_SLOTS = {
    "Weapon": "weapon", "Offhand": "offhand", "Weapon2": "weapon_swap", "Offhand2": "offhand_swap",
    "Helm": "helmet", "BodyArmour": "body", "Gloves": "gloves", "Boots": "boots", "Amulet": "amulet",
    "Ring": "ring1", "Ring2": "ring2", "Ring3": "ring3", "Belt": "belt", "Flask1": "flask1",
    "Flask2": "flask2", "Charm1": "charm1", "Charm2": "charm2", "Charm3": "charm3",
}  # fmt: skip
POB_SLOTS = {
    "Weapon 1": "weapon", "Weapon 2": "offhand", "Weapon 1 Swap": "weapon_swap",
    "Weapon 2 Swap": "offhand_swap", "Helmet": "helmet", "Body Armour": "body", "Gloves": "gloves",
    "Boots": "boots", "Amulet": "amulet", "Ring 1": "ring1", "Ring 2": "ring2", "Ring 3": "ring3",
    "Belt": "belt", "Flask 1": "flask1", "Flask 2": "flask2", "Charm 1": "charm1",
    "Charm 2": "charm2", "Charm 3": "charm3",
}  # fmt: skip
SLOT_ORDER = [
    "weapon", "offhand", "weapon_swap", "offhand_swap", "helmet", "body", "gloves", "boots",
    "amulet", "ring1", "ring2", "ring3", "belt", "flask1", "flask2",
    "charm1", "charm2", "charm3", "charm4", "charm5", "charm6",
]  # fmt: skip


class NotABuild(Exception):
    """The input is no build of the expected kind. The message is fit for the user."""


def category_for(item_class: Optional[str]) -> Optional[str]:
    return CATEGORY_FOR_CLASS.get(item_class or "")


def _int(value: Any) -> Optional[int]:
    try:
        return int(str(value).strip().lstrip("+").rstrip("%"))
    except (TypeError, ValueError):
        return None


def _node_id(value: Any) -> Optional[int]:
    """"node-123", "123" or 123 -> 123."""
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return _int(value.rsplit("-", 1)[-1])
    return None


def _node_ids(values: Optional[Iterable]) -> list[int]:
    return [n for n in (_node_id(v) for v in values or []) if n is not None]


def mods_from_id(
    mod_id: str,
    data: TradeData,
    game: GameData,
    category: Optional[str],
    values: Optional[dict[str, float]] = None,
    kind: Optional[str] = None,
    key: Optional[bool] = None,
) -> list[BuildMod]:
    """A game mod as build mods, one per line. `kind` overrides the mod's own
    (Maxroll files implicits and enchants by section)."""
    mod = game.mod(mod_id)
    if mod is None:
        return [BuildMod(display=mod_id, mod_id=mod_id, kind=kind or "explicit", key=key)]
    kind = kind or mod.kind
    affix = kind in AFFIX_KINDS
    out = []
    for line in mod.lines(values):
        group = _STAT_GROUP.get(kind, "explicit")
        stat_id, stat_text, _ = match_line(
            line.text, data, wants_local(category, line.text), group, affix=affix
        )
        out.append(
            BuildMod(
                display=line.display,
                tier=mod.tier_label if affix else None,
                stat_id=stat_id,
                stat_text=stat_text,
                low=line.low,
                high=line.high,
                key=key,
                mod_id=mod_id,
                kind=kind,
            )
        )
    return out


def _unique_base(name: str, data: TradeData) -> Optional[str]:
    return next((k.type for k in data.items if k.is_unique and k.name == name), None)


def _class_from_slug(class_slug: Optional[str], game: GameData) -> Optional[str]:
    if not class_slug:
        return None
    if class_slug in _SPECIAL_CLASS_SLUGS:
        return _SPECIAL_CLASS_SLUGS[class_slug]
    for item_class in set(game.base_class_by_name.values()):
        s = slug(item_class)
        if s in (class_slug, class_slug + "s", class_slug + "es") or s == class_slug.replace("-", ""):
            return item_class
    return None


def _ordered(items: list[BuildItem]) -> list[BuildItem]:
    rank = {s: i for i, s in enumerate(SLOT_ORDER)}
    return sorted(items, key=lambda i: rank.get(i.slot or "", len(rank)))


# --- Mobalytics ---------------------------------------------------------------------


def parse_mobalytics(
    build: dict, data: TradeData, game: GameData, url: str, title: str
) -> BuildProfile:
    """Mobalytics' `character.build` object (window.__PRELOADED_STATE__), with
    `meta` = {name, class, ascendancy, level} added by the client."""
    if not isinstance(build, dict) or not any(k in build for k in ("equipment", "passiveTree", "skillGems")):
        raise NotABuild("This is not a Mobalytics build: equipment, skill gems and passive tree are missing.")
    items: list[BuildItem] = []
    for key, entry in (build.get("equipment") or {}).items():
        if key in ("mainHand", "offHand"):
            base_slot = "weapon" if key == "mainHand" else "offhand"
            sets = entry if isinstance(entry, dict) and "commonItem" not in entry else {"set1": entry}
            for set_key, set_entry in (sets or {}).items():
                slot = base_slot if set_key == "set1" else f"{base_slot}_swap"
                item = _mobalytics_item(set_entry, slot, data, game)
                if item:
                    items.append(item)
        elif key in MOBALYTICS_SLOTS:
            item = _mobalytics_item(entry, MOBALYTICS_SLOTS[key], data, game)
            if item:
                items.append(item)

    meta = build.get("meta") or {}
    profile = BuildProfile(
        url=url,
        title=title or meta.get("name") or "Mobalytics build",
        items=_ordered(items),
        source=Poe2BuildSource.MOBALYTICS,
        class_name=meta.get("class"),
        ascendancy=meta.get("ascendancy"),
        level=_int(meta.get("level")),
        skills=_mobalytics_skills(build.get("skillGems") or {}, game),
        passives=_mobalytics_passives(build.get("passiveTree") or {}),
    )
    return profile


def _mobalytics_item(entry: Any, slot: str, data: TradeData, game: GameData) -> Optional[BuildItem]:
    common = entry.get("commonItem") if isinstance(entry, dict) else None
    if not isinstance(common, dict):
        return None
    name = common.get("name") or ""
    unique = bool(common.get("isUnique"))
    base = _unique_base(name, data) if unique else name
    item_class = game.base_class_by_name.get(base or "") or _class_from_slug(
        common.get("itemClassSlug"), game
    )
    category = category_for(item_class)
    mods: list[BuildMod] = []
    for kind, field in (("prefix", "prefixes"), ("suffix", "suffixes")):
        for affix in common.get(field) or []:
            mod_id = affix.get("slug") if isinstance(affix, dict) else affix
            if not isinstance(mod_id, str) or not mod_id:
                continue
            must = affix.get("mustHave") if isinstance(affix, dict) else None
            mods.extend(mods_from_id(mod_id, data, game, category, kind=kind, key=must))
    trade_query = None
    request = common.get("poe2TradeRequest")
    if isinstance(request, dict) and request.get("query"):
        try:
            query = request["query"]
            trade_query = json.loads(query) if isinstance(query, str) else query
        except (TypeError, ValueError):
            trade_query = None
    stats = {s.get("name"): s.get("value") for s in common.get("stats") or [] if isinstance(s, dict)}
    return BuildItem(
        name=name or base or slot,
        item_class=item_class or (common.get("itemClassSlug") or ""),
        category=category,
        unique_name=name if unique else None,
        mods=mods,
        slot=slot,
        base=base,
        rarity="unique" if unique else None,
        item_level=_int(stats.get("Item Level")),
        requirements=[
            f"{r.get('name')} {r.get('value')}"
            for r in common.get("requirements") or []
            if isinstance(r, dict) and r.get("name")
        ],
        trade_query=trade_query,
    )


def _mobalytics_skills(skill_gems: dict, game: GameData) -> list[Poe2BuildSkill]:
    out = []
    for gem in skill_gems.get("gems") or []:
        if not isinstance(gem, dict):
            continue
        active = gem.get("activeSkill") or {}
        name = active.get("name") or (game.gem_name(active["gemSlug"]) if active.get("gemSlug") else None)
        if not name:
            continue
        out.append(
            Poe2BuildSkill(
                name=name,
                level=_int(active.get("level")),
                supports=[
                    game.gem_name(s["gemSlug"])
                    for s in gem.get("subSkills") or []
                    if isinstance(s, dict) and s.get("gemSlug")
                ],
                weapon_set=_int(gem.get("weaponSet")),
            )
        )
    return out


def _priority(entries: Optional[list]) -> list[Poe2PassiveNode]:
    out = []
    for e in entries or []:
        node = _node_id(e.get("slug")) if isinstance(e, dict) else _node_id(e)
        if node is not None:
            out.append(Poe2PassiveNode(id=node, name=(e.get("name") or None) if isinstance(e, dict) else None))
    return out


def _mobalytics_passives(tree: dict) -> Optional[Poe2BuildPassives]:
    main = tree.get("mainTree") or {}
    if not main and not tree.get("ascendancyTree"):
        return None
    ascendancy_tree = tree.get("ascendancyTree") or {}
    ascendancy = _priority(ascendancy_tree.get("priorityList"))
    listed = {n.id for n in ascendancy}
    ascendancy += [
        Poe2PassiveNode(id=n) for n in _node_ids(ascendancy_tree.get("selectedSlugs")) if n not in listed
    ]
    return Poe2BuildPassives(
        allocated=_node_ids(main.get("selectedSlugs")),
        priority=_priority(main.get("priorityList")),
        ascendancy=ascendancy,
        weapon_sets=[
            _node_ids((tree.get(key) or {}).get("selectedSlugs")) for key in ("set1Tree", "set2Tree")
        ],
    )


# --- Maxroll ------------------------------------------------------------------------


def maxroll_inner(planner: dict) -> dict:
    inner = planner.get("data")
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except ValueError as error:
            raise NotABuild("The Maxroll planner's data is unreadable.") from error
    if not isinstance(inner, dict) or not inner.get("profiles"):
        raise NotABuild("This Maxroll planner has no build profiles.")
    return inner


def _pick(stages: list[tuple[str, str]], wanted: Optional[str], default: int) -> int:
    if wanted:
        w = wanted.strip().casefold()
        for i, (sid, name) in enumerate(stages):
            if w in (sid.casefold(), name.casefold()):
                return i
        raise NotABuild(f"No stage {wanted!r}. Stages: {', '.join(n for _, n in stages)}.")
    return default if 0 <= default < len(stages) else 0


def parse_maxroll(
    planner: dict, data: TradeData, game: GameData, url: str, stage: Optional[str] = None
) -> BuildProfile:
    """A planner from planners.maxroll.gg/profiles/poe2/<id>."""
    inner = maxroll_inner(planner)
    profiles = [p for p in inner["profiles"] if isinstance(p, dict)]
    stages = [(str(p.get("id") or i), str(p.get("name") or f"Stage {i + 1}")) for i, p in enumerate(profiles)]
    index = _pick(stages, stage, _int(inner.get("activeProfile")) or 0)
    profile = profiles[index]
    all_items = inner.get("items") or {}

    items: list[BuildItem] = []
    equipment = profile.get("equipment") or {}
    variants = equipment.get("variants") or []
    if variants:
        variant = variants[min(_int(equipment.get("active")) or 0, len(variants) - 1)]
        for key, item_id in (variant.get("items") or {}).items():
            raw = all_items.get(str(item_id))
            slot = MAXROLL_SLOTS.get(key)
            if slot and isinstance(raw, dict):
                items.append(_maxroll_item(raw, slot, data, game))

    ascendancy, class_name = game.ascendancy(profile.get("ascendancy"))
    return BuildProfile(
        url=url,
        title=str(planner.get("name") or "Maxroll build"),
        items=_ordered(items),
        source=Poe2BuildSource.MAXROLL,
        class_name=class_name or game.class_name(profile.get("class")),
        ascendancy=ascendancy,
        level=_int(profile.get("level")),
        skills=_maxroll_skills(profile.get("skills") or {}, game),
        passives=_maxroll_passives(profile.get("passives") or {}),
        stages=[Poe2BuildStage(id=sid, name=name) for sid, name in stages] if len(stages) > 1 else [],
        stage=stages[index][0],
    )


def _maxroll_item(raw: dict, slot: str, data: TradeData, game: GameData) -> BuildItem:
    base_name, item_class = game.bases.get(raw.get("base") or "", (None, None))
    rarity = raw.get("rarity")
    unique_name = game.uniques.get(raw.get("unique") or "") or (raw.get("name") if rarity == "unique" else None)
    category = category_for(item_class)
    mods: list[BuildMod] = []
    sections = raw.get("mods") or {}
    for section in ("implicit", "enchant", "fractured", "explicit", "crafted"):
        for mod_id, values in (sections.get(section) or {}).items():
            kind = section if section in ("implicit", "enchant") else None
            mods.extend(
                mods_from_id(mod_id, data, game, category, values=values or None, kind=kind)
            )
    return BuildItem(
        name=unique_name or raw.get("name") or base_name or slot,
        item_class=item_class or "",
        category=category,
        unique_name=unique_name,
        mods=mods,
        slot=slot,
        base=base_name,
        rarity=rarity,
        item_level=_int(raw.get("ilvl")),
    )


def _maxroll_skills(skills: dict, game: GameData) -> list[Poe2BuildSkill]:
    steps = skills.get("steps") or []
    if not steps:
        return []
    step = steps[min(_int(skills.get("step")) or 0, len(steps) - 1)]
    out = []
    for setup in step.get("skills") or []:
        gems = [g for g in setup.get("gems") or [] if isinstance(g, dict) and g.get("id")]
        active = next((g for g in gems if "Support" not in g["id"]), None)
        if active is None:
            continue
        out.append(
            Poe2BuildSkill(
                name=game.gem_name(active["id"]),
                level=_int(active.get("level")),
                supports=[game.gem_name(g["id"]) for g in gems if g is not active],
                weapon_set=_int(setup.get("weaponSet")),
            )
        )
    return out


def _maxroll_passives(passives: dict) -> Optional[Poe2BuildPassives]:
    variants = passives.get("variants") or []
    if not variants:
        return None
    variant = variants[min(_int(passives.get("active")) or 0, len(variants) - 1)]
    main: list[int] = []
    sets: list[list[int]] = [[], []]
    for entry in variant.get("history") or []:
        if isinstance(entry, int):
            if entry not in main:
                main.append(entry)
        elif isinstance(entry, dict) and "remove" in entry:
            gone = set(_node_ids(entry["remove"]))
            main = [n for n in main if n not in gone]
            sets = [[n for n in s if n not in gone] for s in sets]
        elif isinstance(entry, dict) and _node_id(entry.get("id")) is not None:
            n = _node_id(entry["id"])
            which = _int(entry.get("set"))
            target = sets[which - 1] if which in (1, 2) else main
            if n not in target:
                target.append(n)
    return Poe2BuildPassives(
        allocated=main,
        priority=[Poe2PassiveNode(id=n) for n in main],
        weapon_sets=sets,
    )


# --- Path of Building ------------------------------------------------------------------

_POB_CODE = re.compile(r"^[A-Za-z0-9_\-+/=]{40,}$")
_BRACES = re.compile(r"^\{([^}]*)\}")
_ROLL = re.compile(r"\((-?\d+(?:\.\d+)?)-(-?\d+(?:\.\d+)?)\)")
_POB_KEYS = {
    "Unique ID", "Item Level", "Quality", "Sockets", "LevelReq", "Implicits", "Prefix", "Suffix",
    "Rune", "Radius", "Limited to", "Variant", "Selected Variant", "Has Alt Variant",
    "Has Alt Variant Two", "Selected Alt Variant", "Selected Alt Variant Two", "League", "Source",
    "Armour", "Evasion", "Energy Shield", "Ward", "Spirit", "Requires", "Catalyst", "CatalystQuality",
    "ArmourBasePercentile", "EvasionBasePercentile", "EnergyShieldBasePercentile", "Item Class",
    "Talisman Tier", "Cluster Jewel Skill", "Cluster Jewel Node Count",
}  # fmt: skip


def looks_like_pob_code(text: str) -> bool:
    return bool(_POB_CODE.match(text.strip()))


def decode_pob(code: str) -> ElementTree.Element:
    """A Path of Building export: URL-safe base64 of zlib-compressed XML."""
    raw = re.sub(r"\s+", "", code).replace("-", "+").replace("_", "/")
    try:
        packed = base64.b64decode(raw + "=" * (-len(raw) % 4))
        inflater = zlib.decompressobj()
        xml = inflater.decompress(packed, MAX_POB_XML)
        if inflater.unconsumed_tail:
            raise NotABuild("This Path of Building code is too large.")
        root = ElementTree.fromstring(xml)
    except NotABuild:
        raise
    except Exception as error:
        raise NotABuild("This is not a Path of Building code.") from error
    if root.find("Build") is None:
        raise NotABuild("This Path of Building code has no build in it.")
    return root


def encode_pob(xml: str) -> str:
    """The other way round; for tests and fixtures."""
    return base64.urlsafe_b64encode(zlib.compress(xml.encode("utf-8"))).decode("ascii")


def parse_pob(
    code: str, data: TradeData, game: GameData, url: str, title: str = "", stage: Optional[str] = None
) -> BuildProfile:
    root = decode_pob(code)
    build = root.find("Build")
    ascendancy = build.get("ascendClassName") or None
    if ascendancy == "None":
        ascendancy = None

    # Stages: the tree specs.
    tree = root.find("Tree")
    specs = tree.findall("Spec") if tree is not None else []
    stages = [(str(i + 1), s.get("title") or f"Tree {i + 1}") for i, s in enumerate(specs)]
    index = _pick(stages, stage, (_int(tree.get("activeSpec")) or 1) - 1) if stages else 0
    passives = None
    if specs:
        nodes = [n for n in (_int(x) for x in (specs[index].get("nodes") or "").split(",")) if n is not None]
        passives = Poe2BuildPassives(allocated=nodes, priority=[Poe2PassiveNode(id=n) for n in nodes])

    return BuildProfile(
        url=url,
        title=title or (build.get("className") and f"{ascendancy or build.get('className')} (Path of Building)")
        or "Path of Building",
        items=_ordered(_pob_items(root, data, game)),
        source=Poe2BuildSource.POB,
        class_name=build.get("className") or None,
        ascendancy=ascendancy,
        level=_int(build.get("level")),
        skills=_pob_skills(root, game),
        passives=passives,
        stages=[Poe2BuildStage(id=sid, name=name) for sid, name in stages] if len(stages) > 1 else [],
        stage=stages[index][0] if stages else None,
    )


def _pob_items(root: ElementTree.Element, data: TradeData, game: GameData) -> list[BuildItem]:
    items_el = root.find("Items")
    if items_el is None:
        return []
    texts = {el.get("id"): el.text or "" for el in items_el.findall("Item")}
    slots_parent = items_el
    active = items_el.get("activeItemSet")
    item_sets = items_el.findall("ItemSet")
    if item_sets:
        slots_parent = next((s for s in item_sets if s.get("id") == active), item_sets[0])
    out = []
    for slot_el in slots_parent.findall("Slot"):
        slot = POB_SLOTS.get(slot_el.get("name") or "")
        item_id = slot_el.get("itemId")
        if slot and item_id and item_id != "0" and item_id in texts:
            item = parse_pob_item(texts[item_id], slot, data, game)
            if item:
                out.append(item)
    return out


def _resolve(line: str, roll: Optional[float]) -> str:
    """"+(40-59) to maximum Life" with {range:0.5} -> "+50 to maximum Life"."""

    def value(m: re.Match) -> str:
        a, b = float(m.group(1)), float(m.group(2))
        v = a + (roll if roll is not None else 0.0) * (b - a)
        if float(m.group(1)).is_integer() and float(m.group(2)).is_integer():
            return str(int(round(v)))
        return f"{v:g}"

    return _ROLL.sub(value, line)


def _find_base(names: list[str], game: GameData) -> Optional[str]:
    for n in names:
        if n in game.base_class_by_name:
            return n
    # Magic items: the base is inside the name ("Stalwart Ruby Ring of the Fox").
    best = None
    for n in names:
        for base in game.base_class_by_name:
            if base in n and (best is None or len(base) > len(best)):
                best = base
    return best


def parse_pob_item(text: str, slot: str, data: TradeData, game: GameData) -> Optional[BuildItem]:
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines or not lines[0].startswith("Rarity:"):
        return None
    rarity = lines[0].split(":", 1)[1].strip().lower()
    head: list[str] = []
    i = 1
    while i < len(lines) and len(head) < (2 if rarity in ("rare", "unique") else 1):
        head.append(lines[i])
        i += 1
    base = _find_base(list(reversed(head)), game)
    item_class = game.base_class_by_name.get(base or "")
    category = category_for(item_class)
    unique_name = head[0] if rarity == "unique" and head else None

    implicits = 0
    item_level = None
    requirements: list[str] = []
    affix_ids: list[tuple[str, str]] = []
    mod_lines: list[tuple[str, Optional[float], set[str]]] = []
    for line in lines[i:]:
        key, sep, rest = line.partition(":")
        if sep and key in _POB_KEYS:
            rest = rest.strip()
            if key == "Implicits":
                implicits = _int(rest) or 0
            elif key == "Item Level":
                item_level = _int(rest)
            elif key == "LevelReq":
                requirements.append(f"Level {rest}")
            elif key in ("Prefix", "Suffix"):
                mod_id = _BRACES.sub("", rest).strip()
                if mod_id and mod_id != "None":
                    affix_ids.append((mod_id, key.lower()))
            continue
        if line in ("Corrupted", "Mirrored", "Unidentified", "Sanctified"):
            continue
        tags: set[str] = set()
        roll: Optional[float] = None
        while True:
            m = _BRACES.match(line)
            if not m:
                break
            for tag in m.group(1).split(","):
                name, _, value = tag.partition(":")
                if name == "range":
                    try:
                        roll = float(value)
                    except ValueError:
                        pass
                else:
                    tags.add(name)
            line = line[m.end() :]
        mod_lines.append((line, roll, tags))

    # Prefix and suffix ids (newer exports) give the tiers.
    tiers: dict[str, tuple[str, Optional[str], str]] = {}
    for mod_id, kind in affix_ids:
        mod = game.mod(mod_id)
        if mod:
            for ml in mod.lines():
                tiers[template_and_values(ml.text)[0]] = (mod_id, mod.tier_label, kind)

    mods: list[BuildMod] = []
    for n, (line, roll, tags) in enumerate(mod_lines):
        flat = _resolve(line, roll)
        if n < implicits or "implicit" in tags:
            kind = "implicit"
        elif "enchant" in tags:
            kind = "enchant"
        elif "rune" in tags:
            kind = "rune"
        elif rarity == "unique":
            kind = "unique"
        else:
            kind = "explicit"
        mod_id, tier = None, None
        if kind == "explicit":
            known = tiers.get(template_and_values(_resolve(line, 0.0))[0])
            if known:
                mod_id, tier, kind = known
        affix = kind in AFFIX_KINDS
        stat_id, stat_text, values = match_line(
            flat, data, wants_local(category, flat), _STAT_GROUP.get(kind, "explicit"), affix=affix
        )
        ranges = [(float(a), float(b)) for a, b in _ROLL.findall(line)]
        low = sum(min(r) for r in ranges) / len(ranges) if ranges else (
            sum(values) / len(values) if values else None
        )
        high = sum(max(r) for r in ranges) / len(ranges) if ranges else None
        mods.append(
            BuildMod(
                display=flat,
                tier=tier,
                stat_id=stat_id,
                stat_text=stat_text,
                low=low,
                high=high,
                mod_id=mod_id,
                kind=kind,
            )
        )
    return BuildItem(
        name=unique_name or (head[0] if head else base or slot),
        item_class=item_class or "",
        category=category,
        unique_name=unique_name,
        mods=mods,
        slot=slot,
        base=base,
        rarity=rarity,
        item_level=item_level,
        requirements=requirements,
    )


def _pob_skills(root: ElementTree.Element, game: GameData) -> list[Poe2BuildSkill]:
    skills_el = root.find("Skills")
    if skills_el is None:
        return []
    parent = skills_el
    sets = skills_el.findall("SkillSet")
    if sets:
        active = skills_el.get("activeSkillSet")
        parent = next((s for s in sets if s.get("id") == active), sets[0])
    out = []
    for skill in parent.findall("Skill"):
        if skill.get("enabled") == "false":
            continue
        gems = []
        for gem in skill.findall("Gem"):
            gem_id = gem.get("gemId") or gem.get("skillId") or ""
            name = gem.get("nameSpec") or (game.gem_name(gem_id) if gem_id else "")
            if name:
                gems.append((name, "Support" in gem_id, _int(gem.get("level"))))
        active_gem = next((g for g in gems if not g[1]), None)
        if active_gem is None:
            continue
        out.append(
            Poe2BuildSkill(
                name=active_gem[0],
                level=active_gem[2],
                supports=[g[0] for g in gems if g is not active_gem],
            )
        )
    return out
