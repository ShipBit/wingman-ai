"""Mod pools per slot, and build guides: their gear, the must-have mods per slot,
checking a copied item against them."""

from api.enums import Poe2Importance, Poe2SlotModKind
from services.poe2 import build_guide, item_parser
from services.poe2.search_spec import DEFENCE_ORDER
from services.poe2.slot_catalog import SlotCatalog
from tests.poe2.conftest import fixture_text
from tests.poe2.test_items import MISREAD_SWORD

ATTACK_SPEED = "explicit.stat_681332047"
PERCENT_PHYS = "explicit.stat_1509134228"
FLAT_PHYS = "explicit.stat_1940865751"


def test_slot_pools_follow_the_slot(data):
    catalog = SlotCatalog.bundled()
    gloves = catalog.mods("armour.gloves", None, data)
    assert any(m.stat.id == ATTACK_SPEED for m in gloves)
    assert not any(m.stat.id == ATTACK_SPEED for m in catalog.mods("armour.chest", None, data))
    # Totals first: life and resistances as pseudo stats.
    assert gloves[0].stat.id == "pseudo.pseudo_total_life"
    assert gloves[0].kind == Poe2SlotModKind.COMMON
    assert any(m.stat.id == "pseudo.pseudo_total_elemental_resistance" for m in gloves)
    # Pure armour gloves don't roll energy shield.
    ar_gloves = catalog.mods("armour.gloves", "ar", data)
    assert not any("Energy Shield" in m.text for m in ar_gloves)
    assert catalog.defences("armour.helmet") == list(DEFENCE_ORDER)
    # Weapons get the local physical damage stats.
    sword = catalog.mods("weapon.twosword", None, data)
    assert any(m.text == "#% increased Physical Damage" for m in sword)
    assert any(m.stat.text == "#% increased Attack Speed (Local)" for m in sword)
    assert not any(m.stat.id == ATTACK_SPEED for m in sword)
    assert len([m for m in gloves if m.kind != Poe2SlotModKind.COMMON]) > 25
    # Prefixes come before suffixes.
    kinds = [m.kind for m in gloves if m.kind != Poe2SlotModKind.COMMON]
    assert kinds == sorted(kinds, key=lambda k: k != Poe2SlotModKind.PREFIX)


def test_top_roll_and_unknown_slots(data):
    catalog = SlotCatalog.bundled()
    assert catalog.top("pseudo.pseudo_total_life", "armour.gloves", data) > 50
    assert catalog.mods("no.such.slot", None, data) == []
    assert catalog.defences("accessory.ring") == []


def test_build_guide_parsing(data):
    text = fixture_text("build-guide.txt")
    items = build_guide.parse(text, data)
    sword = next(i for i in items if i.category == "weapon.twosword")
    ids = {m.stat_id for m in sword.mods if m.stat_id}
    assert PERCENT_PHYS in ids
    assert FLAT_PHYS in ids
    assert any("Attack Speed" in (m.stat_text or "") for m in sword.mods)
    assert any(i.category == "armour.helmet" for i in items)
    assert len([i for i in items if i.category == "accessory.ring"]) == 2
    unmatched = [m.display for i in items for m in i.mods if m.is_affix and m.stat_id is None]
    assert len(unmatched) <= 3, unmatched

    stats = build_guide.parse_stats(text)
    assert any(s.startswith("Life:") for s in stats)
    assert any(s.startswith("Resistances:") and "75%" in s for s in stats)

    # A copied levelling sword with only % phys: the check shows flat phys missing.
    mine = item_parser.parse(MISREAD_SWORD, data)
    profile = build_guide.BuildProfile(url="", title="", items=items)
    wanted = profile.wanted_stats("weapon.twosword")
    check = {c.stat_id: c for c in build_guide.check(mine, wanted, "weapon.twosword")}
    assert check[PERCENT_PHYS].has is True
    assert check[FLAT_PHYS].has is False

    key, rest = profile.key_and_rest("weapon.twosword")
    key_ids = {m.stat_id for m in key}
    assert {PERCENT_PHYS, FLAT_PHYS} <= key_ids, [m.name for m in key]
    assert any("Attack Speed" in m.name for m in key)
    assert not any("Strength" in m.name for m in key)

    spec = build_guide.upgrade_spec(profile.items_for("weapon.twosword"), key, rest, "available")
    assert spec.category == "weapon.twosword"
    assert spec.min_matching is None
    assert all(s.min is None for s in spec.stats)
    assert len([s for s in spec.stats if s.importance == Poe2Importance.HIGH]) == len(key)
    assert spec.sort_by == "dps"
    assert "must have" in profile.summary_for_ai()


def test_must_have_switch_covers_both_rings(data):
    items = build_guide.parse(fixture_text("build-guide.txt"), data)
    profile = build_guide.BuildProfile(url="u", title="t", items=items)
    rings = profile.items_for("accessory.ring")
    mod = next(m for m in rings[0].mods if m.stat_id)
    twins = [m for r in rings for m in r.mods if m.stat_id == mod.stat_id]
    assert profile.set_key(rings[0].id, mod.id, True)
    assert all(m.key is True for m in twins)


def test_build_profile_round_trip(data):
    items = build_guide.parse(fixture_text("build-guide.txt"), data)
    profile = build_guide.BuildProfile(url="u", title="t", items=items, stats=["Life: 1"])
    api = profile.to_api()
    back = build_guide.BuildProfile.from_api(api.model_validate_json(api.model_dump_json()))
    assert back.to_api() == api


def test_tier_suffix_and_roll_range(data):
    mod = build_guide.mod_from_line("(40-49)% increased Physical DamageP1", data, True)
    assert mod.tier == "P1"
    assert mod.low == 40
    assert mod.display == "(40-49)% increased Physical Damage"
    assert mod.stat_id
    implicit = build_guide.mod_from_line("+10% to Cold Resistance", data, False)
    assert implicit.tier is None and not implicit.is_affix
