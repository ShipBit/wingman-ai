"""Characters and their builds: migration from the single build, discovery
and switching from Client.txt, the API, what follows the active character
(league, level limit, build, coach) and switching by voice."""

import asyncio
import json
import os
import shutil
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.interface import Poe2BuildRequest, Poe2Settings
from services.poe2.api import create_router
from services.poe2.characters import choose
from services.poe2.client_log import ClientLogWatcher, scan_text
from services.poe2.service import Poe2Service
from services.poe2.storage import Storage
from services.poe2.tree_coach import NoGuide
from tests.poe2.conftest import FIXTURES, fixture_text
from tests.poe2.test_items import RARE_RING
from tests.poe2.test_tree_coach import MOBALYTICS_GUIDE, SMALL_TREE, _build
from tests.support import give_poe2_build

LEVEL = "2026/12/13 20:00:00 1 aa [INFO Client 4] : {} ({}) is now level {}"
LOGIN = "2026/12/13 19:00:00 1 aa [INFO Client 4] Async connecting to fra.login.pathofexile2.com:21267"


def _mobalytics(name="Test Duelist"):
    data = json.loads(fixture_text("mobalytics-build.json"))
    data["meta"]["name"] = name
    return data


@pytest.fixture
def client(service):
    app = FastAPI()
    app.include_router(create_router(lambda: service))
    return TestClient(app)


def _sent(service, command: str) -> list:
    return [c for c in service.sent if getattr(c, "command", None) == command]


def _watch(service, tmp_path) -> ClientLogWatcher:
    """Client.txt from the fixture, read once as on start."""
    log = tmp_path / "Client.txt"
    shutil.copy(os.path.join(FIXTURES, "client-characters.txt"), log)
    watcher = ClientLogWatcher(
        service._on_log_event, str(log), known=service.characters.is_known, on_scan=service._on_scan
    )
    watcher.path = log
    watcher._prime(log)
    service.client_log = watcher
    return watcher


# --- migration -------------------------------------------------------------------------


def _old_files(folder, tree: dict | None, build=True) -> Storage:
    storage = Storage(folder)
    if build:
        storage.save_build(_build(MOBALYTICS_GUIDE).to_api())
        storage.save_build_source({"kind": "pob", "payload": "code", "url": "", "title": ""})
    if tree is not None:
        storage.save_tree(tree)
    return storage


def test_the_single_build_and_tree_become_the_imported_character(tmp_path, data):
    folder = str(tmp_path / "poe2")
    tree = {"source": "mobalytics", "character_name": "Kessa", "class_name": "Warrior", "level": 20,
            "allocated": [2, 3], "confirmed": [3], "quest_points": 2}  # fmt: skip
    _old_files(folder, tree)
    service = Poe2Service.for_tests(folder)
    listed = service.characters.all()
    assert len(listed.characters) == 1
    kessa = listed.characters[0]
    assert (kessa.name, kessa.source.value, kessa.class_name, kessa.level) == ("Kessa", "import", "Warrior", 20)
    assert listed.active_character_id == kessa.id and kessa.active_build_id == kessa.builds[0].id
    assert kessa.builds[0].title == "Test guide" and kessa.builds[0].source_kind.value == "mobalytics"
    assert (kessa.tree.allocated, kessa.tree.confirmed, kessa.tree.quest_points) == ([2, 3], [3], 2)
    assert kessa.tree.imported_from == "mobalytics"
    assert service.build().title == "Test guide"
    assert service.characters.build_source(kessa.builds[0].id)["payload"] == "code"
    # The old files are kept as a backup, and migrating happens once.
    for name in ("build.json", "build-source.json", "tree.json"):
        assert not os.path.exists(os.path.join(folder, name))
        assert os.path.exists(os.path.join(folder, "pre-characters", name))
    assert Poe2Service.for_tests(folder).characters.all() == listed


def test_without_a_name_the_latest_log_character_of_the_guides_class(tmp_path):
    folder = str(tmp_path / "poe2")
    storage = _old_files(folder, None)
    # A Witch guide: Bramble (Infernalist), not Kessa (Mercenary) who played last.
    old = storage.build()
    storage.save_build(old.model_copy(update={"class_name": "Witch", "ascendancy": None}))
    log = tmp_path / "Client.txt"
    shutil.copy(os.path.join(FIXTURES, "client-characters.txt"), log)
    storage.save_settings(Poe2Settings(enabled=True, client_log=True, client_log_path=str(log)))
    character = Poe2Service.for_tests(folder).characters.all().characters[0]
    assert (character.name, character.source.value, character.level) == ("Bramble", "log", 31)
    assert (character.class_name, character.ascendancy) == ("Witch", "Infernalist")


def test_without_a_name_or_log_it_is_character_1(tmp_path):
    folder = str(tmp_path / "poe2")
    _old_files(folder, {"allocated": [2], "quest_points": 1})
    character = Poe2Service.for_tests(folder).characters.all().characters[0]
    assert (character.name, character.source.value, character.tree.allocated) == ("Character 1", "manual", [2])


def test_nothing_to_migrate_starts_empty(tmp_path):
    service = Poe2Service.for_tests(str(tmp_path / "poe2"))
    assert service.characters.all().characters == [] and service.status().active_character is None


# --- discovery and switching from Client.txt -----------------------------------------


def test_the_logs_characters_without_other_players():
    result = scan_text(fixture_text("client-characters.txt"))
    # Visitor joined the area, Leafy levelled after Kessa in her session,
    # Stranger was a session's first level-up until Kessa (known) showed up.
    assert {n: (e.character_class, e.level) for n, e in result.characters.items()} == {
        "Bramble": ("Infernalist", 31),
        "Kessa": ("Mercenary", 4),
    }
    assert result.current == "Kessa"


def test_discovery_adds_the_logs_characters_and_activates_the_last(service, tmp_path):
    _watch(service, tmp_path)
    listed = service.characters.all()
    by_name = {c.name: c for c in listed.characters}
    assert set(by_name) == {"Kessa", "Bramble"}
    assert by_name["Kessa"].level == 4 and by_name["Kessa"].class_name == "Mercenary"
    assert by_name["Kessa"].source.value == "log" and by_name["Kessa"].league == "Conquerors of Wraeclast"
    assert listed.active_character_id == by_name["Kessa"].id
    assert _sent(service, "poe2_characters_changed")
    assert service.status().active_character.name == "Kessa"


def test_a_deleted_character_is_not_added_again_by_the_first_read(service, tmp_path):
    _watch(service, tmp_path)
    bramble = service.characters.by_name("Bramble")
    service.delete_character(bramble.id)
    _watch(service, tmp_path)
    assert service.characters.by_name("Bramble") is None
    # Playing it again brings it back.
    service.client_log.feed(LOGIN)
    service.client_log.feed(LEVEL.format("Bramble", "Infernalist", 32))
    assert service.characters.by_name("Bramble").level == 32


def test_auto_switch_follows_the_log(service, tmp_path):
    watcher = _watch(service, tmp_path)
    service.sent.clear()
    # Logged in again: Bramble (known) levels up -> active, with the toast event.
    watcher.feed(LOGIN)
    watcher.feed(LEVEL.format("Bramble", "Infernalist", 32))
    assert service.characters.active().name == "Bramble"
    switched = _sent(service, "poe2_character_switched")
    assert [c.character.name for c in switched] == ["Bramble"]
    # A party member's level-up in the same session changes nothing.
    watcher.feed(LEVEL.format("Partymember", "Monk", 50))
    assert service.characters.active().name == "Bramble" and service.characters.by_name("Partymember") is None
    # A new character is the first to level after a login: added and active.
    watcher.feed(LOGIN)
    watcher.feed(LEVEL.format("Newbie", "Huntress", 2))
    assert service.characters.active().name == "Newbie"
    assert service.characters.active().source.value == "log"
    # A known character's death after a login is a switch too.
    watcher.feed(LOGIN)
    watcher.feed("2026/12/13 20:01:00 1 aa [INFO Client 4] : Kessa has been slain.")
    assert service.characters.active().name == "Kessa"


def test_without_auto_switch_new_characters_are_added_only(service, tmp_path):
    watcher = _watch(service, tmp_path)
    service.update_settings(Poe2Settings(auto_switch_character=False))
    watcher.feed(LOGIN)
    watcher.feed(LEVEL.format("Bramble", "Infernalist", 33))
    assert service.characters.active().name == "Kessa"
    assert service.characters.by_name("Bramble").level == 33
    assert not _sent(service, "poe2_character_switched")


# --- the API -----------------------------------------------------------------------------


def test_characters_over_the_api(client, service):
    assert client.get("/poe2/characters").json() == {"characters": [], "active_character_id": None}
    kessa = client.post("/poe2/characters", json={"name": "Kessa", "class_name": "Witchhunter"}).json()
    assert (kessa["class_name"], kessa["ascendancy"], kessa["source"]) == ("Mercenary", "Witchhunter", "manual")
    assert kessa["league"] == "Conquerors of Wraeclast" and kessa["tree"]["allocated"] == []
    bob = client.post("/poe2/characters", json={"name": "Bob", "league": "Standard"}).json()
    listed = client.get("/poe2/characters").json()
    assert [c["name"] for c in listed["characters"]] == ["Kessa", "Bob"]
    assert listed["active_character_id"] == kessa["id"]  # the first one

    changed = client.patch(f"/poe2/characters/{bob['id']}", json={"name": "Bobby", "archived": True}).json()
    assert changed["name"] == "Bobby" and changed["archived"] and changed["league"] == "Standard"
    assert client.patch(f"/poe2/characters/{bob['id']}", json={"name": "kessa"}).status_code == 422
    assert client.patch("/poe2/characters/nope", json={"name": "x"}).status_code == 404

    assert client.post(f"/poe2/characters/{bob['id']}/activate").json()["id"] == bob["id"]
    assert client.get("/poe2/status").json()["active_character"]["name"] == "Bobby"
    assert client.get("/poe2/status").json()["league"] == "Standard"
    client.delete(f"/poe2/characters/{bob['id']}")
    assert client.get("/poe2/characters").json()["active_character_id"] == kessa["id"]
    assert client.delete(f"/poe2/characters/{bob['id']}").status_code == 404
    events = _sent(service, "poe2_characters_changed")
    assert events and events[-1].active_character_id == kessa["id"]


def test_builds_of_a_character_over_the_api(client, service):
    kessa = client.post("/poe2/characters", json={"name": "Kessa"}).json()
    bob = client.post("/poe2/characters", json={"name": "Bob"}).json()
    page = {"url": "https://mobalytics.gg/poe-2/profile/x", "title": "Duelist guide", "text": "", "data": _mobalytics()}
    build = client.post(f"/poe2/characters/{bob['id']}/builds", json=page).json()
    assert build["source_kind"] == "mobalytics" and build["source_url"] == page["url"]
    assert build["profile"]["title"] == "Duelist guide" and build["title"] == "Duelist guide"
    # The same link again replaces it; another page is a second build.
    again = client.post(f"/poe2/characters/{bob['id']}/builds", json=page).json()
    assert again["id"] == build["id"]
    text = {"url": "https://example.org/guide", "title": "Text guide", "text": fixture_text("build-guide.txt")}
    second = client.post(f"/poe2/characters/{bob['id']}/builds", json=text).json()
    assert second["source_kind"] == "text"
    listed = {c["name"]: c for c in client.get("/poe2/characters").json()["characters"]}
    assert [b["id"] for b in listed["Bob"]["builds"]] == [build["id"], second["id"]]
    assert listed["Bob"]["active_build_id"] == second["id"]
    # Kessa is active and has no build: the compat endpoint says so.
    assert client.get("/poe2/build").json() is None

    client.post(f"/poe2/characters/{bob['id']}/builds/{build['id']}/activate")
    client.post(f"/poe2/characters/{bob['id']}/activate")
    assert client.get("/poe2/build").json()["title"] == "Duelist guide"
    assert client.get("/poe2/status").json()["active_character"]["build_title"] == "Duelist guide"
    # No stages kept for a page: 404.
    assert client.put(f"/poe2/characters/{bob['id']}/builds/{build['id']}/stage", json={"stage": "x"}).status_code == 404
    assert client.post(f"/poe2/characters/{bob['id']}/builds", json={}).status_code == 422
    assert client.post(f"/poe2/characters/{kessa['id']}/builds/{build['id']}/activate").status_code == 404

    client.delete(f"/poe2/characters/{bob['id']}/builds/{build['id']}")
    assert client.get("/poe2/build").json()["title"] == "Text guide"
    client.delete("/poe2/build")
    assert client.get("/poe2/build").json() is None


def test_a_build_from_a_link_with_stages(client, service):
    import httpx

    from tests.poe2.test_build_import import FakeGuides

    service._http_transport = httpx.MockTransport(FakeGuides().handle)
    kessa = client.post("/poe2/characters", json={"name": "Kessa"}).json()
    url = "https://maxroll.gg/poe2/build-guides/titan-guide"
    build = client.post(f"/poe2/characters/{kessa['id']}/builds", json={"source": url}).json()
    assert build["source_kind"] == "maxroll" and build["source_url"] == url and len(build["stages"]) > 1
    early = client.put(
        f"/poe2/characters/{kessa['id']}/builds/{build['id']}/stage", json={"stage": "Early Maps"}
    ).json()
    assert early["id"] == build["id"] and early["stage"] == build["stages"][0]["id"]
    assert early["profile"]["stage"] == early["stage"]
    assert client.get("/poe2/status").json()["active_character"]["stage"] == "Early Maps"
    # An Icy Veins page through its Path of Building link.
    page = {"url": "https://www.icy-veins.com/poe2/titan", "title": "Titan", "text": "PoB: https://pobb.in/AbCdEf12"}
    icy = client.post(f"/poe2/characters/{kessa['id']}/builds", json=page).json()
    assert icy["source_kind"] == "icyveins" and icy["profile"]["source"] == "pob"


def test_the_compat_build_endpoint_makes_a_character(client, service):
    page = {"url": "https://example.org/guide", "title": "Text guide", "text": fixture_text("build-guide.txt")}
    assert client.post("/poe2/build", json=page).json()["title"] == "Text guide"
    character = client.get("/poe2/characters").json()["characters"][0]
    assert character["name"] == "Character 1" and character["builds"][0]["title"] == "Text guide"


def test_a_mobalytics_character_import_merges_by_name(client, service):
    kessa = client.post("/poe2/characters", json={"name": "Kessa"}).json()
    duelist = client.post("/poe2/characters", json={"name": "Test Duelist"}).json()
    assert client.get("/poe2/characters").json()["active_character_id"] == kessa["id"]
    state = client.post("/poe2/tree/current", json={"data": _mobalytics()}).json()
    assert state["allocated"]
    listed = client.get("/poe2/characters").json()
    by_name = {c["name"]: c for c in listed["characters"]}
    assert listed["active_character_id"] == duelist["id"]
    assert by_name["Test Duelist"]["tree"]["imported_from"] == "mobalytics"
    assert by_name["Test Duelist"]["level"] == 91 and by_name["Test Duelist"]["ascendancy"] == "Master at Arms"
    assert by_name["Kessa"]["tree"]["allocated"] == []
    # An unknown name is a new character.
    client.post("/poe2/tree/current", json={"data": _mobalytics("Fresh One")})
    fresh = next(c for c in client.get("/poe2/characters").json()["characters"] if c["name"] == "Fresh One")
    assert fresh["source"] == "import"


def test_settings_overlay_layout_is_partial_and_setup_counts(client, service):
    settings = client.get("/poe2/status").json()["settings"]
    assert settings["overlay"] == {"screen": "auto", "side": "right", "width": "auto", "text_scale": 1.0,
                                   "dock_edge": False, "shortcut": "Alt+T"}  # fmt: skip
    assert settings["open_on_copy"] and settings["auto_switch_character"] and settings["level_follows_character"]
    client.put("/poe2/settings", json={"overlay": {"side": "left", "text_scale": 1.15}})
    overlay = client.put("/poe2/settings", json={"overlay": {"width": "wide"}}).json()["settings"]["overlay"]
    assert (overlay["side"], overlay["text_scale"], overlay["width"], overlay["shortcut"]) == ("left", 1.15, "wide", "Alt+T")
    assert client.put("/poe2/settings", json={"overlay": {"side": "up"}}).status_code == 422

    from services.poe2.setup import Poe2SetupService

    setup = Poe2SetupService(None, service).get_setup()
    assert (setup.characters, setup.builds) == (0, 0)
    kessa = service.create_character(SimpleNamespace(name="Kessa", class_name=None, league=None))
    give_poe2_build(service, _build(MOBALYTICS_GUIDE))
    service.update_character(kessa.id, SimpleNamespace(name=None, class_name=None, league=None, archived=False))
    setup = Poe2SetupService(None, service).get_setup()
    assert (setup.characters, setup.builds) == (1, 1)


# --- what follows the active character ----------------------------------------------------


def test_league_and_level_limit_follow_the_active_character(client, service, trade_site):
    spec = client.post("/poe2/parse", json={"text": "ring life 80"}).json()["spec"]
    client.post("/poe2/search", json={"spec": spec})
    assert "req" not in json.dumps(trade_site.searches[-1]["query"].get("filters", {}))  # no character: no limit
    kessa = service.create_character(SimpleNamespace(name="Kessa", class_name="Mercenary", league="Standard"))
    service.characters.seen("Kessa", "Mercenary", 34, None, activate=True)
    status = client.get("/poe2/status").json()
    assert status["league"] == "Standard" and status["max_level"] == 34
    found = client.post("/poe2/search", json={"spec": spec}).json()
    assert found["league"] == "Standard"
    searched = [r for r in trade_site.requests if r.url.path.startswith("/api/trade2/search/")]
    assert searched[-1].url.path.endswith("/Standard")
    assert "34" in json.dumps(trade_site.searches[-1]["query"]["filters"]["req_filters"])
    # The setting overrides; switched off, no limit.
    assert client.put("/poe2/settings", json={"max_level": 50}).json()["max_level"] == 50
    client.put("/poe2/settings", json={"max_level": None, "level_follows_character": False})
    assert client.get("/poe2/status").json()["max_level"] is None
    assert kessa.league == "Standard"


def test_build_checks_and_the_coach_use_the_active_pair(client, service, tmp_path):
    from services.poe2.passive_tree import PassiveTree

    tree = PassiveTree.from_data(SMALL_TREE)
    service.tree._tree = lambda: tree
    watcher = _watch(service, tmp_path)
    kessa = service.characters.by_name("Kessa")
    bramble = service.characters.by_name("Bramble")
    give_poe2_build(service, _build(MOBALYTICS_GUIDE))  # Kessa's
    service.tree.allocate([2, 3])
    assert service.tree.state().allocated == [2, 3]
    found = service.tree.next(1)
    assert found.guide_title == "Test guide"
    assert (found.points.level, found.points.character_name) == (4, "Kessa")
    # A party member's or Bramble's level-up isn't Kessa's level.
    watcher.feed(LEVEL.format("Partymember", "Warrior", 60))
    assert service.tree.next(1).points.level == 4

    service.activate_character(bramble.id)
    with pytest.raises(NoGuide):
        service.tree.next(1)
    assert service.tree.state().allocated == [] and service.build() is None
    item = asyncio.run(service.item(RARE_RING))
    assert item.build_check == []
    with pytest.raises(Exception):
        asyncio.run(service.vendor_regex(from_build=True))
    trees = _sent(service, "poe2_tree_changed")
    assert trees and trees[-1].state.allocated == []

    service.activate_character(kessa.id)
    assert service.tree.state().allocated == [2, 3] and service.build().title == "Test guide"


def test_open_on_copy(service):
    service.focus.may_read_clipboard = lambda: True
    service._on_clipboard(RARE_RING)
    assert len(_sent(service, "poe2_item_copied")) == 1
    service.update_settings(Poe2Settings(open_on_copy=False))
    service._on_clipboard(RARE_RING)
    assert len(_sent(service, "poe2_item_copied")) == 1 and service.last_item() is not None
    service.set_overlay_open(True)
    service._on_clipboard(RARE_RING)
    assert len(_sent(service, "poe2_item_copied")) == 2


# --- switching by voice -------------------------------------------------------------------


def _people(service):
    kessa = service.create_character(SimpleNamespace(name="Kessa", class_name="Witchhunter", league=None))
    service.create_character(SimpleNamespace(name="Kassandra", class_name="Mercenary", league=None))
    bramble = service.create_character(SimpleNamespace(name="Bramble", class_name="Infernalist", league=None))
    service.characters.activate(bramble.id)
    give_poe2_build(service, _build(MOBALYTICS_GUIDE))
    service.characters.activate(kessa.id)
    return service.characters.all()


def test_choose_by_name_class_and_build(service):
    listed = _people(service)
    ids = {c.name: c.id for c in listed.characters}
    assert choose(listed, "Kessa", None).character_id == ids["Kessa"]
    assert choose(listed, "my witch", None).character_id == ids["Bramble"]
    assert choose(listed, "the infernalist character", None).character_id == ids["Bramble"]
    assert choose(listed, "Brambel", None).character_id == ids["Bramble"]  # misheard
    both = choose(listed, "mercenary", None)
    assert both.question and "Kessa" in both.question and "Kassandra" in both.question
    assert "No character" in choose(listed, "Druid", None).error
    # A build only another character has switches both.
    picked = choose(listed, None, "test guide")
    assert (picked.character_id, picked.build_id) == (ids["Bramble"], listed.characters[2].builds[0].id)
    assert "has no build" in choose(listed, "Kessa", "endgame").error


def test_set_active_and_the_prompt_line(service):
    _people(service)
    line = service.character_line()
    assert line.startswith("Path of Exile 2 character: Kessa, Witchhunter") and "no build" in line
    answer = asyncio.run(service.set_active("my witch", None))
    assert answer.startswith("Path of Exile 2 character: Bramble, Infernalist") and "build: Test guide" in answer
    assert service.characters.active().name == "Bramble"
    assert asyncio.run(service.set_active("mercenary")).startswith("Which one:")
    assert service.characters.active().name == "Bramble"


def test_the_coach_skill_switches_and_the_trade_skill_prompt_has_the_line(service):
    from skills.path_of_exile_2.main import PathOfExile2
    from skills.path_of_exile_2_coach.main import PathOfExile2Coach
    from wingmen.facade import SkillPoe2

    _people(service)
    facade = SkillPoe2()
    facade_service = SkillPoe2._service
    SkillPoe2._service = staticmethod(lambda: service)
    try:
        coach = object.__new__(PathOfExile2Coach)
        coach.wingman = SimpleNamespace(poe2=facade)
        assert "Bramble" in asyncio.run(coach.set_active(character="Bramble"))
        assert facade.active_character.name == "Bramble"

        trade = object.__new__(PathOfExile2)
        trade.wingman = SimpleNamespace(poe2=facade)
        trade.log = SimpleNamespace(warning=lambda *a, **k: None)
        trade.get_tools_description = lambda: ""

        async def no_prompt():
            return None

        from skills.skill_base import Skill

        original = Skill.get_prompt
        Skill.get_prompt = lambda self: no_prompt()
        try:
            prompt = asyncio.run(trade.get_prompt())
        finally:
            Skill.get_prompt = original
        assert prompt.startswith("Path of Exile 2 character: Bramble")
    finally:
        SkillPoe2._service = facade_service
    for skill in (PathOfExile2Coach, PathOfExile2):
        tools = [n for n in dir(skill) if hasattr(getattr(skill, n), "_tool_definition")]
        assert 2 <= len(tools) <= 3
    assert "set_active" in dir(PathOfExile2Coach)


def test_status_and_build_follow_a_switch_from_the_compat_endpoints(service):
    asyncio.run(
        service.load_build(Poe2BuildRequest(url="https://example.org/b", title="B", text=fixture_text("build-guide.txt")))
    )
    first = service.characters.active()
    other = service.create_character(SimpleNamespace(name="Other", class_name=None, league=None))
    service.activate_character(other.id)
    assert service.build() is None and service.build_summary() is None
    service.activate_character(first.id)
    assert service.build().title == "B"
