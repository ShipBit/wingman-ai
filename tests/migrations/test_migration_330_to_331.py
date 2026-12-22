"""3.3.1: the Computer's toggles become commands that name the state, game-action-only commands are added, and
OpenRouter's retired default is replaced. Run as a 3.2.17 config takes it: through 3.3.0, then 3.3.1."""

from types import SimpleNamespace

import pytest

from services.migrations.migration_330_to_331 import STATED, Migration330To331
from services.migrations.migration_331_to_332 import ASKED_ABOUT
from services.migrations.migration_3217_to_330 import Migration3217To330


class _Chain:
    """3.2.17 to 3.3.1, the way the migration chain runs a config."""

    def __init__(self, service):
        self.steps = [Migration3217To330(service), Migration330To331(service)]

    def __getattr__(self, name):
        def run(config):
            for step in self.steps:
                config = getattr(step, name)(config)
            return config

        return run

    def use_template(self, monkeypatch, template):
        for step in self.steps:
            monkeypatch.setattr(step, "shipped_template", template)


@pytest.fixture
def migration() -> _Chain:
    noop = lambda *_: None  # noqa: E731
    service = SimpleNamespace(
        config_manager=None, system_manager=None, templates_dir="", log=noop,
        log_highlight=noop, log_warning=noop, err=noop,
    )
    return _Chain(service)


@pytest.mark.parametrize("step", ["migrate_defaults", "migrate_wingman"])
@pytest.mark.parametrize(
    "before, after",
    [
        ("google/gemini-2.5-flash", "google/gemini-3.5-flash-lite"),
        ("google/gemini-2.5-flash-lite", "google/gemini-2.5-flash-lite"),
    ],
)
def test_only_the_model_openrouter_dropped_is_replaced(migration, step, before, after):
    migrated = getattr(migration, step)({"openrouter": {"conversation_model": before}})

    assert migrated["openrouter"]["conversation_model"] == after


def _computer() -> dict:
    import copy
    from pathlib import Path

    import yaml

    path = Path(__file__).parents[2] / "templates" / "configs" / "Star Citizen" / "Computer.template.yaml"
    return copy.deepcopy(yaml.safe_load(path.read_text(encoding="utf-8")))


def _as_3217(config: dict) -> dict:
    """The Computer as 3.2.17 shipped it: keys only, and one toggle where 3.3.0 has two commands that name the
    state. A command that is nothing but game actions came later."""
    toggle_of = {pair[0]: toggle for toggle, pair in STATED.items()}
    second = {pair[1] for pair in STATED.values()}
    commands = []
    for command in config["commands"]:
        for action in command["actions"]:
            action.pop("sc_action", None)
        if not all(command["actions"]) or command["name"] in second:
            continue
        if command["name"] in toggle_of:
            command = {"name": toggle_of[command["name"]], "actions": command["actions"]}
        commands.append(command)
    config["commands"] = commands
    return config


def _command(config: dict, name: str) -> dict:
    return next(c for c in config["commands"] if c["name"] == name)


def _names(config: dict) -> list[str]:
    return [c["name"] for c in config["commands"]]


@pytest.fixture
def computer(migration, monkeypatch):
    migration.use_template(monkeypatch, _computer)
    return migration


def test_an_untouched_computer_gets_every_shipped_command_and_step(computer):
    migrated = computer.migrate_wingman(_as_3217(_computer()))

    assert _command(migrated, "Headlights On")["actions"] == [
        {"sc_action": {"action_name": "v_lights_on"}, "keyboard": {"hotkey": "l"}}
    ]
    assert not set(STATED).intersection(_names(migrated))
    shipped = [c for c in _computer()["commands"] if c["name"] not in ASKED_ABOUT]  # Those came with 3.3.2.
    assert sorted(_names(migrated)) == sorted(c["name"] for c in shipped)
    for command in shipped:
        steps = [{k: v for k, v in a.items() if v is not None} for a in _command(migrated, command["name"])["actions"]]
        assert steps == command["actions"], command["name"]


def test_a_key_the_user_moved_goes_to_both_commands_that_replace_the_toggle(computer):
    config = _as_3217(_computer())
    _command(config, "Toggle Shields")["actions"][0]["keyboard"]["hotkey"] = "f9"

    migrated = computer.migrate_wingman(config)

    assert _command(migrated, "Shields On")["actions"] == [
        {"sc_action": {"action_name": "v_power_set_shields_on"}, "keyboard": {"hotkey": "f9"}}]
    assert _command(migrated, "Shields Off")["actions"] == [
        {"sc_action": {"action_name": "v_power_set_shields_off"}, "keyboard": {"hotkey": "f9"}}]
    # Where the toggle stood, so the list keeps its order.
    assert _names(migrated)[_names(migrated).index("Shields On") - 1] == "Thrusters Off"


def test_commands_the_user_changed_are_left_alone(computer):
    config = _as_3217(_computer())
    # A switch that now does more than one key, one with a spoken phrase, a renamed one and a sequence with a step
    # of its own.
    _command(config, "Toggle Weapons")["actions"].append({"keyboard": {"hotkey": "x"}})
    _command(config, "Toggle VToL")["instant_activation"] = ["VTOL"]
    _command(config, "Toggle Thrusters")["name"] = "Engines"
    _command(config, "Launch Sequence")["actions"].insert(0, {"wait": 1.0})

    migrated = computer.migrate_wingman(config)

    for name in ("Toggle Weapons", "Toggle VToL", "Engines", "Launch Sequence"):
        assert not any(a.get("sc_action") for a in _command(migrated, name)["actions"]), name
    assert not {"Weapons On", "VToL On", "Thrusters On"}.intersection(_names(migrated))


def test_a_state_the_user_already_made_a_command_for_keeps_its_key_and_the_toggle_stays(computer):
    """Players worked around the toggle with a command per state, each on a key of its own in the game."""
    config = _as_3217(_computer())
    config["commands"].append({"name": "Shields On", "actions": [{"keyboard": {"hotkey": "f1"}}]})

    migrated = computer.migrate_wingman(config)

    assert _command(migrated, "Shields On")["actions"] == [
        {"keyboard": {"hotkey": "f1"}, "sc_action": {"action_name": "v_power_set_shields_on"}}]
    assert "Toggle Shields" in _names(migrated) and "Shields Off" not in _names(migrated)


def test_a_sequence_gets_actions_only_on_the_steps_that_are_switches(computer):
    actions = _command(computer.migrate_wingman(_as_3217(_computer())), "Landing Sequence")["actions"]

    sent = [a["sc_action"]["action_name"] if a.get("sc_action") else None for a in actions]
    # The held `n` is autoland, another game action than the gear: it stays a key.
    assert sent == ["v_vtol_on", "v_deploy_landing_system", None, None, None, "v_power_set_thrusters_off",
                    "v_power_set_off"]
    assert actions[3]["keyboard"] == {"hotkey": "n", "hold": 5.0}


def test_a_wingman_that_is_no_shipped_one_is_not_touched(migration):
    config = {"commands": [{"name": "Toggle Headlights", "actions": [{"keyboard": {"hotkey": "l"}}]}]}

    assert migration.migrate_wingman(config)["commands"][0]["actions"] == [
        {"keyboard": {"hotkey": "l"}, "sc_action": None}
    ]
