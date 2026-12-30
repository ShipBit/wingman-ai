"""The microphone stream.

Opened once and kept open, at the device's own sample rate: asking for 16 kHz
would make PortAudio change the device's rate, and on a duplex interface the
speakers then fail to open ("cannot do in current context") and the input
goes silent. The blocks are resampled to 16 kHz here.

The audio callback copies each block into a queue and returns; a consumer
thread resamples, cuts 512-sample frames and hands them to whoever listens.
Nothing else happens here: no gain, no detection, no recording. Muting the
microphone is not this class's business, the gate downstream simply ignores
the frames.

The stream is restarted when the input device changes, and by a watchdog when
it stops delivering while it claims to be open, or delivers nothing but
digital silence.
"""

import queue
import threading
import time
from typing import Callable, Optional

import numpy as np
import sounddevice

from api.enums import LogType
from services.audio.devices import audio_devices
from services.audio.resample import Resampler
from services.printr import Printr
from services.user_activity import user_activity

SAMPLE_RATE = 16000
FRAME_SAMPLES = 512  # 32 ms, the Silero VAD frame
FRAME_SECONDS = FRAME_SAMPLES / SAMPLE_RATE


def device_blocksize(rate: int) -> int:
    """Frames per block at this rate, one VAD frame's worth. The speakers use
    the same: on a duplex device, two streams with different block sizes make
    CoreAudio reconfigure the device under the other one, which then fails
    with "cannot do in current context" or glitches."""
    return int(round(rate * FRAME_SECONDS))
# No block for this long while the stream is open means the stream is dead.
STALL_SECONDS = 3.0

STALL_SECONDS_MAX = 30.0
"""Each reopen that brings no block doubles the wait, up to this. An Arctis
Nova Pro behind Sonic Studio on Windows was reopened every 3 s for minutes
without ever delivering, and the user lost the microphone each start
(2026-11-02). A device slow to start gets the time it needs, and a dead one
is not opened and closed under the system every 3 s."""

SILENCE_SECONDS = 60.0
"""Blocks of exact zeros for this long mean the stream is dead even though it
runs. On Windows an MME stream keeps delivering zeros when the device goes
away under it: an Arctis Nova 7 that slept or lost its wireless link stayed
silent for hours while Sound Recorder heard it fine (2026-12-02). A real
microphone always has some noise floor; only a muted or gated one is exactly
zero, so each reopen that brings no sound doubles the wait, up to
SILENCE_SECONDS_MAX."""

SILENCE_SECONDS_MAX = 600.0

SILENT_CLIP_SECONDS = 1.0
"""A push-to-talk clip that held no speech, from a microphone that delivered
at least this much audio of exact zeros in a row: reopened right away (see
reopen_if_silent)."""

REOPEN_AFTER_PLAYBACK_SECONDS = 0.5
"""No block for this long when a playback ends: the microphone stopped while
the speakers played and is opened again right away."""

DEVICE_CHECK_SECONDS = 30.0
"""How often to look whether a device the user chose is back, while the system
default stands in for it."""


class AudioInput:
    def __init__(self, on_frame: Callable[[np.ndarray], None]):
        self.on_frame = on_frame
        self.printr = Printr()
        self._queue: "queue.Queue[Optional[np.ndarray]]" = queue.Queue(maxsize=256)
        self._stream: Optional[sounddevice.InputStream] = None
        self._consumer: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        # Whether the last attempt to open the device worked. The error toast is
        # shown once per failure, not once per retry.
        self.available = False
        self._reported = False
        self._error = ""
        self._resampler: Optional[Resampler] = None
        self.device_rate = SAMPLE_RATE
        # Set by stop(): the watchdog then stops retrying.
        self._stopped = False
        # While a wingman speaks the watchdog leaves a silent microphone alone.
        # On a device that is microphone and speakers in one (an EVO4, a
        # headset), opening the speakers stops the microphone on macOS, and
        # reopening it then reconfigures the device under the playing
        # speakers: heard as a crack about 3 s into every answer (2026-10-10).
        # It is reopened when the playback ends instead.
        self._output_busy = False
        self._last_block = time.monotonic()
        self._stall_seconds = STALL_SECONDS
        # Seconds of audio in a row that were exact zeros (see SILENCE_SECONDS).
        # Counted from the blocks that arrive, not the clock: a microphone that
        # stops while the speakers play delivered nothing, not silence.
        self._zeros_s = 0.0
        self._silence_seconds = SILENCE_SECONDS
        # The device number the stream was opened on.
        self.device: Optional[int] = None
        self._next_device_check = 0.0
        audio_devices.use_microphone(self)

    # --- lifecycle ---

    def start(self, report: bool = True) -> bool:
        """``report``: tell the user when it fails."""
        with audio_devices.lock, self._lock:
            self._close_stream()
            self._stopped = False
            # Before the attempt, not after: a failed start must leave the
            # watchdog running, otherwise one bad start (device busy at boot)
            # kills the microphone for the rest of the session.
            self._ensure_consumer()
            error = None
            try:
                device = self.device = sounddevice.default.device[0]
                info = sounddevice.query_devices(device, kind="input")
                self.device_rate = int(round(float(info["default_samplerate"]))) or SAMPLE_RATE
                self._resampler = Resampler(self.device_rate)
                self._stream = sounddevice.InputStream(
                    samplerate=self.device_rate,
                    channels=1,
                    dtype="float32",
                    blocksize=device_blocksize(self.device_rate),
                    device=device,
                    callback=self._callback,
                )
                self._stream.start()
            except Exception as e:
                error = e
            if error:
                # No device, or the system refused it: a setup problem. Told
                # outside the except, so it is not reported as a bug.
                self._close_stream()
                self.available = False
                self._error = str(error)
                if report:
                    self._report_failure()
                return False
            self.available = True
            self._reported = False
            self.printr.print(
                f"Microphone stream opened ({info['name']}, {self.device_rate} Hz).",
                color=LogType.INFO,
                server_only=True,
            )
            return True

    def _report_failure(self) -> None:
        if self._reported:
            return
        self._reported = True
        self.printr.toast_error(
            "Unable to open the microphone. Please check your microphone, "
            "anti-virus and privacy settings. Audio input will be disabled."
        )
        self.printr.print(f"Microphone: {self._error}", color=LogType.WARNING, server_only=True)

    def restart(self) -> bool:
        """After a device change: the stream is bound to the device it was
        opened on. Opened on the devices there are now, so an unplugged
        microphone is replaced instead of asked for again."""
        if audio_devices.ensure_current():
            return self.available
        if self.start(report=False):
            return True
        if audio_devices.refresh():
            return self.available
        self._report_failure()
        return False

    # What AudioDevices needs to read the device list again.

    def owns(self, stream) -> bool:
        return stream is self._stream

    @property
    def in_use(self) -> bool:
        """The user is talking into it. One that delivers nothing is not
        being interrupted, whatever key is down."""
        return user_activity.talking and self.available and not self._stalled(1.0)

    def suspend(self) -> None:
        with self._lock:
            self._close_stream()

    def resume(self) -> None:
        if not self._stopped:
            self.start()

    def set_output_busy(self, busy: bool) -> None:
        """A playback started or ended (see _output_busy)."""
        self._output_busy = busy
        if not busy and not self._stopped and self._stalled(REOPEN_AFTER_PLAYBACK_SECONDS):
            self.printr.print(
                "Microphone was silent while the speakers played; reopening the stream.",
                color=LogType.INFO,
                server_only=True,
            )
            threading.Thread(target=self.restart, name="audio-input-reopen", daemon=True).start()

    def reopen_if_silent(self) -> bool:
        """A push-to-talk clip held no speech. If the microphone has sent only
        exact zeros since well before it, the stream is dead: reopen it now
        rather than wait for the watchdog. Returns whether it did."""
        if self._stopped or self._output_busy or self._zeros_s < SILENT_CLIP_SECONDS:
            return False
        self.printr.print(
            "Microphone sent only digital silence; reopening the stream.",
            color=LogType.WARNING,
            server_only=True,
        )
        self._zeros_s = 0.0
        threading.Thread(target=self.restart, name="audio-input-reopen", daemon=True).start()
        return True

    def _stalled(self, seconds: float) -> bool:
        return time.monotonic() - self._last_block > seconds

    def _ensure_consumer(self) -> None:
        """Called under the lock. The thread runs for the whole session."""
        if self._consumer is None:
            self._consumer = threading.Thread(target=self._consume, name="audio-input", daemon=True)
            self._consumer.start()

    def stop(self) -> None:
        with audio_devices.lock, self._lock:
            self._close_stream()
            self.available = False
            self._stopped = True

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    # --- audio thread ---

    def _callback(self, indata, frames, _time, status) -> None:
        if status and status.input_overflow:
            # Frames were lost in the driver. Nothing to do but know about it.
            self.printr.print("Microphone: input overflow.", server_only=True, color=LogType.WARNING)
        try:
            self._queue.put_nowait(indata[:, 0].copy())
        except queue.Full:
            # The consumer is stuck; dropping a frame is better than blocking the
            # audio thread, which would stall every stream in the process.
            pass

    # --- consumer thread ---

    def _consume(self) -> None:
        while True:
            stalled = False
            try:
                block = self._queue.get(timeout=self._stall_seconds)
            except queue.Empty:
                stalled = True
            if stalled:
                # Outside the except: a microphone that is gone is no bug, and
                # what is logged in there goes to error reporting.
                self._on_stall()
                continue
            if block is None:
                return
            self._on_block(block)

    def _on_stall(self) -> None:
        if self._stopped or self._output_busy:
            return
        if self.available:
            self.printr.print(
                f"Microphone delivered no audio for {self._stall_seconds:.0f} s; reopening the stream.",
                color=LogType.WARNING,
                server_only=True,
            )
        # Otherwise the device was busy or missing when we last tried. Try
        # again quietly; the toast was shown on the first failure.
        self.restart()
        self._stall_seconds = min(self._stall_seconds * 2, STALL_SECONDS_MAX)

    def _on_silence(self) -> None:
        if self._stopped or self._output_busy:
            return
        self.printr.print(
            f"Microphone sent only digital silence for {self._silence_seconds:.0f} s; "
            "reopening the stream.",
            color=LogType.WARNING,
            server_only=True,
        )
        self._zeros_s = 0.0
        self._silence_seconds = min(self._silence_seconds * 2, SILENCE_SECONDS_MAX)
        self.restart()

    def _on_block(self, block: np.ndarray) -> None:
        self._last_block = time.monotonic()
        self._stall_seconds = STALL_SECONDS
        if self._last_block >= self._next_device_check:
            self._next_device_check = self._last_block + DEVICE_CHECK_SECONDS
            if audio_devices.replaced and not self._output_busy:
                audio_devices.ensure_current()
        if np.any(block):
            self._zeros_s = 0.0
            self._silence_seconds = SILENCE_SECONDS
        else:
            self._zeros_s += len(block) / self.device_rate
            if self._zeros_s >= self._silence_seconds:
                self._on_silence()
        resampler = self._resampler
        if resampler is None:
            return
        try:
            for frame in resampler.push(block):
                self.on_frame(frame)
        except Exception as e:
            self.printr.print(
                f"Audio input: frame handler failed: {e}",
                color=LogType.ERROR,
                server_only=True,
            )
