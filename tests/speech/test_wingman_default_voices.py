"""Shipped Wingmen follow the spoken language while they have a default voice."""

import asyncio
import os
from types import SimpleNamespace

import pytest
import yaml

from services.config_service import ConfigService
from services.wingman_default_voices import (
    AZURE_DEFAULTS_FILE,
    DEFAULTS_FILE,
    GERMAN_ELEVENLABS_VOICE,
    INWORLD_DEFAULTS_FILE,
    TEMPLATE_DEFAULTS_FILE,
    apply_default_voices,
    default_voice_for,
    forget_elevenlabs_voice,
    is_default_voice,
    load_default_voices,
    restore_tts_sections,
    restore_voice_defaults,
)
from tests.support import REPO_ROOT, FakeConfigManager, template


def setup(tmp_path, wingmen):
    app = tmp_path / "app"
    (app / os.path.dirname(DEFAULTS_FILE)).mkdir(parents=True)
    (app / DEFAULTS_FILE).write_text(
        "ATC\tlegacy\tazelma\nATC\tde\tde-julia\nATC\ten\tanna\nClippy\tlegacy\talba\nClippy\tde\tde-gaby\n",
        encoding="utf-8",
    )
    folder = tmp_path / "configs" / "Star Citizen"
    folder.mkdir(parents=True)
    for name, config in wingmen.items():
        (folder / f"{name}.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    return str(app), FakeConfigManager(tmp_path), folder


def voice(folder, name):
    return (yaml.safe_load((folder / f"{name}.yaml").read_text()).get("pocket_tts") or {}).get("voice")


def test_the_old_template_voice_moves_to_the_language(tmp_path):
    app, cm, folder = setup(tmp_path, {"ATC": {"name": "ATC", "pocket_tts": {"voice": "azelma", "speed": 1.0}}})
    assert apply_default_voices(cm, app, "de") == ["Star Citizen/ATC"]
    assert voice(folder, "ATC") == "de-julia"
    assert yaml.safe_load((folder / "ATC.yaml").read_text())["pocket_tts"]["speed"] == 1.0
    apply_default_voices(cm, app, "en")
    assert voice(folder, "ATC") == "anna"


def test_a_voice_the_user_picked_stays(tmp_path):
    app, cm, folder = setup(tmp_path, {"ATC": {"pocket_tts": {"voice": "eponine"}}})
    assert apply_default_voices(cm, app, "de") == []
    assert voice(folder, "ATC") == "eponine"


def test_no_voice_of_its_own_gets_one_and_unknown_languages_change_nothing(tmp_path):
    app, cm, folder = setup(tmp_path, {"Clippy": {"name": "Clippy"}, "Other": {"pocket_tts": {"voice": "alba"}}})
    assert apply_default_voices(cm, app, "fr") == []
    assert apply_default_voices(cm, app, "de") == ["Star Citizen/Clippy"]
    assert voice(folder, "Clippy") == "de-gaby"
    assert voice(folder, "Other") == "alba"


def test_another_languages_default_the_user_picked_stays(tmp_path):
    app, cm, folder = setup(tmp_path, {"ATC": {"pocket_tts": {"voice": "azelma"}}})
    apply_default_voices(cm, app, "en")
    assert voice(folder, "ATC") == "anna"
    # The user picks the German default while speaking English.
    config = yaml.safe_load((folder / "ATC.yaml").read_text())
    config["pocket_tts"]["voice"] = "de-julia"
    (folder / "ATC.yaml").write_text(yaml.safe_dump(config))
    assert apply_default_voices(cm, app, "en") == []
    assert apply_default_voices(cm, app, "de") == []
    assert voice(folder, "ATC") == "de-julia"


# ── Azure voices (subscription) ──

AZURE_TABLE = (
    "Computer\tlegacy\tjenny\nComputer\ten\tjenny\nComputer\tde\tkatja\nComputer\t*\tjenny\n"
    "ATC\tlegacy\tandrew\nATC\ten\tguy\nATC\tde\tconrad\nATC\t*\tandrew\n"
)


def setup_azure(tmp_path, wingmen):
    app, cm, folder = setup(tmp_path, wingmen)
    (tmp_path / "app" / os.path.dirname(AZURE_DEFAULTS_FILE)).mkdir(parents=True)
    (tmp_path / "app" / AZURE_DEFAULTS_FILE).write_text(AZURE_TABLE, encoding="utf-8")
    return app, cm, folder


def azure(folder, name):
    config = yaml.safe_load((folder / f"{name}.yaml").read_text())
    return ((config.get("wingman_pro") or {}).get("azure") or {}).get("voice")


def test_the_azure_voice_follows_the_language_like_the_pocket_voice(tmp_path):
    app, cm, folder = setup_azure(tmp_path, {
        "ATC": {"pocket_tts": {"voice": "azelma"}, "wingman_pro": {"azure": {"voice": "andrew", "output_streaming": True}}},
        "Computer": {"name": "Computer"},
    })
    assert apply_default_voices(cm, app, "de") == ["Star Citizen/ATC", "Star Citizen/Computer"]
    assert (azure(folder, "ATC"), voice(folder, "ATC")) == ("conrad", "de-julia")
    assert azure(folder, "Computer") == "katja"
    assert yaml.safe_load((folder / "ATC.yaml").read_text())["wingman_pro"]["azure"]["output_streaming"]
    apply_default_voices(cm, app, "en")
    assert (azure(folder, "ATC"), azure(folder, "Computer")) == ("guy", "jenny")


def test_an_azure_voice_the_user_picked_stays_while_the_pocket_voice_moves(tmp_path):
    app, cm, folder = setup_azure(tmp_path, {
        "ATC": {"pocket_tts": {"voice": "azelma"}, "wingman_pro": {"azure": {"voice": "katja"}}},
    })
    assert apply_default_voices(cm, app, "de") == ["Star Citizen/ATC"]
    assert (azure(folder, "ATC"), voice(folder, "ATC")) == ("katja", "de-julia")


# ── Inworld voices (subscription or own key) ──

INWORLD_TABLE = "ATC\tlegacy\tClive\nATC\ten\tEdward\nATC\tde\tMatthias\nATC\t*\tEdward\n"


def inworld(folder, name):
    return (yaml.safe_load((folder / f"{name}.yaml").read_text()).get("inworld") or {}).get("voice_id")


def test_the_inworld_voice_follows_the_language_and_a_picked_one_stays(tmp_path):
    app, cm, folder = setup(tmp_path, {
        "ATC": {"inworld": {"voice_id": "Clive", "temperature": 1.1}},
        "Clippy": {"inworld": {"voice_id": "Clive"}},
    })
    (tmp_path / "app" / os.path.dirname(INWORLD_DEFAULTS_FILE)).mkdir(parents=True)
    (tmp_path / "app" / INWORLD_DEFAULTS_FILE).write_text(
        INWORLD_TABLE + "Clippy\tlegacy\tAlex\nClippy\t*\tEdward\n", encoding="utf-8"
    )
    apply_default_voices(cm, app, "de")
    assert inworld(folder, "ATC") == "Matthias"
    assert yaml.safe_load((folder / "ATC.yaml").read_text())["inworld"]["temperature"] == 1.1
    # Clive is not Clippy's legacy voice: the user picked it.
    assert inworld(folder, "Clippy") == "Clive"
    apply_default_voices(cm, app, "en")
    assert inworld(folder, "ATC") == "Edward"
    apply_default_voices(cm, app, "it")
    assert inworld(folder, "ATC") == "Edward"


PLAN_VOICES = {
    # The voices each plan with locks includes (plan_voices in wingman-backend,
    # 2026-10-19): Free for Azure, Pro for Inworld.
    AZURE_DEFAULTS_FILE: {
        "zh-CN-XiaoyuMultilingualNeural", "en-US-LewisMultilingualNeural",
        "en-US-AndrewMultilingualNeural", "de-DE-ConradNeural", "fr-FR-HenriNeural",
        "es-ES-AlvaroNeural",
    },
    INWORLD_DEFAULTS_FILE: {
        "Deborah", "Sabine", "Hélène", "Mercedes",
        "Brian", "Edward", "Matthias", "Alain", "Alvaro",
    },
}
SHIPPED = (("Computer", "Star Citizen"), ("ATC", "Star Citizen"), ("Clippy", "General"))


@pytest.mark.parametrize("file, voice_path", [
    (AZURE_DEFAULTS_FILE, ("wingman_pro", "azure", "voice")),
    (INWORLD_DEFAULTS_FILE, ("inworld", "voice_id")),
])
def test_the_shipped_wingmen_speak_with_the_plan_voices(file, voice_path):
    """A default voice the plan locks would be swapped right away."""
    table = load_default_voices(REPO_ROOT, file)
    for name, _ in SHIPPED:
        for language, voice in table[name].items():
            if language != "legacy":
                assert voice in PLAN_VOICES[file], (name, language, voice)
    # The template's voice is the English one and one of the legacy voices,
    # so a new Wingman follows the language from its first start.
    for name, folder in SHIPPED:
        shipped = template(f"{folder}/{name}.template.yaml")
        for key in voice_path:
            shipped = shipped[key]
        assert default_voice_for(table, name, "en") == shipped
        assert is_default_voice(shipped, table[name])


def test_restoring_voices_keeps_everything_else():
    config = {
        "name": "ATC",
        "backstory": "mine",
        "features": {"tts_provider": "elevenlabs", "conversation_provider": "openai"},
        "wingman_pro": {"tts_provider": "inworld", "conversation_model": "x"},
        "openai": {"tts_voice": "nova", "conversation_model": "gpt"},
        "elevenlabs": {"voice": {"name": "Adam"}},
        "sound": {"effects": ["AI"]},
    }
    template_config = {
        "pocket_tts": {"voice": "en-barry"},
        "sound": {"effects": ["LOW_QUALITY_RADIO"]},
        "openai": {"tts_voice": "onyx"},
    }

    restored = restore_tts_sections(config, template_config)

    assert restored == {
        "name": "ATC",
        "backstory": "mine",
        "features": {"conversation_provider": "openai"},
        "wingman_pro": {"conversation_model": "x"},
        "openai": {"conversation_model": "gpt", "tts_voice": "onyx"},
        "pocket_tts": {"voice": "en-barry"},
        "sound": {"effects": ["LOW_QUALITY_RADIO"]},
    }


def test_a_restored_wingman_gets_the_voice_of_the_language(tmp_path):
    app, cm, folder = setup(tmp_path, {"ATC": {"name": "ATC", "pocket_tts": {"voice": "eponine"}}})
    shipped = tmp_path / "ATC.template.yaml"
    shipped.write_text(yaml.safe_dump({"pocket_tts": {"voice": "azelma"}}), encoding="utf-8")

    assert restore_voice_defaults(cm, app, str(folder / "ATC.yaml"), str(shipped), "de")
    assert voice(folder, "ATC") == "de-julia"


def test_a_wingman_of_its_own_inherits_the_default_voices_again(tmp_path):
    app, cm, folder = setup(tmp_path, {"Mine": {"name": "Mine", "pocket_tts": {"voice": "eponine"}}})

    assert restore_voice_defaults(cm, app, str(folder / "Mine.yaml"), None, "de")
    assert voice(folder, "Mine") is None


# ── ElevenLabs (own key) ──

HANNAH = GERMAN_ELEVENLABS_VOICE["id"]


def setup_elevenlabs(tmp_path, computer):
    app, cm, folder = setup(tmp_path, {"Computer": {"name": "Computer", **computer}})
    defaults = tmp_path / "app" / TEMPLATE_DEFAULTS_FILE
    defaults.parent.mkdir(parents=True)
    defaults.write_text(yaml.safe_dump({"elevenlabs": {"voice": {"name": "Adam"}}}))
    cm.write_config(cm.default_config_path, {"elevenlabs": {"voice": {"name": "Adam"}}})
    return app, cm, folder


def elevenlabs_voice(folder):
    config = yaml.safe_load((folder / "Computer.yaml").read_text())
    return ((config.get("elevenlabs") or {}).get("voice") or {}).get("id")


ON_ELEVENLABS = {"features": {"tts_provider": "elevenlabs"}}


def test_a_german_computer_gets_hannah_and_follows_the_language(tmp_path):
    app, cm, folder = setup_elevenlabs(tmp_path, {})
    for language, expected in [("de", HANNAH), ("en", None), ("de", HANNAH)]:
        apply_default_voices(cm, app, language)
        assert elevenlabs_voice(folder) == expected


def test_an_english_computer_keeps_the_default(tmp_path):
    app, cm, folder = setup_elevenlabs(tmp_path, {})
    assert apply_default_voices(cm, app, "en") == []
    assert elevenlabs_voice(folder) is None


@pytest.mark.parametrize("first", ["de", "en"])
def test_a_computer_already_on_elevenlabs_keeps_its_voice(tmp_path, first):
    app, cm, folder = setup_elevenlabs(tmp_path, ON_ELEVENLABS)
    apply_default_voices(cm, app, first)
    apply_default_voices(cm, app, "de")
    assert elevenlabs_voice(folder) is None
    # Also after a detour to another provider.
    cm.write_config(str(folder / "Computer.yaml"), {"name": "Computer"})
    apply_default_voices(cm, app, "de")
    assert elevenlabs_voice(folder) is None


def test_an_own_elevenlabs_voice_stays(tmp_path):
    app, cm, folder = setup_elevenlabs(tmp_path, {"elevenlabs": {"voice": {"id": "mine"}}})
    for language in ("de", "en", "de"):
        apply_default_voices(cm, app, language)
        assert elevenlabs_voice(folder) == "mine"


def test_going_back_to_the_default_voice_sticks(tmp_path):
    app, cm, folder = setup_elevenlabs(tmp_path, {})
    apply_default_voices(cm, app, "de")
    cm.write_config(str(folder / "Computer.yaml"), {"name": "Computer"})
    apply_default_voices(cm, app, "de")
    assert elevenlabs_voice(folder) is None


def test_a_changed_shared_voice_applies_to_the_computer(tmp_path):
    app, cm, folder = setup_elevenlabs(tmp_path, {})
    cm.write_config(cm.default_config_path, {"elevenlabs": {"voice": {"id": "mine"}}})
    apply_default_voices(cm, app, "de")
    assert elevenlabs_voice(folder) is None


def test_a_shared_voice_chosen_later_replaces_hannah(tmp_path):
    app, cm, folder = setup_elevenlabs(tmp_path, {})
    apply_default_voices(cm, app, "de")
    cm.write_config(cm.default_config_path, {"elevenlabs": {"voice": {"id": "mine"}}})
    apply_default_voices(cm, app, "de", elevenlabs_only=True)
    assert elevenlabs_voice(folder) is None


def test_a_restored_computer_gets_hannah_again(tmp_path):
    app, cm, folder = setup_elevenlabs(tmp_path, {})
    apply_default_voices(cm, app, "de")
    cm.write_config(str(folder / "Computer.yaml"), {"name": "Computer"})
    forget_elevenlabs_voice(cm, "Star Citizen/Computer.yaml")
    apply_default_voices(cm, app, "de")
    assert elevenlabs_voice(folder) == HANNAH


def test_picking_elevenlabs_after_a_full_restore_keeps_hannah(tmp_path):
    app, cm, folder = setup_elevenlabs(tmp_path, {})
    computer = str(folder / "Computer.yaml")
    apply_default_voices(cm, app, "de")

    cm.app_root_path = app
    cm.settings_config = SimpleNamespace(spoken_language=SimpleNamespace(value="de"))
    cm.restore_wingman_from_template = lambda **_: cm.write_config(computer, {"name": "Computer"})

    async def load_config(_dir):
        return None

    service = SimpleNamespace(config_manager=cm, load_config=load_config)
    asyncio.run(
        ConfigService.restore_wingman_defaults(
            service,
            SimpleNamespace(directory="Star Citizen"),
            SimpleNamespace(name="Computer"),
        )
    )
    cm.write_config(computer, {**yaml.safe_load((folder / "Computer.yaml").read_text()), **ON_ELEVENLABS})
    apply_default_voices(cm, app, "de")
    assert elevenlabs_voice(folder) == HANNAH
