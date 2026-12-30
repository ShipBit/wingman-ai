"""A skill that changes the voice (Voice Changer, Radio Chatter) got its
ElevenLabs, xVASynth or Hume voice as text: parsing it again, which every load
of a skill does, turned the voice into its string. Every line after the change
failed, for the rest of the session."""

import asyncio
from types import SimpleNamespace

import pytest

from api.enums import TtsProvider
from api.interface import (
    ElevenlabsVoiceConfig,
    HumeVoiceConfig,
    SkillConfig,
    VoiceSelection,
    XVASynthVoiceConfig,
)
from services.wingman_skill_manager import WingmanSkillManager
from skills.radio_chatter.main import RadioChatter
from tests.support import REPO_ROOT
from wingmen.facade import ReadOnlyConfigView

VOICES = [
    (TtsProvider.ELEVENLABS, ElevenlabsVoiceConfig(name="Adam", id="adam-id")),
    (
        TtsProvider.XVASYNTH,
        XVASynthVoiceConfig(model_directory="game", voice_name="pilot", language="en"),
    ),
    (TtsProvider.HUME, HumeVoiceConfig(id="hume-id", name="Ava", provider="HUME_AI")),
    (TtsProvider.EDGE_TTS, "en-US-GuyNeural"),
]


@pytest.mark.parametrize("provider, voice", VOICES)
def test_a_voice_keeps_its_type_when_it_is_parsed_again(provider, voice):
    from_file = VoiceSelection(
        provider=provider.value,
        voice=voice if isinstance(voice, str) else voice.model_dump(),
    )
    assert from_file.voice == voice
    assert VoiceSelection(**from_file.model_dump()).voice == voice


def test_the_voice_changer_loads_its_elevenlabs_voices_as_voices():
    path = f"{REPO_ROOT}/skills/voice_changer/default_config.yaml"
    manager = object.__new__(WingmanSkillManager)
    config = manager._load_skill_config("voice_changer", path, {})
    saved = config.model_dump(mode="json")
    for prop in saved["custom_properties"]:
        if prop["id"] == "voice_changer_voices":
            prop["value"] = [
                {"provider": "elevenlabs", "voice": {"name": "Adam", "id": "adam-id"}}
            ]

    loaded = manager._load_skill_config(
        "voice_changer", path, {"voice_changer": SkillConfig(**saved)}
    )

    voices = next(
        p.value for p in loaded.custom_properties if p.id == "voice_changer_voices"
    )
    assert voices[0].voice == ElevenlabsVoiceConfig(name="Adam", id="adam-id")


def test_radio_chatter_gives_the_wingman_its_own_voice_back():
    voice = ElevenlabsVoiceConfig(name="Adam", id="adam-id")
    skill = object.__new__(RadioChatter)
    skill.wingman = SimpleNamespace(
        config=SimpleNamespace(
            features=SimpleNamespace(tts_provider=TtsProvider.ELEVENLABS),
            elevenlabs=SimpleNamespace(voice=ReadOnlyConfigView(voice)),
        )
    )

    original = asyncio.run(skill._get_original_voice_setting())

    assert original.voice == voice
