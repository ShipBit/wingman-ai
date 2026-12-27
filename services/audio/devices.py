"""The audio devices, kept current while Core runs.

PortAudio reads the device list once, when it starts. A headset plugged in
later is not in it, one that is gone still is, and on MME, where a device is
only a number, an old number can be another device by now. Only a restart of
PortAudio reads the list again, and that ends every open stream.

So the list is read again when something changed and nothing plays: before a
wingman speaks, when the microphone falls silent, when the client asks for the
devices, and after a device could not be opened. The microphone is closed for
that moment and opened again. Nothing looks for changes in the meantime, except
every 30 s while a device the user chose is missing (see AudioInput).

The user's choice is a name, never a number. While that device is gone the
system default takes its place; the choice stays, and counts again as soon as
the device is back.
"""

import asyncio
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Optional, Protocol

import sounddevice as sd

from api.enums import LogType
from api.interface import AudioDeviceSettings
from services.audio.device_names import MME_NAME_LIMIT
from services.audio.system_devices import system_devices
from services.printr import Printr

INPUT, OUTPUT = "input", "output"

OPEN_ERRORS = (sd.PortAudioError, ValueError)
"""ValueError: the number belongs to a microphone by now, not to a speaker."""

STOPPED_STREAM_CLOSES_IN = 1.0
"""A playback that was stopped closes its stream on its own thread, a moment
later."""


@dataclass(frozen=True)
class Choice:
    name: str
    hostapi: Optional[int]
    nth: int = 0
    """Which one, when several devices have the same name."""


class Microphone(Protocol):
    in_use: bool

    def owns(self, stream) -> bool: ...
    def suspend(self) -> None: ...
    def resume(self) -> None: ...


def _restart_portaudio() -> None:
    while sd._initialized:
        sd._terminate()
    sd._initialize()


class AudioDevices:
    def __init__(self):
        # Held while a stream is opened and while the list is read again, so
        # neither happens in the middle of the other. Taken before
        # AudioInput's own lock, never after it.
        self.lock = threading.RLock()
        self.printr = Printr()
        self._streams: "weakref.WeakSet" = weakref.WeakSet()
        self._mic: Optional[Microphone] = None
        self._chosen: dict[str, Optional[Choice]] = {INPUT: None, OUTPUT: None}
        self._missing: dict[str, bool] = {INPUT: False, OUTPUT: False}
        # The settings hold no nth. Remembered for this session.
        self._nth: dict[tuple, int] = {}
        self._listed: Optional[list[dict]] = None
        # On Windows PortAudio sets up COM for the thread it is started on and
        # ends it there. The thread of a turn is gone a moment later.
        self._portaudio_thread = ThreadPoolExecutor(1, "portaudio")
        self._seen = system_devices()

    # --- the list ---

    def current(self) -> list[dict]:
        with self.lock:
            return [dict(d) for d in sd.query_devices()]

    def list_for_client(self) -> list[dict]:
        """The list, remembered: the number the client sends back is one of
        this list, whatever changed since."""
        self._listed = self.current()
        return self._listed

    def choice_of_client(self, index: int, kind: str) -> Choice:
        return self.choice_at(index, kind, self._listed)

    def _matching(self, kind: str, choice) -> list[dict]:
        def same_name(device: dict) -> bool:
            name = device["name"]
            return name == choice.name or (
                # The client shows the full name of a device MME cut off.
                len(name) == MME_NAME_LIMIT and choice.name.startswith(name)
            )

        return [
            d
            for d in sd.query_devices()
            if d[f"max_{kind}_channels"] > 0
            and d["hostapi"] == choice.hostapi
            and same_name(d)
        ]

    def choice_at(self, index: int, kind: str, devices: Optional[list[dict]] = None) -> Choice:
        """The device with that number, as something that outlives the number."""
        with self.lock:
            devices = self.current() if devices is None else devices
            if not 0 <= index < len(devices):
                raise ValueError(f"There is no audio device {index}.")
            device = devices[index]
            twins = [
                d["index"]
                for d in devices
                if d["name"] == device["name"]
                and d["hostapi"] == device["hostapi"]
                and d[f"max_{kind}_channels"] > 0
            ]
            nth = twins.index(index) if index in twins else 0
            return Choice(device["name"], device["hostapi"], nth)

    def index_of(self, device, kind: str) -> Optional[int]:
        """The number of a device now. None is the system default, and what a
        device that is not there resolves to."""
        if device is None or isinstance(device, int):
            return device
        with self.lock:
            found = self._matching(kind, device)
            if not found:
                return None
            nth = getattr(device, "nth", None)
            if nth is None:
                nth = self._nth.get((kind, device.name, device.hostapi), 0)
            return found[min(nth, len(found) - 1)]["index"]

    # --- the user's choice ---

    def choose(self, input_device, output_device) -> tuple:
        """Set both devices, each a number, a Choice, the stored settings or
        None for the system default. Returns what the settings store."""
        with self.lock:
            chosen = {}
            for kind, device in ((INPUT, input_device), (OUTPUT, output_device)):
                if isinstance(device, int):
                    device = self.choice_at(device, kind)
                elif device is not None and not isinstance(device, Choice):
                    key = (kind, device.name, device.hostapi)
                    device = Choice(device.name, device.hostapi, self._nth.get(key, 0))
                if device is not None:
                    self._nth[(kind, device.name, device.hostapi)] = device.nth
                chosen[kind] = device
            self._chosen = chosen
            self._apply()
            return tuple(
                AudioDeviceSettings(name=c.name, hostapi=c.hostapi) if c else None
                for c in (chosen[INPUT], chosen[OUTPUT])
            )

    def _apply(self) -> None:
        indexes = []
        for kind in (INPUT, OUTPUT):
            choice = self._chosen[kind]
            index = self.index_of(choice, kind)
            missing = choice is not None and index is None
            if missing != self._missing[kind]:
                self._missing[kind] = missing
                if missing:
                    text = f"The {kind} device '{choice.name}' is not connected. Using the system default until it is back."
                elif choice is not None:
                    text = f"The {kind} device '{choice.name}' is back."
                else:
                    text = f"The {kind} device is the system default."
                self.printr.print(text, color=LogType.INFO, server_only=True)
            indexes.append(index)
        sd.default.device = indexes

    @property
    def replaced(self) -> bool:
        """The system default stands in for a device the user chose."""
        return any(self._missing.values())

    # --- reading the list again ---

    def use_microphone(self, microphone: Microphone) -> None:
        self._mic = microphone

    def track(self, stream) -> None:
        self._streams.add(stream)

    def _others_open(self) -> bool:
        return any(
            stream._ptr and not (self._mic and self._mic.owns(stream))
            for stream in list(self._streams)
        )

    @property
    def outdated(self) -> bool:
        """The system has other devices by now than the list."""
        now = system_devices()
        return not sd._initialized or (now is not None and now != self._seen)

    def ensure_current(self) -> bool:
        """Read the list again if it is outdated. True when it was read, and
        the microphone opened again."""
        with self.lock:
            return self.outdated and self.refresh()

    def refresh(self) -> bool:
        """Read the list again. False when that has to wait: something plays,
        or the user is talking."""
        with self.lock:
            if (self._mic and self._mic.in_use) or self._others_open():
                return False
            started = time.monotonic()
            seen = system_devices()
            if self._mic:
                self._mic.suspend()
            try:
                self._portaudio_thread.submit(_restart_portaudio).result()
                self._apply()
                self._seen = seen
                self.printr.print(
                    f"Audio devices read again ({(time.monotonic() - started) * 1000:.0f} ms).",
                    color=LogType.INFO,
                    server_only=True,
                )
            except sd.PortAudioError as e:
                # The next attempt starts PortAudio again.
                self.printr.print(
                    f"The audio devices could not be read again: {e}",
                    color=LogType.WARNING,
                    server_only=True,
                )
                return False
            finally:
                if self._mic:
                    self._mic.resume()
            return True

    # --- opening the speakers ---

    def open_output(self, open_stream: Callable, wait: float = STOPPED_STREAM_CLOSES_IN):
        """The stream ``open_stream`` makes, on the devices there are now. It
        is called a second time when the first failed and the list could be
        read again. ``wait``: how long a stopped playback may take to close."""
        if self.outdated:
            self._wait_for_others(wait)
        with self.lock:
            self.ensure_current()
            try:
                return open_stream()
            except OPEN_ERRORS as e:
                error = e
        self._wait_for_others(wait)
        with self.lock:
            if not self.refresh():
                raise error
            return open_stream()

    def _wait_for_others(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while self._others_open() and time.monotonic() < deadline:
            time.sleep(0.02)

    async def others_closed(self) -> None:
        """Wait for a playback that was just stopped to close its stream."""
        deadline = time.monotonic() + STOPPED_STREAM_CLOSES_IN
        while self._others_open() and time.monotonic() < deadline:
            await asyncio.sleep(0.02)


audio_devices = AudioDevices()


def _track_every_stream() -> None:
    """Every stream, a custom skill's own too: a restart of PortAudio frees
    all of them, and a stream used after that would crash Core."""
    original = sd._StreamBase.__init__

    def __init__(self, *args, **kwargs):
        with audio_devices.lock:
            original(self, *args, **kwargs)
            audio_devices.track(self)

    sd._StreamBase.__init__ = __init__


_track_every_stream()
