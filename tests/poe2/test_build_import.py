"""Build guides from structured sources: Mobalytics' page JSON, Maxroll
planners and Path of Building codes, into the profile the trade search uses.
Every fetch goes to a fake site."""

import asyncio
import json
import re

import httpx
import pytest

from api.enums import Poe2BuildSource
from api.interface import Poe2BuildRequest
from services.poe2 import build_import, build_sources, game_data
from services.poe2.build_import import FetchFailed, UnsupportedSource
from services.poe2.build_sources import NotABuild, encode_pob
from tests.poe2.conftest import fixture_text

LIFE = "pseudo.pseudo_total_life"
FLAT_PHYS = "explicit.stat_1940865751"
COLD_RES = "pseudo.pseudo_total_cold_resistance"


@pytest.fixture(scope="module")
def game():
    return game_data.bundled()


def pob_code() -> str:
    return encode_pob(fixture_text("pob-build.xml"))


def test_game_mods_become_item_lines(game):
    life = game.mod("IncreasedLife4")
    assert life.kind == "prefix" and life.tier_label.startswith("P")
    [line] = life.lines()
    assert line.display == "+(40-59) to maximum Life"
    assert line.text == "+40 to maximum Life"
    assert (line.low, line.high) == (40, 59)
    # The item's own rolls, and a stat counted in hundredths shown as the game does.
    [adds] = game.mod("LocalAddedPhysicalDamageTwoHand7").lines(
        {"local_minimum_added_physical_damage": 25, "local_maximum_added_physical_damage": 40}
    )
    assert adds.text == "Adds 25 to 40 Physical Damage"
    assert game.gem_name("prolonged-duration-ii") == "Prolonged Duration II"
    assert game.ascendancy("Warrior1") == ("Titan", "Warrior")


def test_mobalytics_build(data, game):
    build = json.loads(fixture_text("mobalytics-build.json"))
    profile = build_sources.parse_mobalytics(build, data, game, "https://mobalytics.gg/x", "Guide")
    assert profile.source == Poe2BuildSource.MOBALYTICS
    assert (profile.class_name, profile.ascendancy, profile.level) == ("Duelist", "Master at Arms", 91)
    slots = [i.slot for i in profile.items]
    assert slots == ["weapon", "helmet", "ring1", "ring2", "flask1"]
    sword = profile.items[0]
    assert sword.category == "weapon.twosword" and sword.item_class == "Two Hand Swords"
    assert "Level 78" in sword.requirements and sword.item_level == 79
    assert sword.trade_query["query"]["stats"][0]["filters"]
    flat = next(m for m in sword.mods if m.stat_id == FLAT_PHYS)
    assert flat.mod_id == "LocalAddedPhysicalDamageTwoHand7" and flat.kind == "prefix"
    assert flat.tier.startswith("P") and flat.display.startswith("Adds (")
    # Both rings land in the ring slot's wanted stats, life first among the keys.
    key, _ = profile.key_and_rest("accessory.ring")
    assert LIFE in {m.stat_id for m in key}
    assert len(profile.items_for("accessory.ring")) == 2

    assert profile.skills[0].name and profile.skills[0].supports
    passives = profile.passives
    assert len(passives.allocated) == 10 and all(isinstance(n, int) for n in passives.allocated)
    assert passives.priority[0].name and passives.priority[0].id in passives.allocated
    assert passives.ascendancy[0].name
    assert len(passives.weapon_sets[0]) == 3 and passives.weapon_sets[1] == []

    with pytest.raises(NotABuild):
        build_sources.parse_mobalytics({"foo": 1}, data, game, "", "")


def test_maxroll_planner_and_stages(data, game):
    planner = json.loads(fixture_text("maxroll-planner.json"))
    profile = build_sources.parse_maxroll(planner, data, game, "https://maxroll.gg/poe2/planner/test0001")
    assert profile.source == Poe2BuildSource.MAXROLL
    assert [s.name for s in profile.stages] == ["Early Maps", "Endgame"]
    assert profile.stage == profile.stages[1].id  # the planner's own choice
    assert (profile.class_name, profile.ascendancy) == ("Warrior", "Titan")
    gloves = next(i for i in profile.items if i.slot == "gloves")
    assert gloves.category == "armour.gloves" and gloves.rarity == "rare"
    life = next(m for m in gloves.mods if m.stat_id == LIFE)
    # The item's own roll, not the tier's range.
    assert re.fullmatch(r"\+\d+ to maximum Life", life.display) and life.tier.startswith("P")
    shield = next(i for i in profile.items if i.slot == "offhand")
    assert shield.unique_name == "Redblade Banner" and shield.category == "armour.towershield"
    flask = next(i for i in profile.items if i.slot == "flask1" or i.category == "flask.mana")
    assert flask.unique_name == "Lavianga's Spirits"

    skills = profile.skills
    assert skills[0].name and all("Support" not in s for s in skills[0].supports)
    passives = profile.passives
    # The history in order; a later "remove" takes a node out again.
    assert len(passives.allocated) == 11
    assert [n.id for n in passives.priority] == passives.allocated
    assert passives.weapon_sets == [[38130], [30141]]

    early = build_sources.parse_maxroll(planner, data, game, "", stage="early maps")
    assert early.stage == profile.stages[0].id
    with pytest.raises(NotABuild):
        build_sources.parse_maxroll(planner, data, game, "", stage="Nope")


def test_path_of_building_code(data, game):
    profile = build_sources.parse_pob(pob_code(), data, game, "")
    assert profile.source == Poe2BuildSource.POB
    assert (profile.class_name, profile.ascendancy, profile.level) == ("Warrior", "Titan", 88)
    assert [s.name for s in profile.stages] == ["Leveling", "Endgame"]
    assert profile.stage == "2" and len(profile.passives.allocated) == 6
    assert [s.name for s in profile.skills] == ["Earthshatter"]
    assert profile.skills[0].supports == ["Heavy Swing"]

    gloves = next(i for i in profile.items if i.slot == "gloves")
    assert gloves.base == "Massive Mitts" and gloves.category == "armour.gloves"
    life = next(m for m in gloves.mods if m.stat_id == LIFE)
    assert life.display == "+150 to maximum Life"  # {range:0.5} of 140-159
    assert life.mod_id == "IncreasedLife9" and life.kind == "prefix" and life.tier
    cold = next(m for m in gloves.mods if m.stat_id == COLD_RES)
    assert cold.kind == "suffix"
    speed = next(m for m in gloves.mods if "Attack Speed" in m.display)
    assert speed.kind == "explicit" and speed.is_affix
    ring = next(i for i in profile.items if i.slot == "ring1")
    assert ring.mods[0].kind == "implicit" and not ring.mods[0].is_affix
    assert not any(i.slot == "ring2" for i in profile.items)
    shield = next(i for i in profile.items if i.slot == "offhand")
    assert shield.unique_name == "Redblade Banner" and shield.mods[0].kind == "unique"

    leveling = build_sources.parse_pob(pob_code(), data, game, "", stage="Leveling")
    assert len(leveling.passives.allocated) == 3
    with pytest.raises(NotABuild):
        build_sources.parse_pob("bm90IGEgYnVpbGQ" * 4, data, game, "")


def test_sources_are_recognised():
    planner = build_import.classify("https://maxroll.gg/poe2/planner/abc123#2")
    assert planner.fetch == "https://planners.maxroll.gg/profiles/poe2/abc123"
    guide = build_import.classify("https://maxroll.gg/poe2/build-guides/titan-guide")
    assert guide.kind == "maxroll_guide"
    assert build_import.classify("https://pobb.in/AbCdEf12").fetch == "https://pobb.in/AbCdEf12/raw"
    assert build_import.classify("pastebin.com/XyZ123ab").fetch == "https://pastebin.com/raw/XyZ123ab"
    assert build_import.classify(pob_code()).code
    for bad in ("https://mobalytics.gg/poe-2/builds/x", "hello", ""):
        with pytest.raises(UnsupportedSource) as error:
            build_import.classify(bad)
        assert "Maxroll" in str(error.value)
    text = "Get the PoB: https://pobb.in/AbCdEf12 or pastebin.com/raw/XyZ123ab, again pobb.in/AbCdEf12"
    assert build_import.pob_links(text) == ["https://pobb.in/AbCdEf12", "https://pastebin.com/XyZ123ab"]


class FakeGuides:
    """Maxroll, pobb.in and pastebin as an httpx.MockTransport."""

    def __init__(self):
        self.requests = []
        self.planner = fixture_text("maxroll-planner.json")

    def handle(self, request):
        self.requests.append(request)
        url = str(request.url)
        if url == "https://maxroll.gg/poe2/build-guides/titan-guide":
            return httpx.Response(200, text='<div data-poe2-profile="test0001"></div>')
        if url == "https://planners.maxroll.gg/profiles/poe2/test0001":
            return httpx.Response(200, text=self.planner)
        if url == "https://pobb.in/AbCdEf12/raw":
            return httpx.Response(200, text=pob_code())
        return httpx.Response(404, text="not found")


@pytest.fixture
def guides(service):
    fake = FakeGuides()
    service._http_transport = httpx.MockTransport(fake.handle)
    return fake


def test_import_maxroll_guide_and_switch_stage(service, guides):
    profile = asyncio.run(service.import_build("https://maxroll.gg/poe2/build-guides/titan-guide"))
    assert profile.source == Poe2BuildSource.MAXROLL and profile.stage == profile.stages[1].id
    assert all("WingmanAI/" in r.headers["user-agent"] for r in guides.requests)
    assert service.build().title == "Test Titan Build"

    fetched = len(guides.requests)
    early = asyncio.run(service.set_build_stage("Early Maps"))
    assert early.stage == profile.stages[0].id
    assert len(guides.requests) == fetched  # from the kept copy
    # Kept across a restart of Core.
    again = type(service).for_tests(service.storage.folder)
    assert again.build().stage == early.stage

    service.clear_build()
    with pytest.raises(Exception):
        asyncio.run(service.set_build_stage("Endgame"))


def test_import_errors(service, guides):
    with pytest.raises(FetchFailed):
        asyncio.run(service.import_build("https://maxroll.gg/poe2/planner/gone1"))
    with pytest.raises(UnsupportedSource):
        asyncio.run(service.import_build("https://www.icy-veins.com/poe2/some-guide"))


def test_page_text_with_a_pob_link_imports_the_link(service, guides):
    request = Poe2BuildRequest(
        url="https://www.icy-veins.com/poe2/titan", title="Titan guide", text="Export: https://pobb.in/AbCdEf12"
    )
    profile = asyncio.run(service.load_build(request))
    assert profile.source == Poe2BuildSource.POB
    assert profile.url == "https://www.icy-veins.com/poe2/titan" and profile.title == "Titan guide"


def test_page_json_beats_page_text(service):
    request = Poe2BuildRequest(
        url="https://mobalytics.gg/poe-2/profile/x",
        title="My char",
        text="",
        data=json.loads(fixture_text("mobalytics-build.json")),
    )
    profile = asyncio.run(service.load_build(request))
    assert profile.source == Poe2BuildSource.MOBALYTICS and profile.passives.allocated
    upgrade = asyncio.run(service.upgrade_search("accessory.ring"))
    assert LIFE in {f.stat_id for f in upgrade.stats}
