"""The Stream Deck follows what the player is doing, silently, and never presses a key."""

import asyncio
import copy
import json
from types import SimpleNamespace

import pytest
import yaml

import skills.stream_deck_pages.main as module
from api.interface import SkillConfig
from services.sc_telemetry.situation import MODES, SITUATIONS
from skills.stream_deck_pages.main import OPERATOR_MODES, StreamDeckPages, find_page, wanted_pages
from tests.support import template


def player(mode, situation=None, life=None):
    return {"mode": mode, "situation": situation, "life": life}


STATES = [
    (player(mode, situation), operator_mode)
    for mode in MODES
    for situation in (None, *SITUATIONS[mode])
    for operator_mode in ("", *OPERATOR_MODES)
]
"""Everything Core can say about a player who is alive."""


@pytest.mark.parametrize(
    "now, operator_mode, pages",
    [
        (player("ship"), "flight", ("ship",)),
        (player("ship", "combat"), "combat", ("combat", "ship")),
        (player("ship", "landing"), "flight", ("landing", "ship")),
        (player("ship"), "mining", ("mining", "ship")),
        (player("ship", "combat"), "mining", ("combat", "mining", "ship")),
        (player("turret"), "mining", ("mining", "turret", "ship")),
        (player("ground_vehicle"), "", ("ground_vehicle",)),
        (player("on_foot", "combat"), "", ("on_foot_combat", "on_foot")),
        (player("on_foot", life="dead"), "", ()),
        (None, "", ()),
    ],
)
def test_the_page_follows_what_the_player_does(now, operator_mode, pages):
    assert wanted_pages(now, operator_mode) == pages


def page(name, visible=False, **kwargs):
    return {"id": name or "unnamed", "name": name, "is_visible": visible, "is_folder": False, "is_pinned": False, **kwargs}


def profile(name, *layers):
    return {"id": name, "name": name, "layers": list(layers)}


def test_the_profile_on_the_deck_comes_first_and_names_match_loosely():
    profiles = [profile("Old", page("Combat")), profile("Game", page("Start", True), page("combat "))]

    assert find_page(profiles, ["Combat"]) == ("Game", profiles[1]["layers"][1])


def test_the_next_best_name_counts_when_the_first_has_no_page():
    profiles = [profile("Game", page("Ship"))]

    assert find_page(profiles, ["Mining", "Ship"]) == ("Game", profiles[0]["layers"][0])
    assert find_page(profiles, ["Turret"]) is None


def test_a_profile_can_have_the_name_too_and_keeps_the_page_the_user_picked():
    pinned, first, second = page("", is_pinned=True), page("One"), page("Two")
    mining = profile("Mining", pinned, first, second)

    assert find_page([mining], ["Mining"]) == ("Mining", first)
    second["is_visible"] = True
    assert find_page([mining], ["Mining"]) == ("Mining", second)


def test_a_page_of_the_profile_on_the_deck_beats_a_better_one_of_another_game():
    here = profile("Star Citizen", page("Ship", True))
    other_game = profile("Elite", page("Combat"))
    assert find_page([other_game, here], ["Combat", "Ship"]) == ("Star Citizen", here["layers"][0])

    # Neither shows now: the profile that had the page last time is the one.
    here["layers"][0]["is_visible"] = False
    other_game["layers"].append(page("Ship"))
    assert find_page([other_game, here], ["Ship"], home="Star Citizen") == ("Star Citizen", here["layers"][0])

    # A profile of its own for a situation is meant for it.
    combat = profile("Combat", page("One"))
    assert find_page([here, combat], ["Combat", "Ship"]) == ("Combat", combat["layers"][0])


class Deck:
    """The Stream Deck app's MCP server with one device."""

    def __init__(self):
        self.running = True
        self.broken_device = False
        self.generations = 0
        self.calls = []
        self.profiles = [profile("Game", page("Ship", True), page("Combat"), page("Mining"))]

    async def call_server(self, server, tool, arguments):
        assert server == "stream_deck"
        if not self.running:
            return "Error: Elgato Stream Deck is not running on this computer."
        self.calls.append(tool)
        if tool == "generation_start":
            self.generations += 1
            return json.dumps({"generation_id": self.generations})
        if arguments["generation_id"] != self.generations:
            return "error: unknown_generation_id"
        if tool == "device_list":
            return json.dumps({"devices": [{"id": "deck"}] + [{"id": "broken"}] * self.broken_device})
        if arguments.get("device_id") == "broken":
            return "error: Device does not support profile management"
        if tool == "profile_list":
            return json.dumps({"profiles": [{"id": p["id"], "name": p["name"]} for p in self.profiles]})
        layers = self.profiles[0]["layers"]
        if tool == "profile_switch":
            for layer in layers:
                layer["is_visible"] = layer["id"] == arguments["layer_id"]
            return "{}"
        assert tool == "layer_list"
        return json.dumps({"layers": copy.deepcopy(layers)})

    def turn_to(self, name):
        for layer in self.profiles[0]["layers"]:
            layer["is_visible"] = layer["name"] == name

    @property
    def visible(self):
        return next(layer["name"] for layer in self.profiles[0]["layers"] if layer["is_visible"])


@pytest.fixture
def skill():
    deck = Deck()
    skill = StreamDeckPages(
        config=manifest(),
        settings=None,
        wingman=SimpleNamespace(
            sc_telemetry=SimpleNamespace(situation=lambda: skill.now),
            tools=SimpleNamespace(call_server=deck.call_server),
        ),
    )
    skill.log = SimpleNamespace(lines=[], info=lambda text, server_only=False: skill.log.lines.append((text, server_only)))
    skill.now, skill.deck = player("ship"), deck
    return skill


def manifest(**names):
    with open(module.__file__.replace("main.py", "default_config.yaml"), encoding="utf-8") as file:
        config = SkillConfig(**yaml.safe_load(file))
    for prop in config.custom_properties:
        prop.value = names.get(prop.id, prop.value)
    return config


def ticks(skill, count=2, operator_mode="flight"):
    async def run():
        for _ in range(count):
            await skill._on_state({"player": {"operator_mode": operator_mode}})

    asyncio.run(run())


def test_the_deck_switches_once_and_leaves_the_user_alone_after_that(skill):
    skill.now = player("ship", "combat")
    ticks(skill, 5)
    assert skill.deck.visible == "Combat"
    assert skill.deck.calls.count("profile_switch") == 1
    assert skill.log.lines == [("Page: Combat", False)]

    # The user turns to another page in the same fight.
    skill.deck.turn_to("Mining")
    ticks(skill, 5)
    assert skill.deck.visible == "Mining"

    skill.now = player("ship")
    ticks(skill)
    assert skill.deck.visible == "Ship"
    assert "action_execute" not in skill.deck.calls


def test_the_skill_names_the_server_it_works_through():
    """The client switches that server on with the skill."""
    config = manifest()
    servers = [server["name"] for server in template("mcp.template.yaml")["servers"]]

    assert config.requires_mcp == [module.SERVER]
    assert module.SERVER in servers
    # Every page the skill looks for has a setting for its name.
    settings = {prop.id for prop in config.custom_properties}
    assert settings == {page for state in STATES for page in wanted_pages(*state)}


def test_a_state_that_only_passes_by_switches_nothing(skill):
    ticks(skill)
    ticks(skill, 1, "mining")
    ticks(skill, 1, "flight")

    assert "profile_switch" not in skill.deck.calls


def test_an_empty_name_falls_back_to_the_ship(skill):
    asyncio.run(skill.update_config(manifest(landing="")))
    skill.deck.turn_to("Mining")
    skill.now = player("ship", "landing")
    ticks(skill)

    assert skill.deck.visible == "Ship"


def test_a_closed_app_is_tried_again_and_noted_once(skill, monkeypatch):
    monkeypatch.setattr(module, "RETRY_SECONDS", 0.0)
    skill.deck.running = False
    skill.now = player("ship", "combat")
    ticks(skill, 6)
    assert len(skill.log.lines) == 1 and all(server_only for _text, server_only in skill.log.lines)

    skill.deck.running = True
    ticks(skill)
    assert skill.deck.visible == "Combat"


def test_the_app_started_again_needs_no_second_try(skill):
    ticks(skill)
    skill.deck.generations = 7  # it does not know the id from before
    skill.now = player("ship", "combat")
    ticks(skill)

    assert skill.deck.visible == "Combat"
    assert skill.log.lines == [("Page: Combat", False)]


def test_a_device_that_fails_does_not_turn_the_others_back(skill, monkeypatch):
    monkeypatch.setattr(module, "RETRY_SECONDS", 0.0)
    skill.deck.broken_device = True
    skill.now = player("ship", "combat")
    ticks(skill)
    assert skill.deck.visible == "Combat"

    skill.deck.turn_to("Mining")
    ticks(skill, 5)
    ticks(skill, 1, "scanning")  # only scrolled past
    ticks(skill, 3)
    assert skill.deck.visible == "Mining"

    # The fight ends while the other device still fails.
    skill.now = player("ship")
    ticks(skill)
    assert skill.deck.visible == "Ship"


def test_a_name_changed_during_a_switch_counts(skill):
    call = skill.wingman.tools.call_server

    async def rename_meanwhile(server, tool, arguments):
        answer = await call(server, tool, arguments)
        if tool == "profile_switch":
            skill.wingman.tools.call_server = call
            await skill.update_config(manifest(combat="Mining"))
        return answer

    skill.wingman.tools.call_server = rename_meanwhile
    skill.now = player("ship", "combat")
    ticks(skill, 4)
    assert skill.deck.visible == "Mining"


def test_saving_the_wingman_leaves_the_page_and_a_new_name_shows_at_once(skill):
    skill.now = player("ship", "combat")
    ticks(skill)
    skill.deck.turn_to("Ship")

    asyncio.run(skill.update_config(manifest()))
    ticks(skill)
    assert skill.deck.visible == "Ship"

    asyncio.run(skill.update_config(manifest(combat="Mining")))
    ticks(skill)
    assert skill.deck.visible == "Mining"


def test_a_menu_keeps_the_page_and_a_new_session_looks_again(skill, monkeypatch):
    skill.now = player("ship", "combat")
    ticks(skill)
    skill.deck.turn_to("Mining")

    asyncio.run(skill._on_state(None))
    ticks(skill)
    assert skill.deck.visible == "Mining"

    monkeypatch.setattr(module, "NEW_SESSION_SECONDS", -1.0)
    asyncio.run(skill._on_state(None))
    ticks(skill)
    assert skill.deck.visible == "Combat"


@pytest.mark.parametrize("ended_by_core", [False, True])
def test_an_app_that_hangs_is_given_a_pause(skill, monkeypatch, ended_by_core):
    monkeypatch.setattr(module, "SWITCH_SECONDS", 60 if ended_by_core else 0.01)
    calls = []

    async def hang(*args):
        calls.append(args)
        await asyncio.sleep(60)

    skill.wingman.tools.call_server = hang
    skill.now = player("ship", "combat")

    async def run():
        for _ in range(5):
            try:
                await asyncio.wait_for(skill._on_state({}), 0.05 if ended_by_core else 5)
            except TimeoutError:
                pass

    asyncio.run(run())
    assert len(calls) == 1
