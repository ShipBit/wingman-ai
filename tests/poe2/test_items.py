"""Items copied in game: parsing and the search for similar items."""

import json

import pytest

from services.poe2 import item_parser
from services.poe2.search_spec import request_body

RARE_RING = """Item Class: Rings
Rarity: Rare
Rune Loop
Prismatic Ring
--------
Requires: Level 45
--------
Item Level: 79
--------
+8% to all Elemental Resistances (implicit)
--------
+143 to Evasion Rating
+12 to Strength
8% increased Mana Regeneration Rate
+52 to maximum Life
+15% to Cold Resistance
"""

ADVANCED_RING = """Item Class: Rings
Rarity: Rare
Rune Loop
Prismatic Ring
--------
Requires: Level 45
--------
Item Level: 79
--------
{ Implicit Modifier — Elemental, Fire, Cold, Lightning, Resistance }
+8(7-10)% to all Elemental Resistances
--------
{ Prefix Modifier "Vaporous" (Tier: 3) — Defences }
+143(124-151) to Evasion Rating
{ Suffix Modifier "of the Wrestler" (Tier: 7) — Attribute }
+12(9-12) to Strength
{ Suffix Modifier "of the Penguin" (Tier: 7) — Elemental, Cold, Resistance }
+15(11-15)% to Cold Resistance
"""

# Says "Unique", but the trade site knows no such unique: a misread rare.
MISREAD_SWORD = """Item Class: Two Hand Swords
Rarity: Unique
Rift Razor
Arming Longsword
--------
Physical Damage: 30-55 (augmented)
Elemental Damage: 10-20 (augmented)
Critical Hit Chance: 5.00%
Attacks per Second: 1.20
--------
Requires: Level 45, 63 Str, 40 Dex
--------
Item Level: 52
--------
40% increased Physical Damage
Adds 10 to 20 Fire Damage
+12 to Strength
"""

GLOVES = """Item Class: Gloves
Rarity: Rare
Grim Grasp
Riveted Mitts
--------
Armour: 120
Energy Shield: 30
--------
Item Level: 70
--------
+40 to maximum Life
"""


def test_parse_rare_ring(data):
    item = item_parser.parse(RARE_RING, data)
    assert item.rarity == "Rare"
    assert item.name == "Rune Loop"
    assert item.base_type == "Prismatic Ring"
    assert item.item_level == 79
    assert item.required_level == 45
    assert item.category == "accessory.ring"
    assert len(item.mods) == 6, [m.line for m in item.mods]
    assert item.mods[0].group == "implicit"
    assert all(m.match for m in item.mods)


def test_windows_line_endings(data):
    item = item_parser.parse(RARE_RING.replace("\n", "\r\n"), data)
    assert len(item.mods) == 6


def test_advanced_copy(data):
    item = item_parser.parse(ADVANCED_RING, data)
    assert len(item.mods) == 4
    assert item.mods[0].group == "implicit"
    assert item.mods[0].match.values == (8,)
    assert item.mods[-1].match.values == (15,)


def test_not_an_item(data):
    assert item_parser.parse("hello world", data) is None
    assert not item_parser.looks_like_item("Rarity: Rare but no separator")


def test_similar_search(data):
    item = item_parser.parse(RARE_RING, data)
    spec = item_parser.similar_spec(item, data, status="available", tolerance=0.9)
    assert spec.category == "accessory.ring"
    assert spec.rarity == "nonunique"
    life = next(s for s in spec.stats if s.stat_id == "pseudo.pseudo_total_life")
    assert life.min == 46
    assert life.item_value == 52
    cold = next(s for s in spec.stats if s.stat_id == "pseudo.pseudo_total_cold_resistance")
    assert cold.item_value == 15
    assert any(s.stat_id == "pseudo.pseudo_total_strength" for s in spec.stats)


def test_unique_copy(data):
    unique = next(i for i in data.items if i.is_unique and i.category == "accessory")
    text = f"Item Class: Rings\nRarity: Unique\n{unique.name}\n{unique.type}\n--------\nItem Level: 80\n"
    item = item_parser.parse(text, data)
    spec = item_parser.similar_spec(item, data, status="available")
    assert spec.name == unique.name
    assert spec.type == unique.type
    assert spec.stats == []


def test_reduced_becomes_negative_increased(data):
    m = data.stat_index.match("10% reduced Movement Speed", "explicit", False)
    assert "increased Movement Speed" in m.stat.text
    assert m.values == (-10,)


def test_local_armour_stat(data):
    local = data.stat_index.match("+40 to Armour", "explicit", True)
    glob = data.stat_index.match("+40 to Armour", "explicit", False)
    assert local and glob
    if local.stat.id != glob.stat.id:
        assert "(Local)" in local.stat.text


def test_misread_unique_becomes_rare_with_weapon_filters(data):
    item = item_parser.parse(MISREAD_SWORD, data)
    assert item.rarity == "Rare"
    assert item.category == "weapon.twosword"
    assert item.required_level == 45
    assert item.physical_dps == pytest.approx(51, abs=0.01)
    assert item.elemental_dps == pytest.approx(18, abs=0.01)
    spec = item_parser.similar_spec(item, data, status="available")
    assert spec.name is None
    assert spec.category == "weapon.twosword"
    assert next(p for p in spec.props if p.key == "dps").min == 62
    assert not any(p.key == "lvl" for p in spec.props)
    assert spec.stats
    # The max level applies at request time unless the search has its own.
    body = json.dumps(request_body(spec, max_level=52), sort_keys=True, separators=(",", ":"))
    assert '"lvl":{"max":52}' in body


def test_armour_defence_type(data):
    item = item_parser.parse(GLOVES, data)
    assert item.defence == "ar_es"
    assert item_parser.parse(RARE_RING, data).defence is None


def test_to_api(data):
    api = item_parser.parse(ADVANCED_RING, data).to_api()
    assert api.base_type == "Prismatic Ring"
    assert api.mods[0].values == [8]
    assert api.mods[0].stat_id
