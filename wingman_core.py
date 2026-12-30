import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
import platform
import re
import threading
import time
from typing import Optional
import pygame
from google.genai import types
from fastapi import APIRouter, Body, File, Form, HTTPException, UploadFile
import requests
import sounddevice as sd
from showinfm import show_in_file_manager
import keyboard.keyboard as keyboard
import mouse.mouse as mouse
from api.commands import (
    AudioLibraryPlaybackFinishedCommand,
    CoreStateChangedCommand,
    HudProfilesChangedCommand,
    LogCommand,
    ScGameLogStateChangedCommand,
    ScTelemetryStateChangedCommand,
    SttVocabularyChangedCommand,
    VoiceActivationMutedCommand,
)
from api.enums import (
    ConversationProvider,
    DecisionModelProvider,
    CommandTag,
    CoreState,
    LocalAiMode,
    LogSource,
    LogType,
    SpokenLanguage,
    SttProvider,
    WingmanInitializationErrorType,
)
from api.interface import (
    ScGameLogStatus,
    ScTelemetryCatalogField,
    CockpitLibraryState,
    CockpitLibraryUpdate,
    ObsSendResult,
    ObsSource,
    ObsState,
    ScTelemetryLive,
    ScTelemetryPanel,
    ScTelemetryTrends,
    ScSimulatorStatus,
    ScSimulatorUpdate,
    ScTelemetryStatus,
    StarCitizenActionInfo,
    SettingsConfig,
    StarCitizenGameFolder,
    StarCitizenSetup,
    AudioDevice,
    AudioFile,
    AvatarGenerationRequest,
    AvatarPrompt,
    AvatarPromptRequest,
    AvatarVariant,
    BenchmarkResult,
    CommandJoystickConfig,
    InputBinding,
    Config,
    ConfigWithDirInfo,
    CoreStatusResponse,
    ElevenlabsModel,
    ImageStylePrompt,
    MemoryEntryResponse,
    MemoryUpdateRequest,
    MicStatusResponse,
    OpenRouterEndpointResult,
    DetectContextSizeRequest,
    MemorySuiteRequest,
    PlaygroundChatRequest,
    ParakeetSttConfig,
    PocketTTSConfig,
    PocketTTSPreloadResult,
    SoundConfig,
    PresetOverride,
    PronunciationPreset,
    OtherLanguageOption,
    OtherLanguageReport,
    OtherLanguageSetting,
    PronunciationRule,
    SttTestResult,
    SubscriptionRoutes,
    SubscriptionTtsModels,
    VocabularyPreset,
    TestConnectionResult,
    VoiceActivationSettings,
    WingmanInitializationError,
)
from providers.elevenlabs import ElevenLabs
from providers.parakeet import Parakeet
from providers.google import GoogleGenAI
from providers.llama_cpp_provider import LlamaCppProvider
from providers.llama_cpp_remote import LlamaCppRemote
from providers.wingman_support import WingmanSupport
from providers.xvasynth import XVASynth
from providers.pocket_tts import PocketTTS
from wingmen.open_ai_wingman import OpenAiWingman
from wingmen.wingman import Wingman
from services import other_language
from services.file import (
    get_writable_dir,
    get_audio_library_dir,
    get_custom_voices_dir,
    get_custom_skills_dir,
    get_models_dir,
    get_pocket_tts_models_dir,
    get_prompt,
)
from services.audio.device_names import with_full_names
from services.audio.devices import audio_devices
from services.backstory import parse_enhanced_backstory
from services.model_downloader import ModelDownloader
from services.cockpit_library import CockpitLibrary, Conflict, TooLarge
from services.lan_address import lan_addresses
from services.left_behind import is_left_behind
from services.provider_errors import report_failed_lookup
from services.sc_gamelog.service import ScGameLogService
from services.sc_telemetry.service import ScTelemetryService
from services.star_citizen.game_folder import inspect_game_folder
from services.star_citizen.setup import StarCitizenSetupService, log_reader_on, telemetry_on
from services.star_citizen.setup import summary as star_citizen_summary
from services import avatar_studio
from services.stt_provider_manager import SttProviderManager
from services.stt_service import SttService
from services.local_ai_service import LocalAiService
from services.token_utils import count_tokens
from services.local_model_manager import LocalModelManager
from services.voice_service import VoiceService
from services.settings_service import SettingsService
from services.config_service import ConfigService
from services.hud_service import HudService
from services.audio_player import AudioPlayer
from services.audio_library import AudioLibrary
from services.benchmark import Benchmark
from services.image_processing import process_images, validate_image_mime
from services.model_metadata import conversation_model_id, get_model_metadata_service
from services.audio import (
    AudioInput,
    GateParams,
    ListenController,
    ANY_WINGMAN,
    ListenState,
    SileroVad,
    TranscriptionWorker,
    Utterance,
    VoiceGate,
)
from services.audio.transcription_worker import RECORDING_PATH
from services.audio.vocabulary import apply_override, diff_override, list_presets, load_preset, spoken_names
from services.config_manager import ConfigManager
from services import input_bindings
from services.decision_gate import DecisionGate
from services import speech_text
from services.printr import Printr
from services.user_activity import user_activity
from services.secret_keeper import SecretKeeper
from services.system_manager import LOCAL_VERSION, SystemManager
from services.tower import Tower
from services.websocket_user import WebSocketUser
from hud_server.server import HudServer
from hud_server.openxr import sync_layer
from hud_server.platform import hud_supported, unsupported_reason
from hud_server.validation import validate_hud_settings, get_invalid_summary

# Share of a transcript's words that must occur in what the wingman is saying
# for the transcript to count as the wingman's own voice.
ECHO_RATIO = 0.6
# Fewer words of the user's own than this, next to a mostly echoed sentence,
# are misheard echo, not the user.
MIN_OWN_WORDS = 3
# Words the microphone picks up from the speakers come as a piece of the
# wingman's sentence. A shorter run is the user using the same words:
# "I meant landing" against an answer that said "meant landing" lost both.
MIN_ECHO_RUN = 3
# "Stop" said while the wingman is still thinking: the answer that starts
# within this many seconds is cut off right away instead of being played.
STOP_AHEAD_SECONDS = 6.0
# How long the global push-to-talk key must be held before the client shows
# a recording. Its default is the period: a typed one is up well before this.
GLOBAL_PTT_ANNOUNCE_S = 0.3
# A push-to-talk press (key down to the clip being dropped, which includes the
# release grace) shorter than this is a tap, not a try to talk: a silent
# microphone is not reopened for it. Keys like Delete get tapped all the time.
SILENT_MIC_MIN_PRESS_S = 1.0


def _key_source(key) -> str:
    """What identifies a key while it is held. The scan code, not the name:
    the hook may name the same key differently on the way down and up
    ("shift" against "left shift"), and a release under another name would
    leave the key held for good. With the extended flag, since left and right
    Ctrl share a scan code on Windows."""
    scan_code, extended = input_bindings.held_key(key)
    return f"key:{scan_code}:{int(extended)}"


def _words(text: str) -> list[str]:
    return re.findall(r"[a-zäöüßàâçéèêëîïôûùüÿñáíóú']+", text.lower())


class SubscriptionNotSignedIn(Exception):
    """Core has no device token yet, so it cannot ask the subscription backend."""


class JoystickRecordingReplaced(Exception):
    """The user started another recording before this one had a button."""


class WingmanCore(WebSocketUser):
    def __init__(
        self,
        config_manager: ConfigManager,
        app_root_path: str,
        app_is_bundled: bool,
        system_manager: SystemManager,
    ):
        self.printr = Printr()
        self.app_root_path = app_root_path
        speech_text.configure(app_root_path)
        self.system_manager = system_manager
        self.is_client_logged_in: bool = False
        self.client_plan: str = "Free"
        self.client_was_signed_in = False
        """Somebody signed in since Core started (services/attribution.py)."""
        self._started_at = time.monotonic()
        self.client_account_name: str = ""

        self.router = APIRouter()
        tags = ["core"]
        self.router.add_api_route(
            methods=["GET"],
            path="/audio-devices",
            endpoint=self.get_audio_devices,
            response_model=list[AudioDevice],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/voice-activation/mute",
            endpoint=self.start_voice_recognition,
            tags=tags,
        )
        # The client's mute toggle starts from this instead of guessing: with
        # voice activation on, Core listens from the start, and a fresh client
        # used to show "muted" until the first click.
        self.router.add_api_route(
            methods=["GET"],
            path="/voice-activation/status",
            endpoint=self.get_mic_status,
            response_model=MicStatusResponse,
            tags=tags,
        )
        # Bundled word lists per game, switched on with a toggle and editable:
        # the user's edits are stored as a diff so an updated bundle still lands.
        self.router.add_api_route(
            methods=["GET"],
            path="/sc-gamelog/status",
            endpoint=self.get_sc_gamelog_status,
            response_model=ScGameLogStatus,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/sc-telemetry/status",
            endpoint=self.get_sc_telemetry_status,
            response_model=ScTelemetryStatus,
            tags=tags,
        )
        self.router.add_api_route("/sc-telemetry/actions", self.get_sc_actions, methods=["GET"],
                                  response_model=list[StarCitizenActionInfo], tags=tags)
        self.router.add_api_route("/sc-telemetry/retry", self.retry_sc_telemetry, methods=["POST"], tags=tags)
        self.router.add_api_route("/sc-telemetry/panels", self.get_sc_telemetry_panels, methods=["GET"],
                                  response_model=list[ScTelemetryPanel], tags=tags)
        self.router.add_api_route("/sc-telemetry/trends", self.get_sc_telemetry_trends, methods=["GET"],
                                  response_model=ScTelemetryTrends, tags=tags)
        self.router.add_api_route("/sc-telemetry/simulator", self.get_sc_simulator, methods=["GET"],
                                  response_model=ScSimulatorStatus, tags=tags)
        self.router.add_api_route("/sc-telemetry/simulator", self.update_sc_simulator, methods=["POST"],
                                  response_model=ScSimulatorStatus, tags=tags)
        self.router.add_api_route("/sc-telemetry/live", self.get_sc_telemetry_live, methods=["GET"],
                                  response_model=ScTelemetryLive, tags=tags)
        self.router.add_api_route("/cockpit/library", self.get_cockpit_library, methods=["GET"],
                                  response_model=CockpitLibraryState, tags=tags)
        self.router.add_api_route("/cockpit/library", self.save_cockpit_library, methods=["PUT"],
                                  response_model=CockpitLibraryState, tags=tags)
        self.router.add_api_route("/cockpit/obs", self.get_obs_state, methods=["GET"],
                                  response_model=ObsState, tags=tags)
        self.router.add_api_route("/cockpit/obs", self.send_cockpit_to_obs, methods=["POST"],
                                  response_model=ObsSendResult, tags=tags)
        self.router.add_api_route("/network/addresses", self.get_network_addresses, methods=["GET"],
                                  response_model=list[str], tags=tags)
        self.router.add_api_route("/sc-telemetry/simulator/live", self.get_sc_simulator_live, methods=["GET"],
                                  response_model=ScTelemetryLive, tags=tags)
        self.router.add_api_route("/sc-telemetry/preview", self.get_sc_telemetry_preview, methods=["GET"],
                                  response_model=ScTelemetryLive, tags=tags)
        self.router.add_api_route("/sc-telemetry/fields", self.get_sc_telemetry_fields, methods=["GET"],
                                  response_model=list[ScTelemetryCatalogField], tags=tags)
        self.router.add_api_route("/sc-telemetry/setup", self.setup_sc_telemetry, methods=["POST"], tags=tags)
        self.router.add_api_route("/action-confirmation", self.answer_action, methods=["POST"], tags=tags)
        self._sc_setup_lock = asyncio.Lock()
        # The Star Citizen step of the first-start setup. Its switches are
        # the normal skill and MCP toggles.
        self.router.add_api_route(
            methods=["GET"],
            path="/star-citizen/game-folder",
            endpoint=self.check_star_citizen_game_folder,
            response_model=StarCitizenGameFolder,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/star-citizen/setup",
            endpoint=self.get_star_citizen_setup,
            response_model=StarCitizenSetup,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/star-citizen/plays",
            endpoint=self.set_plays_star_citizen,
            response_model=StarCitizenSetup,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/stt/vocabulary/presets",
            endpoint=self.get_stt_vocabulary_presets,
            response_model=list[VocabularyPreset],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/stt/vocabulary/presets/{preset_id}",
            endpoint=self.get_stt_vocabulary_preset,
            response_model=list[str],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["PUT"],
            path="/stt/vocabulary/presets/{preset_id}",
            endpoint=self.put_stt_vocabulary_preset,
            response_model=list[str],
            tags=tags,
        )
        # How the voice says what the chat shows: bundled lists per game, and
        # a preview of the rewritten text for the settings page.
        self.router.add_api_route(
            methods=["GET"],
            path="/tts/pronunciation/presets",
            endpoint=self.get_pronunciation_presets,
            response_model=list[PronunciationPreset],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/tts/pronunciation/presets/{preset_id}",
            endpoint=self.get_pronunciation_preset,
            response_model=list[PronunciationRule],
            tags=tags,
        )
        # A language beyond the seven Wingman supports end to end.
        self.router.add_api_route(
            methods=["GET"],
            path="/spoken_language/others",
            endpoint=self.get_other_languages,
            response_model=list[OtherLanguageOption],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/spoken_language/resolve",
            endpoint=self.resolve_other_language,
            response_model=Optional[OtherLanguageSetting],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/spoken_language/other",
            endpoint=self.set_other_language,
            response_model=OtherLanguageReport,
            tags=tags,
        )
        # The microphone test in Settings: hold, speak, release, read the text.
        self.router.add_api_route(
            methods=["POST"],
            path="/stt/test/start",
            endpoint=self.start_stt_test,
            response_model=bool,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/stt/test/stop",
            endpoint=self.stop_stt_test,
            response_model=Optional[SttTestResult],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/startup-errors",
            endpoint=self.get_startup_errors,
            response_model=list[WingmanInitializationError],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/stop-playback",
            endpoint=self.stop_playback,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/send-text-to-wingman",
            endpoint=self.send_text_to_wingman,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/start-recording-for-wingman",
            endpoint=self.start_recording_for_wingman,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/stop-recording-for-wingman",
            endpoint=self.stop_recording_for_wingman,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/ask-wingman-conversation-provider",
            endpoint=self.ask_wingman_conversation_provider,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/generate-image",
            endpoint=self.generate_image,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/image-style-prompts",
            endpoint=self.get_image_style_prompts,
            response_model=list[ImageStylePrompt],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/avatar-prompt",
            endpoint=self.write_avatar_prompt,
            response_model=AvatarPrompt,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/avatar-variants",
            endpoint=self.get_avatar_variants,
            response_model=list[AvatarVariant],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/avatar-variants",
            endpoint=self.generate_avatar_variant,
            response_model=AvatarVariant,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["DELETE"],
            path="/avatar-variants",
            endpoint=self.delete_avatar_variant,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/send-audio-to-wingman",
            endpoint=self.send_audio_to_wingman,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/reset-conversation-history",
            endpoint=self.reset_conversation_history,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/condense-conversation",
            endpoint=self.condense_conversation,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/wingman-context",
            response_model=str,
            endpoint=self.get_wingman_context,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/wingman-conversation",
            response_model=list[dict],
            endpoint=self.get_wingman_conversation,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/xvasynth/start",
            endpoint=self.start_xvasynth,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/xvasynth/stop",
            endpoint=self.stop_xvasynth,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/xvsynth/model_dirs",
            response_model=list[str],
            endpoint=self.get_xvasynth_model_dirs,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/xvsynth/voices",
            response_model=list[str],
            endpoint=self.get_xvasynth_voices,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/pocket_tts/start",
            endpoint=self.start_pocket_tts,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/pocket_tts/stop",
            endpoint=self.stop_pocket_tts,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/pocket_tts/status",
            endpoint=self.get_pocket_tts_status,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/pocket_tts/models",
            endpoint=self.get_pocket_tts_models,
            tags=tags,
        )

        # Feeds the model picker. This was removed by accident together with the
        # region route on 2026-09-10, which left the picker showing nothing but
        # the stored value.
        self.router.add_api_route(
            methods=["GET"],
            path="/models/wingman-pro",
            response_model=list,
            endpoint=self.get_wingman_pro_models,
            tags=tags,
        )

        # The second lane: the small model behind memory and summarisation.
        self.router.add_api_route(
            methods=["GET"],
            path="/models/wingman-pro/support",
            response_model=list,
            endpoint=self.get_wingman_support_models,
            tags=tags,
        )

        # The models behind the plan's fixed roles (transcription, speech,
        # images, the over-allowance chat model), named on the provider cards.
        self.router.add_api_route(
            methods=["GET"],
            path="/models/wingman-pro/routes",
            response_model=SubscriptionRoutes,
            endpoint=self.get_wingman_routes,
            tags=tags,
        )

        # The plan's TTS models (Azure, Inworld), with locks and usage factor,
        # so the client knows which provider tile to offer.
        self.router.add_api_route(
            methods=["GET"],
            path="/models/wingman-pro/tts",
            response_model=SubscriptionTtsModels,
            endpoint=self.get_wingman_tts_models,
            tags=tags,
        )

        # Same story: handlers that exist but were never reachable, so the
        # client called methods its generated API did not have.
        self.router.add_api_route(
            methods=["POST"],
            path="/local-ai/enhance-backstory",
            endpoint=self.api_enhance_backstory,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/audio-library/generate-sfx/elevenlabs",
            endpoint=self.generate_sfx_elevenlabs,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/elevenlabs/subscription-data",
            endpoint=self.get_elevenlabs_subscription_data,
            tags=tags,
        )

        # The "test connection" buttons in Settings call these. The handlers
        # existed but were never registered, so every one of those buttons hit
        # a method the generated client did not have.
        for test_path, test_endpoint in (
            ("/settings/test/parakeet", self.test_parakeet),
            ("/settings/test/xvasynth", self.test_xvasynth),
            ("/settings/test/pocket-tts", self.test_pocket_tts),
            ("/settings/test/local-ai-support", self.test_local_ai_support),
            ("/settings/test/local-ai-embed", self.test_local_ai_embed),
            ("/settings/test/hud-server", self.test_hud_server),
            ("/settings/test/openai-compatible-tts", self.test_openai_compatible_tts),
            ("/settings/test/decision-model", self.test_decision_model),
        ):
            self.router.add_api_route(
                methods=["POST"],
                path=test_path,
                endpoint=test_endpoint,
                tags=tags,
            )
        self.router.add_api_route(
            methods=["POST"],
            path="/pocket_tts/preload_voice",
            response_model=PocketTTSPreloadResult,
            endpoint=self.preload_pocket_tts_voice,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/pocket_tts/precompute_voices",
            endpoint=self.precompute_pocket_tts_voices,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/open-filemanager/pocket-tts-models",
            endpoint=self.open_pocket_tts_models_directory,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/voices/preprocess",
            endpoint=self.preprocess_custom_voice,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/open-filemanager",
            endpoint=self.open_file_manager,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/open-filemanager/config",
            endpoint=self.open_config_directory,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/open-filemanager/logs",
            endpoint=self.open_logs_directory,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/open-filemanager/audio-library",
            endpoint=self.open_audio_library_directory,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/open-filemanager/custom-voices",
            endpoint=self.open_custom_voices_directory,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/open-filemanager/local-models",
            endpoint=self.open_local_models_directory,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/open-filemanager/custom-skills",
            endpoint=self.open_custom_skills_directory,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/models/openrouter",
            response_model=list,
            endpoint=self.get_openrouter_models,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/models/openrouter/decisions",
            response_model=list,
            endpoint=self.get_openrouter_decision_models,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/models/decision-model-server",
            response_model=list[str],
            endpoint=self.get_decision_model_server_models,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/models/openrouter/endpoints",
            response_model=Optional[OpenRouterEndpointResult],
            endpoint=self.get_openrouter_model_endpoints,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/models/groq",
            response_model=list,
            endpoint=self.get_groq_models,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/models/cerebras",
            response_model=list,
            endpoint=self.get_cerebras_models,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/models/xai",
            response_model=list,
            endpoint=self.get_xai_models,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/models/mistral",
            response_model=list,
            endpoint=self.get_mistral_models,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/models/openai",
            response_model=list,
            endpoint=self.get_openai_models,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/models/elevenlabs",
            response_model=list[ElevenlabsModel],
            endpoint=self.get_elevenlabs_models,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/models/google",
            response_model=list[types.Model],
            endpoint=self.get_google_models,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/models/metadata",
            endpoint=self.get_model_metadata_all,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/models/metadata/{model_id:path}",
            endpoint=self.get_model_metadata,
            tags=tags,
        )
        # TODO: Refactor - move these to a new AudioLibrary service:
        self.router.add_api_route(
            methods=["GET"],
            path="/audio-library",
            response_model=list[AudioFile],
            endpoint=self.get_audio_library,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/audio-library/play",
            endpoint=self.play_from_audio_library,
            tags=tags,
        )
        # ── Local AI Routes ──────────────────────────────────────────
        self.router.add_api_route(
            methods=["GET"],
            path="/settings/local-ai/status",
            endpoint=self.get_local_ai_status,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/settings/local-ai/download-models",
            endpoint=self.download_local_ai_models,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/settings/local-ai/backends",
            endpoint=self.get_local_ai_backends,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/settings/local-ai/support-models",
            endpoint=self.get_local_ai_support_models,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/settings/local-ai/embed-models",
            endpoint=self.get_local_ai_embed_models,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/settings/local-ai/playground/chat",
            endpoint=self.playground_chat,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/settings/local-ai/playground/embed",
            endpoint=self.playground_embed,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/settings/local-ai/playground/benchmark",
            endpoint=self.playground_benchmark,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/settings/local-ai/playground/prompts",
            endpoint=self.playground_list_prompts,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/settings/local-ai/playground/presets",
            endpoint=self.playground_list_presets,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/settings/local-ai/detect-context-size",
            endpoint=self.detect_remote_context_size,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/settings/local-ai/playground/memory-scenarios",
            endpoint=self.playground_list_memory_scenarios,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/settings/local-ai/playground/memory-suite",
            endpoint=self.playground_run_memory_scenario,
            tags=tags,
        )

        self.router.add_api_route(
            methods=["GET"],
            path="/memories/{wingman_name}",
            endpoint=self.get_memories,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["PUT"],
            path="/memories/{entry_id}",
            endpoint=self.update_memory,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["DELETE"],
            path="/memories/{entry_id}",
            endpoint=self.delete_memory,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["DELETE"],
            path="/memories/{wingman_name}/all",
            endpoint=self.clear_memories,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/memories/{wingman_name}/test-extraction",
            endpoint=self.test_memory_extraction,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/memories/{wingman_name}/consolidate",
            endpoint=self.consolidate_memories,
            tags=tags,
        )

        self.config_manager = config_manager
        self.config_manager.perform_hardware_scan(self.system_manager)
        self.config_service = ConfigService(config_manager=config_manager)

        # HUD profiles and the shared HUD containers (_initialize_tower tells it
        # which config's Wingmen load)
        self.hud_service = HudService()
        self.hud_service.configure(config_manager, self.config_service)
        self.hud_service.broadcast_state = self._broadcast_hud_profiles
        self.hud_service.run_on_main_loop = self._run_on_main_loop

        self.config_service.config_events.subscribe(
            "config_loaded", self.initialize_tower
        )
        self.config_service.config_events.subscribe(
            "wingman_config_saved", self.on_wingman_config_saved
        )

        self.secret_keeper: SecretKeeper = SecretKeeper()

        self.event_queue = asyncio.Queue()
        self.audio_player = AudioPlayer(
            event_queue=self.event_queue,
            on_playback_started=self.on_playback_started,
            on_playback_finished=self.on_playback_finished,
        )
        self.audio_library = AudioLibrary(
            callback_playback_finished=self.on_audio_library_playback_finished,
        )

        self.tower: Tower = None
        self.cockpit_library = CockpitLibrary()

        # HUD Server
        self._hud_server: Optional[HudServer] = None

        self.is_started = False
        self.core_state: CoreState = CoreState.STARTING
        self._last_logged_state: Optional[CoreState] = None
        self.core_state_message: str | None = None
        self.core_state_progress: float | None = None
        self.startup_errors: list[WingmanInitializationError] = []
        self.tower_errors: list[WingmanInitializationError] = []
        # One Tower build at a time: a language change during sign-in reloads
        # the config while the sign-in is about to build the Tower itself.
        self._tower_lock = asyncio.Lock()

        self.key_events = {}
        # When "stop" was last said with nothing playing; see _on_transcript.
        self._stop_requested_at = 0.0

        # Joystick thread management
        self._joystick_thread: Optional[threading.Thread] = None
        self._joystick_loop: Optional[asyncio.AbstractEventLoop] = None
        self._joystick_task: Optional[asyncio.Task] = None
        self._joystick_configs: list = []
        self._mouse_hook_registered: bool = False
        self._joystick_recording_active: bool = False
        self._joystick_recording_event: Optional[threading.Event] = None
        self._joystick_recording_result: Optional[dict] = None

        self.settings_service = SettingsService(
            config_manager=config_manager, config_service=self.config_service
        )
        self.star_citizen_setup = StarCitizenSetupService(
            config_service=self.config_service, settings_service=self.settings_service
        )
        # Surface STT download/init progress during runtime settings switches
        # via the same LOADING_CONFIG indicator used at startup; flip back to
        # READY when the switch finishes.
        self.settings_service.stt_status_callback = self._broadcast_loading_status
        self.settings_service.stt_done_callback = self._broadcast_ready
        self.settings_service.vocabulary_changed_callback = self._broadcast_vocabulary
        self.settings_service.settings_events.subscribe(
            "input_bindings_changed", self.on_input_bindings_changed
        )
        # Picks the wingman for a global push-to-talk sentence that named none.
        self._last_answer_from: Optional[str] = None
        # Whether the global key was held long enough to show the recording.
        self._global_ptt_announced = False
        self._global_ptt_timer: Optional[threading.Timer] = None
        # When the push-to-talk key that holds the microphone went down.
        self._ptt_down_at = 0.0
        # Keyboard keys held when a joystick button went down while recording.
        self._joystick_recording_held: list = []
        self.routing_decision_gate = DecisionGate(
            wingman_name="Routing", settings=self.settings_service.settings
        )
        self.settings_service.settings_events.subscribe(
            "audio_devices_changed", self.on_audio_devices_changed
        )
        self.settings_service.settings_events.subscribe(
            "voice_activation_changed", self.set_voice_activation
        )
        self.settings_service.settings_events.subscribe(
            "va_settings_changed", self.on_va_settings_changed
        )
        self.settings_service.settings_events.subscribe(
            "hud_server_settings_changed", self._on_hud_server_settings_changed
        )
        self.settings_service.settings_events.subscribe(
            "sc_gamelog_settings_changed", self._apply_sc_gamelog_settings
        )
        ScGameLogService().status_callback = self._broadcast_sc_gamelog_status
        self.settings_service.settings_events.subscribe(
            "sc_telemetry_settings_changed", self._apply_sc_telemetry_settings
        )
        self.secret_keeper.secret_events.subscribe("secrets_saved", self._telemetry_secret_saved)
        ScTelemetryService().status_callback = self._broadcast_sc_telemetry_status
        ScTelemetryService().passphrase_callback = self._keep_sc_telemetry_passphrase

        self.parakeet = Parakeet(
            settings=self.settings_service.settings.stt.parakeet,
        )
        # Push-to-talk and voice activation both transcribe through this one.
        self.stt_service = SttService(
            settings_service=self.settings_service,
            secret_keeper=self.secret_keeper,
            parakeet=self.parakeet,
            get_hotwords=self._stt_hotwords,
            app_root_path=app_root_path,
        )
        self.xvasynth = XVASynth(settings=self.settings_service.settings.xvasynth)
        self.pocket_tts = PocketTTS(
            settings=self.settings_service.settings.pocket_tts,
            spoken_language=self.settings_service.settings.spoken_language,
            defer_load=True,
            app_root_path=app_root_path,
        )
        self.pocket_tts.on_model_reloaded = self._on_pocket_tts_reloaded
        self._main_loop: Optional[asyncio.AbstractEventLoop] = None

        # Unified model management
        self.model_downloader = ModelDownloader(models_root=get_models_dir())

        # STT provider lifecycle manager
        self.stt_provider_manager = SttProviderManager(
            settings_service=self.settings_service,
            system_manager=self.system_manager,
            model_downloader=self.model_downloader,
            parakeet=self.parakeet,
            app_root_path=app_root_path,
        )

        # Local AI (llama.cpp for summarization + embedding)
        llama_cpp_settings = self.settings_service.settings.llama_cpp
        self.local_model_manager = LocalModelManager(settings=llama_cpp_settings)
        self.llama_cpp_provider = LlamaCppProvider(
            settings=llama_cpp_settings,
            model_manager=self.local_model_manager,
        )
        self.llama_cpp_remote = LlamaCppRemote(settings=llama_cpp_settings)
        self.wingman_support = WingmanSupport(
            subscription=self.settings_service.settings.wingman_pro,
            settings=llama_cpp_settings,
        )
        self.local_ai_service = LocalAiService(
            provider=self.llama_cpp_provider,
            remote=self.llama_cpp_remote,
            cloud=self.wingman_support,
            settings=llama_cpp_settings,
        )

        self.settings_service.initialize(
            parakeet=self.parakeet,
            xvasynth=self.xvasynth,
            pocket_tts=self.pocket_tts,
            local_ai_service=self.local_ai_service,
            stt_provider_manager=self.stt_provider_manager,
        )

        self.voice_service = VoiceService(
            config_manager=self.config_manager,
            audio_player=self.audio_player,
            xvasynth=self.xvasynth,
            pocket_tts=self.pocket_tts,
        )

        self.model_metadata_service = get_model_metadata_service()

        # Microphone: one stream, one voice gate, one state machine. Push-to-talk
        # and voice activation only differ in who opens the gate.
        self.transcription_worker = TranscriptionWorker(self.stt_service)
        try:
            self.vad = SileroVad(app_root_path)
            vad, on_reset = self.vad, self.vad.reset
        except Exception as e:
            # Without the detector every frame counts as speech: push-to-talk
            # still works, voice activation would never close and stays off.
            self.printr.toast_error(f"Voice detector could not be loaded: {e}")
            self.vad = None
            vad, on_reset = (lambda _frame: 1.0), None
        self.voice_gate = VoiceGate(vad, self._gate_params(), on_reset=on_reset)
        self.listen_controller = ListenController(
            gate=self.voice_gate,
            on_utterance=self._on_utterance,
            on_clip_ahead=lambda clip: self.transcription_worker.transcribe_ahead(clip),
            on_state_changed=self._on_listen_state_changed,
            on_dropped=self._on_ptt_dropped,
            on_hold_expired=self._on_hold_expired,
        )
        self.listen_controller.set_listen_while_speaking(
            self.settings_service.settings.voice_activation.listen_while_speaking
        )
        self.audio_input = AudioInput(on_frame=self.listen_controller.feed)
        # Mid-sentence with voice activation counts as busy too: a game event
        # spoken now would land in the user's own transcript.
        user_activity.set_capture_probe(lambda: self.voice_gate.is_capturing)

        self.settings_service.apply_audio_devices()
        self.audio_input.start()

    async def startup(self):
        # Capture the main loop so background workers can schedule coroutines.
        self._main_loop = asyncio.get_running_loop()

        # Parakeet and Pocket TTS were built before the migration replaced the
        # settings object, so they still hold the pre-migration values (a
        # German user upgrading from 3.2.3 would get the English model).
        settings = self.settings_service.settings
        self.parakeet.settings = settings.stt.parakeet
        self.pocket_tts.settings = settings.pocket_tts
        self.pocket_tts.spoken_language = settings.spoken_language
        # The same for the audio devices.
        self.settings_service.apply_audio_devices()
        await self.on_audio_devices_changed()

        # 1. Detect hardware
        await self.set_core_state(
            CoreState.LOADING_CONFIG,
            message="Detecting hardware...",
        )
        self.system_manager.is_cuda_available()

        # 2. STT initialization (settings-aware)
        async def stt_status(message: str, progress: float | None = None):
            await self.set_core_state(
                CoreState.LOADING_CONFIG,
                message=message,
                progress=progress,
            )

        await self.stt_provider_manager.initialize(on_status=stt_status)

        # 3. Voice activation
        if self.settings_service.settings.voice_activation.enabled:
            await self.set_voice_activation(is_enabled=True)

        # The names people say every day go into the speech vocabulary: every
        # wingman of every configuration. Dedupes, so restarts add nothing.
        self.settings_service.seed_vocabulary()

        # 4. TTS initialization (settings-aware, deferred from __init__)
        pocket_settings = self.settings_service.settings.pocket_tts
        if pocket_settings.enable:
            await self.set_core_state(
                CoreState.LOADING_CONFIG,
                message="Downloading TTS model..." if pocket_settings.run_locally else "Initializing text-to-speech...",
            )
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, self.pocket_tts.deferred_init)

        # 5. Local AI init
        #
        # The support model is not downloaded here any more. It runs in the cloud
        # by default, and starting Wingman used to pull 1.28 GB of GGUF
        # unannounced — that now happens when somebody picks Local in Settings.
        #
        # The embedding model is a different matter: it is 250 MB, it feeds the
        # local vector database, and persistent memory is on by default. Skipping
        # it would leave every fresh install with memory quietly not working.
        llama_settings = self.settings_service.settings.llama_cpp
        if llama_settings.mode != LocalAiMode.SERVER:
            await self._ensure_embed_model()
            await self.set_core_state(
                CoreState.LOADING_CONFIG,
                message="Initializing Local AI...",
            )
        await self.local_ai_service.initialize()

        # 6. HUD server
        hud_settings = getattr(self.settings_service.settings, "hud_server", None)
        if hud_settings and hud_settings.enabled and hud_supported():
            await self.set_core_state(
                CoreState.LOADING_CONFIG,
                message="Starting HUD server...",
            )
        await self._start_hud_server_if_enabled()

        # 7. Star Citizen log reader and telemetry
        await self._apply_sc_gamelog_settings(self.settings_service.settings)
        await self._apply_sc_telemetry_settings(self.settings_service.settings)
        # For support: "my command is not sent" is often a switch that is off.
        self.printr.print(
            star_citizen_summary(
                self.settings_service.settings,
                bool(self.secret_keeper.secrets.get("sc_telemetry_passphrase")),
            ),
            server_only=True,
        )

    async def _apply_sc_gamelog_settings(self, settings: SettingsConfig):
        enabled = log_reader_on(settings)
        game_path = settings.star_citizen.game_path
        await ScGameLogService().apply_settings(enabled, game_path)
        # The client shows the warning with a link to the setting; this is
        # the line for the log file.
        if enabled and not inspect_game_folder(game_path).environments:
            self.printr.print(
                f"Star Citizen is not in {game_path or 'an empty folder'}: "
                "the log reader waits for a Game.log that never comes. "
                "Set the game folder in Settings > Star Citizen.",
                color=LogType.WARNING,
                server_only=True,
            )

    async def _broadcast_sc_gamelog_status(self, status: ScGameLogStatus):
        if self._connection_manager:
            await self._connection_manager.broadcast(
                ScGameLogStateChangedCommand(status=status)
            )

    # GET /sc-gamelog/status
    async def get_sc_gamelog_status(self) -> ScGameLogStatus:
        return ScGameLogService().status()

    async def _keep_sc_telemetry_passphrase(self, passphrase: str):
        self.secret_keeper.secrets["sc_telemetry_passphrase"] = passphrase
        await self.secret_keeper.save()

    async def _telemetry_secret_saved(self, secrets: dict):
        if ScTelemetryService().running:
            await self._apply_sc_telemetry_settings(self.settings_service.settings)

    async def _apply_sc_telemetry_settings(self, settings: SettingsConfig):
        # Switched off by the player: the simulator that stood in for the game stops with it.
        was_on = ScTelemetryService().enabled
        if was_on and not telemetry_on(settings) and self._sc_simulator().active:
            self.printr.print("[SC Telemetry] switched off: the simulator stops too", server_only=True)
            await self._sc_simulator().set_active(False)
        await ScTelemetryService().apply_settings(
            telemetry_on(settings), settings.star_citizen.game_path,
            port=settings.sc_telemetry.port,
            update_data=True,
            passphrase=self.secret_keeper.secrets.get("sc_telemetry_passphrase", ""),
            actions=settings.sc_telemetry.actions,
        )

    async def _broadcast_sc_telemetry_status(self, status: ScTelemetryStatus):
        if self._connection_manager:
            await self._connection_manager.broadcast(
                ScTelemetryStateChangedCommand(status=status)
            )

    # GET /sc-telemetry/status
    async def get_sc_telemetry_status(self) -> ScTelemetryStatus:
        return ScTelemetryService().status()

    # GET /sc-telemetry/live
    def get_sc_telemetry_live(self, raw: bool = False) -> ScTelemetryLive:
        """The live telemetry view: every value the game sends now, named and formatted. The client asks while
        the view is open; nothing is computed otherwise."""
        from services.sc_telemetry.live import view

        service = ScTelemetryService()
        frame = service.frame()
        status = service.status()
        player = service.player_state() or {}
        contract = service.tracked_contract()
        if frame is not None and contract and contract.get("details"):
            # Its details come once per revision; the service keeps them between frames.
            frame.setdefault("actor", {}).setdefault("state", {})["tracked_contract"] = {
                "revision": contract["revision"], "details": contract["details"]}
        return ScTelemetryLive(
            library_revision=self.cockpit_library.revision,
            attribution=self._cockpit_attribution(),
            live=frame is not None,
            vehicle=status.vehicle,
            frames=service.frames,
            age_seconds=service.last_frame_age,
            groups=view(frame),
            mode=player.get("mode"),
            situation=player.get("situation"),
            activity=player.get("activity") if frame else None,
            frame=frame if raw else None,
            **self._sc_cockpit(service),
        )

    def _sc_cockpit(self, service) -> dict:
        """The cockpit's Game.log, event log and alerts while the telemetry service reads the game, or the
        simulator in its place (whose Game.log then is the simulator's)."""
        from services.sc_gamelog.service import ScGameLogService
        from services.sc_telemetry.cockpit import from_telemetry, view

        own, alerts = service.cockpit()
        entries = [from_telemetry(event) for event in service.recent(limit=200)] + own
        controller = self._sc_simulator()
        if controller.active:
            log_state, log_events = controller.gamelog()
            source = "simulator"
        else:
            log = ScGameLogService()
            log_state, log_events, source = log.state(), log.recent(limit=200), "game"
        return view(entries, alerts, log_state, log_events, source)

    # GET /sc-telemetry/simulator/live
    def get_sc_simulator_live(self, raw: bool = False) -> ScTelemetryLive:
        """The simulator's values now, shaped like the live view, for the cockpit while the game sends nothing.
        Feeds neither the telemetry service nor the Wingmen; for that the simulator is switched active."""
        from services.sc_telemetry.live import view as live_view
        from services.sc_telemetry.situation import Situation, activity

        from services.sc_telemetry.cockpit import view as cockpit_view

        controller = self._sc_simulator()
        preview = controller.preview()
        frame = preview["frame"]
        vehicle = ((frame.get("vehicle") or {}).get("state") or {})
        entries, alerts = controller.cockpit()
        log_state, log_events = controller.gamelog()
        return ScTelemetryLive(
            library_revision=self.cockpit_library.revision,
            attribution=self._cockpit_attribution(),
            live=True,
            vehicle=vehicle.get("class_name") or None,
            frames=preview["frames"],
            age_seconds=0.0,
            groups=live_view(frame),
            mode=preview["mode"],
            situation=preview["situation"],
            activity=activity(frame, Situation(preview["mode"], preview["situation"])),
            frame=frame if raw else None,
            **cockpit_view(entries, alerts, log_state, log_events, "simulator"),
        )

    # GET /sc-telemetry/preview
    def get_sc_telemetry_preview(self, mode: str, situation: Optional[str] = None) -> ScTelemetryLive:
        """Sample values for one mode and situation, shaped like the live game's, for building cockpits without the
        game (services/sc_telemetry/preview.py). `live` is False: nothing comes from the game."""
        from services.sc_telemetry import preview
        from services.sc_telemetry.situation import Situation, activity
        from services.sc_telemetry.live import view as live_view

        from services.sc_telemetry.cockpit import CockpitWatch, view as cockpit_view
        from services.sc_telemetry.normalize import normalize

        try:
            frame = preview.frame(mode, situation)
            log_state, log_events = preview.gamelog(mode, situation)
        except ValueError as error:
            raise HTTPException(404, str(error)) from None
        vehicle = ((frame.get("vehicle") or {}).get("state") or {})
        # One frame: the alerts it shows by itself (a missile light, thin air), without the holds of a stream.
        watch = CockpitWatch()
        watch.update(normalize(frame), time.time())
        return ScTelemetryLive(
            library_revision=self.cockpit_library.revision,
            attribution=self._cockpit_attribution(),
            live=False,
            vehicle=vehicle.get("class_name") or None,
            frames=0,
            age_seconds=None,
            groups=live_view(frame),
            mode=mode,
            situation=situation or None,
            activity=activity(frame, Situation(mode, situation or None)),
            frame=None,
            **cockpit_view([], watch.alerts, log_state, log_events, "preview"),
        )

    def _cockpit_attribution(self) -> bool:
        from services.attribution import cockpit_attribution

        return cockpit_attribution(self.client_plan, self.is_client_logged_in, self.client_was_signed_in,
                                   time.monotonic() - self._started_at)

    # GET /cockpit/library
    def get_cockpit_library(self) -> CockpitLibraryState:
        """The player's cockpits, the same for every screen that shows them."""
        revision, data = self.cockpit_library.get()
        return CockpitLibraryState(revision=revision, data=data)

    # PUT /cockpit/library
    def save_cockpit_library(self, update: CockpitLibraryUpdate) -> CockpitLibraryState:
        """Keeps the changed cockpits. 409: another screen changed them since `base_revision`; read them again.
        Answers without the document, which the caller has."""
        try:
            revision = self.cockpit_library.put(update.data, update.base_revision)
        except Conflict:
            raise HTTPException(409, "The cockpits changed on another screen") from None
        except TooLarge:
            raise HTTPException(413, "The cockpits are too large") from None
        return CockpitLibraryState(revision=revision, data=None)

    # GET /cockpit/obs
    async def get_obs_state(self) -> ObsState:
        """Whether OBS on this computer is ready to take the cockpit."""
        from services.obs_remote import obs_state

        return await obs_state()

    # POST /cockpit/obs
    async def send_cockpit_to_obs(self, sources: list[ObsSource]) -> ObsSendResult:
        """Puts tiles of the cockpit, or all of it, into the current scene of OBS on this computer."""
        from services.obs_remote import send_to_obs

        try:
            return await send_to_obs(sources)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None

    # GET /network/addresses
    def get_network_addresses(self) -> list[str]:
        """Where a tablet or a second computer at home reaches this one, the likeliest address first."""
        return lan_addresses()

    # GET /sc-telemetry/fields
    def get_sc_telemetry_fields(self) -> list[ScTelemetryCatalogField]:
        """Every value the live view can show, with its group and names."""
        from services.sc_telemetry.live import catalog

        return [ScTelemetryCatalogField(id=f["id"], group=f["group"], label=f["label"],
                                        long_label=f.get("long_label") or f["label"]) for f in catalog()]

    # GET /sc-telemetry/panels
    def get_sc_telemetry_panels(self) -> list[ScTelemetryPanel]:
        """Every panel of the live view: for each mode and situation, the groups that matter in their order."""
        from services.sc_telemetry.situation import panels

        return [ScTelemetryPanel(**panel) for panel in panels()]

    # GET /sc-telemetry/trends
    def get_sc_telemetry_trends(self, seconds: float = 60) -> ScTelemetryTrends:
        """The game's debug statistics (frame rate and times, video memory, ping, packet loss, data rates, the
        server's frame rate, frame times and hitches) over the last `seconds`, at most ten minutes, one sample a
        second: for a tile that draws a value as a trend. The game sends them only while its option Game Telemetry
        Debug Info is on; `state` says whether it does."""
        return ScTelemetryTrends(**ScTelemetryService().performance(seconds))

    def _sc_simulator(self):
        """The telemetry simulator, which the cockpit switches to instead of the game."""
        from services.sc_telemetry.simulator_control import controller

        return controller

    # GET /sc-telemetry/simulator
    def get_sc_simulator(self) -> ScSimulatorStatus:
        return ScSimulatorStatus(**self._sc_simulator().status())

    # POST /sc-telemetry/simulator
    async def update_sc_simulator(self, update: ScSimulatorUpdate) -> ScSimulatorStatus:
        """Starts or stops the simulator in place of the game and moves its play head. With `mode` it first picks
        the scenario and beat that show that mode and situation and repeats that beat."""
        controller = self._sc_simulator()
        try:
            if update.mode is not None:
                controller.show(update.mode, update.situation)
            controller.simulator.update(
                scenario=update.scenario, playing=update.playing, loop=update.loop, speed=update.speed,
                beat=update.beat, seek=update.seek, repeat=update.repeat,
            )
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        if update.active is not None:
            await controller.set_active(update.active)
        return ScSimulatorStatus(**controller.status())

    def get_sc_actions(self):
        return ScTelemetryService().actions()

    async def retry_sc_telemetry(self):
        await ScTelemetryService().stop()
        await self._apply_sc_telemetry_settings(self.settings_service.settings)

    async def setup_sc_telemetry(
        self, environments: Optional[list[str]] = Body(None, embed=True), actions: Optional[bool] = Body(None, embed=True)
    ) -> list[str]:
        """Switches Game Telemetry on in the game: writes it into the user.cfg of each game version that lacks it
        (all installed ones unless named) and returns those versions. A passphrase the game has stays, and Wingman
        takes it over; `actions` defaults to the setting."""
        from services.sc_telemetry.setup import OnlyLinks, Setup, set_up_in
        from services.star_citizen.game_folder import inspect_game_folder

        def log(message: str, color: LogType = LogType.INFO) -> None:
            self.printr.print(f"[SC Telemetry setup] {message}", color=color, server_only=True)

        settings = self.settings_service.settings
        if not telemetry_on(settings):
            log("refused: telemetry is off", LogType.WARNING)
            raise HTTPException(409, "Enable telemetry first")
        game_path = settings.star_citizen.game_path
        if environments is None:
            folder = inspect_game_folder(game_path)
            environments = folder.environments
            log(
                f"game folder {game_path or '(none set)'}: "
                + (f"versions {', '.join(environments)}" if environments
                   else "exists, but holds no game version" if folder.exists else "not found")
            )
        if actions is None:
            actions = settings.sc_telemetry.actions
        async with self._sc_setup_lock:
            key = "sc_telemetry_passphrase"
            previous = self.secret_keeper.secrets.get(key)
            # Why it runs: the client asks when a version is not set up, or the actions changed.
            ready = await asyncio.to_thread(set_up_in, game_path)
            missing = [env for env in environments if env not in ready]
            log(
                f"setting up {', '.join(environments) or 'nothing'}: "
                + (f"not set up yet in {', '.join(missing)}" if missing else "set up already, checking the actions")
                + f"; actions {'on' if actions else 'off'}"
            )
            setup = None
            try:
                setup = Setup(game_path, environments, actions, previous or "")
                await asyncio.to_thread(setup.run)
                # The one that works stays; the reader also tries what the game's files hold.
                self.secret_keeper.secrets[key] = previous or setup.secret
                if not await self.secret_keeper.save():
                    raise OSError("Cannot save passphrase")
            except (OSError, ValueError) as error:
                if previous is None:
                    self.secret_keeper.secrets.pop(key, None)
                else:
                    self.secret_keeper.secrets[key] = previous
                if setup:
                    await asyncio.to_thread(setup.rollback)
                log(f"failed: {error!r}", LogType.ERROR)
                links = isinstance(error, OnlyLinks)
                await self.printr.print_async(
                    "Star Citizen telemetry could not be set up in the game: "
                    + (f"{error}. Wingman does not write through links." if links
                       else "check the game folder in Settings > Star Citizen."),
                    color=LogType.ERROR,
                )
                raise HTTPException(
                    400, str(error) if links else "Check the selected folders and write permissions"
                ) from error
            # A linked version may be set up all the same: PTU linked to LIVE reads the file just written there.
            ready = await asyncio.to_thread(set_up_in, game_path) if setup.linked else []
        left_out = {env: reason for env, reason in setup.linked.items() if env not in ready}
        if left_out:
            await self.printr.print_async(
                f"Star Citizen telemetry was not set up in {', '.join(left_out)}: {'; '.join(left_out.values())}. "
                "Wingman does not write through links.",
                color=LogType.WARNING,
            )
        missing = [env for env in missing if env not in left_out]
        if missing:
            await self.printr.print_async(
                f"Star Citizen telemetry set up in {', '.join(missing)}.", color=LogType.INFO
            )
        return [env for env in dict.fromkeys(environments) if env not in left_out]

    async def answer_action(self, wingman_name: str, proposal_id: str, approved: bool) -> bool:
        """The Yes or No button under a Wingman's question. The proposal is claimed here, under its lock, so the
        button and a spoken answer can never both run it. Running it happens on a thread of its own, like a spoken
        turn: a command waits and holds keys with blocking sleeps that must not stop Core's loop."""
        wingman = self._loaded_wingman(wingman_name)
        claimed = wingman.claim_answer(answer=approved, button=proposal_id) if wingman else None
        if not claimed:
            return False
        _proposal, outcome = claimed
        if outcome not in (True, False):
            return False

        def run():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(wingman.finish_answer(claimed))
            finally:
                loop.close()

        threading.Thread(target=run, name="wingman-answer").start()
        return True

    # GET /star-citizen/game-folder
    def check_star_citizen_game_folder(self, path: str) -> StarCitizenGameFolder:
        return self.star_citizen_setup.check_game_folder(path)

    # GET /star-citizen/setup
    def get_star_citizen_setup(self) -> StarCitizenSetup:
        return self.star_citizen_setup.get_setup()

    # POST /star-citizen/plays
    async def set_plays_star_citizen(self, plays: bool) -> StarCitizenSetup:
        return await self.star_citizen_setup.apply_answer(plays)

    def _get_validated_hud_settings(
        self, hud_settings, log_invalid: bool = True
    ) -> dict:
        """Validate HUD settings and return dict with defaults for invalid values."""
        result = validate_hud_settings(hud_settings)
        invalid = result.pop("_invalid", {})

        if log_invalid and invalid:
            self.printr.print(
                "[HUD] " + get_invalid_summary(invalid), color=LogType.INFO
            )

        return result

    @staticmethod
    def _openxr_settings(hud_settings) -> dict:
        """The settings of the HUD in VR. On only when games can get it: in a build that has the layer."""
        openxr = hud_settings.openxr
        return {**openxr.model_dump(), "enabled": sync_layer(openxr.enabled)}

    async def _start_hud_server_if_enabled(self):
        """Start the HUD server if enabled in settings."""
        hud_settings = getattr(self.settings_service.settings, "hud_server", None)
        if not hud_settings or not hud_settings.enabled:
            sync_layer(False)
            return

        if not hud_supported():
            self.printr.print(
                f"[HUD] {unsupported_reason()}",
                color=LogType.WARNING,
                server_only=True,
            )
            return

        try:
            validated = self._get_validated_hud_settings(hud_settings)
            self._hud_server = HudServer()
            # Run blocking start() in executor to avoid blocking the event loop
            loop = asyncio.get_event_loop()
            success = await loop.run_in_executor(
                None,
                self._hud_server.start,
                validated["host"],
                validated["port"],
                validated["framerate"],
                validated["layout_margin"],
                validated["layout_spacing"],
                validated["screen"],
                self._openxr_settings(hud_settings),
            )
            if not success:
                self.printr.print(
                    f"[HUD] Server failed to start on port {validated['port']}",
                    color=LogType.ERROR,
                    server_only=False,
                )
                self._hud_server = None
            else:
                await self.hud_service.attach_server(self._hud_server)
        except Exception as e:
            self.printr.print(
                f"[HUD] Server error: {e}",
                color=LogType.ERROR,
                server_only=False,
            )
            self._hud_server = None

    async def _on_hud_server_settings_changed(self, hud_settings):
        """Handle HUD server settings changes — start or stop as needed."""
        # Validate settings and apply defaults for invalid values
        validated = self._get_validated_hud_settings(hud_settings)

        should_run = (
            hud_settings is not None
            and hud_settings.enabled
            and hud_supported()
        )
        is_running = self._hud_server is not None and self._hud_server.is_running

        if should_run and not is_running:
            await self._start_hud_server_if_enabled()
        elif not should_run and is_running:
            sync_layer(False)
            await self._stop_hud_server()
        elif should_run and is_running:
            # Server already running - update settings without restart
            try:
                self._hud_server.update_settings(
                    framerate=validated["framerate"],
                    layout_margin=validated["layout_margin"],
                    layout_spacing=validated["layout_spacing"],
                    screen=validated["screen"],
                )
                self._hud_server.update_openxr(self._openxr_settings(hud_settings))
            except Exception as e:
                self.printr.print(
                    f"Error updating HUD server settings: {e}",
                    color=LogType.ERROR,
                    server_only=True,
                )

    async def _stop_hud_server(self):
        """Stop the HUD server if running."""
        if self._hud_server and self._hud_server.is_running:
            await self.hud_service.detach_server()
            await self._hud_server.stop()
            self._hud_server = None

    async def _broadcast_hud_profiles(self, state) -> None:
        if self._connection_manager:
            await self._connection_manager.broadcast(HudProfilesChangedCommand(state=state))

    async def _broadcast_loading_status(
        self, message: str, progress: float | None = None
    ) -> None:
        """Convenience wrapper: emit a LOADING_CONFIG state with a status message.

        Used as the ``stt_status_callback`` so SttProviderManager can surface
        download/init progress during runtime settings changes without needing
        a direct reference to ``set_core_state``.
        """
        await self.set_core_state(
            CoreState.LOADING_CONFIG, message=message, progress=progress
        )

    async def _broadcast_ready(self) -> None:
        """Flip core state back to READY — paired with _broadcast_loading_status."""
        await self.set_core_state(CoreState.READY)

    async def set_core_state(
        self,
        state: CoreState,
        message: str | None = None,
        progress: float | None = None,
    ) -> None:
        """Update the core state and broadcast to all connected clients.

        Args:
            state: The new CoreState
            message: Optional human-readable sub-step detail
            progress: Optional 0.0-1.0 progress for operations with known duration
        """
        self.core_state = state
        self.core_state_message = message
        self.core_state_progress = progress

        # Update is_started for backwards compatibility
        self.is_started = state == CoreState.READY

        # Broadcast state change to connected clients
        if self._connection_manager:
            command = CoreStateChangedCommand(
                state=state, message=message, progress=progress
            )
            await self._connection_manager.broadcast(command)

        # Only log actual state changes, not progress updates within the same state
        if state != self._last_logged_state:
            self._last_logged_state = state
            self.printr.print(
                f"Core state changed: {state.value}",
                color=LogType.STARTUP,
                server_only=True,
            )

    def get_status(self) -> CoreStatusResponse:
        """Get the current core status for the /ping endpoint."""
        return CoreStatusResponse(
            state=self.core_state,
            message=self.core_state_message,
            progress=self.core_state_progress,
            version=LOCAL_VERSION,
            left_behind=is_left_behind(),
        )

    def get_mic_status(self) -> MicStatusResponse:
        """Snapshot of the current mic / voice-activation state (voice_events payload)."""
        state = self.listen_controller.state
        rec_wingman = self.listen_controller.held_wingman
        rec_name = getattr(rec_wingman, "name", None) if rec_wingman else None
        rec_avatar = None
        if rec_wingman is not None:
            getter = getattr(rec_wingman, "get_avatar_path", None)
            if callable(getter):
                try:
                    rec_avatar = getter()
                except Exception:
                    rec_avatar = None
        return MicStatusResponse(
            state=state.value,
            listening=state == ListenState.ARMED,
            # The user's own mute, the same thing the broadcast sends. Holding
            # a push-to-talk key is a state of its own and must not read as
            # "unmuted" to the switch in the client.
            muted=self.listen_controller.user_muted,
            voice_activation_enabled=bool(
                self.settings_service.settings.voice_activation.enabled
            ),
            playing=bool(self.audio_player.is_playing),
            recording=state == ListenState.HELD,
            recording_wingman=rec_name,
            recording_wingman_avatar=rec_avatar,
        )

    def _run_on_main_loop(self, coro) -> None:
        """Schedule a coroutine on the main loop from any thread. The WebSocket
        connections and the ConnectionManager's asyncio.Lock belong to the main loop;
        awaiting them from a throwaway asyncio.run() loop (hotkey threads, FastAPI
        threadpool) intermittently fails or reorders sends."""
        loop = self._main_loop
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(coro, loop)
        else:
            # Pre-startup only; no clients/subscribers exist yet.
            self.ensure_async(coro)

    def _emit_voice_state(self) -> None:
        """Cache the current mic status on the shared AudioPlayer and notify subscribers.

        Routed through the main loop so subscribers run there even when called from the
        keyboard/mouse/joystick input threads (on_press/on_release)."""
        status = self.get_mic_status()
        self.audio_player.voice_state = status
        self._run_on_main_loop(self.audio_player.voice_events.publish("changed", status))

    def _settings_bindings(self) -> list[InputBinding]:
        """The bindings that belong to no wingman: shut up, mute, global PTT."""
        settings = self.settings_service.settings
        return [
            *settings.cancel_tts_bindings,
            *settings.voice_activation.mute_toggle_bindings,
            *settings.global_ptt_bindings,
        ]

    def _all_bindings(self, wingman_configs) -> list[InputBinding]:
        bindings = list(self._settings_bindings())
        for wingman_config in wingman_configs:
            bindings.extend(wingman_config.record_bindings)
        return bindings

    def is_mouse_configured(self, config: Config) -> bool:
        return input_bindings.uses_mouse(self._all_bindings(config.wingmen.values()))

    def is_joystick_configured(self, config: Config) -> bool:
        return bool(
            input_bindings.joystick_configs(self._all_bindings(config.wingmen.values()))
        )

    async def start_joysticks(self):
        # This runs on its own thread, and pygame.init() starts EVERY pygame
        # module - including the mixer, which opens an output device while
        # Core's own audio stack already holds one, and the video subsystem.
        # Only display and joystick are needed here: the loop reads joystick
        # events and never draws. pygame.event.get() refuses to work without a
        # video driver, so display is initialized but left without a window.
        #
        # On macOS the video subsystem reaches into Cocoa and sets the
        # application's main menu, which AppKit only allows on the main thread.
        # Core died with 'API misuse: setting the main menu on a non-main
        # thread' for every user who had a joystick button bound. The dummy
        # driver has no Cocoa in it. Windows and Linux keep their driver.
        if platform.system() == "Darwin":
            os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
        pygame.display.init()
        pygame.joystick.init()
        # Initialize ALL joysticks upfront so they generate events for both
        # normal operation and recording mode.
        joysticks = [
            pygame.joystick.Joystick(x) for x in range(pygame.joystick.get_count())
        ]
        for joystick in joysticks:
            joystick.init()

        running = True
        while running and pygame.joystick.get_init():
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    running = False
                elif event.type == pygame.JOYBUTTONDOWN:
                    joystick_origin = pygame.joystick.Joystick(event.joy)
                    if self._joystick_recording_active:
                        # The keys held with the button, taken on the way down:
                        # they may be let go before the button comes up.
                        self._joystick_recording_held = list(self.key_events.values())
                    # In recording mode, skip normal press handling
                    if not self._joystick_recording_active:
                        for joystick_config in self._joystick_configs:
                            if joystick_origin.get_guid() == joystick_config.guid:
                                self.on_press(
                                    joystick_config=CommandJoystickConfig(
                                        guid=joystick_config.guid, button=event.button
                                    )
                                )
                elif event.type == pygame.JOYBUTTONUP:
                    joystick_origin = pygame.joystick.Joystick(event.joy)
                    # In recording mode, capture the button press and signal the caller
                    if (
                        self._joystick_recording_active
                        and self._joystick_recording_event
                    ):
                        self._joystick_recording_result = {
                            "button": event.button,
                            "guid": joystick_origin.get_guid(),
                            "name": joystick_origin.get_name(),
                        }
                        self._joystick_recording_event.set()
                    else:
                        for joystick_config in self._joystick_configs:
                            if joystick_origin.get_guid() == joystick_config.guid:
                                self.on_release(
                                    joystick_config=CommandJoystickConfig(
                                        guid=joystick_config.guid, button=event.button
                                    )
                                )

            # Sleep longer when idle (no configs and not recording) to reduce CPU usage
            if not self._joystick_configs and not self._joystick_recording_active:
                await asyncio.sleep(0.1)
            else:
                await asyncio.sleep(0.01)

    def _build_joystick_configs(self, config: Config) -> list:
        """Build the list of joystick configs from wingman and settings config."""
        return input_bindings.joystick_configs(
            self._all_bindings(config.wingmen.values())
        )

    async def init_joystick(self, config: Config):
        # Update the configs that the joystick loop reads dynamically
        self._joystick_configs = self._build_joystick_configs(config)

        # If the thread is already running, no need to restart it.
        # The loop reads _joystick_configs on every iteration.
        if self._joystick_thread and self._joystick_thread.is_alive():
            return

        # Clear stale references from a previously dead thread
        self._joystick_thread = None
        self._joystick_loop = None
        self._joystick_task = None

        def run_async_process():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._joystick_loop = loop  # Store reference for cleanup
            try:
                self._joystick_task = loop.create_task(self.start_joysticks())

                # Stop the loop if the task finishes unexpectedly (e.g. exception)
                # so the finally block runs and the thread exits cleanly.
                def on_task_done(task):
                    if task.exception():
                        self.printr.print(
                            f"Joystick event loop error: {task.exception()}",
                            color=LogType.WARNING,
                            server_only=True,
                        )
                    loop.call_soon_threadsafe(loop.stop)

                self._joystick_task.add_done_callback(on_task_done)
                loop.run_forever()
            finally:
                # Ensure the task is cancelled and awaited before closing the loop.
                # asyncio.all_tasks() raises RuntimeError when no loop is running
                # (Python 3.10+), so we use the task reference directly instead.
                task = self._joystick_task
                if task and not task.done():
                    task.cancel()
                    try:
                        loop.run_until_complete(
                            asyncio.gather(task, return_exceptions=True)
                        )
                    except Exception:
                        pass
                loop.close()

        self._joystick_thread = threading.Thread(target=run_async_process, daemon=True)
        self._joystick_thread.name = "JoystickEventLoop"
        self._joystick_thread.start()

    async def record_joystick_action(self) -> dict | None:
        """Record a single joystick button press using the existing joystick event loop.

        If no joystick thread is running, starts one for recording.
        Returns a dict with 'button', 'guid', and 'name' keys, or None if cancelled.
        Raises JoystickRecordingReplaced when another recording starts meanwhile: only one waits for the button.
        """
        if not self._joystick_thread or not self._joystick_thread.is_alive():
            config = (
                self.tower.config if self.tower else self.config_service.current_config
            )
            await self.init_joystick(config)

        # Use a threading.Event to synchronize across event loops instead of
        # asyncio futures, which cannot be awaited from a different loop.
        self.cancel_joystick_recording()
        event = self._joystick_recording_event = threading.Event()
        self._joystick_recording_result = None
        self._joystick_recording_active = True

        try:
            # Poll the threading event from the caller's async loop
            while not event.is_set():
                await asyncio.sleep(0.01)
            if self._joystick_recording_event is not event:
                raise JoystickRecordingReplaced()
            return self._joystick_recording_result
        finally:
            # Not when another recording has started: this state is its own then.
            if self._joystick_recording_event is event:
                self._joystick_recording_active = False
                self._joystick_recording_event = None
                self._joystick_recording_result = None

    def cancel_joystick_recording(self):
        """Cancel an in-progress joystick recording."""
        self._joystick_recording_active = False
        if self._joystick_recording_event:
            self._joystick_recording_event.set()

    async def refresh_input_hooks(self):
        """Refresh mouse and joystick hooks based on current wingman configurations.

        This method should be called when a wingman's activation key (mouse button or
        joystick button) configuration changes to ensure the new keys take effect immediately.

        Note: The on_press handler already dynamically checks tower.wingmen for activation keys,
        so we only need to ensure the hooks are registered and joystick thread has latest config.
        """
        if not self.tower:
            return

        wingman_configs = [wingman.config for wingman in self.tower.wingmen]
        needs_mouse = input_bindings.uses_mouse(self._all_bindings(wingman_configs))

        # Register mouse hook if needed and not already registered
        if needs_mouse and not self._mouse_hook_registered:
            mouse.hook(self.on_mouse)
            self._mouse_hook_registered = True
            self.printr.print(
                "Mouse hook registered for new activation key.",
                color=LogType.INFO,
                server_only=True,
            )

        needs_joystick = bool(
            input_bindings.joystick_configs(self._all_bindings(wingman_configs))
        )

        joystick_running = (
            self._joystick_thread is not None and self._joystick_thread.is_alive()
        )

        if needs_joystick:
            # Update joystick configs dynamically — no thread restart needed.
            # The joystick loop reads _joystick_configs on every iteration.
            current_wingmen = {
                wingman.name: wingman.config for wingman in self.tower.wingmen
            }
            current_config = self.tower.config.model_copy(
                update={"wingmen": current_wingmen}
            )
            await self.init_joystick(current_config)
            self.printr.print(
                "Joystick hooks refreshed for new activation key.",
                color=LogType.INFO,
                server_only=True,
            )
        elif joystick_running and not needs_joystick:
            # No joystick needed anymore — clear configs so the loop idles,
            # but keep the thread alive for future recordings.
            self._joystick_configs = []

    async def on_input_bindings_changed(self, _):
        await self.refresh_input_hooks()

    async def on_wingman_config_saved(self, wingman_config):
        """Called when a wingman config is saved. Refreshes input hooks if needed."""
        await self.refresh_input_hooks()

    async def initialize_tower(self, config_dir_info: ConfigWithDirInfo):
        async with self._tower_lock:
            await self._initialize_tower(config_dir_info)

    async def _initialize_tower(self, config_dir_info: ConfigWithDirInfo):
        if not self.is_client_logged_in:
            # The config shown is another one now. The old Tower must not
            # keep answering until the user signs in again.
            await self.unload_tower()
            self.printr.print(
                "Client not logged in yet - skipping Tower initialization.",
                color=LogType.WARNING,
                server_only=True,
            )
            return

        # The HUD shows this config's profile from now on, before the Wingmen
        # load (they can take a while, or fail). A load without them shows none.
        await self.hud_service.channel_loaded(config_dir_info.config_dir.name)

        # Broadcast state change - wingmen are being initialized
        await self.set_core_state(CoreState.INITIALIZING_WINGMEN)

        await self.unload_tower()

        config = config_dir_info.config

        # Register hooks
        if self.is_mouse_configured(config):
            mouse.hook(self.on_mouse)
            self._mouse_hook_registered = True
        if self.is_joystick_configured(config):
            await self.init_joystick(config)

        # Skill pre-flight: gate eligibility once, before any Wingman loads skills.
        from services.skill_catalog import SkillCatalog
        from api.commands import SkillRegisteredCommand

        skill_catalog = SkillCatalog()
        skill_catalog.scan()
        for rec in skill_catalog.telemetry_records():
            await self._connection_manager.broadcast(SkillRegisteredCommand(**rec))

        # Auto-disable legacy/incompatible skills that are still enabled in any wingman config.
        await self.config_service.disable_ineligible_skills(
            skill_catalog.ineligible_skill_names(),
            skill_catalog.ineligible_folders(),
        )

        self.tower = Tower(
            config=config,
            config_dir=config_dir_info.config_dir,
            config_manager=self.config_manager,
            audio_player=self.audio_player,
            audio_library=self.audio_library,
            xvasynth=self.xvasynth,
            pocket_tts=self.pocket_tts,
            settings_service=self.settings_service,
            local_ai_service=self.local_ai_service,
        )
        self.tower_errors = await self.tower.instantiate_wingmen(
            self.config_manager.settings_config
        )

        for rec in skill_catalog.drain_runtime_records():
            await self._connection_manager.broadcast(SkillRegisteredCommand(**rec))

        # Only show toast errors for non-MCP errors (MCP errors are already logged in mcp_client.py)
        for error in self.tower_errors:
            if error.error_type != WingmanInitializationErrorType.MCP_CONNECTION_FAILED:
                self.printr.toast_error(error.message)

        self.config_service.set_tower(self.tower)
        self._emit_voice_state()

        # Warm the PocketTTS voice cache for all voices used in this config.
        await self._preload_pocket_tts_voices()

        # The startup step for the embedding model runs before the user is
        # signed in, so there are no wingmen yet to say memory is on, and it
        # never downloaded anything. A fresh install then had memory that
        # announced "Memory stored" and kept nothing. Here the wingmen exist.
        # It runs in the background once Core is ready: 260 MB on a slow or
        # broken connection held the whole start at "loading", and a failure
        # message sent while the client was still switching pages was lost.
        needs_embed_model = (
            self.settings_service.settings.llama_cpp.mode != LocalAiMode.SERVER
            and not self.local_model_manager.embed_model_available()
        )

        # Broadcast state change - ready again after tower init
        await self.set_core_state(CoreState.READY)
        if needs_embed_model:
            self._embed_download = asyncio.create_task(self._fetch_embed_model_in_background())

        self.printr.print(
            "Tower initializated.",
            color=LogType.POSITIVE,
            server_only=True,
        )

    async def unload_tower(self):
        if self.tower:
            # Detach first: from here on no key, transcript or voice
            # activation reaches the old wingmen while they unload (each one
            # may run a memory checkpoint first, which takes a while).
            tower, self.tower = self.tower, None
            self.config_service.set_tower(None)
            self.listen_controller.drop_hold()
            await self.stop_playback()
            for wingman in tower.wingmen:
                # One wingman failing to unload must not keep the others,
                # and their MCP servers, running.
                try:
                    await wingman.unload()
                except Exception as e:
                    self.printr.print(
                        f"Unloading {wingman.name} failed: {e}",
                        color=LogType.WARNING,
                        server_only=True,
                    )
                try:
                    await wingman.unload_mcps()
                except Exception as e:
                    self.printr.print(
                        f"Closing the MCP servers of {wingman.name} failed: {e}",
                        color=LogType.WARNING,
                        server_only=True,
                    )

            # Clear joystick configs so the loop idles, but keep the thread
            # alive. Restarting it on a new thread breaks pygame's DirectInput
            # handles which are bound to the thread that created them.
            self._joystick_configs = []

            # Unhook mouse to prevent duplicate hooks
            try:
                mouse.unhook_all()
                self._mouse_hook_registered = False
            except Exception:
                pass  # May fail if no hooks are registered

            self.printr.print(
                "Tower unloaded.",
                server_only=True,
            )

    def on_press(
        self, key=None, mouse_button=None, joystick_config: CommandJoystickConfig = None
    ):
        settings = self.settings_service.settings
        held = list(self.key_events)
        event = {}
        if key is not None:
            event["key"] = input_bindings.held_key(key)
        elif mouse_button is not None:
            event["mouse_button"] = mouse_button
        elif joystick_config is not None:
            event["joystick"] = joystick_config
        else:
            return

        if settings.voice_activation.enabled and input_bindings.any_matches(
            settings.voice_activation.mute_toggle_bindings, held, **event
        ):
            self.listen_controller.toggle_muted()

        if input_bindings.any_matches(settings.cancel_tts_bindings, held, **event):
            self.ensure_async(self.stop_playback())

        if not self.tower or self.listen_controller.held_source is not None:
            return

        # A wingman's own binding first, then the global one that lets the
        # spoken name pick the wingman. The binding needing more keys wins.
        candidates = [
            (binding, wingman)
            for wingman in self.tower.wingmen
            for binding in wingman.get_record_bindings()
        ]
        candidates += [(binding, ANY_WINGMAN) for binding in settings.global_ptt_bindings]
        owner = input_bindings.best_match(candidates, held, **event)
        if owner is None:
            return

        if key is not None:
            source = _key_source(key)
            label = f"key '{key.name}'"
        elif mouse_button is not None:
            source = mouse_button
            label = f"mouse button '{mouse_button}'"
        else:
            source = f"{joystick_config.guid}{joystick_config.button}"
            label = f"joystick button {joystick_config.button}"

        if owner is ANY_WINGMAN:
            self._global_ptt_down(source, label)
        else:
            self._ptt_down(source, owner, label)

    def on_release(
        self, key=None, mouse_button=None, joystick_config: CommandJoystickConfig = None
    ):
        if not self.tower:
            return
        if key is not None:
            source = _key_source(key)
        elif mouse_button is not None:
            source = mouse_button
        elif joystick_config is not None:
            source = f"{joystick_config.guid}{joystick_config.button}"
        else:
            return
        self._ptt_up(source)

    # ───────────────── Push-to-talk (key, mouse, joystick, GUI) ───────────────── #

    def _ptt_down(self, source: str, wingman: Wingman, label: str = "") -> None:
        if not self.listen_controller.ptt_down(source, wingman):
            self.printr.print(
                f"Push-to-talk for {wingman.name} ignored: "
                f"'{self.listen_controller.held_source}' still holds the microphone.",
                color=LogType.WARNING,
                server_only=True,
            )
            return
        self._ptt_down_at = time.monotonic()
        self.printr.print(
            f"Recording started ({wingman.name})",
            source_name=wingman.name,
            command_tag=CommandTag.RECORDING_STARTED,
        )
        if label:
            # Which input it was: a wingman with a key and a joystick button
            # whose recordings break off mid-sentence needs to know which one.
            self.printr.print(
                f"Push-to-talk for {wingman.name}: {label}",
                server_only=True,
            )

    def _global_ptt_down(self, source: str, label: str = "") -> None:
        """The global push-to-talk key: the spoken name picks the wingman, as
        with voice activation."""
        if not self.listen_controller.ptt_down(source, ANY_WINGMAN):
            self.printr.print(
                f"Global push-to-talk ignored: "
                f"'{self.listen_controller.held_source}' still holds the microphone.",
                color=LogType.WARNING,
                server_only=True,
            )
            return
        self._ptt_down_at = time.monotonic()
        if label:
            self.printr.print(f"Global push-to-talk: {label}", server_only=True)
        # The default global key is the period, which people also type. A tap
        # while typing must not flash the recording indicator in the client:
        # it is announced only once the key is really held.
        self._global_ptt_announced = False
        timer = threading.Timer(GLOBAL_PTT_ANNOUNCE_S, self._announce_global_ptt, args=(source,))
        timer.daemon = True
        self._global_ptt_timer = timer
        timer.start()

    def _announce_global_ptt(self, source: str) -> None:
        # A release cancels this timer, so a key still holding is a real hold.
        if (
            self.listen_controller.held_source == source
            and self.listen_controller.held_wingman is ANY_WINGMAN
        ):
            self._global_ptt_announced = True
            self.printr.print(
                "Recording started",
                command_tag=CommandTag.RECORDING_STARTED,
            )

    def _ptt_up(self, source: str) -> None:
        wingman = self.listen_controller.held_wingman
        name = wingman.name if wingman else ""
        if not self.listen_controller.ptt_up(source):
            return
        if wingman is ANY_WINGMAN:
            if self._global_ptt_timer:
                self._global_ptt_timer.cancel()
            if not self._global_ptt_announced:
                return
        self.printr.print(
            f"Recording stopped ({name})",
            source_name=name,
            command_tag=CommandTag.RECORDING_STOPPED,
        )

    def _on_hold_expired(self, source: str) -> None:
        self.printr.print(
            f"'{source}' held the microphone for too long without a release - let go of it.",
            color=LogType.WARNING,
            server_only=True,
        )

    def _on_ptt_dropped(self, wingman: Wingman | None) -> None:
        """The clip behind a push-to-talk key held no speech."""
        name = wingman.name if wingman else ""
        gate = self.voice_gate
        if wingman is ANY_WINGMAN and not self._global_ptt_announced:
            # A period typed somewhere, not a try to talk: the log only.
            self.printr.print(
                "Global push-to-talk tapped without speech.", server_only=True
            )
            return
        self.printr.print(
            f"Skipped recording ({name}) - no speech detected "
            f"(level {gate.clip_peak:.3f}, best speech score {gate.clip_best_score:.2f}, "
            f"threshold {gate.params.threshold:.2f})",
            color=LogType.WARNING,
            source_name=name,
            command_tag=CommandTag.IGNORED_RECORDING,
        )
        if time.monotonic() - self._ptt_down_at < SILENT_MIC_MIN_PRESS_S:
            return
        audio_input = getattr(self, "audio_input", None)
        if audio_input and audio_input.reopen_if_silent():
            self.printr.print(
                "Your microphone sent only silence, so Wingman reconnected it. "
                "Please try again. If it stays silent, check your headset's mute switch.",
                color=LogType.WARNING,
                source_name=name,
            )

    def on_key(self, key):
        held = input_bindings.held_key(key)
        if key.event_type == "down":
            if held in self.key_events:
                # Auto-repeat of a held key: it would toggle mute again and
                # again. The binding fired on the first press already.
                return
            self.key_events[held] = key
            self.on_press(key=key)
        elif key.event_type == "up":
            self.key_events.pop(held, None)
            self.on_release(key=key)

    def on_mouse(self, event):
        # Check if event is of type ButtonEvent
        if not isinstance(event, mouse.ButtonEvent):
            return

        if event.event_type == "down":
            self.on_press(mouse_button=event.button)
        elif event.event_type == "up":
            self.on_release(mouse_button=event.button)

    # called when AudioRecorder regonized voice
    def _stt_hotwords(self) -> list[str]:
        """Words the local decoder should recognise: the name of every running
        wingman plus whatever their skills added at runtime."""
        if not self.tower:
            return []
        words: list[str] = spoken_names(w.config for w in self.tower.wingmen)
        for wingman in self.tower.wingmen:
            words.extend(wingman.stt_hotwords)
        return words

    def _gate_params(self) -> GateParams:
        va = self.settings_service.settings.voice_activation
        return GateParams(
            sensitivity=va.sensitivity,
            end_pause_ms=va.end_pause_ms,
            min_speech_ms=va.min_speech_ms,
            max_utterance_s=va.max_utterance_s,
            pre_roll_ms=va.pre_roll_ms,
        )

    # ───────────────── Utterances → text → wingman ───────────────── #

    def _on_utterance(
        self, utterance: Utterance, wingman: Wingman | None, during_playback: bool
    ) -> None:
        """From the listen controller, on the audio consumer thread. `wingman` is
        the one whose key was held; None means voice activation, the text picks.
        `during_playback` says a wingman was speaking when this was said."""
        user_activity.heard()
        heard_at = time.monotonic() - utterance.duration_s
        self.transcription_worker.submit_utterance(
            utterance,
            on_text=lambda text, benchmark: self._on_transcript(
                text, benchmark, wingman, during_playback, heard_at
            ),
        )

    def process_recording_file(self, wav_path: str, wingman: Wingman | None = None) -> None:
        """A recording that arrived as a file, e.g. from an ESP32 device or the
        client. `wingman` is the one it is meant for; None lets the text pick."""
        if not self.tower:
            return
        heard_at = time.monotonic()
        self.transcription_worker.submit_file(
            wav_path,
            on_text=lambda text, benchmark: self._on_transcript(text, benchmark, wingman, False, heard_at),
        )

    def _on_transcript(
        self,
        text: str,
        benchmark: BenchmarkResult,
        wingman: Wingman | None,
        during_playback: bool,
        heard_at: float | None = None,
    ) -> None:
        """On the transcription thread. Three outcomes:

        - a stop word: the playback stops, nothing is answered;
        - the wingman's own voice picked up by the microphone: dropped;
        - the user talking: any playback stops, and the text goes to a wingman
          on a thread of its own (processing blocks on the LLM and on speech
          synthesis, and the next utterance must not wait for that).
        """
        if not self.tower:
            return
        words = _words(text)
        playing = self.audio_player.is_playing
        # With speakers the microphone hears the wingman, so what the user
        # said while it spoke arrives mixed with the wingman's own words.
        # Those are taken out first; the decisions below are about the rest.
        hits = self._echo_hits(words) if during_playback else [False] * len(words)
        own = [w for w, hit in zip(words, hits) if not hit]
        if self._is_stop(own) or (during_playback and self._has_stop_word(own)):
            # Over the wingman, a stop word anywhere in what the user said
            # is a stop; the rest of it was talking over an answer they did
            # not want, not a request.
            if playing:
                self.printr.print(
                    f"Heard '{text}' - stopping playback.",
                    server_only=True,
                    color=LogType.INFO,
                    breadcrumb="Stop word heard - stopping playback.",
                )
                self._run_on_main_loop(self.stop_playback())
            elif during_playback:
                # The playback it meant is over already. Nothing left to cut off.
                self.printr.print(
                    f"Heard '{text}' - nothing left to stop.",
                    server_only=True,
                    breadcrumb="Stop word heard - nothing left to stop.",
                )
            else:
                # Said in the gap between the question and the answer: the
                # answer is on its way. on_playback_started cuts it off.
                self._stop_requested_at = time.time()
                self.printr.print(
                    f"Heard '{text}' while nothing plays - the next answer will be cut off.",
                    server_only=True,
                    color=LogType.INFO,
                    breadcrumb="Stop word heard while nothing plays - the next answer will be cut off.",
                )
            return
        if during_playback and self._is_echo(words):
            self.printr.print(
                f"Dropped '{text}': that is the wingman's own voice.",
                server_only=True,
                color=LogType.INFO,
                breadcrumb="Dropped a transcript: that is the wingman's own voice.",
            )
            return
        if during_playback and len(own) < len(words):
            stripped = self._text_without_echo(text, hits)
            self.printr.print(
                f"Heard '{text}' over the wingman - taking '{stripped}'.",
                server_only=True,
                color=LogType.INFO,
                breadcrumb="Heard the user over the wingman - taking their part.",
            )
            text = stripped
        tower = self.tower
        if not tower:
            return
        if wingman is ANY_WINGMAN:
            target = self._wingman_for_global_ptt(text, tower)
        else:
            target = wingman or tower.get_wingman_from_text(text)
        if not target:
            return
        if target not in tower.wingmen:
            # Said to a wingman of the config the user just switched away
            # from: its key was held, or its clip was still transcribed.
            self.printr.print(
                f"Dropped '{text}': {target.name} is not loaded anymore.",
                server_only=True,
                color=LogType.INFO,
                breadcrumb=f"Dropped a transcript: {target.name} is not loaded anymore.",
            )
            return
        if playing:
            # Talking on means: skip the rest of the answer.
            self._run_on_main_loop(self.stop_playback())

        def run():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(
                    target.process(transcript=text, transcription_benchmark=benchmark, heard_at=heard_at)
                )
            finally:
                loop.close()

        threading.Thread(target=run, name="wingman-process").start()

    def _wingman_for_global_ptt(self, text: str, tower) -> Wingman | None:
        """Who answers the global push-to-talk key: the wingman named in the
        first words, else the one with the star, else the one the decision
        model thinks most likely when it is on. If that call fails, the wingman who
        answered last. Otherwise nobody: there is no one to guess from."""
        target = tower.get_addressed_wingman(text) or tower.get_asking_wingman() or tower.get_default_wingman()
        if target:
            return target
        if len(tower.wingmen) == 1:
            return tower.wingmen[0]
        self.routing_decision_gate.update_settings(self.settings_service.settings)
        name = self.routing_decision_gate.pick_wingman(
            text,
            [w.config for w in tower.wingmen],
            recent={w.name: w.conversation.last_exchange() for w in tower.wingmen},
            last_answer_from=self._last_answer_from,
        )
        target = next((w for w in tower.wingmen if w.name == name), None)
        if target:
            self.printr.print(
                f"The decision model picked {target.name} for '{text}'.",
                server_only=True,
                breadcrumb=f"The decision model picked {target.name}.",
            )
        elif self.routing_decision_gate.wingman_choice_active:
            # The decision model is on but the call failed: whoever spoke last is the best guess.
            target = next((w for w in tower.wingmen if w.name == self._last_answer_from), None)
            if target:
                self.printr.print(
                    f"The decision model gave no answer, {target.name} answered last and gets '{text}'.",
                    server_only=True,
                    breadcrumb=f"The decision model gave no answer, {target.name} answered last.",
                )
        if not target:
            self.printr.print(
                f"Nobody answered '{text}': say a Wingman's name, give one the ⭐ "
                "or let Fast decisions pick the Wingman.",
                color=LogType.WARNING,
                breadcrumb="Nobody answered: no Wingman was named or starred.",
            )
        return target

    def _is_stop(self, words: list[str]) -> bool:
        """Whether the whole utterance is a stop command. The phrases are read
        fresh from the settings so a change in the client applies to the next
        utterance.

        A phrase counts as a whole. Flattening them into one word set would
        make "Okay", "Please", "Up" and "It" stop commands of their own, since
        each is part of some phrase, and none of them would ever be answered.
        What may stand around a stop word is the other phrases' words, so
        "Halt, bitte" still stops while "Okay" is answered.
        """
        if not words:
            return False
        phrases = [
            tuple(_words(phrase))
            for phrase in self.settings_service.settings.voice_activation.stop_words
        ]
        phrases = [phrase for phrase in phrases if phrase]
        if tuple(words) in set(phrases):
            return True
        on_its_own = {phrase[0] for phrase in phrases if len(phrase) == 1}
        if not any(word in on_its_own for word in words):
            return False
        every_word = {word for phrase in phrases for word in phrase}
        return all(word in every_word for word in words)

    def _has_stop_word(self, words: list[str]) -> bool:
        """Whether a stop word stands anywhere in the words. Used for what the
        user said over the wingman: "stop" between misheard echo words and
        their own protest still means stop."""
        if not words:
            return False
        phrases = [
            tuple(_words(phrase))
            for phrase in self.settings_service.settings.voice_activation.stop_words
        ]
        on_its_own = {phrase[0] for phrase in phrases if len(phrase) == 1}
        return any(word in on_its_own for word in words)

    def _echo_hits(self, words: list[str]) -> list[bool]:
        """For each word, whether it is the wingman's own.

        A word counts only inside a run: at least MIN_ECHO_RUN words in a row
        that the wingman said in a row, or the whole transcript when it is
        that short. One misheard word inside a run does not break it. Single
        words that also occur in the answer are the user's: people answer
        with the words they just heard ("you meant landing").

        A user who repeats the wingman's own sentence word for word is still
        taken for an echo - nothing in the text tells those two apart.
        """
        spoken = _words(self.audio_player.speaking_text)
        hits = [False] * len(words)
        i = 0
        at = 0  # the echo moves forward through the answer
        while i < len(words):
            best_end, best_exact, best_next = i, 0, at
            for j in range(at, len(spoken)):
                if spoken[j] != words[i]:
                    continue
                k, m, exact = i, j, 0
                while k < len(words) and m < len(spoken):
                    if words[k] == spoken[m]:
                        k, m, exact = k + 1, m + 1, exact + 1
                    elif (
                        k + 1 < len(words)
                        and m + 1 < len(spoken)
                        and words[k + 1] == spoken[m + 1]
                    ):
                        # One word misheard, the next one matches again.
                        k, m = k + 2, m + 2
                        exact += 1
                    else:
                        break
                if exact > best_exact:
                    best_end, best_exact, best_next = k, exact, m
            whole = best_end - i == len(words) and best_exact >= min(2, len(words))
            if best_exact >= MIN_ECHO_RUN or whole:
                for k in range(i, best_end):
                    hits[k] = True
                i, at = best_end, best_next
            else:
                i += 1
        return hits

    def _without_echo(self, words: list[str]) -> list[str]:
        """The words that are not the wingman's: what the user said over it."""
        return [w for w, hit in zip(words, self._echo_hits(words)) if not hit]

    @staticmethod
    def _text_without_echo(text: str, hits: list[bool]) -> str:
        """The transcript with the echoed words cut out, the user's own words
        as they were written: capitals and punctuation stay, so "Yeah, I was
        talking about" does not come out as "yeah was talking about"."""
        matches = list(re.finditer(r"[a-zäöüßàâçéèêëîïôûùüÿñáíóú']+", text.lower()))
        out, last = [], 0
        for match, hit in zip(matches, hits):
            if hit:
                out.append(text[last : match.start()])
                last = match.end()
        out.append(text[last:])
        cleaned = "".join(out)
        # What cutting leaves behind: doubled spaces, a comma with no word.
        cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
        cleaned = re.sub(r"([,.;:!?])(?:\s*[,.;:!?])+", r"\1", cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned)
        return cleaned.strip(" ,.;:-")

    def _is_echo(self, words: list[str]) -> bool:
        """Whether these words are what the wingman is saying right now. With
        speakers instead of a headset the microphone hears the wingman; the
        transcript then repeats its sentence, word for word or nearly.

        Nearly: the speech model mishears a word or two of the echo, so a few
        foreign words do not make it the user. Several do, and the user's
        words are then taken without the wingman's.
        """
        meaningful = [(w, hit) for w, hit in zip(words, self._echo_hits(words)) if len(w) >= 3]
        if not meaningful:
            # "hm", "ah": nothing to act on either way
            return True
        own = [w for w, hit in meaningful if not hit]
        if not own:
            return True
        echoed = len(meaningful) - len(own)
        return echoed / len(meaningful) >= ECHO_RATIO and len(own) < MIN_OWN_WORDS

    # GET /stt/vocabulary/presets
    async def get_stt_vocabulary_presets(self) -> list[VocabularyPreset]:
        overrides = self.settings_service.settings.stt.preset_overrides or {}
        return [
            VocabularyPreset(
                id=pid,
                name=name,
                count=len(apply_override(load_preset(self.app_root_path, pid), overrides.get(pid))),
            )
            for pid, name, _count in list_presets(self.app_root_path)
        ]

    # GET /stt/vocabulary/presets/{preset_id}
    async def get_stt_vocabulary_preset(self, preset_id: str) -> list[str]:
        """The list as the user sees it: bundled words with their edits applied."""
        override = (self.settings_service.settings.stt.preset_overrides or {}).get(preset_id)
        return apply_override(load_preset(self.app_root_path, preset_id), override)

    # PUT /stt/vocabulary/presets/{preset_id}
    async def put_stt_vocabulary_preset(self, preset_id: str, words: list[str] = Body(...)) -> list[str]:
        """Store the user's version of a bundled list as a diff against the
        bundle. An empty body resets the list to the bundle; a preset is
        switched off with its toggle, not by emptying it. Returns the
        effective list."""
        if preset_id not in {pid for pid, _name, _count in list_presets(self.app_root_path)}:
            # An unknown id would be stored as an override nothing ever reads.
            return []
        bundled = load_preset(self.app_root_path, preset_id)
        wanted = [w for w in (w.strip() for w in words) if w]
        added, removed = diff_override(bundled, wanted) if wanted else ([], [])
        stt = self.settings_service.settings.stt
        overrides = dict(stt.preset_overrides or {})
        if added or removed:
            overrides[preset_id] = PresetOverride(added=added, removed=removed)
        else:
            overrides.pop(preset_id, None)
        stt.preset_overrides = overrides
        self.config_manager.save_settings_config()
        self.stt_service._preset_cache.pop(preset_id, None)
        return apply_override(bundled, overrides.get(preset_id))

    # ───────────────── Pronunciation (Settings > TTS) ───────────────── #

    # GET /tts/pronunciation/presets
    async def get_pronunciation_presets(self) -> list[PronunciationPreset]:
        # Counted as they apply to the spoken language: a term with a German
        # and an English spelling is one term.
        language = self.settings_service.settings.spoken_language
        return [
            PronunciationPreset(
                id=pid,
                name=name,
                count=len(speech_text.preset_rules_for(self.app_root_path, pid, language)),
            )
            for pid, name, _count in speech_text.list_presets(self.app_root_path)
        ]

    # GET /tts/pronunciation/presets/{preset_id}
    async def get_pronunciation_preset(self, preset_id: str) -> list[PronunciationRule]:
        language = self.settings_service.settings.spoken_language
        return [
            PronunciationRule(written=r.written, spoken=r.spoken)
            for r in speech_text.preset_rules_for(self.app_root_path, preset_id, language)
        ]

    # ───────────────── Other spoken languages ───────────────── #

    # GET /spoken_language/others
    async def get_other_languages(self) -> list[OtherLanguageOption]:
        return other_language.options()

    # POST /spoken_language/resolve
    async def resolve_other_language(
        self, text: str = Body(..., embed=True)
    ) -> Optional[OtherLanguageSetting]:
        """The language ``text`` names: from the list, else the support
        model gives its name and code. None when it names no language."""

        async def ask(system_prompt: str, user: str) -> Optional[str]:
            if not self.local_ai_service or not self.local_ai_service.is_ready():
                return None
            from services.skill_local_ai import SamplingPreset

            result = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: self.local_ai_service.support(
                    user, system_prompt=system_prompt, preset=SamplingPreset.PRECISE, max_output_tokens=80
                ),
            )
            return result.text if result else None

        return await other_language.resolve(text, ask)

    # POST /spoken_language/other
    async def set_other_language(self, language: OtherLanguageSetting) -> OtherLanguageReport:
        """Speak ``language``: set it, and move the Wingmen that speak through
        Pocket TTS to Inworld when it has voices for it. Returns what works
        and what was changed."""
        settings = self.settings_service.settings.model_copy(deep=True)
        stt = self.settings_service.settings.stt
        stt_provider = stt.provider.value if stt.provider.value != "parakeet" else (
            "parakeet" if stt.parakeet.run_locally else "parakeet_remote"
        )
        if language.code in {l.value for l in SpokenLanguage if l != SpokenLanguage.OTHER}:
            # "Deutsch" typed as another language: it is one Wingman speaks
            # end to end, with Pocket TTS and no switch to Inworld. Saving
            # restores switched Wingmen and gives the defaults their voice.
            settings.spoken_language = SpokenLanguage(language.code)
            settings.other_language = None
            await self.settings_service.save_settings(settings)
            return other_language.report(language, stt_provider, True, None, [])
        was_other = settings.spoken_language == SpokenLanguage.OTHER
        settings.spoken_language = SpokenLanguage.OTHER
        settings.other_language = language
        if was_other:
            # Another language than before: its voices are not the right ones.
            other_language.restore_wingmen(self.config_manager)
        await self.settings_service.save_settings(settings)

        voices, provider, subprovider = await self._inworld_voices_for(language.code)
        switched = []
        if voices and provider:
            defaults = self.config_manager.load_defaults_config(silent_on_error=True)
            default_tts = defaults.features.tts_provider.value if defaults else "pocket_tts"
            switched = other_language.switch_wingmen(
                self.config_manager, default_tts, language, provider, voices, subprovider
            )
            if switched and self.config_service.tower:
                await self.config_service.load_config()
        return other_language.report(
            language, stt_provider, bool(voices), provider if switched else None, switched
        )

    async def _inworld_voices_for(self, code: Optional[str]):
        """Voices for ``code``, the provider to reach them through and, for
        the subscription, its voice provider: Inworld when the plan has it,
        else Azure. Without a sign-in, the user's own Inworld key."""
        if not code:
            return [], None, None
        try:
            if self.is_client_logged_in:
                from providers.wingman_subscription import WingmanSubscription

                subscription = WingmanSubscription(
                    wingman_name="system", settings=self.settings_service.settings.wingman_pro
                )
                tts = await self.get_wingman_tts_models()
                has_inworld = not tts.models or any(
                    m.provider == "inworld" and m.available for m in tts.models
                )
                if has_inworld:
                    voices = await asyncio.get_running_loop().run_in_executor(
                        None, subscription.get_available_inworld_voices
                    )
                    return other_language.inworld_speaks(voices, code), "wingman_pro", "inworld"
                voices = await asyncio.get_running_loop().run_in_executor(
                    None, subscription.get_available_azure_voices
                )
                return other_language.azure_speaks(voices, code), "wingman_pro", "azure"
            key = SecretKeeper().secrets.get("inworld")
            if key:
                from providers.inworld import Inworld

                voices = await Inworld(api_key=key, wingman_name="").get_available_voices()
                return other_language.inworld_speaks(voices, code), "inworld", None
        except Exception as e:
            self.printr.print(f"Could not list voices: {e}", server_only=True)
        return [], None, None

    # ───────────────── Microphone test (Settings) ───────────────── #

    # POST /stt/test/start
    async def start_stt_test(self) -> bool:
        return self.listen_controller.capture_start("__test__")

    # POST /stt/test/stop
    async def stop_stt_test(self) -> SttTestResult | None:
        """Release the test capture and transcribe it right here, so the
        settings page gets the text back in the same request."""
        utterance = self.listen_controller.capture_stop("__test__")
        gate = self.voice_gate
        if utterance is None:
            return SttTestResult(
                text="",
                duration_s=0.0,
                level=gate.clip_peak,
                best_score=gate.clip_best_score,
                threshold=gate.params.threshold,
            )
        wav_path = self.transcription_worker.write(utterance)
        started = time.perf_counter()
        text = await asyncio.to_thread(self.stt_service.transcribe, wav_path)
        return SttTestResult(
            text=text or "",
            duration_s=utterance.duration_s,
            transcribe_ms=int((time.perf_counter() - started) * 1000),
            level=gate.clip_peak,
            best_score=gate.clip_best_score,
            threshold=gate.params.threshold,
        )

    def _broadcast_vocabulary(self, vocabulary: list[str]) -> None:
        """A wingman tool taught a spelling, or the names were seeded. An open
        settings page has to hear it: it posts the whole stt block on the next
        change and would write the list it loaded back over this one."""
        self._run_on_main_loop(
            self._connection_manager.broadcast(
                SttVocabularyChangedCommand(vocabulary=vocabulary)
            )
        )

    def _on_listen_state_changed(self, state: ListenState) -> None:
        """From the controller, on whichever thread caused the change.

        The client's mute switch means one thing: the user does not want to
        be heard right now, say while talking to friends on Discord. It is
        the user's own setting, so the controller's own flag is what goes out;
        a held push-to-talk key or a wingman speaking must not flip it, and
        those are states of their own, so the state alone cannot say it.
        """
        user_activity.set_holding(state == ListenState.HELD)
        self._run_on_main_loop(
            self._connection_manager.broadcast(
                VoiceActivationMutedCommand(muted=self.listen_controller.user_muted)
            )
        )
        self._emit_voice_state()

    async def on_audio_devices_changed(self, _devices=None):
        # The speakers are opened for each playback. The microphone is open
        # all the time, on the device it was opened on.
        if self.audio_input.device != sd.default.device[0]:
            self.audio_input.restart()

    async def set_voice_activation(self, is_enabled: bool):
        """Switching voice activation on means listening, not "on but muted"."""
        self.listen_controller.set_voice_activation(is_enabled)

    async def on_playback_started(self, wingman_name: str):
        # For a follow-up on the global push-to-talk key that names nobody.
        self._last_answer_from = wingman_name
        await self.printr.print_async(
            text=f"Playback started ({wingman_name})",
            source_name=wingman_name,
            command_tag=CommandTag.PLAYBACK_STARTED,
        )

        self.listen_controller.playback_started()
        self.hud_service.playback_started(wingman_name)
        if getattr(self, "audio_input", None):
            self.audio_input.set_output_busy(True)
        self._emit_voice_state()

        if time.time() - self._stop_requested_at <= STOP_AHEAD_SECONDS:
            self._stop_requested_at = 0.0
            self.printr.print(
                "Stop was requested a moment ago - cutting this answer off.",
                server_only=True,
                color=LogType.INFO,
            )
            await self.stop_playback()

    async def on_playback_finished(self, wingman_name: str):
        await self.printr.print_async(
            text=f"Playback finished ({wingman_name})",
            source_name=wingman_name,
            command_tag=CommandTag.PLAYBACK_STOPPED,
        )

        self.listen_controller.playback_finished()
        self.hud_service.playback_finished(wingman_name)
        if getattr(self, "audio_input", None):
            self.audio_input.set_output_busy(False)
        self._emit_voice_state()

    async def process_events(self):
        while True:
            callback, wingman_name = await self.event_queue.get()
            await callback(wingman_name)

    def on_va_settings_changed(self, va_settings: VoiceActivationSettings):
        self.listen_controller.update_params(self._gate_params())
        self.listen_controller.set_listen_while_speaking(va_settings.listen_while_speaking)

    def start_voice_recognition(
        self,
        mute: Optional[bool] = False,
        adjust_for_ambient_noise: Optional[bool] = False,
    ):
        """Mute or unmute voice activation. Bound to POST /voice-activation/mute.

        Kept as the endpoint's public name and signature so the client's generated
        API stays stable; `adjust_for_ambient_noise` is history, the detector needs
        no calibration.
        """
        self.listen_controller.set_muted(bool(mute))

    def toggle_voice_recognition(self):
        self.listen_controller.toggle_muted()

    # GET /audio-devices
    def get_audio_devices(self):
        # A device plugged in just now is what the user is looking for.
        audio_devices.ensure_current()
        with audio_devices.lock:
            devices, hostapis = audio_devices.list_for_client(), list(sd.query_hostapis())
        return with_full_names(devices, hostapis)

    # GET /startup-errors
    def get_startup_errors(self):
        return self.startup_errors

    def _loaded_wingman(self, wingman_name: str):
        """The loaded Wingman of that name, or None. There is no Tower before
        sign-in or while the config reloads, and the client may already call."""
        if not self.tower:
            return None
        return self.tower.get_wingman_by_name(wingman_name)

    # POST /stop-playback
    async def stop_playback(self):
        await self.audio_player.stop_playback()

    # POST /start-recording-for-wingman
    async def start_recording_for_wingman(self, wingman_name: str):
        """Start audio recording for a wingman (GUI mic toggle)."""
        if not self.tower:
            return
        wingman = self.tower.get_wingman_by_name(wingman_name)
        if not wingman:
            return
        self._ptt_down("__gui__", wingman)

    # POST /stop-recording-for-wingman
    async def stop_recording_for_wingman(self, wingman_name: str):
        """Stop audio recording and process the result (GUI mic toggle)."""
        if not self.tower:
            return
        self._ptt_up("__gui__")

    # POST /ask-wingman-conversation-provider
    async def ask_wingman_conversation_provider(
        self, wingman_name: str, text: str = Body(...)
    ):
        wingman = self._loaded_wingman(wingman_name)

        if wingman and text:
            if isinstance(wingman, OpenAiWingman):
                messages = [{"role": "user", "content": text}]

                completion = await wingman.actual_llm_call(messages=messages)

                if completion and completion.choices:
                    return completion.choices[0].message.content

        return None

    # POST /generate-image
    async def generate_image(self, text: str, wingman_name: str):
        wingman = self._loaded_wingman(wingman_name)

        if wingman and text:
            if isinstance(wingman, OpenAiWingman):
                return await wingman.generate_image(text=text)

        return None

    # GET /avatar-variants
    async def get_avatar_variants(self, wingman_name: str) -> list[AvatarVariant]:
        return avatar_studio.list_variants(wingman_name)

    # GET /image-style-prompts
    async def get_image_style_prompts(self) -> list[ImageStylePrompt]:
        return avatar_studio.style_prompts()

    # POST /avatar-prompt
    async def write_avatar_prompt(self, request: AvatarPromptRequest) -> AvatarPrompt:
        wingman = self._studio_wingman(request.wingman_name)
        try:
            return AvatarPrompt(
                prompt=await avatar_studio.write_prompt(wingman, request)
            )
        except avatar_studio.AvatarStudioError as e:
            raise HTTPException(status_code=502, detail=str(e))

    # POST /avatar-variants
    async def generate_avatar_variant(
        self, request: AvatarGenerationRequest
    ) -> AvatarVariant:
        wingman = self._studio_wingman(request.wingman_name)
        try:
            return await avatar_studio.generate_variant(wingman, request)
        except avatar_studio.AvatarStudioError as e:
            raise HTTPException(status_code=502, detail=str(e))

    def _studio_wingman(self, wingman_name: str) -> OpenAiWingman:
        wingman = self.tower.get_wingman_by_name(wingman_name) if self.tower else None
        if not isinstance(wingman, OpenAiWingman):
            raise HTTPException(
                status_code=404,
                detail="This wingman is not loaded. Enable it and try again.",
            )
        return wingman

    # DELETE /avatar-variants
    async def delete_avatar_variant(self, wingman_name: str, file_name: str):
        avatar_studio.delete_variant(wingman_name, file_name)

    # POST /send-text-to-wingman
    async def send_text_to_wingman(
        self,
        text: str = Form(""),
        wingman_name: str = Form(""),
        images: list[UploadFile] = None,
    ):
        wingman = self._loaded_wingman(wingman_name)
        if not wingman or not text:
            return

        processed_images = None
        if images:
            if len(images) > 2:
                raise HTTPException(
                    status_code=422, detail="Maximum 2 images allowed per message."
                )

            model_id = conversation_model_id(getattr(wingman, "config", None))
            if model_id:
                supports_vision = await self.model_metadata_service.supports_vision(model_id)
                if not supports_vision:
                    raise HTTPException(
                        status_code=422,
                        detail="The configured conversation model does not support vision/images.",
                    )

            image_bytes = []
            for img_file in images:
                if not validate_image_mime(img_file.content_type or ""):
                    raise HTTPException(
                        status_code=422,
                        detail=f"Unsupported image type: {img_file.content_type}. Allowed: PNG, JPEG, WebP, GIF.",
                    )
                image_bytes.append(await img_file.read())
            processed_images = await asyncio.to_thread(process_images, image_bytes)

        def run_async_process():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(
                    wingman.process(transcript=text, images=processed_images)
                )
            finally:
                loop.close()

        play_thread = threading.Thread(target=run_async_process)
        play_thread.start()

    # POST /send-audio-to-wingman
    async def send_audio_to_wingman(
        self, wingman_name: str, file: UploadFile = File(...)
    ):
        wingman = self._loaded_wingman(wingman_name)
        if not wingman:
            return

        contents = await file.read()

        filename = os.path.join(
            get_writable_dir(RECORDING_PATH), "client_recording.wav"
        )
        with open(filename, "wb") as f:
            f.write(contents)

        # The wav is transcribed by the core's STT service and then answered,
        # the same path a recording from the microphone takes.
        self.process_recording_file(str(filename), wingman)

    # POST /reset-conversation-history
    async def reset_conversation_history(self, wingman_name: Optional[str] = None):
        if wingman_name:
            wingman = self._loaded_wingman(wingman_name)
            if wingman:
                await wingman.reset_conversation_history()
                self.printr.toast(
                    f"Conversation history cleared for {wingman_name}.",
                )
        elif self.tower:
            for wingman in self.tower.wingmen:
                await wingman.reset_conversation_history()
            self.printr.toast(
                "Conversation history cleared.",
            )
        return True

    # POST /condense-conversation
    async def condense_conversation(self, wingman_name: str):
        wingman = self._loaded_wingman(wingman_name)
        if not wingman:
            self.printr.toast_warning(
                f"Cannot summarize: Wingman '{wingman_name}' not found."
            )
            return False
        await wingman.condenser.condense(
            local_ai_service=wingman.local_ai_service,
            persistent_memory_service=wingman.persistent_memory_service,
            force=True,
        )
        return True

    # GET /wingman-context
    def get_wingman_context(self, wingman_name: str) -> str:
        wingman = self._loaded_wingman(wingman_name)
        if not wingman or not hasattr(wingman, "get_last_context"):
            return ""
        return wingman.get_last_context()

    # GET /wingman-conversation
    def get_wingman_conversation(
        self, wingman_name: str, strip_nulls: bool = True
    ) -> list[dict]:
        wingman = self._loaded_wingman(wingman_name)
        if not wingman or not hasattr(wingman, "get_conversation_messages"):
            return []
        return wingman.get_conversation_messages(strip_nulls=strip_nulls)

    def _collect_pocket_tts_voice_ids(self) -> list[str]:
        """Collect the PocketTTS voice IDs used by wingmen in the current tower."""
        if not self.tower:
            return []
        ids: list[str] = []
        seen: set[str] = set()
        for wingman in self.tower.wingmen:
            try:
                voice_id = wingman.config.pocket_tts.voice
            except AttributeError:
                continue
            if not voice_id or voice_id in seen:
                continue
            seen.add(voice_id)
            ids.append(voice_id)
        return ids

    async def _preload_pocket_tts_voices(
        self,
        voice_ids: Optional[list[str]] = None,
        state_message_prefix: str = "Preloading voices",
        restore_ready_state: bool = False,
    ) -> dict[str, bool]:
        """Warm PocketTTS voice state cache.

        When ``voice_ids`` is None, preloads every voice used by the current
        tower. Broadcasts LOADING_CONFIG progress messages so the app header
        bar shows the shared loading indicator. When ``restore_ready_state``
        is True, flips the core state back to READY on completion — use that
        for ad-hoc preloads outside the main startup flow (e.g. a user picks
        a voice in the config screen).
        """
        if not self.pocket_tts.settings.enable or not self.pocket_tts.settings.run_locally:
            return {}
        if not self.pocket_tts.model:
            return {}
        if voice_ids is None:
            voice_ids = self._collect_pocket_tts_voice_ids()
        if not voice_ids:
            return {}

        def preload_and_warm_up() -> dict[str, bool]:
            results = self.pocket_tts.preload_voice_states(voice_ids)
            # Inside the loading phase, so the first answer is not the one
            # that pays for the model's first run.
            ready = next((v for v, ok in results.items() if ok), None)
            self.pocket_tts.warm_up(self.pocket_tts.warm_up_voice(ready))
            return results

        loop = asyncio.get_running_loop()
        preload_task = loop.run_in_executor(None, preload_and_warm_up)
        try:
            await self.set_core_state(
                CoreState.LOADING_CONFIG,
                message=state_message_prefix,
            )
            return await preload_task
        finally:
            if restore_ready_state:
                await self.set_core_state(CoreState.READY)

    def _on_pocket_tts_reloaded(self) -> None:
        """Callback fired after the PocketTTS model finishes (re)loading.

        Runs from the model-load worker thread, so schedule the async preload
        onto the main loop.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = getattr(self, "_main_loop", None)
            if loop is None:
                self.printr.print(
                    "PocketTTS model reload: main loop not captured; skipping preload.",
                    color=LogType.WARNING,
                    server_only=True,
                )
                return
        future = asyncio.run_coroutine_threadsafe(self._after_pocket_tts_reload(), loop)

        def _log_preload_failure(fut):
            exc = fut.exception()
            if exc:
                self.printr.print(
                    f"PocketTTS background preload failed: {exc}",
                    color=LogType.ERROR,
                    server_only=True,
                )

        future.add_done_callback(_log_preload_failure)

    async def _after_pocket_tts_reload(self) -> None:
        """Get the voices ready for the model that was just loaded, under the
        loading indicator, so a voice the user picks later speaks at once.

        The voices the Wingmen use come first. Then the clones the model
        still lacks, with their progress in the indicator: every custom voice
        when the load replaced another model (a new spoken language or
        quality) or Wingman brought new recordings; on any other load only
        clones that exist but are outdated, after a Wingman update brought a
        pocket-tts that computes them differently. Each clone is made once
        per model: 49 shipped voices took 26 s on an M2 Pro (2026-09-24).
        """
        # Recordings Wingman ships for the spoken language (see
        # providers/pocket_tts_voices.py): new ones are cloned right away, and
        # so are those an earlier start copied but was closed before cloning.
        installed = (
            self.pocket_tts.install_bundled_voices()
            or self.pocket_tts.bundled_voices_needing_clone()
        )
        only_stale = not (self.pocket_tts.last_load_switched_model or installed)
        await self._preload_pocket_tts_voices(
            state_message_prefix="Preloading voices",
            restore_ready_state=False,
        )
        try:
            # Every newly loaded model gets its warm-up generation, also when
            # no Wingman uses a Pocket TTS voice to preload (then the one
            # above did none): the first answer after a language switch
            # should start as fast as every later one.
            if self.pocket_tts.model and self.pocket_tts.settings.run_locally:
                await self.set_core_state(CoreState.LOADING_CONFIG, message="Warming up voice")
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: self.pocket_tts.warm_up(self.pocket_tts.warm_up_voice())
                )
            await self._precompute_with_indicator(only_stale)
        finally:
            await self.set_core_state(CoreState.READY)

    async def _precompute_with_indicator(self, only_stale: bool) -> None:
        """Clone what the active model lacks, showing "Preparing voices
        (12/49)" and the progress in the loading indicator."""
        pocket = self.pocket_tts
        if not pocket.settings.enable or not pocket.settings.run_locally or not pocket.model:
            return
        if pocket._precompute_running:
            return
        total = len(
            pocket.list_custom_voices_needing_precompute(
                only_stale=only_stale, spoken_language_only=True
            )
        )
        # What this pass leaves for "Precompute all custom voices": voices of
        # other languages, and on a plain restart those never cloned for this
        # model. Each is cloned when first used.
        left_out = len(pocket.list_custom_voices_needing_precompute()) - total
        if not total:
            self._log_precompute(pocket.model_id, 0, 0, left_out)
            return
        loop = asyncio.get_running_loop()

        def progress(current: int, total: int, _voice: str) -> None:
            asyncio.run_coroutine_threadsafe(
                self.set_core_state(
                    CoreState.LOADING_CONFIG,
                    message=f"Preparing voices ({current}/{total})",
                    progress=(current - 1) / total,
                ),
                loop,
            )

        await self.set_core_state(
            CoreState.LOADING_CONFIG, message=f"Preparing voices (0/{total})", progress=0.0
        )
        result = await loop.run_in_executor(
            None,
            lambda: pocket.precompute_custom_voices(
                progress_cb=progress, only_stale=only_stale, spoken_language_only=True
            ),
        )
        self._log_precompute(
            pocket.model_id, result["succeeded"], result["failed"], left_out
        )

    def _log_precompute(self, model: str, prepared: int, failed: int, left_out: int) -> None:
        """One line per start on what the automatic pass cloned, so a log
        shows whether the voices were ready without counting save lines."""
        line = f"PocketTTS voices for '{model}': {prepared} prepared"
        if failed:
            line += f", {failed} failed"
        if left_out:
            line += f", {left_out} left for when they are used (other languages or never cloned)"
        self.printr.print(
            line + ".",
            color=LogType.WARNING if failed else LogType.INFO,
            server_only=True,
        )

    # POST /pocket_tts/preload_voice
    async def preload_pocket_tts_voice(self, voice: str) -> PocketTTSPreloadResult:
        """Warm the voice-state cache for a single voice (e.g. after a user picks it).

        Broadcasts LOADING_CONFIG core state while working, so the client
        picks up progress via the shared header bar indicator. Resolves once
        the clone + on-disk cache are ready and the core state is back to READY.
        """
        voice = (voice or "").strip()
        if not voice:
            return PocketTTSPreloadResult(ok=False, reason="empty voice id")
        if not self.pocket_tts.settings.enable or not self.pocket_tts.settings.run_locally:
            return PocketTTSPreloadResult(ok=False, reason="pocket_tts unavailable")
        if not self.pocket_tts.model:
            return PocketTTSPreloadResult(ok=False, reason="model not loaded")

        results = await self._preload_pocket_tts_voices(
            voice_ids=[voice],
            state_message_prefix="Preloading voice",
            restore_ready_state=True,
        )
        return PocketTTSPreloadResult(ok=bool(results.get(voice, False)), voice=voice)

    # POST /pocket_tts/precompute_voices
    async def precompute_pocket_tts_voices(self) -> dict:
        """Kick off a background precompute pass over all custom voices
        missing a current ``.<active_model>.safetensors`` cache. Returns
        immediately; progress is surfaced via ``GET /pocket_tts/status``.
        """
        return await self._start_precompute(only_stale=False)

    async def _start_precompute(self, only_stale: bool) -> dict:
        if not self.pocket_tts.settings.enable or not self.pocket_tts.settings.run_locally:
            return {"started": False, "reason": "pocket_tts unavailable", "total": 0}
        if self.pocket_tts.is_loading:
            return {"started": False, "reason": "model loading", "total": 0}
        if not self.pocket_tts.model:
            return {"started": False, "reason": "model not loaded", "total": 0}
        if self.pocket_tts._precompute_running:
            return {
                "started": False,
                "reason": "already running",
                "total": self.pocket_tts._precompute_total,
            }

        targets = self.pocket_tts.list_custom_voices_needing_precompute(
            only_stale=only_stale
        )
        if not targets:
            return {"started": False, "reason": "nothing to do", "total": 0}

        loop = asyncio.get_running_loop()
        # Fire-and-forget: run on the default executor so the HTTP call returns
        # immediately. The method manages its own _precompute_* state for the
        # status poller.
        loop.run_in_executor(
            None, lambda: self.pocket_tts.precompute_custom_voices(only_stale=only_stale)
        )
        return {"started": True, "total": len(targets)}

    # POST /pocket_tts/start
    def start_pocket_tts(self):
        self.pocket_tts.load_model()

    # Post /pocket_tts/stop
    def stop_pocket_tts(self):
        try:
            self.pocket_tts.unload_model()
        except Exception as e:
            self.printr.print(
                f"Error stopping PocketTTS: {e}", color=LogType.ERROR, server_only=True
            )

    # GET /pocket_tts/status
    def get_pocket_tts_status(self) -> dict:
        return self.pocket_tts.get_status()

    # GET /pocket_tts/models
    def get_pocket_tts_models(self) -> list[dict]:
        return self.pocket_tts.get_available_models()

    # POST /open-filemanager/pocket-tts-models
    def open_pocket_tts_models_directory(self):
        show_in_file_manager(get_pocket_tts_models_dir())

    # Windows reserved device names (case-insensitive, with or without extension).
    _RESERVED_WINDOWS_NAMES = frozenset(
        ["CON", "PRN", "AUX", "NUL"]
        + [f"COM{i}" for i in range(1, 10)]
        + [f"LPT{i}" for i in range(1, 10)]
    )
    _MAX_VOICE_STEM_LEN = 80

    def _validate_voice_stem(self, stem: str) -> str:
        """Validate a user-supplied voice name for safe filesystem use.

        Rejects empty names, path separators, dot-traversal, control
        characters, Windows reserved names, overly long names, and stems
        that match a known PocketTTS model tag (which would collide with
        the ``<voice>.<model_tag>.safetensors`` cache naming scheme).
        """
        if not stem:
            raise HTTPException(status_code=400, detail="Voice name cannot be empty.")
        if any(c in stem for c in ("/", "\\")) or ".." in stem:
            raise HTTPException(status_code=400, detail="Invalid voice name.")
        if any(ord(c) < 0x20 for c in stem):
            raise HTTPException(status_code=400, detail="Invalid voice name.")
        if len(stem) > self._MAX_VOICE_STEM_LEN:
            raise HTTPException(
                status_code=400,
                detail=f"Voice name exceeds {self._MAX_VOICE_STEM_LEN} characters.",
            )
        if stem.upper() in self._RESERVED_WINDOWS_NAMES:
            raise HTTPException(status_code=400, detail="Invalid voice name.")
        # Disallow stems that shadow a known model tag — would collide with
        # ``<voice>.<model_tag>.safetensors`` cache files on disk.
        if stem in self.pocket_tts._known_model_tags():
            raise HTTPException(
                status_code=400,
                detail=f"Voice name '{stem}' conflicts with a model ID.",
            )
        return stem

    # POST /voices/preprocess
    async def preprocess_custom_voice(
        self,
        file: UploadFile = File(...),
        name: Optional[str] = Form(None),
        max_duration_s: float = Form(20.0),
        overwrite: bool = Form(False),
    ) -> dict:
        """Clean up an uploaded audio clip for PocketTTS voice cloning.

        Converts to mono 24 kHz WAV, trims silence, normalizes peak, caps duration,
        and saves it into the custom voices directory under ``<name>.wav``.
        Returns metadata about the preprocessed clip.
        """
        from services.voice_preprocessing import (
            preprocess_voice_audio,
            supported_input_extensions,
        )

        src_name = file.filename or "upload.wav"
        src_ext = os.path.splitext(src_name)[1].lower()
        if src_ext not in supported_input_extensions():
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unsupported audio format '{src_ext}'. "
                    f"Supported: {sorted(supported_input_extensions())}"
                ),
            )

        stem = (name or os.path.splitext(src_name)[0]).strip()
        stem = self._validate_voice_stem(stem)

        custom_dir = get_custom_voices_dir()
        dst_path = os.path.join(custom_dir, f"{stem}.wav")
        # Verify the resolved destination actually lives inside custom_dir —
        # belt-and-braces protection against creative filenames that slip past
        # the character-level checks on platforms we don't cover (e.g. Windows
        # drive letters, SMB paths).
        abs_custom = os.path.realpath(custom_dir)
        abs_dst = os.path.realpath(dst_path)
        if os.path.commonpath([abs_custom, abs_dst]) != abs_custom:
            raise HTTPException(status_code=400, detail="Invalid voice name.")
        if os.path.exists(dst_path) and not overwrite:
            raise HTTPException(
                status_code=409,
                detail=f"Voice '{stem}' already exists. Pass overwrite=true to replace it.",
            )

        # Stream upload to a unique temp file — concurrent uploads must not collide.
        import tempfile
        fd, tmp_path = tempfile.mkstemp(
            suffix=src_ext,
            prefix="voice_upload_",
            dir=get_writable_dir(RECORDING_PATH),
        )
        try:
            chunk_size = 1024 * 1024
            with os.fdopen(fd, "wb") as f:
                while True:
                    chunk = await file.read(chunk_size)
                    if not chunk:
                        break
                    f.write(chunk)

            try:
                result = preprocess_voice_audio(
                    src_path=tmp_path,
                    dst_path=dst_path,
                    max_duration_s=max_duration_s,
                )
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e)) from e
            except Exception as e:
                raise HTTPException(
                    status_code=500, detail=f"Preprocessing failed: {e}"
                ) from e
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

        # Drop every stale cache (legacy + per-model) for this stem — the audio changed.
        import glob as _glob
        stale_paths = _glob.glob(os.path.join(custom_dir, f"{stem}.safetensors")) + _glob.glob(
            os.path.join(custom_dir, f"{stem}.*.safetensors")
        )
        for stale in stale_paths:
            try:
                os.remove(stale)
            except OSError:
                pass

        # Drop matching entries from the in-memory voice cache — only those
        # that point at this stem's files, not the whole cache.
        cache = self.pocket_tts.voice_cache
        for cached_key in list(cache.keys()):
            if os.path.basename(cached_key).startswith(f"{stem}."):
                cache.pop(cached_key, None)

        return {
            "filename": f"{stem}.wav",
            "path": result.path,
            "sample_rate": result.sample_rate,
            "duration_seconds": result.duration_seconds,
            "channels": result.channels,
            "original_sample_rate": result.original_sample_rate,
            "original_channels": result.original_channels,
            "original_duration_seconds": result.original_duration_seconds,
            "trimmed_silence_ms": result.trimmed_silence_ms,
            "truncated": result.truncated,
        }

    # POST /xvasynth/start
    def start_xvasynth(self):
        self.xvasynth.start_server()

    # POST /xvasynth/stop
    def stop_xvasynth(self):
        try:
            self.xvasynth.stop_server()
        except Exception as e:
            self.printr.print(
                f"Error stopping XVASynth: {e}", color=LogType.ERROR, server_only=True
            )

    def get_xvasynth_model_dirs(self):
        subfolders = []
        try:
            subfolders = [
                dir.name for dir in os.scandir(self.xvasynth.models_dir) if dir.is_dir()
            ]
        except Exception:
            pass

        return subfolders

    def get_xvasynth_voices(self, model_directory: str):
        voices = []
        directory = os.path.join(self.xvasynth.models_dir, model_directory)
        try:
            # listing all files in the directory
            files = [
                f
                for f in os.listdir(directory)
                if os.path.isfile(os.path.join(directory, f))
            ]

            # extracting unique base filenames
            unique_base_filenames = set(os.path.splitext(f)[0] for f in files)
            voices = list(unique_base_filenames)
        except Exception:
            # this can fail:
            # - on MacOS (always)
            # - in Dev mode if the dev hasn't copied the models dir to the repository
            # in these cases, we return an empty list and the client will lock the controls and show a warning.
            pass
        return voices

    # POST /open-filemanager
    def open_file_manager(self, path: str):
        show_in_file_manager(path)

    # POST /open-filemanager/config
    def open_config_directory(self, config_name: str):
        show_in_file_manager(self.config_manager.get_config_dir_path(config_name))

    # POST /open-filemanager/logs
    def open_logs_directory(self):
        show_in_file_manager(get_writable_dir("logs"))

    # POST /open-filemanager/audio-library
    def open_audio_library_directory(self):
        show_in_file_manager(get_audio_library_dir())

    # POST /open-filemanager/custom-voices
    def open_custom_voices_directory(self):
        show_in_file_manager(get_custom_voices_dir())

    # POST /open-filemanager/local-models
    def open_local_models_directory(self):
        show_in_file_manager(get_models_dir())

    # POST /open-filemanager/custom-skills
    def open_custom_skills_directory(self):
        show_in_file_manager(get_custom_skills_dir())

    # GET /models/openrouter
    async def get_openrouter_models(self):
        # OpenRouter shows its list without a key.
        return await self._list_provider_models(
            "OpenRouter",
            "https://openrouter.ai/api/v1/models",
            in_use=bool(self._configs_with(ConversationProvider.OPENROUTER)),
        )

    # GET /models/openrouter/decisions
    async def get_openrouter_decision_models(self):
        """The decision models OpenRouter lists. They answer only its System
        One route, not chat completions, so the main model's list must not
        offer them and this one offers nothing else."""
        decision = self.settings_service.settings.decision_model
        return await self._list_provider_models(
            "OpenRouter",
            "https://openrouter.ai/api/v1/models",
            params={"output_modalities": "decisions"},
            in_use=decision.enabled and decision.provider == DecisionModelProvider.OPENROUTER,
        )

    # GET /models/decision-model-server
    async def get_decision_model_server_models(self) -> list[str]:
        """The model ids the user's decision model server offers, for the
        model field. oMLX and local-jev list theirs at /v1/models; a server
        that does not gets an empty list and the field stays free text."""
        from providers.decision_model import SERVER_SECRET, server_base_url

        base = server_base_url(self.settings_service.settings.decision_model.server.endpoint)
        if not base:
            return []
        key = self.secret_keeper.secrets.get(SERVER_SECRET, "")
        try:
            response = await asyncio.to_thread(
                requests.get,
                url=f"{base}/v1/models",
                headers={"Authorization": f"Bearer {key}"} if key else {},
                timeout=5,
            )
            response.raise_for_status()
            return [str(m["id"]) for m in response.json().get("data", []) if m.get("id")]
        except Exception as e:
            self.printr.print(
                f"Decision model server: no model list from {base} ({e})",
                color=LogType.WARNING,
                server_only=True,
            )
            return []

    # GET /models/openrouter/endpoints
    async def get_openrouter_model_endpoints(self, model_id: str):
        if not model_id:
            return None
        try:
            response = await asyncio.to_thread(
                requests.get,
                url=f"https://openrouter.ai/api/v1/models/{model_id}/endpoints",
                timeout=10,
            )
            if response.status_code == 404:
                # Every config names an OpenRouter model, used or not. A retired one is only news to somebody
                # whose Wingman answers with it: that one has to pick another.
                if self._uses_openrouter_model(model_id):
                    self.printr.toast_error(
                        f"OpenRouter does not offer the model {model_id} (anymore). Please select another one."
                    )
                else:
                    self.printr.print(
                        f"OpenRouter does not offer the model {model_id} (anymore). No Wingman uses it.",
                        color=LogType.WARNING,
                        server_only=True,
                    )
                return None
            response.raise_for_status()
            content = response.json()
            result = OpenRouterEndpointResult(**content.get("data", {}))
            return result
        except Exception as e:
            report_failed_lookup("OpenRouter", e, in_use=self._uses_openrouter_model(model_id))
            return None

    def _uses_openrouter_model(self, model_id: str) -> bool:
        return any(
            config.openrouter.conversation_model == model_id for config in self._configs_with(ConversationProvider.OPENROUTER)
        )

    def _configs_with(self, provider: ConversationProvider) -> list:
        """The configs of the Wingmen that answer with this provider."""
        wingmen = self.tower.wingmen if self.tower else []
        return [w.config for w in wingmen if w.config.features.conversation_provider == provider]

    async def _list_provider_models(
        self, provider: str, url: str, secret: Optional[str] = None, params: Optional[dict] = None, in_use: bool = False
    ) -> list[dict]:
        """The models a provider lists, for a picker. Empty when they cannot be loaded; who hears about it is decided
        in services/provider_errors.py."""
        headers = {}
        if secret:
            key = await self.secret_keeper.retrieve(key=secret, requester=provider)
            if not key:
                return []  # The client asks for the key.
            headers["Authorization"] = f"Bearer {key}"
        try:
            response = await asyncio.to_thread(requests.get, url=url, params=params, headers=headers, timeout=10)
            response.raise_for_status()
            return response.json().get("data", [])
        except Exception as e:
            report_failed_lookup(provider, e, in_use=in_use)
            return []

    # GET /models/groq
    async def get_groq_models(self):
        return await self._list_provider_models(
            "Groq",
            "https://api.groq.com/openai/v1/models",
            "groq",
            in_use=bool(self._configs_with(ConversationProvider.GROQ)),
        )

    # GET /models/cerebras
    async def get_cerebras_models(self):
        return await self._list_provider_models(
            "Cerebras",
            "https://api.cerebras.ai/v1/models",
            "cerebras",
            in_use=bool(self._configs_with(ConversationProvider.CEREBRAS)),
        )

    # GET /models/xai
    async def get_xai_models(self):
        return await self._list_provider_models(
            "XAI",
            "https://api.x.ai/v1/models",
            "xai",
            in_use=bool(self._configs_with(ConversationProvider.XAI)),
        )

    # GET /models/mistral
    async def get_mistral_models(self):
        return await self._list_provider_models(
            "Mistral",
            "https://api.mistral.ai/v1/models",
            "mistral",
            in_use=bool(self._configs_with(ConversationProvider.MISTRAL)),
        )

    # GET /models/openai
    async def get_openai_models(self):
        return await self._list_provider_models(
            "OpenAI",
            "https://api.openai.com/v1/models",
            "openai",
            in_use=bool(self._configs_with(ConversationProvider.OPENAI)),
        )

    async def _fetch_subscription_models(self) -> dict:
        """The whole model list from the backend: chat models and support models.

        One request for both, because the two pickers in the client are on screen
        at the same time and the backend assembles them from the same catalogue.
        """
        # The device token, saved by the client on sign-in. Never ask for it: the
        # user does not know it, and the client may ask for the models before
        # it has saved the token.
        wingman_pro_token = await self.secret_keeper.retrieve(
            key="wingman_pro", requester="WingmanPro", prompt_if_missing=False
        )
        if not wingman_pro_token:
            raise SubscriptionNotSignedIn()
        response = requests.get(
            url=f"{self.settings_service.settings.wingman_pro.base_url}/api/v1/models",
            timeout=10,
            headers={
                "Authorization": f"Bearer {wingman_pro_token}",
                "Content-Type": "application/json",
            },
        )
        response.raise_for_status()
        body = response.json()
        return body if isinstance(body, dict) else {"models": body}

    async def get_wingman_pro_models(self):
        try:
            body = await self._fetch_subscription_models()
            # The backend answers {plan, models:[{id,name}], support:{...}}; the
            # client wants the bare list, the way the old endpoint returned it.
            return body.get("models", [])
        except SubscriptionNotSignedIn:
            # A fresh install before the first sign-in. Not an error worth a toast.
            return []
        except Exception as e:
            # Asked for at every start, also by people who use another provider.
            report_failed_lookup(
                "Wingman Subscription",
                e,
                in_use=bool(self._configs_with(ConversationProvider.WINGMAN_PRO)),
                own_key=False,
            )
            return []

    # GET /models/wingman-pro/support
    async def get_wingman_support_models(self):
        """The support models this plan offers, for the picker in Settings.

        Fails quietly with an empty list rather than a toast: this is asked for
        on every visit to the settings page, including by people with no
        subscription, and "you are not signed in" is not news worth a popup.
        """
        try:
            body = await self._fetch_subscription_models()
            return (body.get("support") or {}).get("models", [])
        except Exception:
            return []

    # GET /models/wingman-pro/routes
    async def get_wingman_routes(self) -> SubscriptionRoutes:
        """Which models serve the plan's fixed roles. Every field is None when
        not signed in or when the backend is unreachable: a card then says
        "cloud" without naming anything, which is right."""
        try:
            body = await self._fetch_subscription_models()
            routes = body.get("routes")
            if isinstance(routes, dict):
                return SubscriptionRoutes(**routes)
        except Exception:
            pass
        return SubscriptionRoutes()

    # GET /models/wingman-pro/tts
    async def get_wingman_tts_models(self) -> SubscriptionTtsModels:
        """Every TTS model of every plan, `available` for this one. Empty when
        not signed in or when the backend is unreachable."""
        from providers.wingman_subscription import tts_models_from

        try:
            return tts_models_from(await self._fetch_subscription_models())
        except Exception:
            return SubscriptionTtsModels()

    # GET /models/elevenlabs
    async def get_elevenlabs_models(self) -> list[ElevenlabsModel]:
        elevenlabs_api_key = await self.secret_keeper.retrieve(
            key="elevenlabs", requester="Elevenlabs"
        )
        if not elevenlabs_api_key:
            return []
        try:
            elevenlabs = ElevenLabs(api_key=elevenlabs_api_key, wingman_name="")

            # The request limit depends on the subscription tier, and the
            # lookups wait for each other, so all of it runs off the event loop.
            return await asyncio.to_thread(elevenlabs.get_models)
        except Exception as e:
            report_failed_lookup("ElevenLabs", e, in_use=True)  # Asked for by its own settings only.
            return []

    # GET /models/google
    async def get_google_models(self) -> list[types.Model]:
        google_api_key = await self.secret_keeper.retrieve(
            key="google", requester="Google"
        )
        if not google_api_key:
            return []
        google = GoogleGenAI(api_key=google_api_key)
        try:
            return await asyncio.to_thread(google.get_available_models)
        except Exception as e:
            report_failed_lookup("Google", e, in_use=bool(self._configs_with(ConversationProvider.GOOGLE)))
            return []
        finally:
            await google.aclose()

    # GET /models/metadata
    async def get_model_metadata_all(self):
        return await self.model_metadata_service.get_all()

    # GET /models/metadata/{model_id}
    async def get_model_metadata(self, model_id: str):
        result = await self.model_metadata_service.get(model_id)
        if result is None:
            return {}
        return result

    # GET /audio-library
    async def get_audio_library(self):
        return self.audio_library.get_audio_files()

    # POST /audio-library/play
    async def play_from_audio_library(
        self, name: str, path: str, volume: Optional[float] = 1.0
    ):
        await self.audio_library.audio_library_toggle_play(
            audio_file=AudioFile(name=name, path=path), volume_modifier=volume
        )

    def on_audio_library_playback_finished(self, audio_file: AudioFile):
        if self._connection_manager:
            command = AudioLibraryPlaybackFinishedCommand(audio_file=audio_file)
            self.ensure_async(self._connection_manager.broadcast(command))

    async def _fetch_embed_model_in_background(self) -> None:
        """Download the embedding model while the user already works with
        Core, and switch memory on when it is there."""
        if getattr(self, "_embed_downloading", False):
            return
        self._embed_downloading = True
        try:
            if not await self._ensure_embed_model(show_progress=False):
                return
            if self.local_model_manager.embed_model_available():
                await self.local_ai_service.initialize()
                await self.printr.print_async(
                    "Memory model downloaded. Your Wingmen remember from now on.",
                    color=LogType.MEMORY,
                )
        except Exception as error:
            self.printr.print(
                f"Memory model download failed: {error}", color=LogType.ERROR, server_only=True
            )
        finally:
            self._embed_downloading = False

    async def _ensure_embed_model(self, show_progress: bool = True) -> bool:
        """Fetch the embedding model if memory needs it and it is not here yet.

        Only the embedding model, and only when at least one wingman has
        persistent memory switched on. The support model is never fetched
        automatically — see the note at step 5 in ``startup``.
        """
        if self.local_model_manager.embed_model_available():
            return True

        wingmen = self.tower.wingmen if self.tower else []
        if not any(getattr(w.config, "persistent_memory", False) for w in wingmen):
            return False

        await self.printr.print_async(
            "Memory is on but the embedding model is missing — downloading it...",
            color=LogType.INFO,
            server_only=True,
        )

        progress_state = {}

        def on_download_progress(filename, pct, downloaded_mb, total_mb):
            progress_state["filename"] = filename
            progress_state["pct"] = pct
            progress_state["downloaded_mb"] = downloaded_mb
            progress_state["total_mb"] = total_mb

        download_task = asyncio.create_task(
            self.local_model_manager.download_models(
                cuda_available=self.system_manager.is_cuda_available(),
                on_progress=on_download_progress,
                support=False,
            )
        )

        while not download_task.done():
            if show_progress and progress_state:
                pct = progress_state.get("pct", 0)
                dl_mb = progress_state.get("downloaded_mb", 0)
                t_mb = progress_state.get("total_mb", 0)
                await self.set_core_state(
                    CoreState.LOADING_CONFIG,
                    message=f"Downloading the memory model... ({dl_mb} / {t_mb} MB)",
                    progress=pct / 100.0 if pct else None,
                )
            await asyncio.sleep(0.5)

        if not await download_task:
            self.printr.toast_error(
                "Could not download the memory model. Memory stays off until it "
                "is downloaded. Try again in Settings > Local AI or restart Wingman AI."
            )
            return False
        return True

    # ── Local AI Endpoints ────────────────────────────────────────

    # GET /settings/local-ai/status
    async def get_local_ai_status(self) -> dict:
        status = self.local_model_manager.get_status()
        status["is_ready"] = self.local_ai_service.is_ready()
        status["cuda_available"] = self.system_manager.is_cuda_available()
        return status

    # GET /settings/local-ai/backends
    def get_local_ai_backends(self) -> list[str]:
        backends = self.local_model_manager.get_available_backends()
        # Filter CUDA out if not available on this machine
        if not self.system_manager.is_cuda_available():
            backends = [b for b in backends if b != "cuda"]
        return backends

    # GET /settings/local-ai/support-models
    def get_local_ai_support_models(self) -> list[dict]:
        return self.local_model_manager.get_support_models()

    # GET /settings/local-ai/embed-models
    def get_local_ai_embed_models(self) -> list[dict]:
        return self.local_model_manager.get_embed_models()

    # POST /settings/local-ai/download-models
    async def download_local_ai_models(self, support: bool = True) -> dict:
        """Fetch the local models.

        ``support`` is off when the caller only needs embeddings — that is the
        cloud mode case, where the 1.28 GB support model would be dead weight but
        the 250 MB embedding model still feeds the vector database.
        """
        success = await self.local_model_manager.download_models(
            cuda_available=self.system_manager.is_cuda_available(),
            support=support,
        )
        if success:
            await self.local_ai_service.initialize()
        return {
            "success": success,
            **self.local_model_manager.get_status(),
        }

    # POST /settings/local-ai/playground/chat
    async def playground_chat(self, request: PlaygroundChatRequest) -> dict:
        """Test the support model with a system + user message.

        When iterations > 1, runs the same prompt multiple times and returns
        all responses so users can evaluate output variety and quality.
        """
        if not self.local_ai_service.is_ready():
            return {
                "success": False,
                "error": "The Support Model is not ready. In Cloud mode, sign in with your Wingman account; in Local mode, download the models in Settings.",
            }

        iterations = max(1, min(request.iterations, 20))

        def _run():
            benchmark = Benchmark("playground_chat")
            responses = []
            for i in range(iterations):
                label = f"iteration_{i + 1}"
                benchmark.start_snapshot(label)
                result = self.local_ai_service.support(
                    text=request.user_message,
                    system_prompt=request.system_message,
                    temperature=request.temperature,
                    top_p=request.top_p,
                    top_k=request.top_k,
                    presence_penalty=request.presence_penalty,
                    reasoning=request.reasoning,
                )
                snap = benchmark.finish_snapshot()
                elapsed_ms = snap.execution_time_ms if snap else 0
                responses.append({
                    "text": result.text if result.text else "",
                    "reasoning": result.reasoning_content or "",
                    "truncated": result.truncated,
                    "completion_tokens": result.completion_tokens or 0,
                    "time_ms": round(elapsed_ms, 1),
                })
            return responses, benchmark.finish()

        responses, bench_result = await asyncio.to_thread(_run)

        return {
            "success": True,
            "responses": responses,
            # Keep single-response field for backward compat
            "response": responses[0]["text"] if responses else "",
            "benchmark": bench_result.model_dump(),
        }

    # ── Playground lab configuration (single source of truth) ───
    # Maps each prompt to the preset used in production and a realistic
    # example user message that matches the exact format the real code sends.
    PROMPT_LAB_CONFIG: dict[str, dict] = {
        "condense-conversation": {
            "production_preset": "Balanced",
            "production_reasoning": True,
            "example_message": (
                "CONVERSATION TO SUMMARIZE:\n"
                "User: What's the best ship for solo bounty hunting?\n"
                "Assistant: For solo bounty hunting, the Aegis Vanguard Warden is hard to beat. "
                "It has heavy forward firepower, strong shields, and good range. The Drake Cutlass Black "
                "is a more affordable option with decent combat capability plus cargo space.\n"
                "User: I've been flying my Cutlass Black but I keep dying to Hammerheads. Any tips?\n"
                "Assistant: Hammerheads are tough targets for a solo pilot. Focus on hit-and-run attacks "
                "— approach fast, unload on one shield face, then boost away before turrets track you. "
                "Aim for the engines to reduce their mobility. Consider upgrading to Size 3 gimballed "
                "weapons for better sustained DPS.\n"
                "User: Good advice. My org is planning a group bounty night on Saturday, maybe I'll "
                "save the Hammerheads for that.\n"
                "Assistant: That's a smart plan! With a wing of 3-4 fighters, you can coordinate "
                "shield-face attacks and take down Hammerheads much more efficiently. Have someone fly "
                "an ERT-capable ship to pull the contracts.\n"
                "\n---\n"
                "Now list every fact from the conversation above as bullet points.\n"
                "Start from the FIRST message, end at the LAST. Include all secrets, names, "
                "preferences, and creative content:"
            ),
        },
        "extract-memories": {
            "production_preset": "Precise",
            "production_reasoning": False,
            "example_message": (
                "STORED FACTS:\n1. Name is Shackles\n2. Owns an Aurora MR\n\n"
                "EPISODE SO FAR:\n(none)\n\nNEW MESSAGES:\n"
                "user: Hey, can you check the trade prices for laranite at Lorville?\n"
                "assistant: Laranite is currently buying at 31.26 aUEC per unit at the TDD in Lorville. "
                "The sell price at Port Tressler is around 33.10 aUEC, so you'd make about 1.84 per "
                "unit profit on that route.\n"
                "user: Nice, I'll load up my C2 Hercules. It can carry 696 SCU so that should be a "
                "decent run. My buddy Marcus and I have been grinding trade runs all week to save up "
                "for an Idris.\n"
                "assistant: That's ambitious! An Idris is a serious investment. With 696 SCU of "
                "laranite per run, you're looking at about 1,280 aUEC profit per run. How much have "
                "you saved so far?\n"
                "user: We're at about 12 million, still a long way to go. Oh, I also joined the org "
                '"Stellar Logistics Corp" last week, they do coordinated trade convoys which should help.'
            ),
        },
        "greeting-default": {
            "production_preset": "Balanced",
            "example_message": "Generate your greeting.",
        },
        "greeting-returning": {
            "production_preset": "Creative",
            "example_message": "Generate your greeting.",
        },
        "filler-response": {
            "production_preset": "Balanced",
            "example_message": 'User request: "Hola Em, ¿puedes comprobarme si ha cambiado el precio del hierro?"',
        },
        # enhance-backstory: uses the conversation LLM, not the support model — not listed here
        "radio-chatter": {
            "production_preset": None,  # uses main LLM, not support model
            "example_message": (
                "Generate radio chatter between 3 pilots approaching a space station. "
                "5 messages total. They should be requesting landing clearance, commenting "
                "on traffic, and coordinating their approach vectors."
            ),
        },
        "support-default": {
            "production_preset": "Balanced",
            "example_message": (
                "The Aegis Gladius is a light fighter originally developed for the UEE Navy as a "
                "patrol and intercept craft. It features a sleek, angular design optimized for speed "
                "and agility in dogfighting scenarios. The ship has three weapon hardpoints — two "
                "Size 3 on the wings and one Size 3 on the nose — making it a potent threat despite "
                "its small size. It lacks any cargo capacity, reinforcing its pure combat role. The "
                "Gladius has been a mainstay of military and civilian combat pilots since its "
                "introduction, valued for its excellent maneuverability and reliable power plant."
            ),
        },
        "support-tool-response": {
            "production_preset": "Precise",
            "example_message": (
                "DATA TO SUMMARIZE:\n"
                '{"status": "success", "data": {"ship": "Constellation Andromeda", '
                '"manufacturer": "RSI", "role": "Multi-crew explorer", "crew": {"min": 1, "max": 4}, '
                '"cargo_scu": 96, "price_auec": 3250000, "weapons": [{"mount": "Turret", "size": 4, '
                '"count": 2}, {"mount": "Fixed", "size": 5, "count": 2}, {"mount": "Missile", '
                '"size": 2, "count": 28}], "shields": [{"type": "FR-76", "size": "L", "count": 2}], '
                '"quantum_drive": "Odyssey", "status": "Flight Ready", "last_updated": "2954-03-15"}}'
                "\n\n---\n"
                "Summarize the above data. Preserve all key facts, numbers, names, IDs, and status values:"
            ),
        },
        "tts-test-praise": {
            "production_preset": "Precise",
            "example_message": "Generate a sentence.",
        },
    }

    async def playground_list_prompts(self) -> list[dict]:
        """List available prompt templates for the playground."""
        from services.file import get_prompt
        import os

        prompts_dir = os.path.join(
            os.path.abspath(os.path.dirname(__file__)), "prompts"
        )
        results = []
        for filename in sorted(os.listdir(prompts_dir)):
            if filename.endswith(".md"):
                name = filename[:-3]
                content = get_prompt(name)
                first_line = content.split("\n")[0].strip()
                lab_config = self.PROMPT_LAB_CONFIG.get(name, {})
                results.append({
                    "name": name,
                    "label": first_line[:60] + ("…" if len(first_line) > 60 else ""),
                    "content": content,
                    "production_preset": lab_config.get("production_preset"),
                    "production_reasoning": lab_config.get("production_reasoning", False),
                    "example_message": lab_config.get("example_message"),
                })
        return results

    async def playground_list_presets(self) -> list[dict]:
        """List sampling presets from the SamplingPreset enum."""
        from services.skill_local_ai import SamplingPreset

        return [
            {
                "name": preset.name.capitalize(),
                "temperature": preset.temperature,
                "top_p": preset.top_p,
                "top_k": preset.top_k,
                "presence_penalty": preset.presence_penalty,
            }
            for preset in SamplingPreset
        ]

    # POST /settings/local-ai/detect-context-size
    async def detect_remote_context_size(
        self, request: DetectContextSizeRequest
    ) -> dict:
        """Detect a remote llama.cpp support server's context window via /props.

        Lets users point Wingman at a powerful self-hosted model and have all
        the auto-sized budgets scale to its real context window.
        """
        n_ctx = await asyncio.to_thread(
            LlamaCppRemote.detect_context_size, request.host, request.port
        )
        if n_ctx:
            return {"success": True, "n_ctx": n_ctx}
        return {
            "success": False,
            "error": (
                "Could not read context size. Make sure the host/port point at a "
                "reachable llama.cpp server that exposes /props."
            ),
        }

    # GET /settings/local-ai/playground/memory-scenarios
    async def playground_list_memory_scenarios(self) -> list[dict]:
        """List the simulated conversations the Persistent Memory test suite can run.

        The suite lives in the internal eval harness, which is not part of a
        packaged build — it was never listed in ``WingmanAiCore.spec``. Running
        from source with the harness present, this works; otherwise it returns
        an empty list rather than a 500, and the Lab shows nothing to run.
        """
        try:
            from evals.memory_suite.scenarios import SCENARIOS
        except ImportError:
            return []

        return [
            {
                "id": s.id,
                "title": s.title,
                "category": s.category,
                "message_count": len(s.messages),
                "expected_fact_count": len(s.expect_facts),
                "recall_probe_count": len(s.recall),
            }
            for s in SCENARIOS
        ]

    # POST /settings/local-ai/playground/memory-suite
    async def playground_run_memory_scenario(
        self, request: MemorySuiteRequest
    ) -> dict:
        """Run one Persistent Memory scenario end-to-end against the loaded models
        and return a scorecard (extraction facts, recall probes, greeting).

        This drives the REAL pipeline (extract -> store -> recall) on a throwaway
        database, so it never touches the user's actual memories.
        """
        if not self.local_ai_service.is_ready():
            return {
                "success": False,
                "error": "The Support Model is not ready. In Cloud mode, sign in with your Wingman account; in Local mode, download the models in Settings.",
            }

        try:
            from evals.memory_suite.harness import run_scenario
            from evals.memory_suite.profiles import DEFAULT
            from evals.memory_suite.scenarios import get_scenarios
        except ImportError:
            return {
                "success": False,
                "error": (
                    "The memory test suite is not part of this build. It ships "
                    "only with a source checkout of Wingman AI Core."
                ),
            }

        matches = get_scenarios(ids=[request.scenario_id]) if request.scenario_id else []
        if not matches:
            return {"success": False, "error": f"Unknown scenario '{request.scenario_id}'."}

        scenario = matches[0]
        samples = max(1, min(request.samples, 5))
        result = await asyncio.to_thread(
            run_scenario, self.local_ai_service, scenario, DEFAULT, samples
        )
        # Include the conversation so the UI can show what was fed in.
        result["messages"] = scenario.messages
        return {"success": True, "result": result}

    # POST /settings/local-ai/playground/embed
    async def playground_embed(self, texts: list[str] = Body(...)) -> dict:
        """Test the embedding model with one or more texts."""
        if not self.local_ai_service.is_ready():
            return {
                "success": False,
                "error": "The Support Model is not ready. In Cloud mode, sign in with your Wingman account; in Local mode, download the models in Settings.",
            }

        def _run():
            benchmark = Benchmark("playground_embed")
            benchmark.start_snapshot("inference")
            result = self.local_ai_service.embed(texts)
            benchmark.finish_snapshot()
            return result, benchmark.finish()

        result, bench_result = await asyncio.to_thread(_run)

        if result is None:
            return {"success": False, "error": "Embedding returned no result."}

        return {
            "success": True,
            "embeddings": [
                {"text": t, "dimensions": len(e), "preview": e[:8]}
                for t, e in zip(texts, result)
            ],
            "benchmark": bench_result.model_dump(),
        }

    # POST /settings/local-ai/playground/benchmark
    async def playground_benchmark(
        self,
        iterations: int = 3,
    ) -> dict:
        """Run an automated benchmark suite over both models."""
        if not self.local_ai_service.is_ready():
            return {
                "success": False,
                "error": "The Support Model is not ready. In Cloud mode, sign in with your Wingman account; in Local mode, download the models in Settings.",
            }

        iterations = max(1, min(iterations, 20))

        return await asyncio.to_thread(self._run_benchmark_sync, iterations)

    def _run_benchmark_sync(self, iterations: int) -> dict:
        """Blocking benchmark loop — runs in a thread to keep the event loop free."""
        benchmark = Benchmark("full_benchmark")
        results = {"support_runs": [], "embed_runs": []}

        # Support model benchmark
        test_texts = [
            "The quick brown fox jumps over the lazy dog. This is a short test sentence.",
            "Artificial intelligence is transforming how we interact with technology. Large language models can understand and generate human-like text, while embedding models convert text into numerical vectors that capture semantic meaning. These capabilities enable powerful applications like semantic search, text summarization, and conversational AI assistants.",
            "In a galaxy far, far away, there existed a civilization that had mastered the art of faster-than-light travel. Their ships could traverse the vast emptiness between star systems in mere hours. The key to their technology was a crystal found only in the deepest mines of their home world. This crystal, when properly refined and charged, could bend the fabric of spacetime itself, creating tunnels through which spacecraft could pass almost instantaneously. However, the supply of this precious mineral was dwindling, and the civilization faced an existential crisis as they searched for alternatives.",
        ]

        # Cycle through SamplingPreset enum (single source of truth)
        from services.skill_local_ai import SamplingPreset
        all_presets = list(SamplingPreset)

        for i in range(iterations):
            preset = all_presets[i % len(all_presets)]
            for j, text in enumerate(test_texts):
                label = f"support_iter{i+1}_text{j+1}_{len(text)}chars"
                benchmark.start_snapshot(label)
                res = self.local_ai_service.support(
                    text=text,
                    preset=preset,
                )
                benchmark.finish_snapshot()

                # Compute tokens/sec from the snapshot we just finished
                snap = benchmark.snapshots[-1] if benchmark.snapshots else None
                elapsed_sec = (snap.execution_time_ms / 1000.0) if snap else 0
                completion_tokens = (
                    res.completion_tokens if res.completion_tokens else 0
                )
                tokens_per_sec = (
                    completion_tokens / elapsed_sec
                    if elapsed_sec > 0 and completion_tokens > 0
                    else 0
                )

                results["support_runs"].append(
                    {
                        "iteration": i + 1,
                        "input_length": len(text),
                        "output_length": len(res.text) if res.text else 0,
                        "prompt_tokens": res.prompt_tokens if res.prompt_tokens else 0,
                        "completion_tokens": completion_tokens,
                        "tokens_per_sec": round(tokens_per_sec, 1),
                        "label": label,
                        "preset": preset.name,
                        "temperature": preset.temperature,
                        "top_p": preset.top_p,
                        "top_k": preset.top_k,
                        "presence_penalty": preset.presence_penalty,
                    }
                )

        # Embed benchmark
        embed_inputs = [
            ["Hello world"],
            ["The quick brown fox", "jumps over the lazy dog"],
            [
                "Artificial intelligence",
                "machine learning",
                "deep neural networks",
                "natural language processing",
            ],
        ]

        for i in range(iterations):
            for j, texts in enumerate(embed_inputs):
                label = f"embed_iter{i+1}_batch{j+1}_{len(texts)}texts"
                benchmark.start_snapshot(label)
                res = self.local_ai_service.embed(texts)
                benchmark.finish_snapshot()
                results["embed_runs"].append(
                    {
                        "iteration": i + 1,
                        "num_texts": len(texts),
                        "dimensions": len(res[0]) if res else 0,
                        "label": label,
                    }
                )

        bench_result = benchmark.finish()
        snapshots = bench_result.snapshots or []

        # Calculate averages
        sum_times = [
            s.execution_time_ms for s in snapshots if s.label.startswith("support_")
        ]
        emb_times = [
            s.execution_time_ms for s in snapshots if s.label.startswith("embed_")
        ]

        # Tokens/sec stats from support runs
        tps_values = [
            r["tokens_per_sec"]
            for r in results["support_runs"]
            if r["tokens_per_sec"] > 0
        ]
        avg_tokens_per_sec = (
            round(sum(tps_values) / len(tps_values), 1) if tps_values else 0
        )

        return {
            "success": True,
            "iterations": iterations,
            "total_time_ms": bench_result.execution_time_ms,
            "formatted_total_time": bench_result.formatted_execution_time,
            "support_avg_ms": sum(sum_times) / len(sum_times) if sum_times else 0,
            "embed_avg_ms": sum(emb_times) / len(emb_times) if emb_times else 0,
            "avg_tokens_per_sec": avg_tokens_per_sec,
            "snapshots": [s.model_dump() for s in snapshots],
            "runs": results,
        }

    # POST /settings/test/parakeet
    async def test_parakeet(self) -> TestConnectionResult:
        """Test Parakeet by transcribing a short audio sample (locally or remotely)."""
        settings = self.settings_service.settings.stt.parakeet

        if self.settings_service.settings.stt.provider != SttProvider.PARAKEET:
            return TestConnectionResult(
                success=False,
                provider="parakeet",
                error="Parakeet is not the active STT provider.",
            )

        wav_path = os.path.join(self.app_root_path, "audio_samples", "beep.wav")
        config = ParakeetSttConfig(temperature=0.0)

        if settings.run_locally:
            if self.parakeet._loading:
                return TestConnectionResult(
                    success=False,
                    provider="parakeet",
                    error="Parakeet model is still loading. Please wait and try again.",
                )
            if not self.parakeet.model:
                return TestConnectionResult(
                    success=False,
                    provider="parakeet",
                    error="Parakeet model is not loaded. Check STT settings.",
                )

        try:
            result = self.parakeet.transcribe(config=config, filename=wav_path)
            if result and result.text is not None:
                return TestConnectionResult(success=True, provider="parakeet")
            return TestConnectionResult(
                success=False,
                provider="parakeet",
                error="Transcription returned no result.",
            )
        except Exception as e:
            return TestConnectionResult(
                success=False, provider="parakeet", error=str(e)
            )

    # POST /settings/test/decision-model
    async def test_decision_model(self) -> TestConnectionResult:
        """Ask the chosen decision model one yes/no question, the way a turn
        would, with the provider, model and key saved right now."""
        from providers.decision_model import DecisionModelClient, noul

        settings = self.settings_service.settings
        provider = settings.decision_model.provider.value
        client = DecisionModelClient(settings=settings)
        result = await asyncio.to_thread(
            client.decide,
            {"transcript": "Shields up!"},
            {"order": noul("The speaker is giving an order.")},
        )
        if result.ok and result.answers.get("order"):
            return TestConnectionResult(success=True, provider=provider)
        return TestConnectionResult(
            success=False,
            provider=provider,
            error=result.error or "The model answered, but not the question.",
        )

    # POST /settings/test/xvasynth
    async def test_xvasynth(self) -> TestConnectionResult:
        """Test the XVASynth server connection."""
        settings = self.settings_service.settings.xvasynth
        try:
            response = requests.get(
                url=f"{settings.host}:{settings.port}",
                timeout=10,
            )
            if response.ok:
                return TestConnectionResult(success=True, provider="xvasynth")
            return TestConnectionResult(
                success=False,
                provider="xvasynth",
                error=f"Server returned status {response.status_code}",
            )
        except requests.ConnectionError:
            return TestConnectionResult(
                success=False,
                provider="xvasynth",
                error=f"Could not connect to {settings.host}:{settings.port}. Is the server running?",
            )
        except Exception as e:
            return TestConnectionResult(
                success=False, provider="xvasynth", error=str(e)
            )

    # POST /settings/test/local-ai/support
    async def test_local_ai_support(self) -> TestConnectionResult:
        """Test the local AI support model."""
        if not self.local_ai_service.is_ready():
            return TestConnectionResult(
                success=False,
                provider="local_ai_support",
                error="The Support Model is not ready. In Cloud mode, sign in with your Wingman account; in Local mode, download the models in Settings.",
            )
        try:
            result = self.local_ai_service.support(
                text="The quick brown fox jumps over the lazy dog.",
            )
            if result and result.text:
                return TestConnectionResult(success=True, provider="local_ai_support")
            return TestConnectionResult(
                success=False,
                provider="local_ai_support",
                error="Support Model returned no result.",
            )
        except Exception as e:
            return TestConnectionResult(
                success=False, provider="local_ai_support", error=str(e)
            )

    # POST /settings/test/local-ai/embed
    async def test_local_ai_embed(self) -> TestConnectionResult:
        """Test the local AI embedding model.

        Gated on ``embed_ready``, not on ``is_ready``: in Cloud mode the two
        come apart. The Support Model answers over the network while the Embed
        Model still has to be downloaded here, so asking about the Support
        Model would fail this test for anyone who is not signed in — even
        though embedding works fine on their machine.
        """
        if not self.local_ai_service.embed_ready():
            return TestConnectionResult(
                success=False,
                provider="local_ai_embed",
                error="The Embed Model is not ready. Download it in Settings.",
            )
        try:
            result = self.local_ai_service.embed(["hello world"])
            if result and len(result) > 0:
                return TestConnectionResult(success=True, provider="local_ai_embed")
            return TestConnectionResult(
                success=False,
                provider="local_ai_embed",
                error="Embedding returned no result.",
            )
        except Exception as e:
            return TestConnectionResult(
                success=False, provider="local_ai_embed", error=str(e)
            )

    # POST /settings/test/hud-server
    async def test_hud_server(self) -> TestConnectionResult:
        """Test the HUD server connection via its health endpoint."""
        settings = self.settings_service.settings.hud_server
        try:
            host = settings.host or "127.0.0.1"
            port = settings.port or 7862
            # Ensure host has a scheme
            if not host.startswith("http"):
                host = f"http://{host}"
            response = requests.get(
                url=f"{host}:{port}/health",
                timeout=5,
            )
            if response.ok:
                data = response.json()
                if data.get("status") == "healthy":
                    return TestConnectionResult(success=True, provider="hud_server")
                return TestConnectionResult(
                    success=False,
                    provider="hud_server",
                    error=f"HUD server responded but status is '{data.get('status', 'unknown')}'",
                )
            return TestConnectionResult(
                success=False,
                provider="hud_server",
                error=f"Server returned status {response.status_code}",
            )
        except requests.ConnectionError:
            return TestConnectionResult(
                success=False,
                provider="hud_server",
                error=f"Could not connect to HUD server. Is it running?",
            )
        except Exception as e:
            return TestConnectionResult(
                success=False, provider="hud_server", error=str(e)
            )

    # POST /settings/test/pocket-tts
    async def test_pocket_tts(self) -> TestConnectionResult:
        """Test PocketTTS: check local model is loaded or remote server is reachable."""
        settings = self.settings_service.settings.pocket_tts
        if not settings.enable:
            return TestConnectionResult(
                success=False,
                provider="pocket_tts",
                error="PocketTTS is not enabled.",
            )

        if settings.run_locally:
            if self.pocket_tts.model is not None:
                return TestConnectionResult(success=True, provider="pocket_tts")
            return TestConnectionResult(
                success=False,
                provider="pocket_tts",
                error="PocketTTS model is not loaded. Try toggling PocketTTS off and on.",
            )

        # Remote mode — hit the server's health endpoint
        try:
            base = PocketTTS.normalize_remote_url(settings.host, settings.port)
            response = requests.get(
                url=f"{base}/health",
                timeout=5,
            )
            if response.ok:
                return TestConnectionResult(success=True, provider="pocket_tts")
            return TestConnectionResult(
                success=False,
                provider="pocket_tts",
                error=f"Server returned status {response.status_code}",
            )
        except requests.ConnectionError:
            return TestConnectionResult(
                success=False,
                provider="pocket_tts",
                error=f"Could not connect to PocketTTS server at {base}. Is it running?",
            )
        except Exception as e:
            return TestConnectionResult(
                success=False, provider="pocket_tts", error=str(e)
            )

    # POST /settings/test/openai-compatible-tts
    async def test_openai_compatible_tts(
        self,
        base_url: str = Body(..., embed=True),
    ) -> TestConnectionResult:
        """Test an OpenAI-compatible TTS server by probing known endpoints."""
        if not base_url:
            return TestConnectionResult(
                success=False,
                provider="openai_compatible_tts",
                error="No base URL configured.",
            )
        url = base_url.rstrip("/")
        # Try endpoints in order: /health, /audio/speech (GET → 405 still proves liveness), root
        probe_paths = ["/health", "/audio/speech", ""]
        try:
            for path in probe_paths:
                try:
                    response = requests.get(url=f"{url}{path}", timeout=10)
                    # 2xx or 405 (method not allowed) both prove the server is alive
                    if response.ok or response.status_code == 405:
                        return TestConnectionResult(
                            success=True, provider="openai_compatible_tts"
                        )
                except requests.ConnectionError:
                    continue
            return TestConnectionResult(
                success=False,
                provider="openai_compatible_tts",
                error=f"Could not connect to {base_url}. Is the server running?",
            )
        except Exception as e:
            return TestConnectionResult(
                success=False, provider="openai_compatible_tts", error=str(e)
            )

    # POST /local-ai/support
    async def api_support(
        self,
        text: str = Body(..., embed=True),
        system_prompt: str = Body(
            "",
            embed=True,
        ),
    ) -> dict:
        """Public API: Process text using the local AI support model.

        Output token budget is computed automatically from the context window.
        """
        if not self.local_ai_service.is_ready():
            raise HTTPException(
                status_code=503,
                detail="The Support Model is not ready. In Cloud mode, sign in with your Wingman account; in Local mode, download the models in Settings.",
            )
        result = self.local_ai_service.support(
            text=text, system_prompt=system_prompt
        )
        if result.text is None:
            raise HTTPException(status_code=500, detail="Support model call failed.")
        return {"result": result.text}

    # POST /local-ai/enhance-backstory
    async def api_enhance_backstory(
        self,
        wingman_name: str = Body(...),
        backstory: str = Body(...),
    ) -> dict:
        """Enhance a wingman backstory using that wingman's conversation LLM.

        Uses the specific wingman's conversation provider (OpenAI, Groq, etc.)
        — not the local support model — because backstory enhancement requires
        a capable model that can follow complex prompt-engineering rules.
        """
        from wingmen.open_ai_wingman import OpenAiWingman

        wingman = self.tower.get_wingman_by_name(wingman_name) if self.tower else None
        if not wingman or not isinstance(wingman, OpenAiWingman):
            raise HTTPException(
                status_code=404,
                detail=f"Wingman '{wingman_name}' not found or has no conversation provider.",
            )

        MAX_BACKSTORY_TOKENS = 2048
        backstory_tokens = count_tokens(backstory)
        if backstory_tokens > MAX_BACKSTORY_TOKENS:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Backstory too long: ~{backstory_tokens} tokens "
                    f"(max {MAX_BACKSTORY_TOKENS}). "
                    f"Consider shortening your backstory."
                ),
            )

        system_prompt = get_prompt("enhance-backstory")
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": backstory},
        ]

        # 424, not 500: the provider failed (and actual_llm_call already told
        # the user why). A 5xx would be reported as a bug in Core.
        try:
            completion = await wingman.actual_llm_call(messages)
        except Exception as e:
            raise HTTPException(
                status_code=424,
                detail=f"LLM call failed: {e}",
            )

        if not completion or not completion.choices:
            raise HTTPException(
                status_code=424,
                detail="Backstory enhancement failed — no response from LLM.",
            )

        result_text = completion.choices[0].message.content
        if not result_text:
            raise HTTPException(
                status_code=500,
                detail="Backstory enhancement failed — empty response.",
            )

        enhanced, summary = parse_enhanced_backstory(result_text)

        raw_model = getattr(completion, "model", None) or ""
        # Strip date suffixes like "-2025-04-14" for a friendlier display name
        model_name = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", raw_model)
        usage = getattr(completion, "usage", None)
        prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
        completion_tokens = getattr(usage, "completion_tokens", 0) or 0
        return {
            "result": enhanced,
            "summary": summary,
            "model": model_name,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        }

    # GET /local-ai/enhance-backstory-budget
    async def api_enhance_backstory_budget(self) -> dict:
        """Return the max backstory tokens for enhancement.

        Since this now uses the conversation LLM (not the local support model),
        the budget is simply the hard cap.
        """
        MAX_BACKSTORY_TOKENS = 2048
        return {
            "max_backstory_tokens": MAX_BACKSTORY_TOKENS,
        }

    # POST /local-ai/embed
    async def api_embed(self, texts: list[str] = Body(...)) -> dict:
        """Public API: Generate embeddings using the local AI service."""
        if not self.local_ai_service.is_ready():
            raise HTTPException(
                status_code=503,
                detail="The Support Model is not ready. In Cloud mode, sign in with your Wingman account; in Local mode, download the models in Settings.",
            )
        result = self.local_ai_service.embed(texts)
        if result is None:
            raise HTTPException(status_code=500, detail="Embedding failed.")
        return {"embeddings": result}

    # POST /elevenlabs/generate-sfx
    async def generate_sfx_elevenlabs(
        self,
        prompt: str,
        path: str,
        name: str,
        duration_seconds: Optional[float] = None,
        prompt_influence: Optional[float] = None,
    ):
        elevenlabs_api_key = await self.secret_keeper.retrieve(
            key="elevenlabs", requester="Elevenlabs"
        )
        elevenlabs = ElevenLabs(api_key=elevenlabs_api_key, wingman_name="")
        try:
            audio_bytes = await elevenlabs.generate_sound_effect(
                prompt=prompt,
                duration_seconds=duration_seconds,
                prompt_influence=prompt_influence,
            )

            if not name.endswith(".mp3"):
                name += ".mp3"

            directory = os.path.join(get_audio_library_dir(), path)
            os.makedirs(directory, exist_ok=True)

            if os.path.exists(os.path.join(directory, name)):

                def get_unique_filename(directory: str, filename: str) -> str:
                    base, extension = os.path.splitext(filename)
                    counter = 1
                    while os.path.exists(os.path.join(directory, filename)):
                        filename = f"{base}-{counter}{extension}"
                        counter += 1
                    return filename

                name = get_unique_filename(directory, name)

            with open(os.path.join(directory, name), "wb") as f:
                f.write(audio_bytes)

            await self.audio_library.start_playback(
                audio_file=AudioFile(name=name, path=path)
            )
        except ValueError as e:
            self.printr.toast_error(f"Elevenlabs: \n{str(e)}")
            return False

        return True

    # GET /elevenlabs/subscription-data
    async def get_elevenlabs_subscription_data(self):
        elevenlabs_api_key = await self.secret_keeper.retrieve(
            key="elevenlabs", requester="Elevenlabs"
        )
        elevenlabs = ElevenLabs(api_key=elevenlabs_api_key, wingman_name="")
        try:
            # Run the synchronous method in a separate thread
            loop = asyncio.get_running_loop()
            with ThreadPoolExecutor() as pool:
                data = await loop.run_in_executor(
                    pool, elevenlabs.get_subscription_data
                )
            return data
        except Exception as e:
            # The audio library asks for it whenever there is a key, whatever the user speaks with.
            self.printr.print(
                f"ElevenLabs: could not load the subscription: {e}", color=LogType.WARNING, server_only=True
            )

    async def shutdown(self):
        await self.set_core_state(CoreState.SHUTTING_DOWN)

        # Stop HUD Server
        await self._stop_hud_server()
        await ScGameLogService().stop()
        await ScTelemetryService().stop()

        # The wingmen first: their skills (radio chatter, timers) may still
        # be synthesizing, and their memory checkpoint needs the models.
        await self.unload_tower()

        if self.settings_service.settings.xvasynth.enable:
            self.stop_xvasynth()
        if self.settings_service.settings.pocket_tts.enable:
            self.stop_pocket_tts()

        # Stop managed llama-server processes
        self.llama_cpp_provider.unload_models()

        self.printr.print(
            "Core shutdown.",
            server_only=True,
            color=LogType.SYSTEM,
        )

    # GET /memories/{wingman_name}
    def get_memories(self, wingman_name: str):
        # No Tower before sign-in, while the client may already show the page.
        if not self.tower:
            return []
        wingman = self.tower.get_wingman_by_name(wingman_name)
        if not wingman or not hasattr(wingman, "ensure_memory_initialized"):
            return []
        wingman.ensure_memory_initialized()
        if not wingman.persistent_memory_service:
            return []
        entries = wingman.persistent_memory_service.get_all()
        return [
            MemoryEntryResponse(
                id=e.id,
                collection=e.collection,
                entry_type=e.entry_type,
                content=e.content,
                source_wingman=e.source_wingman,
                session_id=e.session_id,
                created_at=e.created_at,
                updated_at=e.updated_at,
            )
            for e in entries
        ]

    # PUT /memories/{entry_id}
    async def update_memory(self, entry_id: int, request: MemoryUpdateRequest):
        # No Tower before sign-in, while the client may already show the page.
        if not self.tower:
            return False
        for wingman in self.tower.wingmen:
            if hasattr(wingman, "persistent_memory_service") and wingman.persistent_memory_service:
                entries = wingman.persistent_memory_service.get_all()
                if any(e.id == entry_id for e in entries):
                    await wingman.persistent_memory_service.update_memory(entry_id, request.content)
                    return True
        return False

    # DELETE /memories/{entry_id}
    def delete_memory(self, entry_id: int):
        # No Tower before sign-in, while the client may already show the page.
        if not self.tower:
            return False
        for wingman in self.tower.wingmen:
            if hasattr(wingman, "persistent_memory_service") and wingman.persistent_memory_service:
                entries = wingman.persistent_memory_service.get_all()
                if any(e.id == entry_id for e in entries):
                    wingman.persistent_memory_service.delete_memory(entry_id)
                    return True
        return False

    # DELETE /memories/{wingman_name}/all
    def clear_memories(self, wingman_name: str):
        # No Tower before sign-in, while the client may already show the page.
        if not self.tower:
            return False
        wingman = self.tower.get_wingman_by_name(wingman_name)
        if wingman and hasattr(wingman, "persistent_memory_service") and wingman.persistent_memory_service:
            wingman.persistent_memory_service.clear_collection()
            self.printr.toast(f"All memories cleared for {wingman_name}.")
            return True
        return False

    # POST /memories/{wingman_name}/consolidate
    async def consolidate_memories(self, wingman_name: str) -> dict:
        """Tidy a wingman's facts with one support-model pass: merge duplicates,
        drop moments that were stored as facts, keep the newer of two
        contradicting entries. Returns ``{"before": n, "after": m, "changed": bool}``."""
        # No Tower before sign-in: no Wingman to find.
        wingman = self.tower.get_wingman_by_name(wingman_name) if self.tower else None
        if not wingman or not hasattr(wingman, "ensure_memory_initialized"):
            raise HTTPException(404, f"Wingman '{wingman_name}' not found")
        wingman.ensure_memory_initialized()
        svc = wingman.persistent_memory_service
        if not svc:
            raise HTTPException(400, f"Persistent memory not enabled for '{wingman_name}'")
        if not self.local_ai_service.is_ready():
            raise HTTPException(503, "The Support Model is not ready.")

        outcome = await svc.consolidate()
        if outcome["changed"]:
            self.printr.toast(
                f"Memories tidied for {wingman_name}: {outcome['before']} → {outcome['after']} facts."
            )
        else:
            self.printr.toast(f"Memories of {wingman_name} were already tidy.")
        return outcome

    # POST /memories/{wingman_name}/test-extraction
    async def test_memory_extraction(
        self,
        wingman_name: str,
        messages: list[dict] = Body(...),
    ):
        """Test memory extraction with a canned conversation.

        Send a list of messages like:
        [
            {"role": "user", "content": "I was born in 1986."},
            {"role": "assistant", "content": "Noted! I'll remember that."},
            {"role": "user", "content": "I fly a Constellation Taurus."},
            ...
        ]

        Returns the raw extraction result (facts, open entries, episode)
        without storing anything.
        """
        # No Tower before sign-in: no Wingman to find.
        wingman = self.tower.get_wingman_by_name(wingman_name) if self.tower else None
        if not wingman or not hasattr(wingman, "ensure_memory_initialized"):
            raise HTTPException(404, f"Wingman '{wingman_name}' not found")

        wingman.ensure_memory_initialized()
        svc = wingman.persistent_memory_service
        if not svc:
            raise HTTPException(400, f"Persistent memory not enabled for '{wingman_name}'")

        from services.file import get_prompt
        from services.skill_local_ai import SamplingPreset

        transcript, user_turns = svc.conversation_text(messages)
        if not transcript:
            raise HTTPException(400, "No valid user/assistant messages provided")

        # The same input a checkpoint builds, against the wingman's real
        # facts, but nothing is written.
        facts = svc.get_all(entry_type="fact")
        facts.sort(key=lambda e: e.updated_at)
        text = svc._checkpoint_input(facts, "", "", transcript, svc.open_entries())
        result = await asyncio.to_thread(
            svc.local_ai_service.support,
            text=text,
            system_prompt=get_prompt("extract-memories"),
            preset=SamplingPreset.PRECISE,
        )

        if not result or not result.text:
            return {"raw_response": None, "parsed": None, "error": "No response from support model"}

        parsed = svc._parse_json_response(result.text)

        return {
            "raw_response": result.text,
            "parsed": parsed,
            "message_count": len(messages),
            "user_turns": user_turns,
        }
