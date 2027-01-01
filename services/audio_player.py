import asyncio
from contextlib import contextmanager
import inspect
import io
import os
import wave
from os import path
from time import perf_counter
from threading import Event, Lock, Thread
from typing import Callable
import numpy as np
import soundfile as sf
import sounddevice as sd
from scipy.signal import resample
from api.enums import LogType, SoundEffect
from api.interface import SoundConfig
from services.audio.devices import OPEN_ERRORS, STOPPED_STREAM_CLOSES_IN, audio_devices
from services.audio.input import device_blocksize
from services.audio.resample import RateConverter
from services.file import get_writable_dir
from services.printr import Printr
from services.pub_sub import PubSub
from services.speech_priority import SpeechPriority, current_speech, must_yield
from services.user_activity import user_activity
from services.sound_effects import (
    get_additional_layer_file,
    get_streaming_gain_boost,
    get_sound_effects,
)

PREVIEW_OUTPUT_DIR = "audio_output"
PREVIEW_OUTPUT_FILE = "generated_audio.wav"
"""The last thing a voice said, a Wingman's answer or a preview, with its
sound effects, to listen to again or share."""

class AudioPlayer:
    def __init__(
        self,
        event_queue: asyncio.Queue,
        on_playback_started: Callable[[str], None],
        on_playback_finished: Callable[[str], None],
    ) -> None:
        self.is_playing = False
        # Counts every playback that starts, so a caller can tell whether the
        # one still playing is still its own.
        self.playback_count = 0
        # How important the playback running now is (services/speech_priority).
        self.playing_priority = SpeechPriority.ANSWER
        self.event_queue = event_queue
        self.event_loop = None
        self.stream = None
        # Stopping a stream and closing it at the same time fails on macOS
        # (AUHAL err -50) and crashes Core on Windows (access violation in
        # PortAudio): stop_playback stops, the playback thread closes, and
        # every stop, start and close of a playback stream holds this lock.
        self.stream_lock = Lock()
        self.raw_stream = None
        # How often playback was stopped. Opening the speakers takes a moment,
        # and until it is through there is no stream a stop could end. So a
        # playback notes the number when it begins and does not start when it
        # has changed by then.
        self.stops = 0
        self.wingman_name = ""
        self.playback_events = PubSub()
        self.stream_event = PubSub()
        # Mic / voice-activation state bus. Core is the sole writer.
        self.voice_events = PubSub()
        self.voice_state = None
        # What is being spoken right now; set by Wingman.play_to_user.
        self.speaking_text = ""
        self.on_playback_started = on_playback_started
        self.on_playback_finished = on_playback_finished
        self.sample_dir = path.join(
            path.abspath(path.dirname(__file__)), "../audio_samples"
        )

    def set_event_loop(self, loop: asyncio.AbstractEventLoop):
        self.event_loop = loop

    @staticmethod
    def output_rate(sample_rate: int) -> int:
        """The rate the speakers are opened at: their own. Opening them at the
        audio's rate switches the device, and on a duplex device (an EVO4, a
        headset) that cuts the microphone off the moment a wingman starts to
        speak. The audio is converted instead."""
        try:
            with audio_devices.lock:
                info = sd.query_devices(sd.default.device[1], kind="output")
            return int(round(float(info["default_samplerate"]))) or int(sample_rate)
        except Exception:
            return int(sample_rate)

    def start_playback(
        self,
        audio,
        sample_rate,
        channels,
        finished_callback,
        volume: list[float] | float,
        stops: int | None = None,
    ):
        """``stops``: self.stops when this playback was decided on, for a
        caller that gets here later, on a thread of its own."""
        if stops is None:
            stops = self.stops
        source, source_rate = audio, sample_rate

        def callback(outdata, frames, time, status):
            # this is a super hacky way to update volume while the playback is running
            local_volume = volume[0] if isinstance(volume, list) else volume
            nonlocal playhead
            chunksize = frames * channels

            # If we are at the end of the audio buffer, stop playback
            if playhead >= len(audio):
                if np.issubdtype(outdata.dtype, np.floating):
                    outdata.fill(0.0)  # Fill with zero for floats
                else:
                    outdata[:] = bytes(
                        len(outdata)
                    )  # Fill with zeros for buffer of int types
                raise sd.CallbackStop

            # Define the end of the current chunk
            end = min(playhead + chunksize, len(audio))
            current_chunk = audio[playhead:end]

            # Handle multi-channel conversion if necessary
            if channels > 1 and current_chunk.ndim == 1:
                current_chunk = np.tile(current_chunk[:, np.newaxis], (1, channels))

            # Flatten the chunk
            current_chunk = current_chunk.ravel()

            required_length = chunksize

            # Ensure current_chunk has the required length
            if len(current_chunk) < required_length:
                padding_length = required_length - len(current_chunk)
                current_chunk = np.pad(current_chunk, (0, padding_length), "constant")
            else:
                current_chunk = current_chunk[:required_length]

            # Reshape current_chunk to match outdata's shape, only if size matches
            try:
                current_chunk = current_chunk.reshape((frames, channels))
                current_chunk = current_chunk * local_volume
                if np.issubdtype(outdata.dtype, np.floating):
                    outdata[:] = current_chunk.astype(outdata.dtype)
                else:
                    outdata_bytes = current_chunk.astype(outdata.dtype).tobytes()
                    outdata_flat = np.frombuffer(outdata_bytes, dtype=outdata.dtype)
                    outdata[:] = outdata_flat.reshape(outdata.shape)
            except ValueError as e:
                print(f"Reshape error: {e}")
                outdata.fill(
                    0.0 if np.issubdtype(outdata.dtype, np.floating) else 0
                )  # Safely fill zero to avoid noise

            # Update playhead
            playhead += frames

            # Check if playback should stop (end of audio).
            # outdata already contains valid audio (+ zero-padding if
            # the chunk was shorter than the buffer), so just signal
            # sounddevice to finish after playing this buffer.
            if playhead >= len(audio):
                raise sd.CallbackStop

        # Initial playhead position
        playhead = 0
        with self.stream_lock:
            if self.stops != stops:
                return
            self.is_playing = True

        # Create and start the audio stream
        done = Event()

        def open_stream():
            nonlocal audio
            device_rate = self.output_rate(source_rate)
            audio = source
            if device_rate != source_rate:
                audio = self._resample_audio(source, source_rate, device_rate)
            return sd.OutputStream(
                samplerate=device_rate,
                channels=channels,
                blocksize=device_blocksize(device_rate),
                callback=callback,
                finished_callback=done.set,
            )

        stream = None
        try:
            # Without a callback this is a beep inside another playback, whose
            # stream stays open: nothing to wait for.
            wait = STOPPED_STREAM_CLOSES_IN if finished_callback else 0
            stream = audio_devices.open_output(open_stream, wait)
            with self.stream_lock:
                if self.stops == stops:
                    self.stream = stream
                    stream.start()
                else:
                    # stop_playback() has reset the state and told everybody.
                    stream.close()
                    return
        except Exception:
            if stream is not None:
                with self.stream_lock:
                    stream.close()
            # Nothing will play, so nothing else ends this playback: Core
            # would wait for it and not listen. Unless a newer one took over.
            if self.stream is stream and self.raw_stream is None:
                self.stream = None
                self.is_playing = False
                if finished_callback:
                    finished_callback()
            raise
        # PortAudio reports the end on its audio thread, where closing the
        # stream fails on macOS ("cannot do in current context"). So close it
        # here, once it ran out or was stopped.
        done.wait()
        with self.stream_lock:
            stream.close()
        # A newer playback may own the player by now: leave its state alone.
        if self.stream is stream:
            self.stream = None
            if finished_callback:
                finished_callback()

    async def stop_playback(self):
        # The cancel hotkey calls this whether or not anything plays, and a held
        # key repeats its key-down about 30 times a second. Reporting "finished"
        # for nothing flooded the log and the client with "Playback finished ()".
        #
        # Counted first, so a playback that is about to start either sees it or
        # has its stream in place for the stop below.
        with self.stream_lock:
            self.stops += 1
            was_playing = (
                self.is_playing or self.stream is not None or self.raw_stream is not None
            )

        stream, self.stream = self.stream, None
        if stream is not None:
            with self.stream_lock:
                try:
                    stream.stop()
                except sd.PortAudioError:
                    pass  # ran out and closed in the meantime

        # Detach before stopping: a streaming TTS may be inside write() on its
        # own thread, and that write fails once the stream stops. Detached
        # first, the writer sees it was stopped on purpose (elevenlabs.py).
        raw_stream, self.raw_stream = self.raw_stream, None
        if raw_stream is not None:
            with self.stream_lock:
                try:
                    raw_stream.stop()
                except sd.PortAudioError:
                    pass  # its writer closed it in the meantime

        self.is_playing = False
        if was_playing:
            await self.notify_playback_finished(self.wingman_name)

    def close_stream(self, stream):
        """Stop and close a streamed playback's stream, on the thread that
        plays it. stop_playback stops the same stream from Core's loop when the
        user talks over the answer; the two at once crashed Core."""
        with self.stream_lock:
            try:
                stream.stop()
            finally:
                stream.close()

    def begin(self, wingman_name: str) -> int:
        """A playback was decided on: the player counts as playing from here.
        Returns the number of stops so far, to start it with."""
        with self.stream_lock:
            self.is_playing = True
            self.wingman_name = wingman_name
            return self.stops

    def start_raw_stream(self, stream, stops: int) -> bool:
        """Make this the playback's stream and start it. False when playback
        was stopped since ``stops``: it stays silent then."""
        with self.stream_lock:
            if self.stops != stops:
                return False
            self.raw_stream = stream
            stream.start()
            return True

    @contextmanager
    def started(self, stream):
        """The stream's own ``with``, closed through close_stream."""
        try:
            stream.start()
            yield stream
        finally:
            self.close_stream(stream)

    async def pause_playback(self):
        with self.stream_lock:
            for stream in (self.stream, self.raw_stream):
                if stream is not None:
                    stream.stop()
        self.is_playing = False

    async def resume_playback(self):
        with self.stream_lock:
            for stream in (self.stream, self.raw_stream):
                # Closed by its playback in the meantime: nothing to resume.
                if stream is not None and not stream.closed:
                    stream.start()
        self.is_playing = True

    def _claim(self) -> bool:
        """Whether the speech about to start may start now; marks it yielded
        when not. Called where the playback would stop the one running."""
        slot = current_speech.get()
        priority = slot.priority if slot else SpeechPriority.ANSWER
        if must_yield(priority, self.is_playing, self.playing_priority, user_activity.busy):
            if slot:
                slot.yielded = True
            return False
        self.playing_priority = priority
        return True

    async def play_with_effects(
        self,
        input_data: bytes | tuple,
        config: SoundConfig,
        wingman_name: str = None,
        mixed_layer_gain_boost_db: float = -9.0,
    ):
        if isinstance(input_data, bytes):
            audio, sample_rate = self._get_audio_from_stream(input_data)
        elif isinstance(input_data, tuple):
            audio, sample_rate = input_data
        else:
            raise TypeError("Invalid input type for stream_with_effects")

        if not self._claim():
            return
        if self.is_playing:
            await self.stop_playback()

        sound_effects = get_sound_effects(config)

        for sound_effect in sound_effects:
            audio = sound_effect(audio, sample_rate)

        mixed_layer_file = None
        for effect in config.effects:
            if not mixed_layer_file:
                mixed_layer_file = get_additional_layer_file(effect)

        if mixed_layer_file:
            audio = self._mix_in_layer(
                audio, sample_rate, mixed_layer_file, mixed_layer_gain_boost_db
            )

        contains_high_end_radio = SoundEffect.HIGH_END_RADIO in config.effects
        if contains_high_end_radio:
            audio = self._add_wav_effect(audio, sample_rate, "Radio_Static_Beep.wav")

        if config.play_beep:
            audio = self._add_wav_effect(audio, sample_rate, "beep.wav")
        elif config.play_beep_apollo:
            audio = self._add_wav_effect(audio, sample_rate, "Apollo_Beep.wav")

        channels = audio.shape[1] if audio.ndim > 1 else 1

        try:
            self._save_generated_audio(audio, sample_rate)
        except Exception:
            pass

        def finished_callback():
            self.is_playing = False
            if self.event_queue is not None and callable(self.on_playback_finished):
                finished_event = (self.on_playback_finished, wingman_name)
                coroutine = self.event_queue.put(finished_event)
                if self.event_loop:
                    asyncio.run_coroutine_threadsafe(coroutine, self.event_loop)

        stops = self.begin(wingman_name)
        self.playback_count += 1
        Thread(
            target=self.start_playback,
            args=(audio, sample_rate, channels, finished_callback, config.volume, stops),
        ).start()

        # Stopped already: "finished" is out, and nothing would end a "started".
        if self.stops == stops:
            await self.notify_playback_started(wingman_name)

    async def notify_playback_started(
        self, wingman_name: str, publish_event: bool = True
    ):
        if publish_event:
            await self.playback_events.publish("started", wingman_name)
        if callable(self.on_playback_started):
            await self.on_playback_started(wingman_name)

    async def notify_playback_finished(
        self, wingman_name: str, publish_event: bool = True
    ):
        if publish_event:
            await self.playback_events.publish("finished", wingman_name)
        if callable(self.on_playback_finished):
            await self.on_playback_finished(wingman_name)

    def _dump_playback_debug(self, out, events, rate, channels, dtype) -> None:
        """WINGMAN_AUDIO_DEBUG=1: what the speakers really got, every callback,
        as playback_debug.wav, and every short callback in the log."""
        try:
            audio = np.frombuffer(b"".join(out), dtype=dtype)
            if channels > 1:
                audio = audio.reshape(-1, channels)
            sf.write(path.join(get_writable_dir(PREVIEW_OUTPUT_DIR), "playback_debug.wav"), audio, rate)
            short = [e for e in events if e[0] == "cb" and e[2] < e[3]]
            flagged = [e for e in events if e[0] == "cb" and e[5]]
            Printr().print(
                f"Playback debug: {len([e for e in events if e[0] == 'cb'])} callbacks, "
                f"{len(short)} short (ran dry) at "
                + ", ".join(f"{e[1]:.3f}s ({e[2]}/{e[3]} bytes, {e[4]} queued)" for e in short[:10])
                + f"; PortAudio flags {[(round(e[1], 3), e[5]) for e in flagged[:10]]}",
                color=LogType.WARNING,
                server_only=True,
            )
        except Exception as e:
            Printr().print(f"Playback debug failed: {e}", color=LogType.WARNING, server_only=True)

    def _save_generated_audio(self, audio: np.ndarray, sample_rate: int) -> None:
        """Fire-and-forget save of what the voice said (PREVIEW_OUTPUT_FILE).

        Runs on a daemon thread with an isolated copy of the buffer so it
        can never block playback start or race with the playback callback.
        Any failure is logged and swallowed — this is a best-effort bonus.
        """
        try:
            audio_snapshot = audio.copy()
        except Exception:
            return

        def _worker():
            try:
                file_path = path.join(
                    get_writable_dir(PREVIEW_OUTPUT_DIR), PREVIEW_OUTPUT_FILE
                )
                sf.write(file_path, audio_snapshot, sample_rate)
            except Exception as e:
                try:
                    Printr().print(
                        f"Failed to save preview audio: {e}",
                        color=LogType.WARNING,
                        server_only=True,
                    )
                except Exception:
                    pass

        try:
            Thread(target=_worker, daemon=True).start()
        except Exception:
            pass

    def play_wav_sample(self, audio_sample_file: str, volume: float):
        file_path = path.join(self.sample_dir, audio_sample_file)
        self.play_wav(file_path, volume)

    def play_wav(self, audio_file: str, volume: list[float] | float):
        audio, sample_rate = self.get_audio_from_file(audio_file)
        with wave.open(audio_file, "rb") as audio_file:
            num_channels = audio_file.getnchannels()
        self.start_playback(audio, sample_rate, num_channels, None, volume)

    def play_mp3(self, audio_sample_file: str, volume: list[float] | float):
        audio, sample_rate = self.get_audio_from_file(audio_sample_file)
        self.start_playback(audio, sample_rate, 2, None, volume)

    async def play_audio_file(
        self,
        filename: str,
        volume: list[float] | float,
        wingman_name: str = None,
        publish_event: bool = True,
    ):
        await self.notify_playback_started(wingman_name, publish_event)
        if filename.endswith(".mp3"):
            self.play_mp3(filename, volume)
        elif filename.endswith(".wav"):
            self.play_wav(filename, volume)
        await self.notify_playback_finished(wingman_name, publish_event)

    def get_audio_from_file(self, filename: str) -> tuple:
        audio, sample_rate = sf.read(filename, dtype="float32")
        return audio, sample_rate

    def _get_audio_from_stream(self, stream: bytes) -> tuple:
        audio, sample_rate = sf.read(io.BytesIO(stream), dtype="float32")
        return audio, sample_rate

    def _add_wav_effect(
        self, audio: np.ndarray, sample_rate: int, audio_sample_file: str
    ) -> np.ndarray:
        beep_audio, beep_sample_rate = self.get_audio_from_file(
            path.join(self.sample_dir, audio_sample_file)
        )

        # Resample the beep sound if necessary to match the sample rate of 'audio'
        if beep_sample_rate != sample_rate:
            beep_audio = self._resample_audio(beep_audio, beep_sample_rate, sample_rate)

        # Ensure beep_audio has the same number of channels as 'audio'
        if beep_audio.ndim == 1 and audio.ndim == 2:
            beep_audio = np.tile(beep_audio[:, np.newaxis], (1, audio.shape[1]))

        if beep_audio.ndim == 2 and audio.ndim == 1:
            audio = audio[:, np.newaxis]

        # Concatenate the beep sound to the start and end of the audio
        audio_with_beeps = np.concatenate((beep_audio, audio, beep_audio), axis=0)

        return audio_with_beeps

    def _resample_audio(
        self, audio: np.ndarray, original_sample_rate: int, target_sample_rate: int
    ) -> np.ndarray:
        # Calculate the number of samples after resampling
        num_original_samples = audio.shape[0]
        num_target_samples = int(
            round(num_original_samples * target_sample_rate / original_sample_rate)
        )
        # Use scipy.signal resample method to resample the audio to the target sample rate
        resampled_audio = resample(audio, num_target_samples)

        return resampled_audio

    def _mix_in_layer(
        self,
        audio: np.ndarray,
        sample_rate: int,
        mix_layer_file: str,
        mix_layer_gain_boost_db: float = 0.0,
    ) -> np.ndarray:
        noise_audio, noise_sample_rate = self.get_audio_from_file(
            path.join(self.sample_dir, mix_layer_file)
        )

        if noise_sample_rate != sample_rate:
            noise_audio = self._resample_audio(
                noise_audio, noise_sample_rate, sample_rate
            )

        # Ensure both audio and noise_audio have compatible shapes for addition
        if noise_audio.ndim == 1:
            noise_audio = noise_audio[:, None]

        if audio.ndim == 1:
            audio = audio[:, None]

        if noise_audio.shape[1] != audio.shape[1]:
            noise_audio = np.tile(noise_audio, (1, audio.shape[1]))

        # Ensure noise_audio length matches audio length
        if len(noise_audio) < len(audio):
            repeat_count = int(np.ceil(len(audio) / len(noise_audio)))
            noise_audio = np.tile(noise_audio, (repeat_count, 1))[: len(audio)]

        noise_audio = noise_audio[: len(audio)]

        # Convert gain boost from dB to amplitude factor
        amplitude_factor = 10 ** (mix_layer_gain_boost_db / 20)

        # Apply volume scaling to the mixed-in layer
        audio_with_noise = audio + amplitude_factor * noise_audio
        return audio_with_noise

    async def stream_with_effects(
        self,
        buffer_callback,
        config: SoundConfig,
        wingman_name: str,
        mix_layer_gain_boost_db: float = 0.0,
        buffer_size=2048,
        sample_rate=16000,
        channels=1,
        dtype="int16",
        use_gain_boost=False,
        prebuffer_ms: int = 0,
    ):
        """Play audio as a provider delivers it.

        ``buffer_callback`` fills the bytearray it is handed and returns how
        many bytes it wrote, 0 at the end. It may be a coroutine function, so a
        provider that has to wait for its next chunk does not block the event
        loop while it does.

        ``prebuffer_ms`` holds the speakers back until that much audio is
        queued. A provider that makes audio barely faster than real time
        otherwise runs dry at its first pause and the speakers click.
        """
        # Decided before the device opens: a line that must wait does not
        # touch the output at all.
        if not self._claim():
            return
        stops = self.stops
        buffer = bytearray()
        # The loop below appends while PortAudio's thread takes from the front.
        # Without the lock, and with the front taken by rebinding the name
        # (buffer = buffer[n:]), a block appended between the copy and the
        # assignment was lost: measured 2026-09-23, 43-171 ms missing in 5 of
        # 6 Pocket TTS previews - the short break mid-sentence.
        buffer_lock = Lock()
        # Set when the stream is opened: they depend on the device.
        device_rate, converters, prebuffer_bytes = sample_rate, [], 0
        stream_finished = False
        data_received = False
        playing = prebuffer_ms <= 0
        mixed_pos = 0

        mix_layer_file = None
        for effect in config.effects:
            if not mix_layer_file:
                mix_layer_file = get_additional_layer_file(effect)
                # if we boost the actual audio, we need to boost the mixed layer as well
                if use_gain_boost:
                    mix_layer_gain_boost_db += get_streaming_gain_boost(effect)

        if mix_layer_file:
            noise_audio, noise_sample_rate = self.get_audio_from_file(
                path.join(self.sample_dir, mix_layer_file)
            )
            if noise_sample_rate != sample_rate:
                noise_audio = self._resample_audio(
                    noise_audio, noise_sample_rate, sample_rate
                )
            if channels > 1 and noise_audio.ndim == 1:
                noise_audio = np.tile(noise_audio[:, None], (1, channels))
            noise_audio = noise_audio.flatten()

        def get_mixed_chunk(length):
            nonlocal mixed_pos, noise_audio
            chunk = np.zeros(length, dtype=np.float32)
            remaining = length
            while remaining > 0:
                if mixed_pos >= len(noise_audio):
                    mixed_pos = 0
                end_pos = min(len(noise_audio), mixed_pos + remaining)

                num_samples_to_copy = end_pos - mixed_pos
                if num_samples_to_copy > remaining:
                    num_samples_to_copy = remaining

                chunk[length - remaining : length - remaining + num_samples_to_copy] = (
                    noise_audio[mixed_pos : (mixed_pos + num_samples_to_copy)]
                )
                remaining -= num_samples_to_copy
                mixed_pos = mixed_pos + num_samples_to_copy
            return chunk

        debug = os.environ.get("WINGMAN_AUDIO_DEBUG") == "1"
        debug_t0 = perf_counter()
        debug_out: list[bytes] = []
        debug_events: list[tuple] = []

        def callback(outdata, frames, time, status):
            nonlocal stream_finished, data_received, playing
            # Silence first, always. The stream starts before the voice
            # provider has delivered its first chunk, and PortAudio hands
            # the callback a buffer that still holds the previous playback:
            # left as it is, that plays as a burst of noise.
            outdata[:] = bytes(len(outdata))
            num_elements = frames * channels
            byte_size = np.dtype(dtype).itemsize
            with buffer_lock:
                if data_received and len(buffer) == 0:
                    stream_finished = True
                    return
                if not playing:
                    if not data_received and len(buffer) < prebuffer_bytes:
                        return
                    playing = True
                # Taken out in place, so an append can never land in a copy.
                taken = bytes(buffer[: num_elements * byte_size])
                del buffer[: num_elements * byte_size]
                if debug:
                    debug_events.append(("cb", perf_counter() - debug_t0, len(taken),
                                         num_elements * byte_size, len(buffer), str(status)))

            if taken:
                data_chunk = np.frombuffer(taken, dtype=dtype).astype(np.float32)

                if len(data_chunk) < num_elements:
                    data_chunk = np.pad(
                        data_chunk, (0, num_elements - len(data_chunk)), "constant"
                    )

                if channels > 1 and data_chunk.ndim == 1:
                    data_chunk = np.tile(data_chunk[:, None], (1, channels)).flatten()

                data_chunk = data_chunk[: frames * channels]

                # Already mixed and at the playback volume: the loop below
                # does both before it fills the buffer. Doing them here again
                # played the radio noise twice and the volume squared (0.5
                # came out as 0.25), measured 2026-09-23.
                data_chunk_bytes = data_chunk.flatten().astype(dtype).tobytes()
                outdata[: len(data_chunk_bytes)] = data_chunk_bytes[: len(outdata)]
            if debug and playing:
                debug_out.append(bytes(outdata))

        def open_stream():
            nonlocal device_rate, converters, prebuffer_bytes
            device_rate = self.output_rate(sample_rate)
            converters = [RateConverter(sample_rate, device_rate) for _ in range(channels)]
            # ``buffer`` holds audio at the device rate.
            prebuffer_bytes = (
                device_rate * channels * np.dtype(dtype).itemsize * prebuffer_ms // 1000
            )
            return sd.RawOutputStream(
                samplerate=device_rate,
                channels=channels,
                dtype=dtype,
                blocksize=device_blocksize(device_rate),
                callback=callback,
            )

        async def fill(target: bytearray) -> int:
            filled = buffer_callback(target)
            if inspect.isawaitable(filled):
                filled = await filled
            return filled

        def to_device_rate(chunk: np.ndarray) -> np.ndarray:
            if device_rate == sample_rate:
                return chunk
            if channels == 1:
                return converters[0].convert(chunk)
            planes = chunk.reshape(-1, channels)
            converted = [converters[c].convert(planes[:, c]) for c in range(channels)]
            return np.stack(converted, axis=1).reshape(-1)

        # The devices are only read again when nothing plays, and the one the
        # current playback runs on may be the one that is gone.
        async def end_current_playback():
            nonlocal stops
            stops += 1  # this one is ours
            await self.stop_playback()
            await audio_devices.others_closed()

        if self.is_playing and audio_devices.outdated:
            await end_current_playback()
        try:
            opened = audio_devices.open_output(open_stream, wait=0)
        except OPEN_ERRORS:
            if not self.is_playing:
                raise
            await end_current_playback()
            opened = audio_devices.open_output(open_stream, wait=0)

        with self.started(opened) as stream:
            if self.is_playing:
                stops += 1
                await self.stop_playback()

            with self.stream_lock:
                if self.stops != stops:
                    return
                self.raw_stream = stream
                self.is_playing = True
            self.playback_count += 1
            # stop_playback() reports "finished" with self.wingman_name, so it
            # must track the raw-stream playback too, not just start_playback().
            self.wingman_name = wingman_name
            await self.notify_playback_started(wingman_name)
            if self.raw_stream is not stream:
                # Stopped while the start was announced; stop_playback()
                # already reset state and notified listeners.
                return

            if config.play_beep:
                self.play_wav_sample("beep.wav", config.volume)
            elif config.play_beep_apollo:
                self.play_wav_sample("Apollo_Beep.wav", config.volume)

            contains_high_end_radio = SoundEffect.HIGH_END_RADIO in config.effects
            if contains_high_end_radio:
                self.play_wav_sample("Radio_Static_Beep.wav", config.volume)

            sound_effects = get_sound_effects(
                config=config, use_gain_boost=use_gain_boost
            )
            spoken_chunks: list[np.ndarray] = []
            audio_buffer = bytearray(buffer_size)
            filled_size = await fill(audio_buffer)
            while filled_size > 0 and self.raw_stream is stream:
                data_in_numpy = np.frombuffer(
                    audio_buffer[:filled_size], dtype=dtype
                ).astype(np.float32)

                for sound_effect in sound_effects:
                    data_in_numpy = sound_effect(
                        data_in_numpy, sample_rate, reset=False
                    )

                if mix_layer_file:
                    noise_chunk = get_mixed_chunk(len(data_in_numpy))
                    # Convert gain boost from dB to amplitude factor
                    amplitude_factor = 10 ** (mix_layer_gain_boost_db / 20)
                    data_in_numpy = data_in_numpy + noise_chunk * amplitude_factor

                # Snapshot post-effects, post-mix audio for the generated
                # audio file before per-playback volume is baked in (matches
                # play_with_effects).
                spoken_chunks.append(data_in_numpy)

                data_in_numpy = data_in_numpy * config.volume
                # Listeners on the event (the client, an ESP32) get the audio
                # as the provider made it; the speakers get it at their rate.
                processed_buffer = data_in_numpy.astype(dtype).tobytes()
                converted = to_device_rate(data_in_numpy).astype(dtype).tobytes()
                with buffer_lock:
                    buffer.extend(converted)
                    if debug:
                        debug_events.append(("fill", perf_counter() - debug_t0, len(converted), len(buffer)))
                await self.stream_event.publish("audio", processed_buffer)
                filled_size = await fill(audio_buffer)

            data_received = True

            if spoken_chunks:
                try:
                    full = np.concatenate(spoken_chunks)
                    # data_in_numpy holds int-range floats (from int dtype frombuffer);
                    # scale to [-1, 1] so the saved float WAV plays at correct level.
                    np_dtype = np.dtype(dtype)
                    if np.issubdtype(np_dtype, np.integer):
                        full = full / float(np.iinfo(np_dtype).max)
                    if channels > 1:
                        full = full.reshape(-1, channels)
                    self._save_generated_audio(full.astype(np.float32), sample_rate)
                except Exception:
                    pass
            # stop_playback() detaches raw_stream and kills the audio callback,
            # so stream_finished would never turn True — bail out then. Async
            # sleep keeps the owning event loop responsive while draining.
            while not stream_finished and self.raw_stream is stream:
                await asyncio.sleep(0.1)

            if debug and debug_out:
                self._dump_playback_debug(debug_out, debug_events, device_rate, channels, dtype)
            if self.raw_stream is not stream:
                # Interrupted via stop_playback(), which already reset state
                # and notified listeners. Skip the trailing beeps.
                return
            self.raw_stream = None

            contains_high_end_radio = SoundEffect.HIGH_END_RADIO in config.effects
            if contains_high_end_radio:
                self.play_wav_sample("Radio_Static_Beep.wav", config.volume)

            if config.play_beep:
                self.play_wav_sample("beep.wav", config.volume)
            elif config.play_beep_apollo:
                self.play_wav_sample("Apollo_Beep.wav", config.volume)

            self.is_playing = False
            await self.notify_playback_finished(wingman_name)
