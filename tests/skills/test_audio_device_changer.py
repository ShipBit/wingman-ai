"""Audio Device Changer stores a device number. When a headset is plugged in
the numbers move, and the voice went to another device or to none."""

import asyncio
from types import SimpleNamespace

from services.audio.devices import Choice
from skills.audio_device_changer.main import AudioDeviceChanger


def skill_for(setting, devices):
    skill = object.__new__(AudioDeviceChanger)
    skill.original_audio_device, skill.switched, skill._devices = None, False, {}
    skill.retrieve_custom_property_value = lambda *_: setting
    warnings, used = [], []
    skill.log = SimpleNamespace(
        info=lambda *a, **k: None, warning=lambda *a, **k: warnings.append(a), error=print
    )

    async def set_output_device(device):
        used.append(device)
        return True

    skill.wingman = SimpleNamespace(
        audio=SimpleNamespace(
            output_device="the user's own",
            keep_output_device=lambda i: devices[i] if i < len(devices) else None,
            set_output_device=set_output_device,
        )
    )
    return skill, used, warnings


def test_the_device_stays_the_same_when_the_numbers_move():
    devices = [Choice("Speakers", 0), Choice("Stream", 0)]
    skill, used, _ = skill_for(1, devices)

    asyncio.run(skill.on_play_to_user("Hi", None))
    asyncio.run(skill.playback_finished(None))
    devices.insert(0, Choice("Headset", 0))
    asyncio.run(skill.on_play_to_user("Hi", None))

    assert used == [Choice("Stream", 0), "the user's own", Choice("Stream", 0)]


def test_a_number_without_a_device_leaves_the_users_own_and_says_so_once():
    skill, used, warnings = skill_for(22, [Choice("Speakers", 0)])
    for _ in range(3):
        asyncio.run(skill.on_play_to_user("Hi", None))
    assert used == []
    assert len(warnings) == 1
