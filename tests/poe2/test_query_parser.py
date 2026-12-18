"""The shorthand parser: what a player types becomes a trade search."""

import json

from services.poe2.search_spec import request_body


def test_data_loads(data):
    assert len(data.stats) > 5000
    assert any(i.type == "Sapphire Ring" for i in data.items)
    assert data.default_league.id == "Conquerors of Wraeclast"
    assert data.currency_image_url("divine")


def test_ring_life_res_price(parser):
    r = parser.parse("ring life 80 res 60 2 div")
    assert r.spec.category == "accessory.ring"
    assert [s.stat_id for s in r.spec.stats] == [
        "pseudo.pseudo_total_life",
        "pseudo.pseudo_total_elemental_resistance",
    ]
    assert [s.min for s in r.spec.stats] == [80, 60]
    assert r.spec.price.max == 2
    assert r.spec.price.currency == "divine"
    assert r.unrecognized == []


def test_number_before_stat(parser):
    r = parser.parse("boots 30 ms 50ex")
    assert r.spec.category == "armour.boots"
    assert r.spec.stats[0].stat_id == "pseudo.pseudo_increased_movement_speed"
    assert r.spec.stats[0].min == 30
    assert r.spec.price.max == 50
    assert r.spec.price.currency == "exalted"


def test_free_text_finds_stat(parser):
    r = parser.parse("wand spell damage 60")
    assert r.spec.category == "weapon.wand"
    assert "spell damage" in r.spec.stats[0].text.lower()
    assert r.spec.stats[0].min == 60


def test_fire_damage_is_not_fire_resistance(parser):
    stat = parser.parse("fire damage").spec.stats[0]
    assert "resistance" not in stat.stat_id
    assert "fire damage" in stat.text.lower()


def test_chaos_price_vs_chaos_res(parser):
    r = parser.parse("chaos res 20 belt 50 chaos")
    assert r.spec.stats[0].stat_id == "pseudo.pseudo_total_chaos_resistance"
    assert r.spec.stats[0].min == 20
    assert r.spec.price.currency == "chaos"
    assert r.spec.category == "accessory.belt"


def test_unique_by_name(data, parser):
    unique = next(i for i in data.items if i.is_unique and len(i.name.split(" ")) >= 2)
    r = parser.parse(unique.name.lower())
    assert r.spec.name == unique.name
    assert r.spec.type == unique.type


def test_base_type(parser):
    r = parser.parse("sapphire ring life")
    assert r.spec.type == "Sapphire Ring"
    assert r.spec.stats[0].stat_id == "pseudo.pseudo_total_life"


def test_merge_into_existing(parser):
    first = parser.parse("ring life 70").spec
    second = parser.parse("cold 30", base=first).spec
    assert second.category == "accessory.ring"
    assert len(second.stats) == 2
    assert second.stats[-1].min == 30
    assert len(first.stats) == 1  # the base is not changed


def test_shorthand_sentence(parser):
    r = parser.parse("2h sword ias double phys lvl52 sort by dps")
    assert r.spec.category == "weapon.twosword"
    texts = [s.text for s in r.spec.stats]
    assert len(texts) == 3, texts
    assert any("increased Attack Speed" in t for t in texts)
    assert any("increased Physical Damage" in t for t in texts)
    assert any(t.startswith("Adds") and "Physical Damage" in t for t in texts)
    level = next(p for p in r.spec.props if p.key == "lvl")
    assert level.max == 52 and level.min is None
    assert r.spec.sort_by == "dps"
    assert r.unrecognized == []
    assert request_body(r.spec)["sort"] == {"dps": "desc"}


def test_more_shorthand(parser):
    a = parser.parse("ammy i82 crit multi rarity").spec
    assert a.category == "accessory.amulet"
    assert next(p for p in a.props if p.key == "ilvl").min == 82
    assert len(a.stats) == 2, [s.text for s in a.stats]
    w = parser.parse("t15 waystone").spec
    assert w.category == "map.waystone"
    assert next(p for p in w.props if p.key == "map_tier").min == 15
    g = parser.parse("gloves crit ias ele res 60").spec
    assert not any(p.key == "crit" for p in g.props)
    assert any("Critical Hit Chance" in s.text for s in g.stats)
    assert any(
        s.stat_id == "pseudo.pseudo_total_elemental_resistance" and s.min == 60 for s in g.stats
    )


def test_gloves_attack_speed_is_global(parser):
    gloves = parser.parse("gloves ias").spec
    assert gloves.stats[0].stat_id == "explicit.stat_681332047", gloves.stats[0].text
    sword = parser.parse("2h sword ias").spec
    assert "Local" in sword.stats[0].text


def test_prop_filter(parser):
    r = parser.parse("amulet spirit 30 ilvl 80")
    assert {p.key for p in r.spec.props} == {"spirit", "ilvl"}
    assert next(p for p in r.spec.props if p.key == "spirit").min == 30
    assert next(p for p in r.spec.props if p.key == "ilvl").min == 80


def test_price_minimum_and_sort_cheapest(parser):
    r = parser.parse("belt life >3 div cheapest")
    assert r.spec.price.min == 3 and r.spec.price.max is None
    assert r.spec.sort_by is None


def test_unknown_words_are_reported(parser):
    r = parser.parse("ring qwzxv")
    assert r.unrecognized == ["qwzxv"]


def test_request_body(parser):
    spec = parser.parse("ring life 80 2 div").spec
    body = json.dumps(request_body(spec), sort_keys=True, separators=(",", ":"))
    assert '"category":{"option":"accessory.ring"}' in body
    assert '"id":"pseudo.pseudo_total_life"' in body
    assert '"price":{"max":2,"option":"divine"}' in body
    assert '"sort":{"price":"asc"}' in body
