"""Audio devices that come and go while Core runs. PortAudio reads its list
once, so a headset plugged in later was never found, and on MME, where a
device is only a number, an old number failed ("A device ID has been used that
is out of range") or was another device by then."""

import asyncio
import threading
from types import SimpleNamespace

import numpy as np
import pytest
import sounddevice as sd

from api.interface import AudioDeviceSettings, AudioSettings, SettingsConfig
from services import audio_player as player_module
from services.audio import devices as devices_module
from services.audio import input as input_module
from services.audio.devices import AudioDevices
from services.audio.input import AudioInput
from services.audio_player import AudioPlayer
from services.settings_service import SettingsService
from tests.support import template

MME, WASAPI = 0, 1
OUT, IN = (0, 2), (1, 0)
HEADSET = AudioDeviceSettings(name="Headset", hostapi=MME)
HEADSET_MIC = AudioDeviceSettings(name="Headset Mic", hostapi=MME)


class System:
    """The devices of the computer, and a PortAudio that knows the ones that
    were there when it was started. As on MME, a stream is opened by number:
    it gets the device that has the number now."""

    def __init__(self):
        self.connected = [
            ("Speakers", MME, OUT),
            ("Webcam Mic", MME, IN),
            ("Headset", MME, OUT),
            ("Headset Mic", MME, IN),
            ("Headset", WASAPI, OUT),
        ]
        self.opened = []
        self.starts = 0
        self.initialize()

    def plug(self, *devices, first=False):
        self.connected = [*devices, *self.connected] if first else [*self.connected, *devices]

    def unplug(self, prefix):
        self.connected = [d for d in self.connected if not d[0].startswith(prefix)]

    def seen_by_the_system(self):
        return tuple(self.connected)

    def initialize(self):
        self.starts += 1
        self.listed = [
            {
                "index": number,
                "name": name,
                "hostapi": hostapi,
                "max_input_channels": channels[0],
                "max_output_channels": channels[1],
                "default_samplerate": 48000.0,
            }
            for number, (name, hostapi, channels) in enumerate(self.connected)
        ]

    def default(self, kind):
        key = f"max_{kind}_channels"
        return next((d["index"] for d in self.listed if d[key] and d["hostapi"] == MME), -1)

    def query(self, device=None, kind=None):
        if device is None and kind is None:
            return self.listed
        if device is None or device == -1:
            device = self.default(kind)
        if device == -1:
            raise sd.PortAudioError("Error querying device -1")
        return self.listed[device]


@pytest.fixture
def system(monkeypatch):
    system = System()
    current = [None, None]

    class Default:
        @property
        def device(self):
            kinds = ("input", "output")
            return [system.default(k) if d is None else d for k, d in zip(kinds, current)]

        @device.setter
        def device(self, pair):
            current[:] = pair

    # What conftest switched off is what these tests are about.
    monkeypatch.undo()
    monkeypatch.setattr(devices_module, "system_devices", system.seen_by_the_system)
    monkeypatch.setattr(sd, "query_devices", system.query)
    monkeypatch.setattr(sd, "default", Default())
    monkeypatch.setattr(sd, "_initialized", 1)

    def terminate():
        assert not [s for s in system.opened if s._ptr], "PortAudio stopped under an open stream"
        sd._initialized -= 1

    def initialize():
        sd._initialized += 1
        system.initialize()

    monkeypatch.setattr(sd, "_terminate", terminate)
    monkeypatch.setattr(sd, "_initialize", initialize)

    audio_devices = AudioDevices()
    for module in (devices_module, input_module, player_module):
        monkeypatch.setattr(module, "audio_devices", audio_devices)
    monkeypatch.setattr("services.settings_service.audio_devices", audio_devices)
    system.devices = audio_devices

    class Stream:
        kind, position = "output", 1

        def __init__(self, device=None, finished_callback=None, **_):
            number = sd.default.device[self.position] if device is None else device
            if not 0 <= number < len(system.connected):
                raise sd.PortAudioError("A device ID has been used that is out of range")
            self.device_name, self.hostapi, _channels = system.connected[number]
            self.finished_callback = finished_callback
            self._ptr = object()
            system.opened.append(self)
            audio_devices.track(self)

        def start(self):
            if self.finished_callback:
                threading.Thread(target=self.finished_callback).start()

        def stop(self):
            pass

        def close(self):
            self._ptr = None

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.close()

    class Microphone(Stream):
        kind, position = "input", 0

    monkeypatch.setattr(sd, "OutputStream", Stream)
    monkeypatch.setattr(sd, "InputStream", Microphone)
    return system


def speak(system):
    """Plays a line, returns the device it was heard on."""
    AudioPlayer(None, None, None).start_playback(np.zeros(480), 48000, 1, None, 1.0)
    return system.opened[-1].device_name


def microphone(system):
    mic = AudioInput(on_frame=lambda frame: None)
    mic._ensure_consumer = lambda: None
    mic.printr = SimpleNamespace(print=lambda *a, **k: None, toast_error=mic_errors(mic))
    mic.start()
    return mic


def mic_errors(mic):
    mic.toasts = []
    return mic.toasts.append


# --- the speakers ---


def test_the_headset_is_replaced_while_it_is_gone_and_used_again_when_it_is_back(system):
    system.devices.choose(None, HEADSET)
    assert speak(system) == "Headset"

    system.unplug("Headset")
    assert speak(system) == "Speakers"

    system.plug(("Headset", MME, OUT))
    assert speak(system) == "Headset"


def test_numbers_that_moved_do_not_send_the_voice_to_another_device(system):
    system.devices.choose(None, 0)
    system.plug(("HDMI", MME, OUT), first=True)
    assert speak(system) == "Speakers"


def test_the_host_api_of_the_choice_is_kept(system):
    system.devices.choose(None, AudioDeviceSettings(name="Headset", hostapi=WASAPI))
    system.plug(("HDMI", MME, OUT), first=True)
    speak(system)
    assert (system.opened[-1].device_name, system.opened[-1].hostapi) == ("Headset", WASAPI)


def test_the_second_of_two_devices_with_one_name_stays_the_second(system):
    system.plug(("USB Audio", MME, OUT), ("USB Audio", MME, OUT))
    system.devices.refresh()
    system.devices.choose(None, 6)
    system.plug(("HDMI", MME, OUT), first=True)
    system.devices.refresh()
    assert sd.default.device[1] == 7


def test_nothing_is_read_again_while_nothing_changed(system):
    system.devices.choose(None, HEADSET)
    for _ in range(3):
        speak(system)
    assert system.starts == 1


def test_a_system_without_a_cheap_answer_reads_again_after_a_failure(system, monkeypatch):
    monkeypatch.setattr(devices_module, "system_devices", lambda: None)
    system.devices.choose(None, HEADSET)
    system.connected = system.connected[:1]
    assert speak(system) == "Speakers"


def test_the_list_waits_for_a_stream_somebody_else_has_open(system):
    other = sd.OutputStream()  # a custom skill's own
    system.unplug("Headset")
    assert not system.devices.ensure_current()
    other.close()
    assert system.devices.ensure_current()


def test_without_any_speakers_the_playback_ends_instead_of_going_on_forever(system):
    system.connected = []
    player, finished = AudioPlayer(None, None, None), []
    player.is_playing = True

    with pytest.raises(sd.PortAudioError):
        player.start_playback(np.zeros(480), 48000, 1, lambda: finished.append(True), 1.0)

    assert finished == [True]
    assert not player.is_playing


# --- the microphone ---


def test_an_unplugged_microphone_is_replaced_and_comes_back(system):
    system.devices.choose(HEADSET_MIC, None)
    mic = microphone(system)
    assert mic._stream.device_name == "Headset Mic"

    system.unplug("Headset")
    mic._on_stall()
    assert mic._stream.device_name == "Webcam Mic"
    assert mic.toasts == []

    system.plug(("Headset Mic", MME, IN))
    mic._next_device_check = 0.0
    mic._on_block(np.ones(1536, dtype=np.float32))
    assert mic._stream.device_name == "Headset Mic"


def test_the_microphone_is_open_again_after_the_speakers_changed(system):
    mic = microphone(system)
    system.unplug("Headset")
    speak(system)
    assert mic._stream._ptr
    assert mic.available


def test_without_any_microphone_the_user_is_told_once_and_a_new_one_is_found(system):
    mic = microphone(system)
    system.unplug("Headset")
    system.unplug("Webcam")
    for _ in range(3):
        mic._on_stall()
    assert len(mic.toasts) == 1
    assert not mic.available

    system.plug(("New Mic", MME, IN))
    mic._on_stall()
    assert mic._stream.device_name == "New Mic"
    assert mic.available


def test_the_user_is_not_cut_off_mid_sentence(system, monkeypatch):
    mic = microphone(system)
    mic._on_block(np.ones(1536, dtype=np.float32))
    monkeypatch.setattr(input_module, "user_activity", SimpleNamespace(talking=True))
    system.unplug("Headset")
    assert not system.devices.ensure_current()
    assert system.starts == 1


# --- the user's choice ---


def service(system, audio):
    service = SettingsService.__new__(SettingsService)
    settings = SettingsConfig(**{**template("settings.yaml"), "audio": audio})
    service.config_manager = SimpleNamespace(
        settings_config=settings, save_settings_config=lambda: None
    )
    service.printr = SimpleNamespace(print=lambda *a, **k: None)
    service.converted_audio_settings = False

    async def publish(*_):
        pass

    service.settings_events = SimpleNamespace(publish=publish)
    service.apply_audio_devices()
    return service


def test_a_missing_device_stays_the_choice_when_the_client_saves(system):
    system.unplug("Headset")
    system.devices.refresh()
    settings = service(system, {"input": None, "output": HEADSET.model_dump()})

    given = settings.get_settings().audio
    assert given == AudioSettings(input=None, output=None)
    # The user picks a microphone; the client sends the missing side as it got it.
    asyncio.run(settings._save_audio_devices(AudioSettings(input=1, output=None)))

    assert settings.settings.audio == AudioSettings(
        input=AudioDeviceSettings(name="Webcam Mic", hostapi=MME), output=HEADSET
    )


def test_the_system_default_can_be_chosen_again(system):
    settings = service(system, {"input": None, "output": HEADSET.model_dump()})
    assert settings.get_settings().audio.output == 2
    asyncio.run(settings._save_audio_devices(AudioSettings()))
    assert settings.settings.audio.output is None


def test_a_number_from_the_client_means_the_device_the_client_showed(system):
    settings = service(system, None)
    settings.get_settings()
    shown = system.devices.list_for_client()
    system.plug(("HDMI", MME, OUT), first=True)
    system.devices.refresh()

    asyncio.run(settings._save_audio_devices(AudioSettings(output=shown[2]["index"])))

    assert settings.settings.audio.output == HEADSET
    assert speak(system) == "Headset"


def test_the_settings_keep_the_name_not_the_number(system):
    settings = service(system, {"input": 3, "output": 2})
    settings.get_settings()
    assert settings.settings.audio == AudioSettings(input=HEADSET_MIC, output=HEADSET)
