"""3.3.5: AI models that end in January 2027, and Flight Ready through the game."""

from copy import deepcopy
from os import path
from unittest.mock import MagicMock

import pytest

from services.migrations.migration_334_to_335 import OUR_ENDED_DEFAULTS, Migration334To335
from tests.support import REPO_ROOT, read_yaml, template

DEFAULT = template("defaults.yaml")["openai"]["conversation_model"]


def migrate(config, step="migrate_wingman", current=None):
    service = MagicMock(current_wingman=current, templates_dir=path.join(REPO_ROOT, "templates"))
    service.config_manager.read_config = read_yaml
    return getattr(Migration334To335(service), step)(deepcopy(config))


def test_the_default_for_an_own_openai_key_is_a_model_that_lives():
    assert DEFAULT and DEFAULT not in OUR_ENDED_DEFAULTS
    migrated = migrate({"openai": {"conversation_model": "gpt-4.1-mini", "tts_voice": "nova"}}, "migrate_defaults")
    assert migrated["openai"] == {"conversation_model": DEFAULT, "tts_voice": "nova"}


@pytest.mark.parametrize("model", ["gpt-6-luna", "gpt-5.5", "", None])
def test_another_default_is_kept(model):
    config = {"openai": {"conversation_model": model}}
    assert migrate(config, "migrate_defaults") == config


def test_a_model_the_user_picked_with_an_own_key_is_kept():
    config = {
        "openai": {"conversation_model": "gpt-4o"},
        "openrouter": {"conversation_model": "openai/gpt-4.1-mini"},
        "local_llm": {"conversation_model": "gpt-4o"},
    }
    assert migrate(config) == config


@pytest.mark.parametrize("step", ["migrate_wingman", "migrate_defaults"])
@pytest.mark.parametrize("model", ["openai/gpt-4.1-mini", "alibaba/qwen4-35b-a3b", "google/gemma-4-26b-a4b-it"])
def test_a_model_that_left_the_subscription_becomes_the_plans_default(model, step):
    migrated = migrate({"wingman_pro": {"conversation_deployment": model, "tts_provider": "azure"}}, step)
    assert migrated == {"wingman_pro": {"conversation_deployment": "", "tts_provider": "azure"}}


@pytest.mark.parametrize("pro", [None, {}, {"conversation_deployment": ""}, {"conversation_deployment": "zai/glm-5.3-flash"}])
def test_any_other_choice_in_the_subscription_is_kept(pro):
    assert migrate({"wingman_pro": pro}) == {"wingman_pro": pro}


def test_what_a_shipped_wingman_says_and_does_stays():
    atc = template("Star Citizen/ATC.template.yaml")
    assert migrate(atc, current=("Star Citizen", "ATC.yaml")) == atc


COMPUTER = ("Star Citizen", "Computer.yaml")


def _flight_ready(config: dict) -> dict:
    return next(c for c in config["commands"] if c["name"] == "Flight Ready")


def _computer_as_334() -> dict:
    """The Computer as 3.3.4 shipped it: Flight Ready with keys only."""
    config = template("Star Citizen/Computer.template.yaml")
    for action in _flight_ready(config)["actions"]:
        action.pop("sc_action", None)
    return config


def test_an_untouched_flight_ready_goes_through_the_game():
    assert migrate(_computer_as_334(), current=COMPUTER) == template("Star Citizen/Computer.template.yaml")


def test_a_flight_ready_the_user_changed_stays():
    own_key, own_action, renamed = _computer_as_334(), _computer_as_334(), _computer_as_334()
    _flight_ready(own_key)["actions"][2]["keyboard"]["hotkey"] = "f7"
    _flight_ready(own_action)["actions"][0]["sc_action"] = {"action_name": "v_power_set_on"}
    _flight_ready(renamed)["name"] = "Power up"
    for config in (own_key, own_action, renamed):
        assert migrate(config, current=COMPUTER) == config


def test_flight_ready_of_a_wingman_that_is_not_ours_stays():
    config = _computer_as_334()
    assert migrate(config, current=("Star Citizen", "Bob.yaml")) == config
