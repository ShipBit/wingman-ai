"""Star Citizen telemetry is released on every channel. The gate it had stays tested: where a feature is not
released, its code ships, but the stream never starts and the UI shows none of it."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from services import build_channel, features
from services.features import drop_unreleased_features
from services.module_manager import ModuleManager
from services.sc_telemetry.service import ScTelemetryService
from services.star_citizen import setup as sc_setup
from tests.support import REPO_ROOT

SC_EVENTS = Path(REPO_ROOT) / "skills" / "sc_game_events" / "default_config.yaml"


@pytest.fixture
def unreleased(monkeypatch):
    monkeypatch.setattr(build_channel, "CHANNEL", "production")
    monkeypatch.setattr(features, "RELEASED_ON", {features.SC_TELEMETRY: ("unstable",)})


@pytest.fixture
def released(monkeypatch):
    monkeypatch.setattr(build_channel, "CHANNEL", "unstable")


def _sc_events() -> dict:
    return yaml.safe_load(SC_EVENTS.read_text(encoding="utf-8"))


def _telemetry_groups(manifest: dict) -> set[str]:
    return {group["id"] for group in manifest["property_groups"] if group.get("feature") == features.SC_TELEMETRY}


@pytest.mark.parametrize("channel", ["production", "unstable", "internal"])
def test_every_channel_offers_telemetry(monkeypatch, channel):
    monkeypatch.setattr(build_channel, "CHANNEL", channel)
    assert features.released(features.SC_TELEMETRY)
    assert ScTelemetryService().status().released is True
    assert _telemetry_groups(drop_unreleased_features(_sc_events()))


def test_unreleased_telemetry_never_runs_even_when_switched_on(unreleased):
    settings = SimpleNamespace(
        sc_telemetry=SimpleNamespace(enabled=True),
        star_citizen=SimpleNamespace(plays=True),
    )
    assert sc_setup.telemetry_on(settings) is False


def test_unreleased_telemetry_says_so_in_its_status(unreleased):
    assert ScTelemetryService().status().released is False


def test_star_citizen_events_offers_no_telemetry_setting_while_unreleased(unreleased):
    manifest = _sc_events()
    telemetry_groups = _telemetry_groups(manifest)
    assert telemetry_groups

    offered = drop_unreleased_features(manifest)

    assert not {group["id"] for group in offered["property_groups"]} & telemetry_groups
    assert not [prop["id"] for prop in offered["custom_properties"] if prop.get("group") in telemetry_groups]
    assert any(prop["id"] == "react_mission" for prop in offered["custom_properties"])


def test_released_telemetry_keeps_every_setting(released):
    manifest = _sc_events()
    count = len(manifest["custom_properties"])

    offered = drop_unreleased_features(manifest)

    assert len(offered["custom_properties"]) == count
    assert _telemetry_groups(offered)


def test_star_citizen_events_describes_itself_without_telemetry_where_it_is_unreleased(unreleased):
    offered = drop_unreleased_features(_sc_events())

    assert "unreleased" not in offered
    for text in offered["description"].values():
        assert "telemetr" not in text.lower()


def test_star_citizen_events_names_ship_events_where_telemetry_is_released(released):
    offered = drop_unreleased_features(_sc_events())

    assert "unreleased" not in offered
    assert "shields" in offered["description"]["en"].lower()


@pytest.mark.parametrize("channel, offered", [("production", False), ("unstable", True)])
def test_a_skill_that_is_nothing_without_telemetry_is_only_offered_with_it(monkeypatch, channel, offered):
    monkeypatch.setattr(build_channel, "CHANNEL", channel)
    monkeypatch.setattr(features, "RELEASED_ON", {features.SC_TELEMETRY: ("unstable",)})

    skills = {skill.name for skill in ModuleManager.read_available_skills()}

    assert ("StreamDeckPages" in skills) is offered
    assert "ScGameEvents" in skills
