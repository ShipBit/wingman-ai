"""The skill facade (`self.wingman` in a skill): audio devices, the voice,
command categories, the HUD connection and the Star Citizen folder."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml

from api.enums import TtsProvider, WingmanProTtsProvider
from api.interface import AudioDeviceSettings, AudioSettings, CommandCategoryConfig
from wingmen import facade


def _run(coro):
    return asyncio.run(coro)


def test_switching_the_output_keeps_the_input():
    service = MagicMock()
    microphone = AudioDeviceSettings(name="Not connected right now", hostapi=0)
    service.settings.audio = AudioSettings(input=microphone, output=None)
    service.set_audio_devices = AsyncMock()
    audio = facade.SkillAudio(SimpleNamespace(settings_service=service))

    assert _run(audio.set_output_device(7))
    service.set_audio_devices.assert_awaited_once_with(input_device=microphone, output_device=7)


def _subscription_config(subprovider):
    return SimpleNamespace(
        features=SimpleNamespace(tts_provider=TtsProvider.WINGMAN_PRO),
        wingman_pro=SimpleNamespace(
            tts_provider=subprovider,
            azure=SimpleNamespace(voice="en-US-AndrewMultilingualNeural", output_streaming=True),
        ),
        inworld=SimpleNamespace(voice_id="Ashley", output_streaming=True),
    )


def test_the_subscription_voice_follows_its_voice_provider():
    inworld = _subscription_config(WingmanProTtsProvider.INWORLD)
    azure = _subscription_config(WingmanProTtsProvider.AZURE)

    assert facade.SkillTts(SimpleNamespace(config=inworld)).voice == "Ashley"
    assert facade.SkillTts(SimpleNamespace(config=azure)).voice == "en-US-AndrewMultilingualNeural"


def test_a_voice_is_applied_to_the_subscriptions_voice_provider():
    azure = _subscription_config(WingmanProTtsProvider.AZURE)
    assert facade.apply_voice_to_current_provider(azure, "de-DE-KatjaNeural") == (
        "de-DE-KatjaNeural", "Wingman Pro / Azure TTS"
    )
    assert azure.wingman_pro.azure.voice == "de-DE-KatjaNeural"
    assert azure.inworld.voice_id == "Ashley"

    inworld = _subscription_config(WingmanProTtsProvider.INWORLD)
    facade.apply_voice_to_current_provider(inworld, "Edward")
    assert inworld.inworld.voice_id == "Edward"
    assert inworld.inworld.output_streaming is False


def _pocket_wingman(voice_ids):
    pocket = SimpleNamespace(
        get_available_voices=AsyncMock(
            return_value=[SimpleNamespace(id=v) for v in voice_ids]
        )
    )
    return SimpleNamespace(
        config=SimpleNamespace(
            features=SimpleNamespace(tts_provider=TtsProvider.POCKET_TTS),
            pocket_tts=SimpleNamespace(voice="alba"),
        ),
        tts=SimpleNamespace(),
        _shared_providers={"pocket_tts": pocket},
    )


def test_a_pocket_tts_voice_without_its_file_is_missing():
    tts = facade.SkillTts(_pocket_wingman(["alba", "moxxi1"]))

    assert [v.id for v in _run(tts.voices())] == ["alba", "moxxi1"]
    assert _run(tts.missing_voices(["alba", "moxxi", "moxxi1"])) == ["moxxi"]


def test_a_pocket_tts_voice_cloned_only_for_another_model_is_missing():
    from api.enums import VoiceCloneState

    wingman = _pocket_wingman([])
    wingman._shared_providers["pocket_tts"].get_available_voices = AsyncMock(
        return_value=[
            SimpleNamespace(id="alba", clone_state=None),
            SimpleNamespace(id="sean_murray", clone_state=VoiceCloneState.MISSING),
            SimpleNamespace(id="moxxi", clone_state=VoiceCloneState.OUTDATED),
        ]
    )

    assert _run(facade.SkillTts(wingman).missing_voices(["alba", "sean_murray", "moxxi"])) == [
        "sean_murray"
    ]


def test_a_missing_voice_is_not_set():
    wingman = _pocket_wingman(["alba"])

    result = _run(facade.SkillTts(wingman).set_voice("Fabieng"))

    assert "Fabieng" in result
    assert wingman.config.pocket_tts.voice == "alba"


def test_categories_are_saved_with_the_commands(tmp_path, monkeypatch):
    from services.config_manager import ConfigManager

    manager = ConfigManager.__new__(ConfigManager)
    manager.config_dir = str(tmp_path)
    (tmp_path / "cfg").mkdir()
    path = tmp_path / "cfg" / "Bob.yaml"
    path.write_text(yaml.safe_dump({"name": "Bob"}))
    monkeypatch.setattr(manager, "read_default_config", lambda: {"commands": []}, raising=False)
    monkeypatch.setattr(
        manager, "write_config",
        lambda p, data: path.write_text(yaml.safe_dump(data)) or True, raising=False,
    )

    category = CommandCategoryConfig(id="c1", name="Learned")
    manager.save_wingman_commands(
        config_dir=SimpleNamespace(directory="cfg"),
        wingman_file=SimpleNamespace(file="Bob.yaml"),
        commands=[],
        command_categories=[category],
    )
    saved = yaml.safe_load(path.read_text())
    assert saved["command_categories"] == [{"id": "c1", "name": "Learned"}]

    # None leaves what the file has alone.
    manager.save_wingman_commands(
        config_dir=SimpleNamespace(directory="cfg"),
        wingman_file=SimpleNamespace(file="Bob.yaml"),
        commands=[],
    )
    assert yaml.safe_load(path.read_text())["command_categories"] == [{"id": "c1", "name": "Learned"}]


def _hud(monkeypatch, *, chat=True, info=True, skill=None):
    """A SkillHud for "Bob" (and `skill`) over a fake HUD service that runs."""
    from services.hud_service import HudService

    service = MagicMock(available=True)
    monkeypatch.setattr(HudService, "_instance", service)
    wingman = SimpleNamespace(
        name="Bob", config=SimpleNamespace(hud=SimpleNamespace(chat=chat, info=info)),
        get_avatar_path=lambda: None,
    )
    return facade.SkillHud(wingman, skill), service


def test_info_goes_to_the_shared_panel_with_who_added_it(monkeypatch):
    from hud_server.constants import GROUP_INFO

    hud, service = _hud(monkeypatch, skill="Star Citizen Events")

    assert _run(hud.add_info("Fuel", "low"))
    service.add_info.assert_called_once_with(
        GROUP_INFO, "Fuel", "low", color=None, duration=None,
        added_by="the Star Citizen Events skill of Bob",
    )


def test_a_wingman_with_its_info_switch_off_does_not_write_to_the_panel(monkeypatch):
    hud, service = _hud(monkeypatch, info=False)

    assert not _run(hud.add_info("Fuel", "low"))
    service.add_info.assert_not_called()


def test_a_skills_own_group_is_named_after_the_wingman_and_goes_with_the_skill(monkeypatch):
    hud, service = _hud(monkeypatch)

    group = hud.group("mic", anchor="top_right", width=72)
    _run(group.add_info(" ", "![](mic.png)"))
    hud._release()

    service.create_group.assert_called_with("Bob_mic", "persistent", {"anchor": "top_right", "width": 72})
    service.delete_group.assert_called_once_with("Bob_mic", "persistent")


def _star_citizen(game_path: str):
    settings = SimpleNamespace(star_citizen=SimpleNamespace(plays=True, game_path=game_path))
    return facade.SkillStarCitizen(SimpleNamespace(settings=settings))


def test_a_tool_shows_the_logo_of_a_skill_loaded_from_its_file(tmp_path):
    # As custom skills (and every skill in the release) are loaded: from the
    # file, without being registered as a module
    import importlib.util

    from PIL import Image

    folder = tmp_path / "uexcorp_beta"
    folder.mkdir()
    (folder / "main.py").write_text("class UEXCorpBeta:\n    def lookup(self):\n        return 1\n")
    Image.new("RGB", (8, 8)).save(folder / "logo.png")
    spec = importlib.util.spec_from_file_location("UEXCorpBeta", folder / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    wingman = SimpleNamespace(tool_skills={"uex_lookup": module.UEXCorpBeta()})

    assert facade.SkillTools(wingman).icon("uex_lookup") == str(folder / "logo.png")


def test_star_citizen_gives_skills_the_environment_folder(tmp_path):
    (tmp_path / "LIVE").mkdir()
    star_citizen = _star_citizen(str(tmp_path))
    assert star_citizen.found and star_citizen.environments == ("LIVE",)
    assert star_citizen.environment_path("live") == tmp_path / "LIVE"
    assert star_citizen.environment_path("PTU") is None


def test_star_citizen_is_read_only_for_skills():
    try:
        _star_citizen("").game_path = "C:\\elsewhere"
    except facade.FacadeError:
        return
    raise AssertionError("a skill could move the game folder")


def test_the_history_gives_skills_dicts_also_for_the_models_answers():
    from openai.types.chat import ChatCompletionMessage

    answer = ChatCompletionMessage(role="assistant", content="Timer set.")
    wingman = SimpleNamespace(
        conversation=SimpleNamespace(messages=[{"role": "user", "content": "Set a timer"}, answer])
    )

    history = facade.SkillConversation(wingman).history()

    assert [m.get("role") for m in history] == ["user", "assistant"]
    assert history[1]["content"] == "Timer set."


def test_a_spelling_a_skill_adds_is_shown_to_the_user(monkeypatch):
    from services.printr import Printr

    shown = []
    monkeypatch.setattr(Printr, "print", lambda self, text, **kw: shown.append((text, kw.get("source_name"))))
    vocabulary = []

    def add(entries):
        new = [e for e in entries if e not in vocabulary]
        vocabulary.extend(new)
        return new

    wingman = SimpleNamespace(name="Bob", settings_service=SimpleNamespace(add_vocabulary=add))
    stt = facade.SkillStt(wingman)

    assert stt.remember_spelling("Hurston", heard="Houston")
    assert not stt.remember_spelling("Hurston", heard="Houston")

    assert len(shown) == 1
    text, source = shown[0]
    assert "Houston" in text and "Hurston" in text and source == "Bob"


def test_a_skill_calls_an_mcp_server_in_the_background():
    async def call_tool(name, arguments):
        return f"{name} {arguments}"

    registry = SimpleNamespace(
        get_connected_server_names=lambda: {"deck"},
        is_mcp_tool=lambda name: name == "mcp_deck_show",
        call_tool=call_tool,
    )
    # Nothing else of the Wingman is there: no chat, no conversation.
    tools = facade.SkillTools(SimpleNamespace(mcp_registry=registry))

    assert asyncio.run(tools.call_server("deck", "show", {"page": 1})) == "mcp_deck_show {'page': 1}"
    with pytest.raises(facade.FacadeError, match="not connected"):
        asyncio.run(tools.call_server("other", "show"))
    with pytest.raises(facade.FacadeError, match="switched it off"):
        asyncio.run(tools.call_server("deck", "delete"))


def _picked(voice, provider=TtsProvider.WINGMAN_PRO):
    return SimpleNamespace(provider=provider, voice=voice)


def test_the_subscriptions_two_voice_providers_do_not_share_voices():
    """Voice Changer and Radio Chatter sent "Sabine" to Azure: the backend
    refused it and nothing was spoken until the voice changed again."""
    azure = facade.SkillTts(SimpleNamespace(config=_subscription_config(WingmanProTtsProvider.AZURE)))
    inworld = facade.SkillTts(SimpleNamespace(config=_subscription_config(WingmanProTtsProvider.INWORLD)))

    for voice in ("de-DE-KatjaNeural", "sr-Latn-RS-NicholasNeural", "zh-CN-shaanxi-XiaoniNeural"):
        assert azure.can_speak(_picked(voice)) and not inworld.can_speak(_picked(voice))
    for voice in ("Sabine", "Hélène", "Jean-Pierre", "workspace__my-voice"):
        assert inworld.can_speak(_picked(voice)) and not azure.can_speak(_picked(voice))
    assert not azure.can_speak(_picked("de-DE-KatjaNeural", TtsProvider.EDGE_TTS))


def test_a_voice_of_the_other_voice_provider_is_not_set():
    wingman = SimpleNamespace(
        name="ATC", config=_subscription_config(WingmanProTtsProvider.AZURE)
    )

    result = _run(facade.SkillTts(wingman).set_voice("Sabine"))

    assert "Sabine" in result and "ATC" in result
    assert wingman.config.wingman_pro.azure.voice == "en-US-AndrewMultilingualNeural"


def test_the_voice_changer_only_picks_voices_the_wingman_can_speak():
    from skills.voice_changer.main import VoiceChanger

    tts = facade.SkillTts(SimpleNamespace(config=_subscription_config(WingmanProTtsProvider.AZURE)))
    tts.set_voice = AsyncMock(return_value="ok")
    skill = object.__new__(VoiceChanger)
    skill.wingman = SimpleNamespace(name="ATC", tts=tts)
    skill.voice_current_index = None

    for _ in range(5):
        _run(skill._switch_voice([_picked("Sabine"), _picked("de-DE-KatjaNeural"), _picked("Josef")]))

    assert {call.args[0] for call in tts.set_voice.await_args_list} == {"de-DE-KatjaNeural"}
    assert "No configured voice" in _run(skill._switch_voice([_picked("Sabine")]))


def test_radio_chatter_keeps_the_wingmans_voice_for_a_voice_it_cannot_speak():
    from skills.radio_chatter.main import RadioChatter

    config = _subscription_config(WingmanProTtsProvider.AZURE)
    tts = facade.SkillTts(SimpleNamespace(config=config))
    tts.set_voice = AsyncMock()
    skill = object.__new__(RadioChatter)
    skill.wingman = SimpleNamespace(name="ATC", tts=tts, config=config)
    skill.settings = SimpleNamespace(debug_mode=False)

    _run(skill._switch_voice(_picked("Sabine")))
    tts.set_voice.assert_not_awaited()
    _run(skill._switch_voice(_picked("de-DE-KatjaNeural")))
    tts.set_voice.assert_awaited_once_with("de-DE-KatjaNeural")
