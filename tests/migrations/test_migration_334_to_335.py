"""3.3.5: three of the Computer's commands get the game's action in front of the keys they always pressed."""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from services.migrations.migration_334_to_335 import GAME_ACTIONS, Migration334To335

TEMPLATE = Path(__file__).parents[2] / "templates" / "configs" / "Star Citizen" / "Computer.template.yaml"


def _computer() -> dict:
    return yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))


def _as_334() -> dict:
    """The Computer as 3.3.4 shipped it: these commands with keys only."""
    config = _computer()
    for name in GAME_ACTIONS:
        for action in _command(config, name)["actions"]:
            action.pop("sc_action", None)
    return config


def _command(config: dict, name: str) -> dict:
    return next(c for c in config["commands"] if c["name"] == name)


@pytest.fixture
def migration(monkeypatch) -> Migration334To335:
    noop = lambda *_: None  # noqa: E731
    step = Migration334To335(SimpleNamespace(
        config_manager=None, system_manager=None, templates_dir="", log=noop,
        log_highlight=noop, log_warning=noop, err=noop,
    ))
    monkeypatch.setattr(step, "shipped_template", _computer)
    return step


def test_an_untouched_computer_becomes_the_shipped_one(migration):
    assert migration.migrate_wingman(_as_334()) == _computer()


def test_what_the_user_changed_stays_as_it_is(migration):
    config = _as_334()
    _command(config, "Flight Ready")["actions"][2]["keyboard"]["hotkey"] = "f7"  # a key of their own
    _command(config, "Toggle Light Amplification")["actions"] = [{"keyboard": {"hotkey": "f8"}}]  # recorded anew
    _command(config, "Toggle Hardpoint Lock")["name"] = "Ports"
    before = deepcopy(config)

    assert migration.migrate_wingman(config) == before


def test_a_game_action_the_user_chose_and_a_removed_command_stay(migration):
    config = _as_334()
    _command(config, "Flight Ready")["actions"][0]["sc_action"] = {"action_name": "v_power_set_on"}
    config["commands"].remove(_command(config, "Toggle Hardpoint Lock"))

    migrated = migration.migrate_wingman(config)

    assert _command(migrated, "Flight Ready")["actions"][0]["sc_action"] == {"action_name": "v_power_set_on"}
    assert "Toggle Hardpoint Lock" not in [c["name"] for c in migrated["commands"]]


def test_a_wingman_that_is_not_ours_is_left_alone(migration, monkeypatch):
    monkeypatch.setattr(migration, "shipped_template", lambda: None)
    before = _as_334()
    assert migration.migrate_wingman(deepcopy(before)) == before
