"""3.3.5: AI models that end in January 2027, and an ATC that does not claim to give clearances."""

from copy import deepcopy
from os import path
from unittest.mock import MagicMock

import pytest

from services.migrations.migration_334_to_335 import OLD_ATC_COMMANDS, OUR_ENDED_DEFAULTS, Migration334To335
from tests.support import REPO_ROOT, read_yaml, template

DEFAULT = template("defaults.yaml")["openai"]["conversation_model"]
OLD_ATC = path.join(REPO_ROOT, "tests", "fixtures", "atc_3_3_4.yaml")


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


ATC = ("Star Citizen", "ATC.yaml")


def test_an_unchanged_atc_only_passes_requests_on():
    shipped = template("Star Citizen/ATC.template.yaml")
    migrated = migrate(read_yaml(OLD_ATC), current=ATC)
    assert migrated["prompts"]["backstory"] == shipped["prompts"]["backstory"]
    told = {c["name"]: c["description"] for c in shipped["commands"]}
    for command in migrated["commands"]:
        assert command["description"] == told[command["name"]] != OLD_ATC_COMMANDS[command["name"]]


def test_what_the_user_wrote_for_atc_is_kept():
    own_story = read_yaml(OLD_ATC)
    own_story["prompts"]["backstory"] += "\nYou are called Bob."
    assert migrate(own_story, current=ATC) == own_story

    own_command = read_yaml(OLD_ATC)
    own_command["commands"][0]["description"] = "Mine"
    assert migrate(own_command, current=ATC)["commands"][0]["description"] == "Mine"
