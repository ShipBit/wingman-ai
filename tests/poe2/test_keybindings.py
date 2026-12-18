"""The game's key bindings for the PoE2 Wingmen's comfort commands, from a
preferences file of our own (fixtures/prefs); nothing of a real game install
is read."""

import asyncio
import os
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.enums import Poe2InputMode
from api.interface import CommandConfig, ConfigDirInfo, WingmanConfigFileInfo
from services.poe2 import keybindings
from services.poe2.api import create_router
from tests.poe2.conftest import FIXTURES, fixture_text
from tests.support import template

PREFS = os.path.join(FIXTURES, "prefs", keybindings.FILE_NAME)


def keys(bindings):
    return {b.command: b.hotkey for b in bindings}


def test_codes_become_wingman_hotkeys():
    assert keybindings.hotkey("85 2") == ("ctrl+u", None)
    assert keybindings.hotkey("85 6") == ("ctrl+alt+u", None)
    assert keybindings.hotkey("67 1") == ("shift+c", None)
    assert keybindings.hotkey("9") == ("tab", None)
    assert keybindings.hotkey("112") == ("f1", None)
    assert keybindings.hotkey("98") == ("num 2", None)
    assert keybindings.hotkey("0") == (None, None)
    assert keybindings.hotkey("4") == (None, "middle")


def test_wasd_mode_reads_its_own_section():
    mode, bindings = keybindings.parse(fixture_text(os.path.join("prefs", keybindings.FILE_NAME)))
    assert mode == Poe2InputMode.WASD
    found = keys(bindings)
    assert found["OpenMap"] == "z" and found["OpenInventory"] == "tab"
    assert found["OpenAtlasPassives"] == "ctrl+alt+u" and found["OpenPortal"] == "t"
    assert found["OpenWorld"] is None  # unbound
    assert "OpenChallenges" not in found  # not in the file: left alone
    social = next(b for b in bindings if b.command == "OpenSocial")
    assert social.hotkey is None and social.mouse_button == "middle"

    click_mode, click = keybindings.parse(
        fixture_text(os.path.join("prefs", keybindings.FILE_NAME)).replace("=wasd", "=")
    )
    assert click_mode == Poe2InputMode.CLICK
    assert keys(click)["OpenMap"] == "tab" and keys(click)["OpenPortal"] is None


def test_utf16_file_and_only_that_file(tmp_path):
    path = tmp_path / keybindings.FILE_NAME
    path.write_bytes(fixture_text(os.path.join("prefs", keybindings.FILE_NAME)).encode("utf-16"))
    result = keybindings.read(path)
    assert result.found and result.mode == Poe2InputMode.WASD
    other = tmp_path / "production_Config.ini"
    other.write_text("[GENERAL]\n")
    with pytest.raises(ValueError):
        keybindings.read(other)
    assert keybindings.find(str(path)) == path
    assert keybindings.find(str(tmp_path / "missing.ini")) is None


def guide_commands() -> list[CommandConfig]:
    return [CommandConfig(**c) for c in template("Path of Exile 2/Guide.template.yaml")["commands"]]


def test_commands_follow_the_game():
    _, bindings = keybindings.parse(fixture_text(os.path.join("prefs", keybindings.FILE_NAME)))
    commands, changed = keybindings.apply(guide_commands(), bindings)
    assert changed
    by_name = {c.name: c for c in commands}
    assert by_name["OpenMap"].actions[0].keyboard.hotkey == "z"
    assert by_name["OpenAtlasPassives"].actions[0].keyboard.hotkey == "ctrl+alt+u"
    assert "OpenWorld" not in by_name  # unbound in the game
    assert by_name["OpenPortal"].actions[0].keyboard.hotkey == "t"  # added, it is bound
    # Mouse-bound and unlisted commands keep their keys.
    original = {c.name: c for c in guide_commands()}
    for name in ("OpenSocial", "OpenChallenges"):
        assert by_name[name].actions == original[name].actions
    # Once applied, nothing changes any more.
    assert keybindings.apply(commands, bindings)[1] is False
    # Bound again later: the template's command comes back.
    world = next(b for b in bindings if b.command == "OpenWorld")
    rebound = [b.model_copy(update={"hotkey": "u"}) if b is world else b for b in bindings]
    back, changed = keybindings.apply(commands, rebound, guide_commands())
    assert changed and {c.name: c for c in back}["OpenWorld"].actions[0].keyboard.hotkey == "u"


class FakeConfigs:
    """Core's config service and manager in memory: the two shipped PoE2
    Wingmen and one the user made ("Mine", a copy of the Guide)."""

    def __init__(self, current: str = "Path of Exile 2"):
        self.config_dir = ConfigDirInfo(
            name="Path of Exile 2", directory="Path of Exile 2", is_default=False, is_deleted=False
        )
        self.files = {
            name: WingmanConfigFileInfo(name=name, file=f"{name}.yaml", is_deleted=False, avatar="")
            for name in ("Guide", "Trader", "Mine")
        }
        self.commands = {
            name: [CommandConfig(**c) for c in template(f"Path of Exile 2/{name}.template.yaml")["commands"]]
            for name in ("Guide", "Trader")
        }
        self.commands["Mine"] = deepcopy(self.commands["Guide"])
        self.saved = {}
        self.reloads = []
        self.templates_dir = os.path.join(os.path.dirname(FIXTURES), "no-templates")
        self.current_config_dir = SimpleNamespace(name=current)
        self.config_manager = self

    def get_config_dir(self, name):
        return self.config_dir if name == "Path of Exile 2" else None

    def get_wingmen_configs(self, config_dir):
        return list(self.files.values())

    def can_restore_wingman_from_template(self, config_dir, wingman_file):
        return wingman_file.name != "Mine"

    def load_wingman_config(self, config_dir, wingman_file):
        return SimpleNamespace(commands=deepcopy(self.commands[wingman_file.name]))

    def save_wingman_commands(self, config_dir, wingman_file, commands):
        self.saved[wingman_file.name] = commands
        self.commands[wingman_file.name] = commands

    async def load_config(self, config_dir):
        self.reloads.append(config_dir.name)


def test_import_rewrites_the_poe2_wingmen():
    configs = FakeConfigs()
    _, bindings = keybindings.parse(fixture_text(os.path.join("prefs", keybindings.FILE_NAME)))
    written = asyncio.run(keybindings.write_to_wingmen(configs, bindings))
    assert sorted(written.wingmen) == ["Guide", "Trader"]
    # Counted once across both Wingmen: new keys, the unbound OpenWorld
    # removed, OpenPortal added.
    assert {"OpenMap", "OpenWorld", "OpenPortal"} <= written.commands
    assert "GoToHideout" not in written.commands  # its key is the template's already
    trader = {c.name: c for c in configs.saved["Trader"]}
    assert trader["OpenInventory"].actions[0].keyboard.hotkey == "tab"
    assert trader["GoToHideout"].actions[0].keyboard.hotkey == "enter"
    assert "OpenPortal" in trader
    assert configs.reloads == ["Path of Exile 2"]
    assert keys(keybindings.current(configs))["OpenMap"] == "z"

    # The user's own Wingman keeps every command, also the unbound OpenWorld.
    assert "Mine" not in configs.saved
    assert "OpenWorld" in {c.name for c in configs.commands["Mine"]}

    other = FakeConfigs(current="Star Citizen")
    asyncio.run(keybindings.write_to_wingmen(other, bindings))
    assert other.saved and other.reloads == []

    # Nothing left to change: no Wingman written, no command counted.
    again = asyncio.run(keybindings.write_to_wingmen(configs, bindings))
    assert again.wingmen == [] and again.commands == set()


def test_api(service, tmp_path, monkeypatch):
    monkeypatch.setattr(keybindings, "candidate_paths", lambda: [tmp_path / keybindings.FILE_NAME])
    configs = FakeConfigs()
    app = FastAPI()
    app.include_router(create_router(lambda: service, lambda: configs))
    client = TestClient(app)

    never = client.get("/poe2/keybindings").json()
    assert never["imported_at"] is None and never["imported_mode"] is None and never["imported_count"] is None

    missing = client.post("/poe2/keybindings/import", json={"path": str(tmp_path / keybindings.FILE_NAME)})
    assert missing.json()["found"] is False and not configs.saved
    assert client.get("/poe2/keybindings").json()["imported_at"] is None  # no file, no import

    imported = client.post("/poe2/keybindings/import", json={"path": PREFS}).json()
    assert imported["found"] and imported["mode"] == "wasd" and imported["path"] == PREFS
    assert {b["command"]: b["hotkey"] for b in imported["bindings"]}["OpenMap"] == "z"
    assert configs.saved
    assert imported["imported_at"] > 0 and imported["imported_mode"] == "wasd"
    assert imported["imported_count"] == 8

    now = client.get("/poe2/keybindings").json()
    assert (now["imported_at"], now["imported_mode"], now["imported_count"]) == (
        imported["imported_at"],
        "wasd",
        imported["imported_count"],
    )
    assert now["found"] is False and now["mode"] is None
    assert {b["command"]: b["hotkey"] for b in now["bindings"]}["OpenMap"] == "z"
