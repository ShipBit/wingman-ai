"""Search strings for the game's vendor and stash search field.

`highlights` stands in for the game: quoted groups are ANDed, `!` negates a
group, each group is a case-insensitive regex tried line by line."""

import asyncio
import re

import pytest

from api.interface import Poe2Settings
from services.poe2 import game_data, vendor_regex
from services.poe2.vendor_regex import Corpus, Generator, Want, generalize, int_range, stat_targets
from tests.support import give_poe2_build


def run(coro):
    return asyncio.run(coro)


def highlights(query: str, item: str) -> bool:
    lines = [l for l in item.splitlines() if l.strip()]
    for negated, body in re.findall(r'"(!?)([^"]*)"', query):
        hit = any(re.search(body, line, re.I) for line in lines)
        if hit == bool(negated):
            return False
    return True


# A few mod lines as the game writes them (numbers vary).
FIXTURE_MODS = [
    "+(30-39) to maximum Life",
    "+(10-15) to maximum Mana",
    "(10-35)% increased Movement Speed",
    "(10-15)% increased Movement Speed while Sprinting",
    "Minions have (10-15)% increased Movement Speed",
    "+(6-45)% to Fire Resistance",
    "+(6-45)% to Cold Resistance",
    "+(3-15)% to all Elemental Resistances",
    "Minions have +(10-15)% to all Elemental Resistances",
    "(5-16)% increased Attack Speed",
    "(20-30)% increased Fire Damage",
    "+(5-30) to Strength",
    "+(5-15) to all Attributes",
]


@pytest.fixture(scope="module")
def small():
    lines = [generalize(m) for m in FIXTURE_MODS] + ["item class: boots", "item class: rings", "rarity: rare"]
    return Corpus(lines, {generalize(m): float(m.split("-")[1].split(")")[0]) for m in FIXTURE_MODS})


@pytest.fixture(scope="module")
def corpus():
    return Corpus.from_game_data(game_data.bundled())


def test_int_range_matches_exactly_the_numbers():
    for lo, hi in [(30, 99), (65, 99), (6, 99), (80, 999), (1, 9), (100, 999), (7, 7)]:
        pattern = re.compile(f"(?:{int_range(lo, hi)})")
        assert [n for n in range(0, 1000) if pattern.fullmatch(str(n))] == list(range(lo, hi + 1))
    assert int_range(30, 99) == "[3-9]\\d"


def test_pieces_are_unique_among_the_fixture_mods(small):
    for targets in (["#% to fire resistance"], ["# to maximum life"], ["#% increased attack speed"]):
        for piece in small.pieces(targets):
            matched = [l for l in small.lines if re.search(piece, l)]
            assert set(matched) == set(targets), (piece, matched)
    # Movement speed has no piece of its own ("Minions have …" ends alike):
    # only among the lines that start with a number.
    ms = ["#% increased movement speed"]
    assert small.pieces(ms) is None
    for piece in small.pieces(ms, lead=True):
        matched = [l for l in small.lines if l.startswith("#") and re.search(piece, l)]
        assert matched == ms
    # Several lines: the fewest pieces that cover them all and nothing else.
    fire = stat_targets(small, "pseudo.pseudo_total_fire_resistance", "")
    assert set(fire) == {"#% to fire resistance", "#% to all elemental resistances"}
    query = '"' + Generator(small).stat_fragment(Want("fire", fire)) + '"'
    items = {l: l.replace("#", "+12", 1).replace("#", "20") for l in small.lines}
    assert {l for l, text in items.items() if highlights(query, text)} == set(fire)


def test_movement_speed_with_a_minimum(corpus):
    want = Want("ms", stat_targets(corpus, "pseudo.pseudo_increased_movement_speed", ""), min=30)
    query = '"' + Generator(corpus).stat_fragment(want) + '"'
    assert highlights(query, "Item Class: Boots\n35% increased Movement Speed")
    assert highlights(query, "+30(30-35)% increased Movement Speed")  # the advanced display
    assert not highlights(query, "25% increased Movement Speed")
    assert not highlights(query, "35% increased Movement Speed while Sprinting")
    assert not highlights(query, "Minions have 35% increased Movement Speed")


def test_header_filters_and_any_or_all(corpus):
    gen = Generator(corpus)
    life = Want("life", stat_targets(corpus, "pseudo.pseudo_total_life", ""), min=60)
    fire = Want("fire", stat_targets(corpus, "pseudo.pseudo_total_fire_resistance", ""))
    wants = [
        vendor_regex.class_want("accessory.ring"),
        Want("rare", ["rarity: rare"], kind="rarity"),
        Want("ilvl", ["item level: #"], min=65, kind="item_level"),
        life,
        fire,
    ]
    any_of = gen.build(wants)
    every = gen.build(wants, mode="all")
    assert any_of.regex.count('"') == 2 * 4 and every.regex.count('"') == 2 * 5
    ring = "Item Class: Rings\nRarity: Rare\nRune Loop\nPrismatic Ring\nItem Level: 79\n+72 to maximum Life"
    assert highlights(any_of.regex, ring) and not highlights(every.regex, ring)
    assert highlights(every.regex, ring + "\n+12% to all Elemental Resistances")
    assert not highlights(any_of.regex, ring.replace("79", "52"))
    assert not highlights(any_of.regex, ring.replace("Rings", "Amulets"))
    assert not highlights(any_of.regex, ring.replace("+72", "+42"))
    assert [p.label for p in any_of.parts][-2:] == ["life", "fire"]
    # A maximum required level excludes the items above it.
    capped = gen.build([Want("lvl", corpus.find(lambda l: l.startswith("requires: level #")), min=40, kind="max_level"), fire])
    assert highlights(capped.regex, "Requires: Level 33\n+20% to Fire Resistance")
    assert not highlights(capped.regex, "Requires: Level 45, 63 Str\n+20% to Fire Resistance")


def test_the_limit_drops_minimums_then_stats(corpus):
    ids = [
        "pseudo.pseudo_total_life", "pseudo.pseudo_total_mana", "pseudo.pseudo_increased_movement_speed",
        "pseudo.pseudo_total_fire_resistance", "pseudo.pseudo_total_cold_resistance",
        "pseudo.pseudo_total_lightning_resistance", "pseudo.pseudo_total_chaos_resistance",
        "pseudo.pseudo_total_strength", "pseudo.pseudo_total_dexterity", "pseudo.pseudo_total_intelligence",
    ]  # fmt: skip
    wants = [Want(i, stat_targets(corpus, i, ""), min=20) for i in ids]
    result = Generator(corpus).build(wants, mode="all")
    assert len(result.regex) <= vendor_regex.LIMIT
    short = Generator(corpus).build(wants, mode="all", limit=120)
    assert len(short.regex) <= 120 and short.dropped and short.dropped[-1] == ids[-len(short.dropped)]


def test_service_builds_copies_and_the_watcher_skips_it(service, tmp_path):
    class Backend:
        count, text, reads = 1, "", 0

        def counter(self):
            return self.count

        def read(self):
            self.reads += 1
            return self.text

        def write(self, text):
            self.text, self.count = text, self.count + 1

    from services.poe2.clipboard_watcher import ClipboardWatcher

    backend = Backend()
    service.clipboard = ClipboardWatcher(lambda: True, lambda _: None, backend=backend)
    service.clipboard.poll_once()
    backend.reads = 0
    result = run(service.vendor_regex("boots 30 ms fire res life", copy=True))
    assert backend.text == result.regex and result.length == len(result.regex) <= result.limit == 250
    assert [p.label for p in result.parts][0] == "Boots"
    assert not service.clipboard.poll_once() and backend.reads == 0
    every = run(service.vendor_regex("each: gloves attack speed accuracy"))
    assert every.regex.count('"') == 2 * 3
    with pytest.raises(Exception, match="No build"):
        run(service.vendor_regex("what my build wants"))


def test_service_from_build(service):
    from services.poe2.build_guide import BuildItem, BuildMod, BuildProfile

    boots = BuildItem(
        name="Boots", item_class="Boots", category="armour.boots", unique_name=None,
        mods=[
            BuildMod(display="+30% increased Movement Speed", stat_id="explicit.stat_2250533757",
                     stat_text="#% increased Movement Speed", key=True, kind="prefix"),
            BuildMod(display="+40% to Fire Resistance", stat_id="explicit.stat_3372524247",
                     stat_text="+#% to Fire Resistance", key=False, kind="suffix"),
        ],
    )  # fmt: skip
    give_poe2_build(service, BuildProfile(url="", title="", items=[boots]))
    result = run(service.vendor_regex(from_build=True))
    assert [p.label for p in result.parts] == ["#% increased Movement Speed"]
    slot = run(service.vendor_regex(from_build=True, slot="boots"))
    assert slot.parts[0].label == "Boots"


def test_immersive_search_goes_to_the_vendor_view(service, trade_site):
    service.update_settings(Poe2Settings(immersive=True, listing_status="online"))
    run(service.search_text("ring life 80"))
    assert trade_site.searches[-1]["query"]["status"] == {"option": "securable"}
    sent = [type(c).__name__ for c in service.sent]
    assert "Poe2VendorCommand" in sent and "Poe2SearchResultsCommand" not in sent
    page = service.vendor()
    assert page.page == 0 and page.page_size == 5 and len(page.items) == 5 and page.has_next
    block = service.screen_context()
    assert "vendor view" in block and "listings 1-5 of 25" in block and len(block) <= 1000
    # Paging: words, then past the listings fetched so far.
    assert run(service.turn_vendor_page("show me more")).page == 1
    assert run(service.turn_vendor_page("next five")).page == 2
    assert run(service.turn_vendor_page("previous")).page == 1
    assert run(service.turn_vendor_page("back to the first ones")).page == 0
    assert run(service.turn_vendor_page("with cold res")) is None
    last = run(service.vendor_page(4))
    assert last.page == 4 and len(last.items) == 5 and not last.has_next
    assert run(service.vendor_page(9)).page == 4
    # A refine starts again at the first page.
    run(service.refine("cold res 20"))
    assert service.vendor().page == 0 and "Cold" in service.vendor().summary
    service.close_vendor()
    assert service.vendor() is None and type(service.sent[-1]).__name__ == "Poe2VendorCloseCommand"
    # Off: the overlay again, with the listing setting.
    service.set_immersive(False)
    run(service.search_text("ring life 80"))
    assert type(service.sent[-1]).__name__ == "Poe2SearchResultsCommand"
    assert trade_site.searches[-1]["query"]["status"] == {"option": "online"}


def test_vendor_and_regex_endpoints(service):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from services.poe2.api import create_router

    app = FastAPI()
    app.include_router(create_router(lambda: service))
    client = TestClient(app)
    assert client.get("/poe2/vendor").json() is None
    assert client.post("/poe2/vendor/page", json={"page": 0}).status_code == 404
    regex = client.post("/poe2/regex", json={"request": "boots 30 ms"}).json()
    assert regex["limit"] == 250 and regex["length"] == len(regex["regex"]) and regex["parts"]
    assert client.post("/poe2/regex", json={"from_build": True}).status_code == 404
    run(service.search_text("ring life 80"))
    page = client.post("/poe2/vendor/page", json={"page": 1}).json()
    assert page["page"] == 1 and len(page["items"]) == 5 and page["query_id"]
    assert client.get("/poe2/vendor").json()["page"] == 1
    assert client.delete("/poe2/vendor").status_code == 200
    assert client.get("/poe2/vendor").json() is None
