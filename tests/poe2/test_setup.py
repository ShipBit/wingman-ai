"""The answer to "Do you play Path of Exile 2?" switches the PoE2 service with
clipboard and Client.txt and the PoE2 skill on the shipped Wingmen on or off;
the user's own Wingmen are left alone."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.enums import Poe2FeatureKind
from api.interface import ConfigDirInfo, Poe2Settings, WingmanConfigFileInfo
from services.poe2 import keybindings
from services.poe2 import setup as poe2_setup
from services.poe2.api import create_router
from services.poe2.setup import Poe2SetupService


@pytest.fixture
def configs(monkeypatch):
    """Core's config service in memory: Trader and Guide ship with Wingman,
    "Mine" is the user's."""
    monkeypatch.setattr(
        poe2_setup.ModuleManager,
        "read_available_skills",
        staticmethod(
            lambda: [
                SimpleNamespace(
                    name="PathOfExile2",
                    config=SimpleNamespace(display_name="Path of Exile 2 Trade", platforms=None),
                )
            ]
        ),
    )
    config_dir = ConfigDirInfo(
        name="Path of Exile 2", directory="Path of Exile 2", is_default=False, is_deleted=False
    )
    wingmen = {
        name: WingmanConfigFileInfo(name=name, file=f"{name}.yaml", is_deleted=False, avatar="")
        for name in ("Trader", "Guide", "Mine")
    }
    manager = MagicMock()
    manager.get_config_dir.side_effect = lambda name: config_dir if name == "Path of Exile 2" else None
    manager.get_wingmen_configs.return_value = list(wingmen.values())
    manager.can_restore_wingman_from_template.side_effect = (
        lambda config_dir, wingman_file: wingman_file.name != "Mine"
    )
    manager.mcp_config = SimpleNamespace(servers=[])
    files = {
        name: SimpleNamespace(discoverable_skills=["PathOfExile2", "Timer"], discoverable_mcps=[])
        for name in wingmen
    }
    manager.load_wingman_config.side_effect = lambda config_dir, wingman_file: deepcopy(files[wingman_file.name])
    writes = []

    def save_wingman_config(config_dir, wingman_file, wingman_config):
        writes.append(wingman_file.name)
        files[wingman_file.name] = wingman_config

    manager.save_wingman_config.side_effect = save_wingman_config
    reloads = []

    async def load_config(config_dir):
        reloads.append(config_dir.name)

    return SimpleNamespace(
        config_manager=manager,
        current_config_dir=config_dir,
        load_config=load_config,
        files=files,
        writes=writes,
        reloads=reloads,
    )


@pytest.fixture
def setup(service, configs, monkeypatch, tmp_path):
    service.start = lambda: None  # no clipboard or Client.txt watcher in tests
    service.focus.game_in_front = lambda: False  # no window list
    monkeypatch.setattr(keybindings, "candidate_paths", lambda: [tmp_path / keybindings.FILE_NAME])
    setup = Poe2SetupService(configs, service)
    setup.printr = MagicMock()
    return setup


def test_the_question_is_open_until_answered(setup):
    assert setup.get_setup().plays is None


def test_yes_switches_the_service_clipboard_client_log_and_the_skill_on(setup, service, configs):
    service.update_settings(Poe2Settings(clipboard=False, client_log=False, max_level=40))
    for name in configs.files:
        configs.files[name].discoverable_skills = ["Timer"]
    result = asyncio.run(setup.apply_answer(True))
    settings = service.settings
    assert settings.plays and settings.enabled and settings.clipboard and settings.client_log
    assert settings.max_level == 40  # the rest stays
    assert result.plays is True and result.settings.enabled
    assert configs.files["Trader"].discoverable_skills == ["Timer", "PathOfExile2"]
    assert configs.files["Guide"].discoverable_skills == ["Timer", "PathOfExile2"]
    assert sorted(configs.writes) == ["Guide", "Trader"]
    assert configs.reloads == ["Path of Exile 2"]


def test_no_switches_the_service_and_the_skill_off(setup, service, configs):
    asyncio.run(setup.apply_answer(True))
    asyncio.run(setup.apply_answer(False))
    settings = service.settings
    assert settings.plays is False and settings.enabled is False
    for name in ("Trader", "Guide"):
        assert configs.files[name].discoverable_skills == ["Timer"]


def test_the_users_own_wingmen_are_not_touched(setup, configs):
    asyncio.run(setup.apply_answer(False))
    assert "Mine" not in configs.writes
    assert configs.files["Mine"].discoverable_skills == ["PathOfExile2", "Timer"]
    assert [w.wingman_file.name for w in setup.get_setup().wingmen] == ["Trader", "Guide"]


def test_no_write_and_no_reload_when_nothing_changes(setup, configs):
    asyncio.run(setup.apply_answer(True))  # the templates have the skill already
    assert configs.writes == [] and configs.reloads == []


def test_a_wingman_that_fails_does_not_stop_the_others(setup, configs):
    def save_wingman_config(config_dir, wingman_file, wingman_config):
        if wingman_file.name == "Trader":
            raise OSError("disk full")
        configs.files[wingman_file.name] = wingman_config

    configs.config_manager.save_wingman_config.side_effect = save_wingman_config
    asyncio.run(setup.apply_answer(False))
    assert configs.files["Guide"].discoverable_skills == ["Timer"]
    assert configs.reloads == ["Path of Exile 2"]


def test_the_setup_lists_the_features_and_the_follow_ups(setup, service, tmp_path):
    result = setup.get_setup()
    trader = result.wingmen[0]
    assert [(f.kind, f.name, f.display_name, f.enabled, f.on_by_default) for f in trader.features] == [
        (Poe2FeatureKind.SKILL, "PathOfExile2", "Path of Exile 2 Trade", True, True)
    ]
    assert result.logged_in is False and result.keybindings_found is False
    assert "Grinding Gear Games" in result.disclaimer

    (tmp_path / keybindings.FILE_NAME).write_text("[GENERAL]\n")
    found = setup.get_setup()
    assert found.keybindings_found and found.keybindings_path == str(tmp_path / keybindings.FILE_NAME)
    assert found.keybindings_imported_at is None and found.keybindings_imported_count is None

    service.remember_keybindings_import("click", 3)
    imported = setup.get_setup()
    assert imported.keybindings_imported_at is not None
    assert imported.keybindings_imported_mode.value == "click" and imported.keybindings_imported_count == 3


def test_a_skill_that_is_not_installed_is_left_out(setup, monkeypatch):
    monkeypatch.setattr(poe2_setup.ModuleManager, "read_available_skills", staticmethod(lambda: []))
    assert setup.get_setup().wingmen[0].features == []


def test_api(setup, service, configs):
    app = FastAPI()
    app.include_router(create_router(lambda: service, lambda: configs))
    client = TestClient(app)
    assert client.get("/poe2/setup").json()["plays"] is None
    answered = client.post("/poe2/plays", params={"plays": False}).json()
    assert answered["plays"] is False and answered["settings"]["enabled"] is False
    assert answered["wingmen"][0]["features"][0]["enabled"] is False


def test_the_passive_coach_goes_on_the_guide_only(setup, configs, monkeypatch):
    monkeypatch.setattr(
        poe2_setup.ModuleManager,
        "read_available_skills",
        staticmethod(
            lambda: [
                SimpleNamespace(name=name, config=SimpleNamespace(display_name=name, platforms=None))
                for name in ("PathOfExile2", "PathOfExile2Coach")
            ]
        ),
    )
    for name in configs.files:
        configs.files[name].discoverable_skills = ["Timer"]
    asyncio.run(setup.apply_answer(True))
    assert configs.files["Trader"].discoverable_skills == ["Timer", "PathOfExile2"]
    assert configs.files["Guide"].discoverable_skills == ["Timer", "PathOfExile2", "PathOfExile2Coach"]
    asyncio.run(setup.apply_answer(False))
    assert configs.files["Guide"].discoverable_skills == ["Timer"]
