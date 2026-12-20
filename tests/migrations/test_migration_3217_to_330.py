"""3.3.0: Star Citizen telemetry on the official API is off until the player agrees in the client."""

from types import SimpleNamespace

import pytest

from services.migrations.migration_3217_to_330 import Migration3217To330


@pytest.fixture
def migration() -> Migration3217To330:
    noop = lambda *_: None  # noqa: E731
    service = SimpleNamespace(
        config_manager=None, system_manager=None, templates_dir="", log=noop,
        log_highlight=noop, log_warning=noop, err=noop,
    )
    return Migration3217To330(service)


@pytest.mark.parametrize("before", [{"enabled": True}, {"enabled": False}, None])
def test_telemetry_starts_off_so_everyone_is_asked_once(migration, before):
    old = {} if before is None else {"sc_telemetry": dict(before)}

    migrated = migration.migrate_settings(old)["sc_telemetry"]

    assert migrated == {"enabled": False, "port": 2942, "confirmation_seconds": 15, "actions": False}


def _computer() -> dict:
    import copy
    from pathlib import Path

    import yaml

    path = Path(__file__).parents[2] / "templates" / "configs" / "Star Citizen" / "Computer.template.yaml"
    return copy.deepcopy(yaml.safe_load(path.read_text(encoding="utf-8")))


def _without_game_actions(config: dict) -> dict:
    """The Computer as 3.2.17 shipped it: keys only. A command that is nothing but game actions came later."""
    for command in config["commands"]:
        for action in command["actions"]:
            action.pop("sc_action", None)
    config["commands"] = [c for c in config["commands"] if all(c["actions"])]
    return config


def _command(config: dict, name: str) -> dict:
    return next(c for c in config["commands"] if c["name"] == name)


@pytest.fixture
def computer(migration, monkeypatch):
    monkeypatch.setattr(migration, "shipped_template", _computer)
    return migration


def test_the_shipped_switches_get_the_game_action_next_to_their_key(computer):
    migrated = computer.migrate_wingman(_without_game_actions(_computer()))

    assert _command(migrated, "Toggle Headlights")["actions"] == [
        {"sc_action": {"action_name": "v_lights"}, "keyboard": {"hotkey": "l"}}
    ]
    # Exactly the steps the template has get an action, each the template's.
    for shipped in _computer()["commands"]:
        if not any(c["name"] == shipped["name"] for c in migrated["commands"]):
            continue
        assert [a.get("sc_action") for a in _command(migrated, shipped["name"])["actions"]] == [
            a.get("sc_action") for a in shipped["actions"]
        ], shipped["name"]


def test_a_key_the_user_moved_stays_and_gets_the_action(computer):
    config = _without_game_actions(_computer())
    _command(config, "Toggle Shields")["actions"][0]["keyboard"]["hotkey"] = "f9"

    actions = _command(computer.migrate_wingman(config), "Toggle Shields")["actions"]

    assert actions == [{"sc_action": {"action_name": "v_power_toggle_shields"}, "keyboard": {"hotkey": "f9"}}]


def test_commands_the_user_changed_are_left_alone(computer):
    config = _without_game_actions(_computer())
    # A switch that now does more than one key, a sequence with a step of its own, a renamed command.
    _command(config, "Toggle Weapons")["actions"].append({"keyboard": {"hotkey": "x"}})
    _command(config, "Launch Sequence")["actions"].insert(0, {"wait": 1.0})
    _command(config, "Toggle Thrusters")["name"] = "Engines"
    _command(config, "Toggle VToL")["actions"][0]["keyboard"]["hold"] = 1.0

    migrated = computer.migrate_wingman(config)

    for name in ("Toggle Weapons", "Launch Sequence", "Engines", "Toggle VToL"):
        assert not any(a.get("sc_action") for a in _command(migrated, name)["actions"]), name


def test_a_sequence_gets_actions_only_on_the_steps_that_are_switches(computer):
    actions = _command(computer.migrate_wingman(_without_game_actions(_computer())), "Landing Sequence")["actions"]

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
