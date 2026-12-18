#!/usr/bin/env python3
"""Write services/poe2/data/game-data.json: the part of the RePoE PoE2 dump that
build imports need.

    python scripts/poe2_game_data.py <folder>

<folder> holds mods.json, base_items.json, item_classes.json, uniques.json,
characters.json and ascendancies.json from https://repoe-fork.github.io/poe2/ (download them yourself; this script
reads only local files). Only needed after a game patch; Core reads the JSON.

Output:
- "mods": game mod id -> [text, kind, tier, [[stat id, min, max], ...]]. kind is
  "p" prefix, "s" suffix, "u" unique, "i" implicit, "c" corrupted. tier is the
  in-game tier (1 = best) among the mods of the same family and item tags, 0
  when there is none. text keeps RePoE's ranges: "+(40-59) to maximum Life".
- "bases": metadata path -> [name, item class as the trade site writes it].
- "gems": metadata path -> name.
- "uniques": art id (Maxroll's "unique") -> unique name.
- "classes": character id ("StrFourb", the end of its metadata path) -> class name.
- "ascendancies": ascendancy id ("Warrior1") -> [name, class name].

The data is Grinding Gear Games'; RePoE is MIT licensed (docs/poe2.md).
"""

import json
import os
import sys
from collections import defaultdict

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO_ROOT, "services", "poe2", "data", "game-data.json")

MOD_DOMAINS = {"item", "flask", "misc", "desecrated"}
KINDS = {"prefix": "p", "suffix": "s", "unique": "u", "corrupted": "c"}
GEAR_CLASSES = {
    "Body Armour", "Helmet", "Gloves", "Boots", "TowerShield", "Buckler", "Focus", "Targe",
    "CrestShield", "Quiver", "One Hand Mace", "Two Hand Mace", "Warstaff", "Crossbow", "Spear",
    "Bow", "Two Hand Sword", "Talisman", "One Hand Sword", "Dagger", "TrapTool", "One Hand Axe",
    "Two Hand Axe", "Flail", "Wand", "Staff", "Sceptre", "Claw", "Ring", "Amulet", "Belt",
    "LifeFlask", "ManaFlask", "UtilityFlask", "Jewel", "Relic",
}  # fmt: skip
GEM_CLASSES = {"Active Skill Gem", "Support Skill Gem", "Meta Skill Gem"}


def load(folder: str, name: str):
    with open(os.path.join(folder, name), "r", encoding="utf-8") as f:
        return json.load(f)


def tiers(mods: dict) -> dict[str, int]:
    """In-game tier of every prefix and suffix: 1 for the highest level of its
    family (same type, kind and item tags), counting down."""
    families: dict[tuple, list[tuple[int, str]]] = defaultdict(list)
    for mod_id, m in mods.items():
        if m.get("generation_type") not in ("prefix", "suffix") or m.get("is_essence_only"):
            continue
        tags = tuple(sorted(w["tag"] for w in m.get("spawn_weights") or [] if w["weight"] > 0))
        families[(m.get("type"), m["generation_type"], tags)].append(
            (m.get("required_level") or 0, mod_id)
        )
    out: dict[str, int] = {}
    for members in families.values():
        for rank, (_, mod_id) in enumerate(sorted(members, reverse=True), start=1):
            out[mod_id] = rank
    return out


def main(folder: str) -> int:
    mods = {
        k: m
        for k, m in load(folder, "mods.json").items()
        if m.get("domain") in MOD_DOMAINS and m.get("text")
    }
    tier_of = tiers(mods)
    base_items = load(folder, "base_items.json")
    classes = load(folder, "item_classes.json")
    uniques = load(folder, "uniques.json")

    implicit_ids = {i for b in base_items.values() for i in b.get("implicits") or []}
    out_mods = {}
    for mod_id, m in sorted(mods.items()):
        kind = KINDS.get(m.get("generation_type"))
        if kind is None:
            if mod_id not in implicit_ids:
                continue
            kind = "i"
        stats = [[s["id"], s.get("min"), s.get("max")] for s in m.get("stats") or []]
        out_mods[mod_id] = [m["text"], kind, tier_of.get(mod_id, 0), stats]

    bases, gems = {}, {}
    for path, b in sorted(base_items.items()):
        if b.get("release_state") == "unreleased":
            continue
        item_class = b.get("item_class")
        if item_class in GEAR_CLASSES:
            name = (classes.get(item_class) or {}).get("name") or item_class
            bases[path] = [b["name"], name]
        elif item_class in GEM_CLASSES and b.get("name"):
            gems[path] = b["name"]

    out_uniques = {}
    for u in uniques.values():
        art = (u.get("visual_identity") or {}).get("id")
        if art and u.get("name"):
            out_uniques[art] = u["name"]

    classes_out = {}
    for c in load(folder, "characters.json"):
        classes_out[c["metadata_id"].rsplit("/", 1)[-1]] = c["name"]
    ascendancies = {}
    for asc_id, a in load(folder, "ascendancies.json").items():
        character = a.get("character")
        class_name = character[1] if isinstance(character, list) and len(character) > 1 else None
        if a.get("name"):
            ascendancies[asc_id] = [a["name"], class_name]
        if isinstance(character, list) and character and class_name:
            classes_out.setdefault(str(character[0]).rsplit("/", 1)[-1], class_name)

    data = {
        "_source": "RePoE fork, Path of Exile 2 (repoe-fork.github.io/poe2), MIT. Game data (c) Grinding Gear Games.",
        "mods": out_mods,
        "bases": bases,
        "gems": gems,
        "uniques": dict(sorted(out_uniques.items())),
        "classes": dict(sorted(classes_out.items())),
        "ascendancies": dict(sorted(ascendancies.items())),
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        f.write("\n")
    print(f"{OUT}: {len(out_mods)} mods, {len(bases)} bases, {len(gems)} gems, {len(out_uniques)} uniques")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
