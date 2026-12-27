from copy import deepcopy
from os import path
from typing import Awaitable, Callable, Optional
from fastapi import APIRouter
from api.enums import LogType, SpokenLanguage, SttProvider, ToastType
from api.interface import (
    AudioSettings,
    AudioDeviceSettings,
    SettingsConfig,
)
from providers.parakeet import Parakeet
from providers.xvasynth import XVASynth
from providers.pocket_tts import PocketTTS
from services.binding_owners import (
    SETTINGS_SLOTS,
    announce,
    get_slot,
    settings_owner,
    take_from_settings,
)
from services.input_bindings import added_bindings
from services.config_manager import ConfigManager
from services.local_ai_service import LocalAiService
from services.audio.devices import audio_devices
from services import other_language
from services import elevated_input
from services.config_service import ConfigService
from services.spoken_language import LANGUAGE_NAMES
from services.wingman_default_voices import (
    apply_default_voices,
    switch_to_azure_for_language,
)
from services.printr import Printr
from services.pub_sub import PubSub


def device_index(device, kind: str) -> int | None:
    """A sounddevice index for `device`: an index, None (system default) or the
    AudioDeviceSettings (name + host API) the settings store. A device that is
    gone resolves to None."""
    return audio_devices.index_of(device, kind)


class SettingsService:
    def __init__(self, config_manager: ConfigManager, config_service: ConfigService):
        self.printr = Printr()
        self.config_manager = config_manager
        self.config_service = config_service
        self.converted_audio_settings = False
        # The device numbers the client was given with the settings.
        self._audio_for_client = AudioSettings()
        self.get_settings()
        self.settings_events = PubSub()
        self.parakeet: Parakeet = None
        self.xvasynth: XVASynth = None
        self.pocket_tts: PocketTTS = None
        self.local_ai_service: LocalAiService = None
        # Injected by WingmanCore to surface STT download/init progress via
        # the shared LOADING_CONFIG indicator during runtime settings changes.
        # ``stt_status_callback`` broadcasts per-step progress, ``stt_done_callback``
        # flips the state back to READY once the switch finishes.
        self.stt_status_callback: Optional[
            Callable[[str, Optional[float]], Awaitable[None]]
        ] = None
        self.stt_done_callback: Optional[Callable[[], Awaitable[None]]] = None
        # Injected by WingmanCore. The settings page holds the stt block it
        # loaded and posts all of it back on the next change, so a word added
        # by a wingman tool has to reach an open page or it is written away.
        self.vocabulary_changed_callback: Optional[Callable[[list[str]], None]] = None

        self.router = APIRouter()
        tags = ["settings"]

        self.router.add_api_route(
            methods=["GET"],
            path="/settings",
            endpoint=self.get_settings,
            response_model=SettingsConfig,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/settings",
            endpoint=self.save_settings,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/settings/audio-devices",
            endpoint=self.set_audio_devices,
            tags=tags,
        )

    def initialize(
        self,
        parakeet: Parakeet,
        xvasynth: XVASynth,
        pocket_tts: PocketTTS,
        local_ai_service: LocalAiService = None,
        stt_provider_manager=None,
    ):
        self.parakeet = parakeet
        self.xvasynth = xvasynth
        self.pocket_tts = pocket_tts
        self.local_ai_service = local_ai_service
        self.stt_provider_manager = stt_provider_manager

    # --- speech vocabulary ---

    def add_vocabulary(self, entries: list[str]) -> list[str]:
        """Add entries ("Hurston" or "Houston=Hurston"), persist, return what
        was new. Used by the wingman tools and the skill facade."""
        from services.audio.vocabulary import format_entry, parse_entry

        current = list(self.settings.stt.vocabulary or [])
        known = {e.lower() for e in current}
        added: list[str] = []
        for raw in entries:
            correct, heard = parse_entry(raw)
            entry = format_entry(correct, heard)
            if len(correct) < 3 or entry.lower() in known:
                continue
            current.append(entry)
            known.add(entry.lower())
            added.append(entry)
        if added:
            self.settings.stt.vocabulary = current
            self.config_manager.save_settings_config()
            self.printr.print(
                f"Speech vocabulary: added {', '.join(added)}", server_only=True, color=LogType.INFO
            )
            self._announce_vocabulary()
        return added

    def seed_vocabulary(self) -> list[str]:
        """Put the names people say every day into the list, once: every
        wingman of every configuration, and the signed-in user. Runs at start
        and after login; the list dedupes, so a second run adds nothing."""
        names: list[str] = []
        for config_dir in self.config_manager.get_config_dirs():
            if getattr(config_dir, "is_deleted", False):
                continue
            for wingman_file in self.config_manager.get_wingmen_configs(config_dir):
                if getattr(wingman_file, "is_deleted", False):
                    continue
                raw = self.config_manager.read_config(
                    path.join(self.config_manager.config_dir, config_dir.directory, wingman_file.file)
                )
                name = (raw or {}).get("name") or wingman_file.name
                if name:
                    names.append(str(name))
        if self.settings.user_name:
            names.append(self.settings.user_name)
        return self.add_vocabulary(names)

    def remove_vocabulary(self, words: list[str]) -> int:
        """Drop every entry whose correct spelling or heard form matches."""
        from services.audio.vocabulary import parse_entry

        drop = {" ".join(w.split()).lower() for w in words if w}
        current = list(self.settings.stt.vocabulary or [])
        kept = [
            e for e in current
            if parse_entry(e)[0].lower() not in drop
            and (parse_entry(e)[1] or "").lower() not in drop
            and e.lower() not in drop
        ]
        removed = len(current) - len(kept)
        if removed:
            self.settings.stt.vocabulary = kept
            self.config_manager.save_settings_config()
            self.printr.print(
                f"Speech vocabulary: removed {removed} entries", server_only=True, color=LogType.INFO
            )
            self._announce_vocabulary()
        return removed

    def _announce_vocabulary(self) -> None:
        """Tell an open settings page what the list looks like now."""
        if self.vocabulary_changed_callback:
            self.vocabulary_changed_callback(list(self.settings.stt.vocabulary or []))

    @property
    def settings(self):
        """Always the object the config manager holds. Migration at start
        replaces that object; a reference taken before it would write into
        a settings copy that is never saved."""
        return self.config_manager.settings_config

    # GET /settings
    def get_settings(self):
        """The client works with device numbers. The settings themselves keep
        the names: a number is another device after the next change, and a
        device that is not connected has none."""
        self._audio_for_client = self._get_audio_settings_indexed(
            not self.converted_audio_settings
        )
        self.converted_audio_settings = True
        return self.config_manager.settings_config.model_copy(
            update={"audio": self._audio_for_client}
        )

    # POST /settings
    async def save_settings(self, settings: SettingsConfig):
        old = deepcopy(self.config_manager.settings_config)
        await self._give_recorded_bindings_one_owner(settings, old)

        # Speech-to-text. One block for every wingman and both ways of talking.
        old_stt = old.stt
        new_stt = settings.stt
        # The edits to a bundled hotword list are written by their own
        # endpoint. The settings page holds the block it loaded, so taking its
        # copy here would throw away every edit made since - keep ours.
        new_stt.preset_overrides = old_stt.preset_overrides
        # The shared providers hold a reference to their settings object;
        # hand them the new one before anything reads it.
        self.parakeet.settings = new_stt.parakeet
        self.config_manager.settings_config.stt = new_stt

        reload_needed = new_stt.provider != old_stt.provider
        if new_stt.provider == SttProvider.PARAKEET:
            old_pk, new_pk = old_stt.parakeet, new_stt.parakeet
            reload_needed = reload_needed or (
                old_pk.execution_provider != new_pk.execution_provider
                or old_pk.run_locally != new_pk.run_locally
            )
        if reload_needed and self.stt_provider_manager:
            # Let the manager unload the old model and download/load the new one.
            try:
                await self.stt_provider_manager.switch_provider(
                    new_stt.provider, on_status=self.stt_status_callback
                )
            finally:
                if self.stt_done_callback:
                    await self.stt_done_callback()
            self.printr.print(
                f"Speech-to-text provider: {new_stt.provider.value}.",
                server_only=True,
            )

        # audio devices
        await self._save_audio_devices(settings.audio or AudioSettings())

        # XVASynth
        if not self.xvasynth:
            self.printr.toast_error(
                "XVASynth is not initialized. Please run SettingsService.initialize()",
            )
            return
        self.xvasynth.update_settings(settings=settings.xvasynth)
        self.config_manager.settings_config.xvasynth = settings.xvasynth

        # PocketTTS
        if not self.pocket_tts:
            self.printr.toast_error(
                "PocketTTS is not initialized. Please run SettingsService.initialize()",
            )
            return
        # The spoken language picks the Pocket TTS model, so a new language
        # reloads it like a new quality does.
        self.config_manager.settings_config.spoken_language = settings.spoken_language
        self.config_manager.settings_config.other_language = settings.other_language
        self.pocket_tts.update_settings(
            settings=settings.pocket_tts, spoken_language=settings.spoken_language
        )
        self.config_manager.settings_config.pocket_tts = settings.pocket_tts
        if settings.spoken_language != old.spoken_language:
            self.printr.print(
                f"Spoken language: {settings.spoken_language.value}. "
                f"Pocket TTS model: {self.pocket_tts.model_id}.",
                server_only=True,
                color=LogType.INFO,
            )
            # Back from another language: the Wingmen it moved to Inworld
            # speak through Pocket TTS again (services/other_language.py).
            restored = []
            if (
                old.spoken_language == SpokenLanguage.OTHER
                and settings.spoken_language != SpokenLanguage.OTHER
            ):
                restored = other_language.restore_wingmen(self.config_manager)
            # Shipped Wingmen still on a default voice follow the language.
            changed = apply_default_voices(
                self.config_manager,
                self.config_manager.app_root_path,
                settings.spoken_language.value,
            )
            # Pocket TTS is the default for English only: for another language
            # the Wingmen still on it with a default voice move to Azure.
            moved = switch_to_azure_for_language(
                self.config_manager,
                self.config_manager.app_root_path,
                settings.spoken_language.value,
            )
            if moved:
                wingmen = [m for m in moved if m != "defaults"] or ["all Wingmen using the defaults"]
                await self.printr.print_async(
                    f"Spoken language {LANGUAGE_NAMES.get(settings.spoken_language, settings.spoken_language.value)}: "
                    f"these Wingmen now speak with Azure voices: {', '.join(wingmen)}.",
                    color=LogType.INFO,
                )
            # Also without a Tower: before sign-in the config is already parsed,
            # and the Tower starts from that copy, not from the rewritten files.
            if changed or restored or moved:
                await self.config_service.load_config(
                    self.config_service.current_config_dir
                )

        # Local AI (llama.cpp)
        if self.local_ai_service:
            await self.local_ai_service.update_settings_async(settings.llama_cpp)
            self.config_manager.settings_config.llama_cpp = settings.llama_cpp

        # Decision model. Nothing to react to: the gates read the switches and
        # the provider on every call, so the next utterance follows them
        # without a restart.
        self.config_manager.settings_config.decision_model = settings.decision_model

        # voice activation
        self.config_manager.settings_config.voice_activation = settings.voice_activation

        if settings.voice_activation.enabled != old.voice_activation.enabled:
            await self.settings_events.publish(
                "voice_activation_changed", settings.voice_activation.enabled
            )
            self.printr.print(
                f"Voice activation {'enabled' if settings.voice_activation.enabled else 'disabled'}.",
                server_only=True,
            )

        new_va, old_va = settings.voice_activation, old.voice_activation
        if any(
            getattr(new_va, field) != getattr(old_va, field)
            for field in (
                "sensitivity", "end_pause_ms", "max_utterance_s", "min_speech_ms",
                "pre_roll_ms", "listen_while_speaking", "stop_words",
            )
        ):
            await self.settings_events.publish(
                "va_settings_changed", settings.voice_activation
            )
            self.printr.print("Voice Activation settings changed.", server_only=True)

        # rest
        self.config_manager.settings_config.wingman_pro = settings.wingman_pro
        if self.local_ai_service:
            # The cloud support model talks to whatever base_url this holds.
            self.local_ai_service.update_subscription(settings.wingman_pro)
        self.config_manager.settings_config.debug_mode = settings.debug_mode
        self.config_manager.settings_config.streamer_mode = settings.streamer_mode
        self.config_manager.settings_config.show_token_count = settings.show_token_count
        self.config_manager.settings_config.filler_responses = settings.filler_responses
        if settings.elevated_input != self.config_manager.settings_config.elevated_input:
            self.config_manager.settings_config.elevated_input = settings.elevated_input
            elevated_input.apply(settings.elevated_input)
        self.config_manager.settings_config.pronunciation = settings.pronunciation

        # Bindings that belong to no wingman: shut up and global push-to-talk.
        # Mute came in with voice_activation above.
        self.config_manager.settings_config.cancel_tts_bindings = settings.cancel_tts_bindings
        self.config_manager.settings_config.global_ptt_bindings = settings.global_ptt_bindings
        if (
            settings.cancel_tts_bindings != old.cancel_tts_bindings
            or settings.global_ptt_bindings != old.global_ptt_bindings
            or settings.voice_activation.mute_toggle_bindings
            != old.voice_activation.mute_toggle_bindings
        ):
            # A new mouse or joystick button needs its hook now, not after a restart.
            await self.settings_events.publish("input_bindings_changed", None)

        # HUD server. hud_profiles are not taken from the page: they have their
        # own endpoints (/hud/profiles) and a drag in the preview changes them
        # while the page is open.
        self.config_manager.settings_config.hud_server = settings.hud_server
        if settings.hud_server != old.hud_server:
            await self.settings_events.publish(
                "hud_server_settings_changed", settings.hud_server
            )

        # Star Citizen: the game folder, and the log reader that reads it
        self.config_manager.settings_config.star_citizen = settings.star_citizen
        self.config_manager.settings_config.sc_gamelog = settings.sc_gamelog
        self.config_manager.settings_config.sc_telemetry = settings.sc_telemetry
        # star_citizen as a whole: the answer "I play" starts or stops it too.
        if (
            settings.sc_gamelog != old.sc_gamelog
            or settings.star_citizen != old.star_citizen
        ):
            await self.settings_events.publish(
                "sc_gamelog_settings_changed", settings
            )
        if (
            settings.sc_telemetry != old.sc_telemetry
            or settings.star_citizen != old.star_citizen
        ):
            await self.settings_events.publish(
                "sc_telemetry_settings_changed", settings
            )

        # save the config file
        self.config_manager.save_settings_config()

        # update running wingmen (tower is None while a config (re)loads or failed to load)
        if self.config_service.tower:
            for wingman in self.config_service.tower.wingmen:
                await wingman.update_settings(
                    settings=self.config_manager.settings_config
                )

    async def _give_recorded_bindings_one_owner(
        self, settings: SettingsConfig, old: SettingsConfig
    ) -> None:
        """A key just recorded for push-to-talk for all Wingmen, shut up or
        mute is that one's now: the other lists and every Wingman's
        push-to-talk lose it. These keys work in every config, so the Wingmen
        of every config lose it."""
        for slot in SETTINGS_SLOTS:
            recorded = added_bindings(get_slot(settings, slot), get_slot(old, slot))
            if not recorded:
                continue
            lost = take_from_settings(settings, recorded, keep=slot)
            lost += await self.config_service.take_bindings_from_wingmen(
                recorded, self.config_manager.get_config_dirs()
            )
            if lost:
                announce(settings_owner(slot), lost)

    def save_settings_to_disk(self):
        """Persist current settings to disk without triggering provider updates."""
        self.config_manager.save_settings_config()

    def apply_audio_devices(self):
        """Use the stored devices."""
        stored = self.config_manager.settings_config.audio
        if stored is not None:
            named = self._named(stored)
            self.config_manager.settings_config.audio = named
            audio_devices.choose(named.input, named.output)

    async def _save_audio_devices(self, posted: AudioSettings):
        """The client sends all settings with every change, the device numbers
        as it got them. Only a side the user changed is taken over: the other
        one may be a device that is not connected, which the client shows as
        the system default."""
        given = self._audio_for_client
        if posted == given:
            return
        stored = self.config_manager.settings_config.audio or AudioSettings()
        devices = {}
        for kind in ("input", "output"):
            device = getattr(posted, kind)
            if device == getattr(given, kind):
                device = getattr(stored, kind)
            elif isinstance(device, int):
                device = audio_devices.choice_of_client(device, kind)
            devices[kind] = device
        await self.set_audio_devices(devices["input"], devices["output"])
        self._audio_for_client = posted

    async def set_audio_devices(
        self,
        input_device: Optional[int | AudioDeviceSettings] = None,
        output_device: Optional[int | AudioDeviceSettings] = None,
    ):
        """Each side is a number, the stored name + host API, or None for the
        system default. A stored device that is not connected stays chosen; the
        system default stands in for it."""
        input_settings, output_settings = audio_devices.choose(
            input_device, output_device
        )
        self.config_manager.settings_config.audio = AudioSettings(
            input=input_settings,
            output=output_settings,
        )

        await self.settings_events.publish(
            "audio_devices_changed",
            (
                audio_devices.index_of(input_settings, "input"),
                audio_devices.index_of(output_settings, "output"),
            ),
        )
        self.printr.print("Audio devices changed.", server_only=True)

    def _get_audio_settings_indexed(self, write: bool = True) -> AudioSettings:
        """The stored devices as numbers, None where the system default is
        used. ``write``: say in the log which ones, and store a number left by
        an older version as the name it stands for."""
        stored = self.config_manager.settings_config.audio
        if stored is None:
            return AudioSettings()

        named = self._named(stored)
        indexed = AudioSettings(
            input=device_index(named.input, "input"),
            output=device_index(named.output, "output"),
        )
        if write:
            for kind in ("input", "output"):
                self._log_audio_device(
                    kind,
                    getattr(stored, kind),
                    getattr(named, kind),
                    getattr(indexed, kind),
                )
            if named != stored:
                self.config_manager.settings_config.audio = named
                self.config_manager.save_settings_config()
                self.printr.print("Audio settings updated.", server_only=True)
        return indexed

    @staticmethod
    def _named(audio: AudioSettings) -> AudioSettings:
        """Numbers replaced by names. A number that is no such device (any
        more) becomes the system default."""

        def named(device, kind):
            if not isinstance(device, int):
                return device
            try:
                choice = audio_devices.choice_at(device, kind)
            except ValueError:
                return None
            settings = AudioDeviceSettings(name=choice.name, hostapi=choice.hostapi)
            return settings if device_index(settings, kind) is not None else None

        return AudioSettings(
            input=named(audio.input, "input"), output=named(audio.output, "output")
        )

    def _log_audio_device(self, kind: str, stored, named, index) -> None:
        if stored is None:
            text = f"No {kind} device set. Using default."
        elif index is None:
            name = f" '{named.name}'" if named else ""
            self.printr.print(
                f"Configured {kind} device{name} not found. Using default.",
                toast=ToastType.NORMAL,
                color=LogType.WARNING,
                server_only=True,
            )
            return
        else:
            text = f"Using {kind} device '{named.name}'."
        self.printr.print(text, color=LogType.INFO, server_only=True)
