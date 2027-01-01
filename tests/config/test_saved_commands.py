"""Saving a Wingman changes what the user changed in its commands, and nothing else.

Up to 3.3.5 a save without any change left `{name, confirm}` of the command that
clears the conversation, and that rest replaced the whole command on loading:
"Forget everything!" did nothing anymore.
"""

from os import path

import pytest

from api.interface import CommandConfig
from tests.support import read_yaml, write_yaml

RESET = "ResetConversationHistory"


class Saved:
    """A shipped Wingman, loaded and saved the way the app does it."""

    def __init__(self, manager):
        self.manager = manager
        self.dir = manager.find_default_config()
        self.wingman = manager.get_wingmen_configs(self.dir)[0]
        self.path = path.join(manager.config_dir, self.dir.directory, self.wingman.file)

    def load(self):
        return self.manager.load_wingman_config(self.dir, self.wingman)

    def save(self, config):
        assert self.manager.save_wingman_config(self.dir, self.wingman, config)

    def commands(self) -> dict:
        return {command.name: command.model_dump(mode="json") for command in self.load().commands}

    def entries(self) -> list:
        return [cmd for cmd in read_yaml(self.path).get("commands") or [] if cmd["name"] == RESET]

    def write_entry(self, entry: dict) -> None:
        raw = read_yaml(self.path)
        others = [cmd for cmd in raw.get("commands") or [] if cmd["name"] != RESET]
        write_yaml(self.path, {**raw, "commands": [*others, {"name": RESET, **entry}]})

    def update(self) -> None:
        """What every update does to the file (ConfigMigrationService)."""
        defaults = self.manager.read_default_config()
        write_yaml(self.path, self.manager.deep_diff(defaults, read_yaml(self.path)))


@pytest.fixture
def saved(boot_config_manager):
    return Saved(boot_config_manager())


def reset(config) -> CommandConfig:
    return next(command for command in config.commands if command.name == RESET)


def test_a_save_without_a_change_changes_no_command(saved):
    before = saved.commands()
    assert before[RESET]["instant_activation"] and before[RESET]["is_system_command"]

    for _ in range(2):
        saved.save(saved.load())
        assert saved.commands() == before
    assert saved.entries() == []


def test_saving_only_the_commands_changes_none_either(saved):
    before = saved.commands()

    saved.manager.save_wingman_commands(saved.dir, saved.wingman, saved.load().commands)

    assert saved.commands() == before
    assert saved.entries() == []


def test_a_change_is_kept_whole_and_survives_an_update(saved):
    config = saved.load()
    # A second answer next to the shipped one: only the new one used to be saved.
    responses = [*reset(config).responses, "All gone."]
    reset(config).responses = responses
    expected = {**saved.commands()[RESET], "responses": responses}

    saved.save(config)
    assert saved.commands()[RESET] == expected
    saved.update()
    assert saved.commands()[RESET] == expected


@pytest.mark.parametrize(
    "left",
    [
        {"confirm": False},  # saved once
        {"confirm": False, "is_system_command": False, "force_instant_activation": False},  # and again
    ],
)
def test_what_an_earlier_save_broke_is_whole_again(saved, left):
    before = saved.commands()
    saved.write_entry(left)

    assert saved.commands() == before
    saved.update()
    assert saved.commands() == before
    assert saved.entries() == []


def test_a_phrase_added_while_the_shipped_ones_were_gone_stays(saved):
    shipped = saved.commands()[RESET]
    saved.write_entry({"is_system_command": False, "instant_activation": ["Start anew"]})

    now = saved.commands()[RESET]

    assert now == {**shipped, "instant_activation": [*shipped["instant_activation"], "Start anew"]}
    saved.save(saved.load())
    assert saved.commands()[RESET] == now


def test_of_two_own_commands_with_one_name_the_last_counts(saved):
    raw = read_yaml(saved.path)
    twins = [{"name": "Twin", "responses": ["One."]}, {"name": "Twin", "instant_activation": ["two"]}]
    write_yaml(saved.path, {**raw, "commands": [*(raw.get("commands") or []), *twins]})

    twin = saved.commands()["Twin"]

    assert twin["instant_activation"] == ["two"] and twin["responses"] is None
