import time
import uuid
from typing import Literal, Optional, Union
from typing_extensions import Annotated, TypedDict
from pydantic import (
    Base64Str,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from api.enums import (
    DecisionModelProvider,
    VoiceCloneState,
    ConversationProvider,
    CoreState,
    ImageGenerationProvider,
    ImageStyle,
    HudAlign,
    LocalAiMode,
    PocketTtsQuality,
    ScGameLogRulesProblem,
    ScTelemetryState,
    SkillRequirement,
    StarCitizenFeatureKind,
    SpokenLanguage,
    McpAuthType,
    McpTransportType,
    CustomPropertyType,
    TtsVoiceGender,
    SoundEffect,
    SttProvider,
    TtsProvider,
    WingmanInitializationErrorType,
    WingmanProTtsProvider,
    PerplexityModel,
    Poe2BuildSource,
    Poe2CharacterSource,
    Poe2ContactOutcome,
    Poe2FeatureKind,
    Poe2Importance,
    Poe2InputMode,
    Poe2SlotModKind,
    Poe2TreeNodeKind,
    RecordingDevice,
)


class WingmanConfigFileInfo(BaseModel):
    name: str
    """"The name of this config used to display in the UI/Terminal, without file extension.

    Examples: Board Computer"""
    file: str
    """The actual name of the file in the file system (name + file extension).

    Examples: Board Computer.yaml"""
    is_deleted: bool
    """Deprecated - always False. Deleted wingman configs no longer exist in the
    file system; deletion state is tracked in configs/context.yaml.
    Kept for API client compatibility."""

    avatar: Annotated[str, Base64Str]
    """The avatar of the wingman or the default avatar if none is set. Encoded as base64 string."""


class ConfigDirInfo(BaseModel):
    name: str
    """"The name of this config used to display in the UI/Terminal.

    Examples: Star Citizen
    """
    directory: str
    """The actual name of the directory in the file system. Always equals name.

    Kept separate for API client compatibility."""
    is_default: bool
    """Whether this config is the default config that is used on launch
    (as tracked in configs/context.yaml)."""
    is_deleted: bool
    """Deprecated - always False. Deleted config dirs no longer exist in the
    file system; deletion state is tracked in configs/context.yaml.
    Kept for API client compatibility."""
    # TODO: icon(?)


class SystemCore(TypedDict):
    version: str
    cuda_available: bool
    gpu_name: Optional[str]
    is_dev: bool
    """True when Core runs from source (not a bundled/frozen build)."""
    hud_supported: bool
    """The HUD can run here (hud_server.platform): Windows, macOS, Linux with
    X11 or XWayland. The client shows the HUD settings only then."""


class SystemInfo(BaseModel):
    os: str
    core: SystemCore


class ErrorReportingState(BaseModel):
    enabled: Optional[bool]
    """None until the user has chosen. Core sends nothing before that."""


class WingmanInitializationError(BaseModel):
    wingman_name: str
    message: str
    error_type: WingmanInitializationErrorType
    secret_name: Optional[str] = None


class CoreStatusResponse(BaseModel):
    """Response model for /ping endpoint providing detailed Core status."""

    state: CoreState
    """The current lifecycle state of Wingman AI Core."""
    message: Optional[str] = None
    """Human-readable sub-step detail for the current state."""
    progress: Optional[float] = None
    """0.0–1.0 progress for operations with known duration."""


class MicStatusResponse(BaseModel):
    """Current microphone / voice-activation state, published as the payload of the
    AudioPlayer.voice_events "changed" event (skill facade: audio.mic_status)."""

    state: str
    """off | muted | armed | held | paused. The one field that says it all; the
    booleans below are derived from it."""
    listening: bool
    """True when voice activation is on and the mic is not muted (nor paused for playback)."""
    muted: bool = False
    """True only when the user muted the mic (switch or hotkey). A held
    push-to-talk key or a speaking wingman does not count."""
    voice_activation_enabled: bool
    """Whether voice activation (vs push-to-talk) is configured."""
    playing: bool
    """True while a wingman is currently playing back audio (the mic is paused then)."""
    recording: bool
    """True while a push-to-talk / mouse / joystick key is held or a GUI mic toggle is active."""
    recording_wingman: Optional[str] = None
    """Name of the wingman currently being recorded, or None when not recording."""
    recording_wingman_avatar: Optional[str] = None
    """Local file path to the recording wingman's avatar (PNG), or None when not recording."""


class VoiceInfo(BaseModel):
    id: Optional[str] = None
    name: Optional[str] = None
    gender: Optional[TtsVoiceGender] = None
    locale: Optional[str] = None
    languages: Optional[list[str]] = None
    provider: Optional[str] = None
    description: Optional[str] = None
    """A short line on how the voice sounds, e.g. "ruhig, gemächlich"."""
    locked: bool = False
    """The voice needs a higher plan. Subscription voices only; the backend
    plays a free voice of the same gender instead, previews play it as is."""
    clone_state: VoiceCloneState = VoiceCloneState.CURRENT
    """Pocket TTS custom voices only: whether the voice fits the loaded model
    or only an old clone without its recording is left."""


# from sounddevice lib
class AudioDevice(BaseModel):
    name: str
    index: int
    hostapi: int
    max_input_channels: int
    max_output_channels: int
    default_low_input_latency: float
    default_low_output_latency: float
    default_high_input_latency: float
    default_high_output_latency: float
    default_samplerate: int


# CONFIG MODELS


class AudioDeviceSettings(BaseModel):
    hostapi: Optional[int] = 0
    name: str


class AudioSettings(BaseModel):
    input: Optional[int | AudioDeviceSettings] = None
    output: Optional[int | AudioDeviceSettings] = None


class XVASynthSettings(BaseModel):
    enable: bool
    host: str
    port: int
    install_dir: str
    """The path to your installation of XVASynth. Usually in your Steam installation directory."""
    process_device: str
    """Can be cpu or gpu. You may need to take additional steps to have XVASynth run on your GPU."""


class PocketTTSSettings(BaseModel):
    enable: bool
    run_locally: bool = True
    quality: PocketTtsQuality
    """Size of the model for `spoken_language`. The model itself follows the
    language and is not a setting of its own (services/spoken_language.py)."""
    custom_model: Optional[str] = None
    """A YAML config from the Pocket TTS models folder to load instead of the
    built-in model. None loads the built-in model for `spoken_language`."""
    host: str
    port: int


class PocketTTSPreloadResult(BaseModel):
    ok: bool
    voice: Optional[str] = None
    reason: Optional[str] = None


class ParakeetSettings(BaseModel):
    run_locally: bool = True
    execution_provider: str
    """cpu, directml (Windows, any GPU) or cuda (NVIDIA). Picked on the first
    start: cuda when nvidia-smi finds a GPU, else cpu."""
    host: str = ""
    """Where a Parakeet server runs when `run_locally` is off. Empty until
    the user fills it in; nothing is contacted before that."""
    port: int = 9876
    model: str
    """The model name sent to that server. A server that hosts several models
    (oMLX, LM Studio) wants its own id, e.g. `parakeet-tdt-0.6b-v3`. Its API
    key, if it needs one, is the secret `parakeet`."""


class ParakeetSttConfig(BaseModel):
    temperature: float


class ParakeetTranscript(BaseModel):
    text: str


class ElevenlabsLanguage(BaseModel):
    language_id: str
    name: str


class ElevenlabsModelMetadata(BaseModel):
    model_config = ConfigDict(protected_namespaces=())
    model_id: str
    name: str
    can_be_finetuned: bool
    can_do_text_to_speech: bool
    can_do_voice_conversion: bool
    can_use_style: bool
    can_use_speaker_boost: bool
    serves_pro_voices: bool
    token_cost_factor: bool
    description: str
    requires_alpha_access: bool
    max_characters_request_free_user: int
    max_characters_request_subscribed_user: int
    maximum_text_length_per_request: int


class ElevenlabsModel(BaseModel):
    model_config = ConfigDict(protected_namespaces=())
    name: str
    model_id: str
    description: str
    max_characters: int
    cost_factor: int
    supported_languages: list[ElevenlabsLanguage]
    metadata: ElevenlabsModelMetadata


class ElevenlabsVoiceConfig(BaseModel):
    """You can either set a voice by name or by ID. If you set both, the ID will be used."""

    name: Optional[str] = None
    """You can configure "Premade voices" from the dropdown on https://elevenlabs.io/speech-synthesis by name.

    Might be overridden by id if both are set!
    """

    id: Optional[str] = None
    """To use a cloned or custom voice from their "Voice Library", copy it to your VoiceLab and paste the ID here.
    Only you(r) API key has acces to these voice IDs, so you can't share them.

    Overrides name if both are set!
    """


class ElevenlabsVoiceSettingsConfig(BaseModel):
    stability: Annotated[float, Field(strict=True, ge=0, le=1)]
    """0.0 - 1.0"""

    similarity_boost: Annotated[float, Field(strict=True, ge=0, le=1)]
    """0.0 - 1.0"""

    style: Annotated[float, Field(strict=True, ge=0, le=1)]
    """Not available for eleven_turbo_v2. 0.0 - 1.0"""

    use_speaker_boost: bool
    """Adds a delay to the playback"""

    speed: Annotated[float, Field(strict=True, ge=0.7, le=1.2)]
    """Speaking rate, 1.0 is normal. 0.7 - 1.2, the range every model takes."""


class ElevenlabsConfig(BaseModel):
    model: str
    """see https://elevenlabs.io/docs/speech-synthesis/models"""

    voice: ElevenlabsVoiceConfig
    voice_settings: ElevenlabsVoiceSettingsConfig
    output_streaming: bool
    use_tts_prompt: bool
    tts_prompt: str


class HumeVoiceConfig(BaseModel):
    id: str
    name: str
    provider: str


class HumeConfig(BaseModel):
    description: Optional[str] = None
    voice: HumeVoiceConfig


class InworldAudioConfig(BaseModel):
    audio_encoding: str
    """The audio encoding to use. Supported values: LINEAR16, MP3, OGG_OPUS, ALAW, MULAW"""
    bitrate: float
    """The bitrate to use for the audio encoding in bps. Default is 128k"""
    sample_rate_hertz: float
    """The synthesis sample rate (in hertz) for this audio. Accepts values within the range [8000, 48000]. Default is 48k"""
    streaming_sample_rate_hertz: int
    """The sample rate (in hertz) to use for streaming audio (LINEAR16 format). Accepts values within the range [8000, 48000]. Default is 24000 for good balance of quality and performance."""
    speaking_rate: float
    """Speaking rate/speed, in the range [0.5, 1.5]. 1.0 is the normal native speed supported by the specific voice. The default is 1.0."""


class InworldConfig(BaseModel):
    tts_endpoint: str
    model_id: str
    """inworld-tts-1, inworld-tts-1-max"""
    voice_id: str
    """The ID of the voice to use for synthesizing speech."""
    audio_config: InworldAudioConfig
    temperature: float
    """Determines the degree of randomness when sampling audio tokens to generate the response. Accepts values between 0 and 2. Defaults to 0.8"""
    output_streaming: bool
    use_tts_prompt: bool
    tts_prompt: str


class EdgeTtsConfig(BaseModel):
    voice: str
    """
    All available EdgeTTS voices: https://github.com/ShipBit/wingman-ai/blob/0d7e80c65d1adc6ace084ebacc4603c70a6e3757/docs/available-edge-tts-voices.md

    Voice samples: https://speech.microsoft.com/portal/voicegallery
    """


class PocketTTSConfig(BaseModel):
    voice: Optional[str] = None
    speed: float
    output_streaming: bool


class OpenAiCompatibleTtsConfig(BaseModel):
    api_key: str
    """Your local TTS provider probably won't need an API key, but if it does, you can set it here. The OpenAI client needs one to be initialized, so don't remove it even if you don't use it."""
    voice: Optional[str] = None
    base_url: Optional[str] = None
    model: Optional[str] = None
    speed: float
    output_streaming: bool
    use_tts_prompt: bool
    tts_prompt: str
    voices_endpoint: Optional[str] = None


class XVASynthVoiceConfig(BaseModel):
    model_config = ConfigDict(protected_namespaces=())
    model_directory: str
    """The model (or game) directory in which your downloaded voice resides. The model directories are located in [xva-install-dir]/resources/app/models/."""
    voice_name: str
    """The name of the voice you downloaded to use (without file extension)"""
    language: str
    """The language the voice will speak in as 2-letter locale code. Some XVASynth voices are trained to be multilingual."""


class XVASynthTtsConfig(BaseModel):
    pace: float
    """The speed of the voice playback."""
    use_super_resolution: bool
    """Whether to use XVASynth's super resolution mode. Will take longer and generally not recommended."""
    use_cleanup: bool
    """Whether to use XVASynth's cleanup mode. May make voice quality better or worse depending on the voice model."""

    voice: XVASynthVoiceConfig


class OpenAiConfig(BaseModel):
    conversation_model: str
    """ The model to use for conversations aka "chit-chat" and for function calls.
    """

    tts_voice: str
    """The voice to use when generating the audio. Supported voices are alloy, ash, ballad, coral, echo, fable, onyx, nova, sage, shimmer."""

    tts_model: str
    """One of the available TTS models: tts-1, tts-1-hd"""

    tts_speed: float
    """The speed of the generated audio. Select a value from 0.25 to 4.0. 1.0 is the default."""

    base_url: Optional[str] = None
    """ If you want to use a different API endpoint, uncomment this and configure it here.
    Use this to hook up your local in-place OpenAI replacement like Ollama or if you want to use a proxy.

    https://api.openai.com # or the localhost address of your local LLM etc.
    """

    organization: Optional[str] = None
    """If you have an organization key, you can set it here."""

    output_streaming: bool


class PromptConfig(BaseModel):
    system_prompt: str
    """The "context template" for the Wingman. Contains variables that will be replaced by the user (backstory) and/or skills."""

    backstory: Optional[str] = None
    """The backstory of the Wingman. Edit this to control how your Wingman should behave."""


class MistralConfig(BaseModel):
    conversation_model: str
    endpoint: str


class PerplexityConfig(BaseModel):
    conversation_model: PerplexityModel
    endpoint: str


class XaiConfig(BaseModel):
    conversation_model: str
    endpoint: str


class GroqConfig(BaseModel):
    conversation_model: str
    endpoint: str


class CerebrasConfig(BaseModel):
    conversation_model: str
    endpoint: str


class GoogleConfig(BaseModel):
    conversation_model: str


class OpenRouterConfig(BaseModel):
    conversation_model: str
    endpoint: str


class OpenRouterArchitecture(BaseModel):
    tokenizer: str
    instruct_type: Optional[str]
    modality: str


class OpenRouterEndpointPricing(BaseModel):
    request: Optional[str] = None
    image: Optional[str] = None
    prompt: Optional[str] = None
    completion: Optional[str] = None
    input: Optional[str] = None
    output: Optional[str] = None
    discount: Optional[float] = None


class OpenRouterEndpoint(BaseModel):
    name: str
    context_length: float
    pricing: OpenRouterEndpointPricing
    provider_name: str
    supported_parameters: Optional[list[str]] = None


class OpenRouterEndpointResult(BaseModel):
    id: str
    name: str
    created: float
    description: str
    architecture: OpenRouterArchitecture
    endpoints: list[OpenRouterEndpoint]


class LocalLlmConfig(BaseModel):
    conversation_model: Optional[str] = None
    endpoint: str


class AzureTtsConfig(BaseModel):
    """Azure voices through the subscription. The region is the backend's
    business, so only the voice and the streaming switch are left."""

    voice: str
    """Full Azure short name, e.g. "en-US-JennyMultilingualNeural"."""
    output_streaming: bool


class WingmanProConfig(BaseModel):
    tts_provider: WingmanProTtsProvider
    azure: AzureTtsConfig

    conversation_deployment: str = ""
    """Gateway id of the chat model, or empty to follow the plan's default.

    Empty is the normal case. The backend resolves it to whatever the plan lists
    as default at that moment, so changing the default in /admin reaches every
    user without a release and without a migration. A concrete id here is a
    deliberate pick by the user; if the plan stops offering it, the backend
    serves its default instead of failing.
    """



class WingmanProSettings(BaseModel):
    base_url: str
    """Wingman backend. One region, so there is no endpoint to choose."""


class SoundConfig(BaseModel):
    play_beep: bool
    """adds a Beep/Quindar sound before and after the wingman talks"""

    play_beep_apollo: bool
    """adds a Apollo Beep sound before and after the wingman talks"""

    effects: list[SoundEffect]
    """You can put as many sound effects here as you want. They stack and are added in the defined order here."""

    volume: float
    """The volume for playback. 0.0 - 1.0"""


class CommandJoystickConfig(BaseModel):
    button: Optional[int] = None
    """The joystick button to press. Optional."""

    name: Optional[str] = None
    """The joystick name to use. Optional."""

    guid: Optional[str] = None
    """The joystick GUID to use. Optional."""


class KeyStroke(BaseModel):
    """One keyboard key. On Windows left and right Ctrl (also Alt, Enter and
    the arrows against the numpad) share a scan code and differ only in
    `extended`, so a key is the pair, never the scan code alone."""

    scan_code: Optional[int] = None
    """None: the key is known by name only (templates, and keys saved without
    a code before 3.2.12). It is then looked up on the machine that runs it,
    since scan codes differ between Windows, macOS and Linux."""
    extended: bool
    name: str
    """Shown to the user. Matching uses scan_code and extended when there is a
    scan code."""


class InputBinding(BaseModel):
    """One way to trigger something: a key combination, a mouse button or a
    joystick button. Mouse and joystick may come with keyboard keys that must
    be held as well, like Ctrl + Mouse 4."""

    device: RecordingDevice
    keys: list[KeyStroke]
    """Keyboard: the whole combination. Mouse and joystick: the keys held with
    the button, usually none."""

    mouse_button: Optional[str] = None
    """Set when device is mouse."""

    joystick: Optional[CommandJoystickConfig] = None
    """Set when device is joystick."""


class VoiceActivationSettings(BaseModel):
    """Hands-free listening. Off means the user holds a wingman's record key.
    Which provider transcribes is not decided here but in ``SttSettings``:
    push-to-talk and voice activation share it."""

    enabled: bool
    """Whether to use voice activation or not. If you disable this, you need to use the record key to record your voice."""

    mute_toggle_bindings: list[InputBinding]
    """Keys that switch the microphone on and off while voice activation is on,
    to talk to other people without the Wingman listening."""

    sensitivity: float = 0.5
    """How easily the voice detector opens: 0 needs a clear voice, 1 opens on a
    whisper. Applies to push-to-talk too, where it trims silence off the clip."""

    end_pause_ms: int = 500
    """Silence that ends an utterance."""

    max_utterance_s: float = 160.0
    """Cut here even mid-sentence and send what was said; the rest becomes the
    next utterance. Keeps commands quick for people who never stop talking."""

    min_speech_ms: int = 200
    """Shorter bursts of speech are noise."""

    pre_roll_ms: int = 300
    """Audio kept from before the detector noticed speech."""

    listen_while_speaking: bool = False
    """Whether the microphone stays open while a wingman speaks, so "stop"
    cuts it off and talking on skips the answer. For headsets: through
    speakers the microphone hears the wingman itself, and the wingman then
    answers its own words or stops itself. Off means deaf while speaking."""

    stop_words: list[str] = ['stop', 'stopp', 'stop it', 'stop please', 'shut up', 'be quiet', 'silence', 'enough', 'halt', 'sei still', 'ruhe', 'schluss', 'bitte stopp', 'okay stop', 'basta', 'silencio', 'para', 'cállate', 'callate', 'arrête', 'arrete', 'tais-toi', 'assez', "stop s'il te plaît"]
    """Phrases that stop a wingman mid-sentence and are not answered. An
    utterance counts when every word in it comes from these phrases, so
    "okay stop please" works with "okay stop" and "stop please" listed."""


class PronunciationRule(BaseModel):
    """How to say something the voice gets wrong: "aUEC" -> "Alpha U E C"."""

    written: str
    spoken: str
    """Digits are fine: they are read in the spoken language afterwards."""


class PronunciationSettings(BaseModel):
    """How the text handed to the voice is rewritten, for every TTS provider
    (services/speech_text.py). The chat keeps what the Wingman wrote."""

    rules: list[PronunciationRule]
    """The user's own rules. They win over every bundled one."""
    presets: list[str]
    """Bundled lists switched on, by id ("star_citizen")."""


class PronunciationPreset(BaseModel):
    """A bundled pronunciation list, one per game."""

    id: str
    name: str
    count: int


class VocabularyPreset(BaseModel):
    """A bundled word list for the speech correction, one per game."""

    id: str
    name: str
    count: int


class PresetOverride(BaseModel):
    """The user's edits to a bundled list, kept apart from it so an update of
    the bundled file still reaches them."""

    added: list[str] = []
    removed: list[str] = []


class SttTestResult(BaseModel):
    """What the microphone test in Settings heard."""

    text: str
    duration_s: float
    """Length of the recorded clip."""
    transcribe_ms: int = 0
    """How long the provider took to turn the clip into text."""
    level: float
    """Peak level of the clip, 0..1."""
    best_score: float
    """Best speech probability the detector saw, 0..1."""
    threshold: float


class SttSettings(BaseModel):
    """Speech-to-text, configured once for every wingman and for both ways of
    talking (record key and voice activation)."""

    provider: SttProvider

    vocabulary: list[str] = []
    """Special words no speech model knows: place names, ship names, people.
    Every transcript is corrected against them afterwards, whatever the
    provider. The names of the active wingmen count without being listed."""

    presets: list[str] = ["star_citizen"]
    """Bundled word lists that apply on top of the user's own, by id
    ("star_citizen"). Switched on in Settings; the words stay in the bundled
    file and never enter the user's list."""

    preset_overrides: dict[str, PresetOverride] = {}
    """Per preset id: what the user added to and removed from the bundled list."""

    parakeet: ParakeetSettings
    parakeet_config: ParakeetSttConfig


class FeaturesConfig(BaseModel):
    """You can override various AI providers if your Wingman supports it. Our OpenAI wingman does!

    Note that the other providers may have additional config blocks. These are only used if the provider is set here.
    """

    tts_provider: TtsProvider
    conversation_provider: ConversationProvider
    image_generation_provider: ImageGenerationProvider
    condense_conversation: bool
    """Shorten the conversation once a request passes its history limit (64,000
    tokens, or half of a smaller model's window): old tool responses are cleared
    first, then older turns are summarized by the support model. Below the limit
    nothing is touched. Off, the history is only shortened when a request would
    not fit the model at all. See docs/context-and-shortening.md."""


class AudioFile(BaseModel):
    path: str
    """The audio file to play. Required."""

    name: str
    """The name of the audio file."""


class AudioFileConfig(BaseModel):
    files: list[AudioFile]
    """The audio file(s) to play. If there are multiple, a random file will be played."""

    volume: float
    """The volume to play the audio file at."""

    wait: bool
    """Whether to wait for the audio file to finish playing before continuing."""

    stop: Optional[bool] = None
    """Whether to stop instead of play the audio file. (Only stop or resume can be true)"""

    resume: Optional[bool] = None
    """Whether to resume instead of play from the last stopped audio file. (Only stop or resume can be true)"""


class CommandKeyboardConfig(BaseModel):
    hotkey: str
    """The hotkey. Can be a single key like 'a' or a combination like 'ctrl+shift+a'."""

    hotkey_codes: Optional[list[int]] = None
    """The hotkey codes. Can be a single key like 65 or a combination like 162+160+65. Optional."""

    hotkey_extended: Optional[bool] = None
    """Whether the hotkey is an extended key. Optional. One flag for the whole
    combination: older recordings only. A combination with `keys` ignores it."""

    keys: Optional[list[KeyStroke]] = None
    """The keys with an extended flag each, written by recordings since 3.2.12.
    None in older actions, which then play exactly as they always did."""

    hold: Optional[float] = None
    """The duration the key will be pressed in seconds. Optional."""

    press: Optional[bool] = None
    """Whether to press the key. Optional."""

    release: Optional[bool] = None
    """Whether to release the key. Optional."""


class CommandMouseConfig(BaseModel):
    button: Optional[str] = None
    """The mouse button to press. Optional."""

    hold: Optional[float] = None
    """The duration the button will be pressed in seconds. Optional."""

    scroll: Optional[int] = None
    """The amount to scroll up (positive integer) or down (negative integer), example 10 or -10. Must have 'scroll' as key above to work."""

    move: Optional[list[int]] = None
    """The x, y coordinates to move to relative to the current mouse position, expected [x,y] format in yaml.  Must have associated button press to work."""

    move_to: Optional[list[int]] = None
    """The x, y coordinates to move the mouse to on the screen, expected [x,y] format in yaml.  Must have associated button press to work."""


class CommandSkillActionConfig(BaseModel):
    skill_name: str
    """The Skill class name that owns the @command_action function (e.g. 'Timer')."""
    function_name: str
    """The @command_action method name to invoke."""
    parameters: Optional[dict] = None
    """Static parameter values for the function, keyed by parameter name."""


class StarCitizenAction(BaseModel):
    action_name: str = Field(min_length=1, max_length=256)
    hold_ms: Optional[int] = Field(default=None, ge=0, le=10000)


class StarCitizenActionInfo(BaseModel):
    action_name: str
    category: str
    holdable: bool


class CommandActionConfig(BaseModel):
    sc_action: Optional[StarCitizenAction] = None
    """A Star Citizen action the game does through its telemetry API, selected by the player. With `keyboard` in
    the same step (or `mouse`), that input is the fallback: used only when the game cannot be asked (game actions
    off, no connection, the action gone in a patch), never as well. Steps one after another combine both."""

    keyboard: Optional[CommandKeyboardConfig] = None
    """The keyboard configuration for this action. Optional."""

    wait: Optional[float] = None
    """Wait time in seconds before pressing the next key. Optional."""

    mouse: Optional[CommandMouseConfig] = None
    """The mouse configuration for this action. Optional."""

    write: Optional[str] = None
    """The word or phrase to type, for example, to type text in a login screen.  Must have associated button press to work.  May need special formatting for special characters."""

    audio: Optional[AudioFileConfig] = None
    """The audio file to play. Optional."""

    joystick: Optional[CommandJoystickConfig] = None
    """The joystick configuration for this action. Optional."""

    skill_action: Optional[CommandSkillActionConfig] = None
    """Invoke a skill's @command_action function with static parameters. Optional."""


class CommandCategoryConfig(BaseModel):
    """Configuration for a command category."""

    id: str
    """Unique identifier for the category (UUID)."""

    name: str
    """Display name of the category."""


class CommandConfig(BaseModel):
    name: str
    """This is where the magic happens!
    You just define a name for your command and the AI will automagically decide when to call it. Not kidding!
    We use "DeployLandingGear" here but a number of lines like "I want to land", "Get ready to land" etc. will also work.
    If the Wingman doesn't call your command, try to rephrase the name here.
    """
    description: Optional[str] = None
    """What this command does, in one line, for the models that have to pick it.

    Optional, and empty is normal: a command the user recorded themselves has
    no description until they write one, and the name alone is usually enough.
    It earns its keep where two commands are easy to confuse — "Autoland",
    "Autodock", "Toggle Landing System" and "Landing Sequence" all read as
    "land the ship", and the name cannot say which is which.

    Measured 2026-09-20 on the shipped Star Citizen config, 152 spoken
    transcripts: descriptions took the chat model from 0.884 to 0.952 and the
    System One model from 0.863 to 0.973. They cost nothing in latency. Say
    what the command does and, where a neighbour could be mistaken for it,
    what it is NOT for.
    """

    category_id: Optional[str] = None
    """Optional category ID to group commands."""
    is_system_command: Optional[bool] = False
    """Whether this is a system command that cannot be deleted or edited by the user."""
    instant_activation: Optional[list[str]] = None
    """Optional: Faster - like Voice Attack! Provide phrases that will instantly activate the command (without AI roundtripping). You need to say the exact phrase to execute the command"""
    force_instant_activation: Optional[bool] = False
    """Optional: If true, the command will only be executed if the exact phrase is said. If false, the command will be executed if the exact phrase is said, or if the AI thinks it makes sense based on name and context."""
    responses: Optional[list[str]] = None
    """Optional: Provide responses that will be used when the command is executed. A random one will be chosen (if multiple)."""
    additional_context: Optional[str] = None
    """Optional: Provide additional context for the LLM after command execution."""
    actions: Optional[list[CommandActionConfig]] = None
    """The actions to execute when the command is called. You can use keyboard, mouse and wait actions here."""


class CustomClassConfig(BaseModel):
    module: str
    """Where your code is located. Use '.' as path separator!"""

    name: str
    """The name of your class within your file/module."""


class LabelValuePair(BaseModel):
    label: str
    value: str | int | float | bool


class VoiceSelection(BaseModel):
    provider: TtsProvider
    subprovider: Optional[WingmanProTtsProvider] = None
    voice: str | ElevenlabsVoiceConfig | XVASynthVoiceConfig | HumeVoiceConfig

    @model_validator(mode="before")
    def check_voice_config(cls, values):

        def __parse_voice(provider: any, voice: any):
            if provider == "elevenlabs":
                return ElevenlabsVoiceConfig.model_validate(voice)
            if provider == "xvasynth":
                return XVASynthVoiceConfig.model_validate(voice)
            if provider == "hume":
                return HumeVoiceConfig.model_validate(voice)
            return str(voice)

        if isinstance(values, list):
            for value in values:
                value["voice"] = __parse_voice(
                    value.get("provider"), value.get("voice")
                )
        else:
            values["voice"] = __parse_voice(values.get("provider"), values.get("voice"))

        return values


class CustomProperty(BaseModel):
    id: str
    """The name of the property. Has to be unique"""
    name: str
    """The "friendly" name of the property, displayed in the UI."""
    value: (
        str
        | int
        | float
        | bool
        | list[int | float]
        | VoiceSelection
        | list[VoiceSelection]
        | AudioFileConfig
        | Optional[int | AudioDeviceSettings]
    )
    """The value of the property"""
    property_type: CustomPropertyType
    """Determines the type of the property and which controls to render in the UI."""
    hint: Optional[str] = None
    """A hint for the user, displayed in the UI."""
    required: Optional[bool] = False
    """Marks the property as required in the UI."""
    options: Optional[list[LabelValuePair]] = None
    """If property_type is set to 'single_select', you can provide options here. May also hold meta information for other property types like "multiple" for voice_selection."""
    group: Optional[str] = None
    """The id of a group from the skill's `property_groups`. None shows the property above all groups."""
    platforms: Optional[list[str]] = None
    """The systems the property is offered on: 'windows', 'darwin' (macOS), 'linux'. Core drops it elsewhere. None offers it everywhere."""

    @field_validator("group", mode="before")
    @classmethod
    def _group_id(cls, group):
        # A typo in a manifest must not cost the skill: anything but an id
        # shows the property ungrouped.
        return group if isinstance(group, str) and group else None


class CustomPropertyGroup(BaseModel):
    """A heading in the UI that custom properties are grouped under."""

    id: str
    """Unique within the skill. Properties name it in their `group`."""
    name: str
    """The heading displayed in the UI."""
    hint: Optional[str] = None
    """A line below the heading."""
    toggle: Optional[str] = None
    """The id of a boolean property that turns the whole group on or off. The UI shows it as the switch in the heading."""
    requires: Optional[list[SkillRequirement]] = None
    """Core services the group's settings need switched on, like the Star Citizen log reader. While one is off,
    the client moves the group into a folded section that says what to switch on. None means none."""


class EventSwitches(BaseModel):
    """Marks a skill whose grouped boolean settings switch reactions on, on every Wingman by itself: two
    Wingmen with the same switch on both react. The client then warns which switches are on twice."""

    master: Optional[str] = None
    """A boolean setting that switches all reactions of the Wingman off, like "Speak about events on its own"."""


class SharedEventSwitch(BaseModel):
    """A reaction switch that is on for more than one Wingman of a config: each of them reacts."""

    property_id: str
    name: str
    group: Optional[str] = None
    """The name of the switch's group, for the UI."""
    wingmen: list[str]


class EventSkillWingman(BaseModel):
    """A Wingman of a config that could react with a skill that has `event_switches`, and whether it does."""

    wingman_file: WingmanConfigFileInfo
    enabled: bool
    """The skill is on for this Wingman."""
    reacts_to: list[SkillRequirement]
    """The services whose events it speaks about right now. Empty although the skill is on: its master switch or
    every group is off, or the services do not run."""


class LocalizedMetadata(BaseModel):
    en: str
    de: Optional[str] = None
    es: Optional[str] = None
    fr: Optional[str] = None


class SkillConfig(CustomClassConfig):
    display_name: str
    author: Optional[str] = None
    tags: Optional[list[str]] = None
    description: LocalizedMetadata
    prompt: Optional[str] = None
    """An additional prompt that extends the system prompt of the Wingman."""
    custom_properties: Optional[list[CustomProperty]] = None
    """You can add custom properties here to use in your custom skill class."""
    property_groups: Optional[list[CustomPropertyGroup]] = None
    """Groups for the custom properties, in the order the UI shows them. None shows all properties ungrouped."""
    hint: Optional[LocalizedMetadata] = None
    examples: Optional[list[LocalizedMetadata]] = None
    platforms: Optional[list[str]] = None
    """List of supported platforms: 'windows', 'darwin' (macOS), 'linux'. If None, skill works on all platforms."""
    requires: Optional[list[SkillRequirement]] = None
    """Core services that must be switched on in the settings, like the HUD or
    the Star Citizen log reader. The client greys the skill out until they are.
    None means the skill needs none."""
    event_switches: Optional[EventSwitches] = None
    """Set when every Wingman with this skill reacts on its own to the switches in its property groups: the
    client warns about a switch that is on for two Wingmen. None for every other skill."""
    requires_any: Optional[list[SkillRequirement]] = None
    """Core services of which at least one must be switched on, like the Star
    Citizen log reader or its telemetry for a skill that reads both. The client
    greys the skill out until one is. None means no such choice."""
    requires_mcp: Optional[list[str]] = None
    """Names of the MCP servers (mcp.yaml) the skill works through. The client
    switches them on for the Wingman together with the skill, and says so when
    one is off. None means the skill needs none."""
    auto_activate: Optional[bool] = False
    """If True, this skill's tools are always available without LLM activation.
    Use for event-driven skills or skills that should always be active when enabled.
    Auto-activated skills are hidden from activate_skill and don't need LLM activation."""
    discoverable_by_default: Optional[bool] = True
    """Whether this skill is discoverable by default when creating new wingmen.
    Set to False for specialized skills that most users won't need immediately.
    Users can still make skills discoverable per wingman."""
    discovery_keywords: Optional[list[str]] = None
    """Optional keywords to help LLMs discover this skill during activation.

    Guidelines:
    1. Use ONLY if description + tags aren't enough for discovery
    2. Focus on terms users might say (not developer jargon)
    3. Include alternate names, specific examples, common queries
    4. Keep it concise - 5-10 keywords is usually enough
    5. Always in English only

    Examples:
    - ['trading', 'routes', 'cargo', 'commodities', 'ships']
    - ['screenshots', 'OCR', 'image analysis', 'text recognition']
    - ['flight simulator', 'altitude', 'speed', 'autopilot', 'navigation']
    """
    api_version: Optional[int] = None
    """Skill API contract version. Declares which version of the Skill base class +
    WingmanContext facade this skill targets. Independent of the Wingman app version —
    it only changes when the skill-facing contract makes a breaking change. Skills
    without this field are treated as legacy (pre-v3) and are not loaded. Current: 3."""
    version: Optional[str] = None
    """Optional skill release version (free-form, e.g. '2.0.1'). Used for telemetry only."""

    @field_validator("property_groups", mode="before")
    @classmethod
    def _usable_property_groups(cls, groups):
        # A broken group must not cost the skill: it is left out, and its
        # properties are shown ungrouped. The first of two equal ids wins.
        if not isinstance(groups, list):
            return None
        usable = []
        seen = set()
        for group in groups:
            if isinstance(group, CustomPropertyGroup):
                group = group.model_dump()
            if not isinstance(group, dict):
                continue
            group_id, name = group.get("id"), group.get("name")
            hint, toggle = group.get("hint"), group.get("toggle")
            if not (isinstance(group_id, str) and group_id and isinstance(name, str) and name):
                continue
            if group_id in seen:
                continue
            seen.add(group_id)
            usable.append(
                {
                    "id": group_id,
                    "name": name,
                    "hint": hint if isinstance(hint, str) else None,
                    "toggle": toggle if isinstance(toggle, str) and toggle else None,
                    # Only services Core knows: an unknown one would fold the group away for good.
                    "requires": [
                        getattr(r, "value", r)
                        for r in group.get("requires") or []
                        if getattr(r, "value", r) in {e.value for e in SkillRequirement}
                    ]
                    or None,
                }
            )
        return usable or None


class SkillToolInfo(BaseModel):
    """Basic info about a tool in a skill."""

    name: str
    """The tool's function name."""

    description: str
    """Brief description of what the tool does."""


class SkillBase(BaseModel):
    name: str
    config: SkillConfig
    logo: Optional[Annotated[str, Base64Str]] = None
    tools: Optional[list[SkillToolInfo]] = None
    """List of tools provided by this skill."""

    is_custom: bool = False
    """Whether this skill is a custom (user-installed) skill from custom_skills directory."""

    is_local: bool = False
    """Whether this skill is a local/in-development skill in the source skills dir (not git-tracked).
    Only True in dev mode for skills that exist in ./skills/ but are not committed to git."""

    folder_name: str = ""
    """The skill's directory name on disk (e.g. 'heads_up'). May differ from 'name' (the class name)."""


class WingmanSkillState(BaseModel):
    """Skill info with enabled/disabled state for a specific wingman."""

    skill: SkillBase
    """The skill configuration and metadata."""

    is_enabled: bool
    """Whether the skill is enabled for this wingman (in discoverable_skills list)."""


class SkillVerdictInfo(BaseModel):
    """What the SkillCatalog decided about one skill on this boot.

    Same payload as the `skill_registered` WebSocket command, offered as a
    snapshot: the broadcast happens once while the tower initializes, so a
    client that connects or reloads later would never learn why a skill is off.
    """

    skill: str
    """Name of the skill."""
    origin: str
    """Where the skill came from: 'bundled' | 'custom'."""
    outcome: str
    """'ok' | 'failed' | 'quarantined' | 'legacy_v2'."""
    id_hash: str
    """Hash of the skill's identity."""
    version: Optional[str] = None
    """Skill version if available."""
    api_version: Optional[int] = None
    """Skill API version if available."""


class MissingSkillInfo(BaseModel):
    """A skill a Wingman is configured for that is not installed on this system.

    Core knows nothing about it beyond the name the Wingman config stores, so it
    cannot appear in the normal skill list. The client renders it as a disabled
    row instead of letting it disappear without a word.
    """

    name: str
    """The skill name as stored in the Wingman's discoverable_skills."""

    module: Optional[str] = None
    """The module path from the Wingman's skills list, if the config has one."""


# ─────────────────────────────── MCP Configuration ─────────────────────────────── #


class McpServerConfig(BaseModel):
    """Configuration for an MCP (Model Context Protocol) server connection."""

    name: str
    """Unique identifier for this MCP server (e.g., 'context7', 'docker'). Used as key for secrets."""

    display_name: str
    """Human-readable name shown in the UI."""

    description: Optional[str] = None
    """Brief description of what this MCP server provides."""

    hint: Optional[LocalizedMetadata] = None
    """What the user has to set up for this server, shown in the UI. The model does not see it."""

    type: McpTransportType
    """Transport type: 'http' for hosted servers, 'stdio' for local processes, 'sse' for Server-Sent Events."""

    # HTTP/SSE transport settings
    url: Optional[str] = None
    """URL for HTTP or SSE transports (e.g., 'https://mcp.context7.com/mcp')."""

    headers: Optional[dict[str, str]] = None
    """Optional headers for HTTP requests. API keys should use SecretKeeper with 'mcp_<name>' prefix."""

    auth: McpAuthType = McpAuthType.API_KEY
    """How to authenticate against this server.

    Defaults to API_KEY, which is what every server did before 3.2.1 and costs
    nothing when no secret is stored: the bearer header is only added if the
    secret `mcp_<name>` exists. OAUTH runs an authorization code grant instead.
    """

    oauth_client_id: Optional[str] = None
    """OAuth client id to use instead of registering one dynamically.

    Leave empty for servers that support Dynamic Client Registration (RFC 7591) —
    the usual case, and Wingman registers itself on first use. Set it for servers
    that have no registration endpoint, such as ElevenLabs, which expects a
    client id metadata document URL here.
    """

    oauth_scopes: Optional[list[str]] = None
    """OAuth scopes to request. Empty means whatever the server grants by default."""

    disabled_tools: Optional[list[str]] = None
    """Tool names (as the server reports them) that are hidden from the model.

    Every tool a server offers is still listed in the UI, but a disabled one is
    left out of the prompt and cannot be called. Empty means everything is on.

    This matters for size: a server's tool definitions go into the prompt in
    full once the server is activated, and some servers are far too large for
    that. ElevenLabs offers 111 tools whose schemas come to roughly 222,000
    tokens; the seven a voice assistant needs come to about 6,800.
    """

    # STDIO transport settings
    command: Optional[str] = None
    """Command to run for stdio transport (e.g., 'docker', 'python', 'npx')."""

    args: Optional[list[str]] = None
    """Arguments for the command (e.g., ['mcp', 'gateway', 'run'])."""

    env: Optional[dict[str, str]] = None
    """Environment variables to set for the process."""

    timeout: Optional[int] = None
    """Connection timeout in seconds. Defaults to 30s for HTTP/SSE, 60s for stdio."""

    # Common settings
    discoverable_by_default: bool = False
    """Whether this MCP server is discoverable by default for new wingmen.
    Set to False for specialized MCP servers that most users won't need immediately.
    Users can still make MCP servers discoverable per wingman."""

    # Optional metadata
    version: Optional[str] = None
    """Version of the MCP server, if known."""

    discovery_keywords: Optional[list[str]] = None
    """Optional keywords to help LLMs discover this MCP server during activation.

    Guidelines:
    1. Use ONLY if description isn't enough for discovery
    2. Focus on terms users might say (not technical jargon)
    3. Include alternate names, specific use cases, common queries
    4. Keep it concise - 5-10 keywords is usually enough
    5. Always in English only

    Examples:
    - ['web search', 'internet', 'Google', 'research', 'find information']
    - ['documentation', 'API docs', 'library reference', 'code examples']
    - ['Docker containers', 'images', 'compose', 'Kubernetes', 'registry']
    """


class McpToolInfo(BaseModel):
    """Information about a tool provided by an MCP server."""

    name: str
    """The tool's function name as provided by the MCP server."""

    prefixed_name: str
    """The prefixed tool name used internally (e.g., 'mcp_context7_resolve_library')."""

    description: str
    """Description of what the tool does."""

    server_name: str
    """Name of the MCP server that provides this tool."""

    input_schema: Optional[dict] = None
    """JSON Schema for the tool's input parameters."""

    is_enabled: bool = True
    """False when the tool is in the server's `disabled_tools` list."""


class McpServerState(BaseModel):
    """MCP server info with connection state for a specific wingman."""

    config: McpServerConfig
    """The MCP server configuration."""

    is_enabled: bool
    """Whether the MCP server is enabled for this wingman (in discoverable_mcps list)."""

    is_connected: bool
    """Whether the server is currently connected."""

    tools: Optional[list[McpToolInfo]] = None
    """List of tools provided by this server when connected."""

    error: Optional[str] = None
    """Error message if connection failed."""

    not_running: bool
    """A server on this computer whose program does not run: no error, Wingman connects once it does."""

    oauth: Optional["McpOAuthStatus"] = None
    """OAuth state, present only for servers whose auth is 'oauth'."""


class McpOAuthStatus(BaseModel):
    """Whether Wingman holds a usable OAuth token for an MCP server."""

    server_name: str
    """The MCP server this status belongs to."""

    is_authorized: bool
    """True when a token is stored. It may still be expired — see `is_expired`."""

    is_expired: bool = False
    """True when the stored access token has passed its expiry.

    Not fatal on its own: a refresh token, when the server issued one, renews it
    silently on the next request.
    """

    can_refresh: bool = False
    """True when a refresh token is stored, so an expired token renews itself."""

    scopes: Optional[list[str]] = None
    """Scopes the server granted, as reported in the token response."""

    expires_at: Optional[float] = None
    """Unix timestamp the access token expires at, if the server said."""


class McpOAuthStartResult(BaseModel):
    """Result of asking Core to begin an OAuth flow."""

    success: bool
    """False when the URL could not be built — see `error`."""

    server_name: str
    """The MCP server the flow belongs to."""

    authorization_url: Optional[str] = None
    """The consent page to open in the user's browser."""

    error: Optional[str] = None
    """Why the flow could not be started."""


# McpServerState refers to McpOAuthStatus before it exists, so the reference has
# to be resolved once both are defined.
McpServerState.model_rebuild()


class TestConnectionResult(BaseModel):
    """Result of testing a provider connection."""

    success: bool
    """Whether the connection test succeeded."""

    provider: str
    """The provider/secret name that was tested."""

    error: Optional[str] = None
    """Error message if the test failed."""


class McpConnectResult(BaseModel):
    """Result of attempting to connect to an MCP server."""

    success: bool
    """Whether the connection was successful."""

    server_name: str
    """The MCP server name that was connected."""

    tools: Optional[list[McpToolInfo]] = None
    """List of tools provided by this server if connection succeeded."""

    error: Optional[str] = None
    """Error message if connection failed."""


class McpConfig(BaseModel):
    """Central MCP configuration loaded from mcp.yaml.

    This defines all available MCP servers that any Wingman can use.
    Individual Wingmen control which servers are discoverable using their discoverable_mcps list.
    """

    servers: list[McpServerConfig] = []
    """List of all available MCP server configurations."""


class HudConfig(BaseModel):
    """A Wingman's use of the shared HUD containers."""

    chat: bool
    """Show the conversation in the shared chat container."""
    info: bool
    """Give the Wingman the info panel tools."""


class NestedConfig(BaseModel):
    prompts: PromptConfig
    sound: SoundConfig
    features: FeaturesConfig
    hud: HudConfig
    openai: OpenAiConfig
    mistral: MistralConfig
    groq: GroqConfig
    cerebras: CerebrasConfig
    google: GoogleConfig
    openrouter: OpenRouterConfig
    local_llm: LocalLlmConfig
    edge_tts: EdgeTtsConfig
    openai_compatible_tts: OpenAiCompatibleTtsConfig
    elevenlabs: ElevenlabsConfig
    hume: HumeConfig
    inworld: InworldConfig
    xvasynth: XVASynthTtsConfig
    pocket_tts: PocketTTSConfig
    wingman_pro: WingmanProConfig
    perplexity: PerplexityConfig
    xai: XaiConfig
    commands: Optional[list[CommandConfig]] = None
    command_categories: Optional[list[CommandCategoryConfig]] = None
    skills: Optional[list[SkillConfig]] = None
    """User's skill configuration overrides. Skills not listed here use defaults."""

    discoverable_skills: list[str] = []
    """List of skill names that are discoverable to the LLM for this wingman.
    This is a whitelist - only skills in this list are available at runtime.
    Empty list means no skills are discoverable.
    Example: ["ConversationStarter", "AutoScreenshot"] to make only these skills available."""

    discoverable_mcps: list[str] = []
    """List of MCP server names that are discoverable to the LLM for this wingman.
    This is a whitelist - only MCP servers in this list are available at runtime.
    Empty list means no MCP servers are discoverable.
    Example: ["wingman_date_time", "wingman_starhead"] to make only these MCPs available."""

    disabled_skill_tools: list[str] = []
    """Skill tool names this wingman hides from the model.

    A skill stays enabled, but a tool listed here is left out of the prompt and
    cannot be called. Tool names are unique across skills, so no skill prefix is
    needed. Empty means every tool of every enabled skill is on.
    """


class WingmanConfig(NestedConfig):
    def __getitem__(self, item):
        return self.extra_properties.get(item)

    def __setitem__(self, key, value):
        self.extra_properties[key] = value

    custom_properties: Optional[list[CustomProperty]] = None
    """You can add custom properties here to use in your custom wingman class."""

    disabled: Optional[bool] = False
    """Set this to true if you want to disable this wingman. You can also just remove it from the config."""

    custom_class: Optional[CustomClassConfig] = None
    """If you want to use a custom Wingman (Python) class, you can specify it here."""
    name: str
    """The "friendly" name of this Wingman. Can be changed by the user."""
    description: Optional[str] = None
    """A short description of this Wingman."""
    record_bindings: list[InputBinding]
    """The "push-to-talk" keys, mouse and joystick buttons for this wingman.
    Keep one pressed while talking. Each binding belongs to one wingman only."""
    is_voice_activation_default: Optional[bool] = None
    """If voice activation is enabled and this is true, the Wingman will listen to your voice by default and without saying its name."""
    persistent_memory: bool = True
    """Enable persistent memory — automatically remember and recall facts across sessions using local AI."""
    created_with_version: Optional[str] = None
    """The version of Wingman AI that created this configuration. Used to detect configs that may benefit from restoring updated defaults."""


class Config(NestedConfig):
    """You can override these default settings for each wingman.
    If you do that, make sure you keep the "hierarchy" of the config intact.
    """

    wingmen: Optional[dict[str, WingmanConfig]] = None
    """The Wingmen in this config. You can add as many as you want!"""


class MemoryEntryResponse(BaseModel):
    """A persistent memory entry returned from the API."""

    id: int
    collection: str
    entry_type: str
    content: str
    source_wingman: Optional[str] = None
    session_id: Optional[str] = None
    created_at: float
    updated_at: float


class MemoryUpdateRequest(BaseModel):
    """Request to update a memory entry's content."""

    content: str


class ConfigsInfo(BaseModel):
    config_dirs: list[ConfigDirInfo]
    current_config_dir: ConfigDirInfo


class ConfigWithDirInfo(BaseModel):
    config: Config
    config_dir: ConfigDirInfo


class NewWingmanTemplate(BaseModel):
    wingman_config: WingmanConfig
    avatar: Annotated[str, Base64Str]


class DuplicateWingmanRequest(BaseModel):
    """Request payload for duplicating a Wingman into a target config/context."""

    source_config_dir: ConfigDirInfo
    source_wingman_file: WingmanConfigFileInfo
    target_config_dir: ConfigDirInfo
    new_name: str


class DuplicateWingmanResult(BaseModel):
    """Result of a Wingman duplication request."""

    config_dir: ConfigDirInfo
    wingman_file: WingmanConfigFileInfo


class DuplicateConfigRequest(BaseModel):
    """Request payload for duplicating an entire config/context."""

    source_config_dir: ConfigDirInfo
    new_name: str


class HudServerSettings(BaseModel):
    """HUD Server settings for global configuration."""

    enabled: bool
    """Whether the HUD server should auto-start with Wingman AI Core."""

    host: str
    """The interface to listen on. Use '127.0.0.1' for local only, '0.0.0.0' for LAN access."""

    port: int
    """The port to listen on."""

    framerate: int
    """HUD overlay rendering framerate. Higher = smoother but more CPU. Minimum 1."""

    layout_margin: int
    """Margin from screen edges in pixels for HUD elements. Between 0 and 200."""

    layout_spacing: int
    """Spacing between stacked HUD windows in pixels. Between 0 and 100."""

    screen: int
    """Which screen/monitor to render the HUD on (1 = primary, 2 = secondary, etc.)."""


class HudArea(BaseModel):
    """Where a shared HUD container lives, in pixels on the HUD monitor."""

    x1: int
    """Left edge."""
    y1: int
    """Top edge."""
    x2: int
    """Right edge. The container is x2 - x1 wide."""
    y2: int
    """Bottom edge. The container grows up to y2 - y1 high."""
    align: HudAlign
    """Where the container sits in its area when its content is shorter."""


class HudStyle(BaseModel):
    """The look of every HUD window, skill groups included unless they set their own."""

    font_size: int
    font_family: str
    accent_color: str
    """Titles and highlights (hex)."""
    bg_color: str
    """Background (hex, #RRGGBB)."""
    bg_opacity: int
    """Background transparency only, 0-100. Text and borders stay."""
    text_color: str
    border_radius: int
    content_padding: int
    opacity: int
    """Transparency of the whole window, text included, 0-100."""
    typewriter_effect: bool


class HudProfile(BaseModel):
    """Layout and look of the HUD, applied when a config (channel) loads."""

    id: str
    name: str
    is_default: bool
    """Applies to every config no profile names. Exactly one profile has it."""
    configs: list[str]
    """Names of the configs this profile applies to."""
    chat: HudArea
    """The chat container all Wingmen share."""
    info: HudArea
    """The info panel container all Wingmen share."""
    style: HudStyle
    max_display_time: float
    """Seconds a chat message stays when no audio plays."""
    audio_stop_delay: float
    """Seconds a chat message stays after the Wingman stops speaking."""
    display_tool_names: bool
    """Show tool names instead of skill/server names on the chat message."""
    user_name: str
    """What the chat calls the user. Empty: the account name the client is
    signed in with, or "User" without one."""
    chat_flow: bool
    """Show the conversation as a running chat, earlier messages above the
    newest. Off: the chat shows only the newest message."""
    restore_info_items: bool
    """Bring info panels back after Core restarts."""


class HudProfilesState(BaseModel):
    """The HUD profiles and what Core currently does with them."""

    profiles: list[HudProfile]
    active_profile_id: Optional[str]
    """The profile the config whose Wingmen are loaded uses. None until a
    config's Wingmen load (on start, before the client signs in)."""
    preview_profile_id: Optional[str]
    """The profile shown as preview panels, None when no preview runs."""
    hud_available: bool
    """The HUD server runs (switched on, on an OS the HUD supports)."""


class ObsSource(BaseModel):
    """A page of the client's to show in OBS: a tile of the cockpit, or all of it."""

    name: str
    path: str
    """/panel/<cockpit>/<tile> or /overlay/<cockpit> (its src/lib/Telemetry/view.ts)."""
    x: float
    """Its place in parts of the OBS canvas, 0 to 1, like the other three."""
    y: float
    w: float
    h: float


class ObsSendResult(BaseModel):
    status: Literal["sent", "not_running", "server_off", "wrong_password", "failed"]
    """server_off: OBS's WebSocket server is not switched on in OBS."""
    scene: Optional[str]
    """The scene of OBS the sources are in now; None when they were not sent."""
    may_need_restart: bool
    """OBS may show the sources only after it was started again (its first browser source, on a Mac)."""


class ObsState(BaseModel):
    """Whether the cockpit can be sent to OBS, for the hint beside it."""

    ready: bool
    """OBS runs and lets Wingman in."""
    switched_on: bool
    """OBS's WebSocket server is switched on in OBS's settings; OBS may still not run."""


class CreateHudProfileRequest(BaseModel):
    name: str
    copy_from: Optional[str] = None
    """Id of the profile to copy. Without it the new profile starts from the template."""


class HudProfilePreviewRequest(BaseModel):
    enabled: bool


class DetectContextSizeRequest(BaseModel):
    host: str
    port: int


class PlaygroundChatRequest(BaseModel):
    system_message: str
    user_message: str
    temperature: float = 1.0
    top_p: float = 1.0
    top_k: int = 20
    presence_penalty: float = 2.0
    reasoning: bool = False
    iterations: int = 1


class MemorySuiteRequest(BaseModel):
    scenario_id: str
    samples: int = 1


class LlamaCppSettings(BaseModel):
    mode: LocalAiMode = LocalAiMode.CLOUD
    """Where the support model runs: on our backend, on this machine, or on a
    llama-server the user runs elsewhere. Replaced the old `run_locally` flag,
    which could only say local or remote."""
    support_cloud_model: str = ""
    """Gateway id of the cloud support model, empty means the plan's default.

    Deliberately free text rather than an enum: the list lives in the backend and
    changes without a Wingman release. An id the plan no longer offers is not an
    error — the backend answers with the plan default and says so."""
    gpu_backend: str = "cpu"
    """GPU backend for llama-server: 'cpu' (default), 'vulkan' (works on all GPUs), 'cuda' (NVIDIA only, fastest)."""
    support_model: str = "Qwen3.5-4B-Q4_K_M.gguf"
    embed_model: str = "nomic-embed-text-v1.5.f16.gguf"
    n_ctx: int
    """Context window size for the local support model. Minimum 2048."""
    n_threads: int
    """Number of CPU threads for local inference. 0 = auto (half of logical cores, max 8)."""
    support_remote_host: str
    support_remote_port: int
    embed_remote_host: str
    embed_remote_port: int

    @property
    def run_locally(self) -> bool:
        """Whether llama.cpp runs on this machine.

        True for LOCAL, and also for CLOUD: the embedding model stays here even
        when the support model does not, because the vector database it feeds is
        local and vectors from a different model would not be comparable.
        """
        return self.mode != LocalAiMode.SERVER


class DecisionModelOpenRouterSettings(BaseModel):
    model: str
    """OpenRouter id of the decision model, e.g. `~typesafe/jev-latest` or
    `cloudflare/clef-flash`. Its key is the secret `openrouter`, the same one
    the main model uses."""


class DecisionModelServerSettings(BaseModel):
    endpoint: str
    """Where a server of the user's answers `/v1/systemone`, e.g.
    `http://127.0.0.1:8000/v1` for oMLX. With or without the `/v1`. Empty
    until the user fills it in; nothing is contacted before that."""
    model: str
    """The model name sent to that server. Its API key, if it needs one, is
    the secret `decision_model_server`."""


class DecisionModelSettings(BaseModel):
    """The decision model: a layer in front of the main model.

    A decision model answers typed questions instead of writing text — which
    command was asked for, which skills a turn needs, whether the microphone
    heard a request at all, whether a heard word is a game name. It answers in
    about 300 ms where a chat model takes over a second, and it cannot return
    a value outside the options it was given.

    Who answers is `provider`: the Wingman Subscription, where the plan picks
    the model and /admin can change it without a Wingman release, or
    OpenRouter or a server of the user's, where the user names it.
    """

    provider: DecisionModelProvider
    """Who answers. The Wingman Subscription unless the user picked another."""

    openrouter: DecisionModelOpenRouterSettings
    server: DecisionModelServerSettings

    enabled: bool
    """Whether any of Core's decisions may go to the decision model.

    The master switch over the four below, one per place it decides. Off
    means every one of those places decides the way it did before, which is
    always a working path and never an error."""

    commands: bool
    """Whether the model is asked which command a request means, before the
    main model is asked anything.

    Its own switch because it is the one decision that runs on spec. Every
    other use waits until there is something to resolve — a name the speech
    model mangled, a title said differently — and costs nothing when there is
    not. This one asks on every request, including the ones that were never
    going to be a command.

    Measured 2026-09-21 against gpt-4.1-mini on the shipped Star Citizen
    config: the keypress happens after 0.48 s instead of 1.13 s, and the
    spoken confirmation after 1.49 s instead of 2.13 s. A request that is not
    a command costs 0.46 s and changes nothing. For someone who only talks to
    their Wingman, that is all it ever does."""

    wingman_choice: bool
    """Whether the model picks the Wingman for a sentence from the global
    push-to-talk key that names none, when no Wingman has the star. Off,
    such a sentence goes to nobody."""

    vocabulary: bool
    """Whether the model confirms the game names the speech recognition
    corrects ("cutless" to Cutlass). Off, the matcher decides alone."""

    skills: bool
    """Whether skills may ask the model (`self.wingman.system_one`): UEX Corp
    matching a ship or place, Spotify a playlist, the HUD a panel. Off, each
    skill decides the way it does without it."""


class OtherLanguageSetting(BaseModel):
    """A language beyond the six Wingman supports end to end."""

    code: Optional[str] = None
    """ISO 639 code, e.g. "nl"; None when the language has none (Klingon
    has "tlh", a made-up one has nothing)."""
    name: str
    """The language's name in itself, e.g. "Nederlands"."""
    english_name: str
    """Its English name, e.g. "Dutch", for the conversation model."""


class StarCitizenSettings(BaseModel):
    """Star Citizen for every feature that needs the game: the log reader now,
    the key bindings later. Skills read it as `self.wingman.star_citizen`."""

    plays: Optional[bool] = None
    """The answer to "Do you play Star Citizen?" from the setup after the
    first start. None until the user answered; the client asks while it is.
    The default is needed: the settings are written without None values."""
    game_path: str
    """The StarCitizen folder that holds LIVE, PTU and the other environments."""


class StarCitizenGameFolder(BaseModel):
    """What Core found in a Star Citizen folder."""

    path: str
    exists: bool
    environments: list[str]
    """Environment folders in it, e.g. ["LIVE", "PTU"]. Empty for a folder
    that exists but is not the game's."""


class StarCitizenFeature(BaseModel):
    """A skill or MCP server on one of the shipped Star Citizen Wingmen."""

    kind: StarCitizenFeatureKind
    name: str
    """The skill name or MCP server name, as in discoverable_skills or
    discoverable_mcps."""
    display_name: str
    enabled: bool
    on_by_default: bool
    """Switched on when the user says they play Star Citizen."""
    requires: list[SkillRequirement]
    """Settings the feature needs switched on, e.g. the log reader."""
    requires_any: list[SkillRequirement]
    """Settings of which the feature needs at least one switched on, e.g. the
    log reader or the telemetry."""
    star_citizen: bool = True
    """False for a feature that works without the game, like the HUD. The
    answer to "Do you play Star Citizen?" leaves it as it is."""


class StarCitizenSetupWingman(BaseModel):
    """A shipped Star Citizen Wingman and its Star Citizen features."""

    config_dir: ConfigDirInfo
    wingman_file: WingmanConfigFileInfo
    features: list[StarCitizenFeature]


class StarCitizenSetup(BaseModel):
    """Everything the Star Citizen step of the first-start setup shows."""

    game_folder: StarCitizenGameFolder
    """The folder from the settings, or the one Core found if that one is
    not the game's."""
    wingmen: list[StarCitizenSetupWingman]


class ScGameLogSettings(BaseModel):
    """Core reads Star Citizen's Game.log live and hands the events to skills
    (services/sc_gamelog, `self.wingman.sc_gamelog`). The folder it reads is
    `star_citizen.game_path`."""

    enabled: bool
    """Off for someone who does not play Star Citizen. On, the reader waits
    for a Game.log at almost no cost."""


class ScGameLogMaintainer(BaseModel):
    """Who maintains the Game.log rules, to contact when they break."""

    name: str
    discord: Optional[str] = None
    url: Optional[str] = None


class ScGameLogStatus(BaseModel):
    """What the Star Citizen log reader is doing, for the settings page."""

    running: bool
    game_path: str
    game_path_found: bool
    """Whether the StarCitizen folder holds at least one environment."""
    environments: list[str]
    """Environments with a Game.log right now, e.g. ["LIVE"]."""
    active_environment: Optional[str] = None
    """The environment with the newest event."""
    rules_version: str
    rules_revision: int
    rules_downloaded: bool
    """False while the reader uses the rules shipped with Wingman."""
    rules_last_success: Optional[float] = None
    """Unix time GitHub last answered with usable rules."""
    rules_problem: Optional[ScGameLogRulesProblem] = None
    rules_problem_detail: Optional[str] = None
    maintainer: ScGameLogMaintainer
    error: Optional[str] = None
    """Why the reader cannot run, e.g. its database cannot be opened."""


class ScTelemetrySettings(BaseModel):
    """Star Citizen telemetry over authenticated loopback gRPC at about 20 Hz."""

    enabled: bool
    port: int = Field(ge=1, le=65535)
    confirmation_seconds: int = Field(ge=5, le=60)
    actions: bool
    """Let the player's own commands trigger the game's actions (lights, scanner, ...)
    through the telemetry API: writes `server.game.telemetry.trigger.actions.enabled`
    into the game's user.cfg. Every action still needs the player's own order or yes."""


class ScTelemetryLiveField(BaseModel):
    """One value of the live telemetry view, named and formatted by CIG's field catalog."""

    id: str
    label: str
    value: str
    level: Optional[str] = None
    """warning, danger or critical when the catalog's default threshold trips."""
    number: Optional[float] = None
    """The value in the units shown, for dials and tapes; None for words."""
    ratio: Optional[float] = None
    """0 to 1 for a ratio or a gauge (current of max), for bars."""
    source: str
    """Where in the game's frame the value comes from: its path, or for a derived value what it reads."""
    raw: str
    """The value as the game sends it (for a derived value: as read from the frame), in JSON."""


class ScTelemetryLiveGroup(BaseModel):
    """One thing a player looks at: flight, altitude, fuel, defense, systems, power, quantum, weapons, assists,
    vehicle, vitals, environment, location or player (services/sc_telemetry/live.py GROUPS)."""

    id: str
    fields: list[ScTelemetryLiveField]


class ScTelemetryCatalogField(BaseModel):
    """One value the live view can show, whether the game sends it right now or not: for picking values in the
    cockpit editor (services/sc_telemetry/live.py catalog)."""

    id: str
    group: str
    label: str
    long_label: str


class ScTelemetryPanelSlot(BaseModel):
    group: str
    size: str
    """regular or compact: how the group shows when it is not the panel's main instrument."""


class ScTelemetryPanel(BaseModel):
    """The groups that matter for one mode and situation, in the order they matter; the first the frame can fill
    is the main instrument."""

    mode: str
    situation: Optional[str]
    """None: the mode's own panel, without a situation."""
    groups: list[ScTelemetryPanelSlot]


class ScCockpitInjury(BaseModel):
    """One injured body part as the Game.log reported it (services/sc_telemetry/cockpit.py)."""

    part: str
    """head, torso, left_arm, right_arm, left_leg or right_leg."""
    severity: str
    """minor, moderate or severe, in the game's words, lower case."""
    tier: Optional[int]
    """The treatment tier the game asks for: 1 needs the best med bed, 3 the least. None: the log named none."""
    since: Optional[float]
    """Unix time the log reported it; None when that is not known."""


class ScCockpitContract(BaseModel):
    """A contract the Game.log saw accepted and not yet ended."""

    id: str
    name: str
    objectives: list[str]
    """The open objectives, the latest last."""


class ScCockpitMoney(BaseModel):
    """The latest change of money, from the log (reward, fine, purchase) or the telemetry's wallet."""

    amount: float
    """aUEC, negative when money went out."""
    at: float
    text: str


class ScCockpitGameLog(BaseModel):
    """What Star Citizen's Game.log knows now and the telemetry does not, for the cockpit. Values are the last the
    log reported, not continuous readings."""

    available: bool
    """False while no Game.log was read (reader off, no game): every value below is then empty."""
    source: str
    """game, simulator or preview."""
    environment: Optional[str]
    """LIVE, PTU, ... (SIMULATOR for the simulator); None without a log."""
    injuries: list[ScCockpitInjury]
    """Injured body parts, head to foot. Healed in a med bed or by a respawn, they are gone."""
    armistice: Optional[bool]
    """Inside an armistice zone (combat prohibited); None: the log has not said."""
    restricted: Optional[bool]
    """Inside a restricted area; None: the log has not said."""
    monitored: Optional[bool]
    """In monitored space (comm array up); None: the log has not said."""
    jurisdiction: Optional[str]
    location: Optional[str]
    """Where the player arrived last (a station, a city), None once they left or when unknown."""
    system: Optional[str]
    ship: Optional[str]
    """The ship the player is aboard, as the game names it; None when not aboard one."""
    own_ship: Optional[bool]
    """Whether that ship is the player's own; None when not known."""
    contracts: list[ScCockpitContract]
    crime_stat_raised_at: Optional[float]
    """Unix time the log last said the CrimeStat went up; None when it has not."""
    last_money: Optional[ScCockpitMoney]
    """None until money moved."""


class ScCockpitEvent(BaseModel):
    """One line of the cockpit's event log: from the Game.log, the telemetry or the cockpit's own watch."""

    id: str
    """Stable for the same event, for keys and to tell new lines from old."""
    at: float
    """Unix time it happened."""
    kind: str
    """What happened, in snake_case, to translate or give an icon: the telemetry's event ids (shields_down,
    jump_started, ...), the log's (injury, mission_accepted, armistice_zone_entered, weapon_drawn, hangar_ready, ...)
    and the cockpit's (missile_inbound, gear_down_airborne)."""
    text: str
    """The line in English, ready to show, e.g. "Minor injury: torso – tier 3"."""
    tone: str
    """info, good, warning, danger or critical."""
    source: str
    """log, telemetry or cockpit."""
    data: dict[str, Union[str, int, float, bool]]
    """The values behind the text a client may want (part, tier, amount, item, ...)."""


class ScCockpitAlert(BaseModel):
    """Something that holds right now, worst first in the list: a missile inbound is critical, the cockpit may turn
    red for it."""

    id: str
    """missile_inbound, locked_on, under_fire, shields_down, proximity, low_fuel, gear_down_airborne, suit_oxygen,
    health_low, downed or dead."""
    tone: str
    """warning, danger or critical."""
    text: str
    since: float
    """Unix time it began."""


class ScTelemetryLive(BaseModel):
    """What the game sends right now, for the live telemetry view."""

    live: bool
    """Frames are coming; the groups are empty otherwise."""
    vehicle: Optional[str] = None
    frames: int
    """Frames read since Core started: when it grows, new data came."""
    age_seconds: Optional[float] = None
    """Seconds since the last frame; None before the first."""
    groups: list[ScTelemetryLiveGroup]
    mode: Optional[str]
    """The mode that fits what the player does: on_foot, ship, turret (a gunner's seat or a small ship's remote
    turret) or ground_vehicle (hover bikes, rovers) (services/sc_telemetry/situation.py MODES); None before the
    first frame."""
    situation: Optional[str]
    """What the moment is about within the mode: combat on foot; combat, quantum or landing in a ship; turret and
    ground_vehicle have none. None for the mode's own panel."""
    activity: Optional[str]
    """What the player is doing right now, finer than mode and situation, in short snake_case
    (services/sc_telemetry/situation.py ACTIVITIES, e.g. dead, downed, suffocating, eva, indoors, gunner, riding,
    weapons_lock): for the cockpit to show; it switches nothing."""
    frame: Optional[dict] = None
    """The raw frame as the game sent it, only when asked for (raw=true)."""
    gamelog: ScCockpitGameLog
    """What the Game.log knows now: injuries, zones, the ship aboard, contracts, money."""
    events: list[ScCockpitEvent]
    """The latest events of the log, the telemetry and the cockpit, newest first, at most 20."""
    alerts: list[ScCockpitAlert]
    """What holds right now, worst first; empty while no frame comes."""
    library_revision: int
    """The revision of the player's cockpits (CockpitLibraryState): another one than the screen has means to read
    them again."""
    attribution: bool
    """A screen beside the app shows Wingman's mark: the free plan (services/attribution.py)."""


class CockpitLibraryState(BaseModel):
    """The player's cockpits as Core keeps them for every screen (services/cockpit_library.py)."""

    revision: int
    """Grows with every change; 0 before the first."""
    data: Optional[dict]
    """The client's document (its src/lib/Telemetry/skin/shared.ts); None before the first change."""


class CockpitLibraryUpdate(BaseModel):
    base_revision: int
    """The revision the change was made on; refused with 409 when it is no longer the current one."""
    data: dict


class ScSimulatorBeat(BaseModel):
    """One step of a simulator scenario: what the player does, when and how long (seconds)."""

    index: int
    label: str
    start: float
    duration: float
    mode: Optional[str]
    """The mode the live detection shows for the most of this beat (on_foot, ship, turret or ground_vehicle);
    None only before the first frame."""
    situation: Optional[str]
    """The situation it shows within that mode; None for the mode's own panel."""


class ScSimulatorScenario(BaseModel):
    """One situation of the game in the simulator's catalog (services/sc_telemetry/simulator.py CATALOG)."""

    id: str
    mode: str
    """on_foot, ship, turret or ground_vehicle: the mode of the live telemetry it is built for. Each beat says
    what it really shows."""
    situations: list[str]
    """The situations it brings on screen within that mode; an empty string is the mode's own panel."""
    recordings: list[str]
    """The recordings of the live game it rests on (tests/star_citizen/sc_telemetry_fixtures)."""
    video: bool
    """Whether a video of a recorded session was handed over too."""
    playable: bool
    """Built: offered in the controller. Otherwise it is still to build."""
    duration: float
    beats: list[ScSimulatorBeat]


class ScSimulatorStatus(BaseModel):
    """The telemetry simulator: whether it stands in for the game and where its play head is."""

    active: bool
    scenario: str
    playing: bool
    loop: bool
    speed: float
    speeds: list[float]
    time: float
    duration: float
    beat: int
    progress: float
    """How far into the current beat, 0 to 1."""
    repeat: Optional[int]
    """The beat that plays over and over; None plays on."""
    scenarios: list[ScSimulatorScenario]


class ScSimulatorUpdate(BaseModel):
    """A change to the simulator. Every field is optional: None leaves that part as it is."""

    active: Optional[bool] = None
    scenario: Optional[str] = None
    playing: Optional[bool] = None
    loop: Optional[bool] = None
    speed: Optional[float] = None
    beat: Optional[int] = None
    """Jump to this beat and load its state at once."""
    seek: Optional[float] = None
    """Jump to this second of the scenario."""
    repeat: Optional[int] = None
    """Play this beat over and over; -1 plays on into the next beat when it ends."""
    mode: Optional[str] = None
    """Show this mode (with `situation`): loads the scenario and repeats the beat that shows it best, before the
    other fields apply. 400 for a mode and situation the cockpit does not have."""
    situation: Optional[str] = None
    """With `mode`: the situation to show; None for the mode's own panel."""


class ScTelemetryStatus(BaseModel):
    """What Star Citizen's telemetry is doing, for the settings page."""

    state: ScTelemetryState
    released: bool
    """False on a channel the feature has not reached yet (services/features.py):
    the client shows nothing of it then."""
    vehicle: Optional[str] = None
    """The ship the pilot sits in, while live."""
    detail: Optional[str] = None
    """Why the stream is incompatible or unavailable, for a bug report."""
    set_up_in: list[str]
    """The game versions whose user.cfg already switches telemetry on with Wingman's passphrase: the settings
    need not ask for a passphrase or offer to set it up there."""


class SettingsConfig(BaseModel):
    audio: Optional[AudioSettings] = None
    stt: SttSettings
    voice_activation: VoiceActivationSettings
    wingman_pro: WingmanProSettings
    xvasynth: XVASynthSettings
    pocket_tts: PocketTTSSettings
    llama_cpp: LlamaCppSettings
    decision_model: DecisionModelSettings
    hud_server: HudServerSettings
    hud_profiles: list[HudProfile]
    star_citizen: StarCitizenSettings
    sc_gamelog: ScGameLogSettings
    sc_telemetry: ScTelemetrySettings
    debug_mode: bool
    streamer_mode: bool
    show_token_count: bool
    """Show token counts on Wingman messages and in the conversation status
    bar. Off by default: most users do not know what a token is, and the
    number means nothing to them."""
    filler_responses: bool
    """Speak a short line, written by the support model in the user's language,
    while a slow tool runs and the Wingman has not said anything yet."""
    elevated_input: Optional[bool] = None
    """Windows: send commands and hear push-to-talk keys in a game that runs as
    administrator, through the input helper next to Core. None follows the
    update channel: on for unstable, off for production. The default is needed
    because configs are written without None values, so a None never reaches
    the file."""
    pronunciation: PronunciationSettings
    cancel_tts_bindings: list[InputBinding]
    """Stop the Wingman mid-answer ("shut up"). One setting for every Wingman."""
    global_ptt_bindings: list[InputBinding]
    """Push-to-talk for every Wingman at once: hold it and say the Wingman's
    name, like with voice activation."""
    user_name: Optional[str] = None
    hardware_scan_performed: bool = False
    spoken_language: SpokenLanguage
    """The one language the user and their Wingmen speak. Every
    language-specific provider setting is derived from it."""
    other_language: Optional[OtherLanguageSetting] = None
    """The language when `spoken_language` is OTHER; None otherwise. The
    default keeps a settings.yaml from before 3.2.4 loadable even where the
    migration did not run (a missing required field stopped Core in 3.2.2)."""


class OtherLanguageOption(BaseModel):
    """One entry of the searchable list of other languages."""

    code: str
    native: str
    en: str
    de: str
    fr: str
    es: str
    aliases: list[str]
    """Other names people use ("Holländisch"), for the search."""
    parakeet: bool
    """Parakeet transcribes it."""


class OtherLanguageReport(BaseModel):
    """What works and what Wingman changed after an other language was set."""

    language: OtherLanguageSetting
    stt_provider: str
    """"parakeet", "parakeet_remote" or "wingman_pro"."""
    stt_supported: bool
    """Parakeet transcribes the language (the subscription detects any)."""
    inworld_supported: bool
    """Inworld has voices for the language."""
    tts_provider: Optional[str] = None
    """The provider the Wingmen were switched to; None when none fits."""
    switched_wingmen: list[str] = []
    """"config/wingman" of each Wingman moved to `tts_provider`."""


class SubscriptionModel(BaseModel):
    id: str
    name: str


class SubscriptionRoutes(BaseModel):
    """The models behind the plan's fixed roles, decided in /admin, so the
    client asks rather than assumes. None means the plan has no such access."""

    stt: Optional[SubscriptionModel] = None
    """Transcription."""
    tts: Optional[SubscriptionModel] = None
    """Speech."""
    image: Optional[SubscriptionModel] = None
    """Image generation."""
    systemone: Optional[SubscriptionModel] = None
    """The decision model. None means the plan has no System One access, and
    the client then says so rather than naming a model that will not answer."""
    downgraded: Optional[SubscriptionModel] = None
    """What chat falls back to once the allowance is used up."""


class SubscriptionTtsModel(BaseModel):
    id: str
    name: str
    provider: str
    """Either "azure" or "inworld", the values of WingmanProTtsProvider."""
    available: bool
    """False: another plan has it, this one does not."""
    usage_factor: int
    """How much of the allowance a spoken sentence uses, relative to the
    cheapest TTS model (1). Never a price."""


class SubscriptionTtsModels(BaseModel):
    """The `tts` part of the backend's /api/v1/models: every TTS model of every
    plan, so the client can show what is locked."""

    default: Optional[str] = None
    """The plan's default TTS model id. None when the backend did not answer."""
    models: list[SubscriptionTtsModel] = []


class MachineHash(BaseModel):
    machine_hash: str
    """sha256 of the machine's id, salted. The raw id never leaves Core."""


class BenchmarkResult(BaseModel):
    label: str
    execution_time_ms: float
    formatted_execution_time: str
    snapshots: Optional[list["BenchmarkResult"]] = None


BenchmarkResult.model_rebuild()


class RequestUsage(BaseModel):
    """What one model request of a turn used, as the provider counted it."""

    input_tokens: int
    cached_tokens: int
    output_tokens: int
    tool_calls: list[str] = []
    """The tools the model called in its answer to this request, in order.
    Empty for the request that wrote the reply. It says what the request was
    for: ``activate_capability`` loads a skill, which changes the tool list
    and so starts the provider's prompt cache over."""


class TokenUsage(BaseModel):
    """What one Wingman turn used, as the provider counted it.

    A turn with tool calls asks the model two or three times, and each of those
    requests sends the whole conversation again, so every field is the sum over
    all requests of the turn. Only token counts, never money: the backend
    strips the cost before Core sees an answer.
    """

    input_tokens: int
    """Tokens sent to the model, summed over every request of the turn."""
    cached_tokens: int
    """The part of ``input_tokens`` the provider served from its prompt cache.
    0 when the provider does not report it."""
    output_tokens: int
    """Tokens the model wrote, summed over every request of the turn."""
    requests: list[RequestUsage] = []
    """Every request of the turn on its own, in order. The input of the last
    one is how large the context is now; the sums above are what the turn
    cost."""


class AvatarPromptRequest(BaseModel):
    """Lets the wingman's model write the prompt for a new avatar variant."""

    wingman_name: str
    style: ImageStyle
    """The art style preset. Its text opens the prompt."""
    wishes: str
    """What the user wants, in any language. May be empty: then the backstory
    alone decides. With `refine` it says what should change."""
    refine: bool
    """True when the image will be built on a reference image. Then the
    prompt says what changes instead of describing the whole character."""


class AvatarPrompt(BaseModel):
    prompt: str
    """The complete prompt: style, character description and framing."""


class ImageStylePrompt(BaseModel):
    """What a style preset adds to an image prompt."""

    style: ImageStyle
    prompt: str
    """Empty for NONE."""


class AvatarGenerationRequest(BaseModel):
    """One new avatar variant from the avatar studio."""

    wingman_name: str
    prompt: str
    """The complete prompt. Core sends it to the image model as is."""
    style: ImageStyle
    """The style preset the prompt was written with. Stored with the variant,
    so the studio selects it again when the user goes back to it."""
    reference: Optional[str] = None
    """File name of an earlier variant, or an uploaded image as data URL. The
    new image keeps its character. None generates from scratch."""


class AvatarVariant(BaseModel):
    """A generated avatar, kept on disk until the user deletes it."""

    file_name: str
    url: str
    """Path on Core that serves the image, relative to Core's base URL."""
    path: str
    """Absolute file path, for "show in folder"."""
    prompt: str
    """The complete prompt the image was made from."""
    style: ImageStyle
    created: float
    """Unix timestamp."""


# --- Path of Exile 2 (services/poe2, REST /poe2) ------------------------------
# Not config: these are the request and response types of the PoE2 trade
# feature. Its settings live in the service's own JSON file, so they need no
# config migration.


class Poe2StatFilter(BaseModel):
    """One wanted stat of a trade search, e.g. "+# total maximum Life"."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    """Row id, stable while the user edits the search."""
    stat_id: str
    """The trade site's stat id, e.g. "pseudo.pseudo_total_life"."""
    text: str
    """The stat's wording with "#" for numbers, plain text."""
    min: Optional[float] = None
    max: Optional[float] = None
    importance: Optional[Poe2Importance] = None
    """None: a plain required filter without weights (the shorthand parser
    and searches saved before weights). OFF: not part of the search."""
    item_value: Optional[float] = None
    """The value on a copied item, a hint next to the editable minimum."""
    scale: Optional[float] = None
    """A top roll of this stat in the slot. Weights are divided by it, so life
    (about 150) and attack speed (about 15) count alike at the same importance."""


class Poe2PropFilter(BaseModel):
    """A numeric or option filter of the item, e.g. item level, armour, spirit."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    group: str
    """The trade site's filter group, e.g. "equipment_filters"."""
    key: str
    """The filter's key in its group, e.g. "ar", "ilvl", "lvl"."""
    label: str
    min: Optional[float] = None
    max: Optional[float] = None
    enabled: bool = True
    option: Optional[str] = None
    """For option filters, e.g. "true"."""
    input: Optional[str] = None
    """For text filters, e.g. a seller account."""


class Poe2PriceFilter(BaseModel):
    min: Optional[float] = None
    max: Optional[float] = None
    currency: Optional[str] = None
    """None means "Exalted Orb equivalent"; otherwise a currency id like "divine"."""


class Poe2SearchSpec(BaseModel):
    """The editable search. Core turns it into the trade site's query."""

    name: Optional[str] = None
    """A unique's name."""
    type: Optional[str] = None
    """A base type, e.g. "Sapphire Ring"."""
    category: Optional[str] = None
    """A trade category, e.g. "armour.gloves"."""
    rarity: Optional[str] = None
    """"unique", "rare", "magic", "normal" or "nonunique"."""
    status: str = "securable"
    """Listing status: "securable" (instant buyout), "online", "available", "any"."""
    stats: list[Poe2StatFilter] = Field(default_factory=list)
    props: list[Poe2PropFilter] = Field(default_factory=list)
    price: Optional[Poe2PriceFilter] = None
    indexed: Optional[str] = None
    """Listed within, e.g. "1day", "3days", "1week"."""
    corrupted: Optional[bool] = None
    min_matching: Optional[int] = None
    """Stat filters count as "at least n of them" instead of "all" (no weights then)."""
    sort_by: Optional[str] = None
    """None: best match with weights, else cheapest. "price": cheapest first.
    Otherwise a trade sort key ("dps", "pdps", "ar", ...), highest first."""
    defence: Optional[str] = None
    """Defence types of an armour piece: "ar", "ev", "es", "ar_ev", "ar_es",
    "ev_es" or "ar_ev_es"."""


class Poe2League(BaseModel):
    id: str
    text: str


class Poe2OverlayLayout(BaseModel):
    """Where and how big the overlay is. Core only keeps it; the client applies it."""

    screen: str = "auto"
    """"auto" (the monitor holding the game window) or a monitor's name."""
    side: Literal["right", "left"] = "right"
    width: Literal["auto", "compact", "standard", "wide"] = "auto"
    """Compact 440, standard 560, wide 660 logical px; auto by screen width."""
    text_scale: float = 1.0
    """Zoom of the overlay: 0.9, 1.0, 1.15 or 1.3."""
    dock_edge: bool = False
    """On ultrawide screens dock to the screen edge instead of the centred 16:9 area."""
    shortcut: str = "Alt+T"
    """Shows and hides the overlay."""


class Poe2Settings(BaseModel):
    """PoE2 settings, kept in the service's own poe2/settings.json."""

    plays: Optional[bool] = None
    """The answer to "Do you play Path of Exile 2?" from the setup after the
    first start (POST /poe2/plays). None until the user answered; the client
    asks while it is."""
    enabled: bool = False
    """The user plays PoE2 and turned it on: Core watches the clipboard and
    reads Client.txt (each with its own switch below). Searches work without it."""
    league: Optional[str] = None
    """None: the current softcore trade league."""
    max_level: Optional[int] = None
    """Searches without a level filter of their own only find items usable up to
    this level. None: no override (the active character's level with
    `level_follows_character`, else no limit)."""
    listing_status: str = "securable"
    """Default listing status of new searches."""
    clipboard: bool = True
    """Read items copied in game (only when the clipboard changed and the game or
    the overlay is in front)."""
    client_log: bool = True
    """Read the game's Client.txt for level, area and trade whispers."""
    client_log_path: Optional[str] = None
    """Client.txt chosen by the user. None: Core looks in the usual places."""
    tolerance: float = 0.9
    """A similar search wants at least this share of a copied item's values."""
    use_build_for_copied_items: bool = True
    live_sound: bool = True
    live_notify: bool = True
    whisper_notify: bool = True
    immersive: bool = False
    """Immersive mode: the Wingman's searches find instant buyouts only and
    show the best few in the vendor view instead of the overlay."""
    overlay: Poe2OverlayLayout = Field(default_factory=Poe2OverlayLayout)
    """Partial updates work inside it too."""
    open_on_copy: bool = True
    """An item copied in game opens the overlay (poe2_item_copied); off, the
    event is sent only while the overlay is open already."""
    auto_switch_character: bool = True
    """The character Client.txt shows playing becomes the active one."""
    auto_confirm_passives: bool = True
    """Passive points the player allocates or refunds in game (Client.txt)
    are confirmed in the active character's tree by themselves."""
    level_follows_character: bool = True
    """Searches find items up to the active character's level unless
    `max_level` overrides it."""


class Poe2Feature(BaseModel):
    """A skill or MCP server on one of the shipped Path of Exile 2 Wingmen."""

    kind: Poe2FeatureKind
    name: str
    """The skill name or MCP server name, as in discoverable_skills or
    discoverable_mcps."""
    display_name: str
    enabled: bool
    on_by_default: bool
    """Switched on when the user says they play Path of Exile 2."""


class Poe2SetupWingman(BaseModel):
    """A shipped Path of Exile 2 Wingman and its Path of Exile 2 features."""

    config_dir: ConfigDirInfo
    wingman_file: WingmanConfigFileInfo
    features: list[Poe2Feature]


class Poe2Setup(BaseModel):
    """Everything the Path of Exile 2 step of the first-start setup shows."""

    plays: Optional[bool] = None
    """The answer so far; None until the user answered."""
    settings: Poe2Settings
    """`enabled` (the PoE2 service: clipboard, Client.txt, overlay, Alt+T),
    `clipboard` and `client_log` are the step's switches (PUT /poe2/settings)."""
    clipboard_supported: bool
    """False on Linux: no clipboard switch to show."""
    logged_in: bool
    """Logged in to pathofexile.com (live searches, whispers)."""
    account: Optional[str] = None
    keybindings_found: bool
    """The game's preferences file exists, for the key bindings import. Only
    checked, not read."""
    keybindings_path: Optional[str] = None
    keybindings_imported_at: Optional[float] = None
    """When the key bindings were last imported (Unix seconds). None: never;
    the step offers the import."""
    keybindings_imported_mode: Optional[Poe2InputMode] = None
    keybindings_imported_count: Optional[int] = None
    """Comfort commands that import changed."""
    disclaimer: str
    """GGG's disclaimer, to show with the step."""
    wingmen: list[Poe2SetupWingman]
    characters: int = 0
    """Characters not archived."""
    builds: int = 0
    """Builds of all characters."""
    client_log_found: bool = False
    """Client.txt exists where Core looks (or at the path the user set). Only
    checked here, not read."""


class Poe2Status(BaseModel):
    league: Optional[str] = None
    """The league searches go to."""
    leagues: list[Poe2League]
    logged_in: bool
    account: Optional[str] = None
    data_loaded: bool
    """The trade site's stats and items are loaded (needed for parsing)."""
    data_error: Optional[str] = None
    max_level: Optional[int] = None
    """The level limit searches use: `settings.max_level`, else the active
    character's level (`level_follows_character`), else None."""
    character_name: Optional[str] = None
    character_class: Optional[str] = None
    character_level: Optional[int] = None
    """From the player's last level-up in Client.txt."""
    area: Optional[str] = None
    """Area code from Client.txt, e.g. "G4_town"."""
    area_level: Optional[int] = None
    game_in_front: bool
    clipboard_supported: bool
    """False where Core cannot watch the clipboard (Linux for now)."""
    client_log_path: Optional[str] = None
    """The Client.txt Core reads, None if none was found."""
    settings: Poe2Settings
    disclaimer: str
    """GGG asks every tool to show this wherever PoE2 features appear."""
    active_character: Optional["Poe2ActiveCharacter"] = None
    """The character searches, the build and the coach follow; None: free
    search without a level limit."""


class Poe2SessionRequest(BaseModel):
    poesessid: str
    """The POESESSID cookie from the client's login window."""


class Poe2OverlayState(BaseModel):
    open: bool
    """The PoE2 overlay is open: Core may read the clipboard then."""


class Poe2SlotMod(BaseModel):
    stat_id: str
    text: str
    kind: Poe2SlotModKind
    top: float
    """A top-tier roll, used to balance weights."""


class Poe2StatEntry(BaseModel):
    id: str
    text: str
    type: str
    """Stat group: "pseudo", "explicit", "implicit", ..."""


class Poe2TextRequest(BaseModel):
    text: str


class Poe2ParseResult(BaseModel):
    spec: Poe2SearchSpec
    unrecognized: list[str]
    """Words the parser could not place."""


class Poe2ParsedMod(BaseModel):
    line: str
    group: str
    """"explicit", "implicit", "rune", "enchant", "desecrated", "fractured", "crafted"."""
    stat_id: Optional[str] = None
    values: list[float]


class Poe2ParsedItem(BaseModel):
    """An item copied in game with Ctrl/Cmd+C."""

    item_class: str
    rarity: str
    name: Optional[str] = None
    base_type: str
    category: Optional[str] = None
    item_level: Optional[int] = None
    quality: Optional[int] = None
    gem_level: Optional[int] = None
    required_level: Optional[int] = None
    corrupted: bool
    unidentified: bool
    physical_dps: Optional[float] = None
    elemental_dps: Optional[float] = None
    total_dps: Optional[float] = None
    armour: Optional[float] = None
    evasion: Optional[float] = None
    energy_shield: Optional[float] = None
    spirit: Optional[float] = None
    mods: list[Poe2ParsedMod]


class Poe2BuildCheck(BaseModel):
    """One mod the loaded build wants on this slot and whether the item has it."""

    name: str
    stat_id: Optional[str] = None
    key: bool
    """A must-have of the slot."""
    has: bool


class Poe2ItemResult(BaseModel):
    item: Poe2ParsedItem
    spec: Poe2SearchSpec
    build_check: list[Poe2BuildCheck]


class Poe2ModLine(BaseModel):
    text: str
    tier: Optional[str] = None
    hash: Optional[str] = None


class Poe2ModSection(BaseModel):
    kind: str
    """"enchant", "rune", "implicit", "fractured", "explicit", "desecrated",
    "mutated" or "crafted", in tooltip order."""
    lines: list[Poe2ModLine]


class Poe2ItemView(BaseModel):
    """A listing, ready to draw like the in-game tooltip. Bookmarks store it as is."""

    id: str
    name: str
    type_line: str
    rarity: Optional[str] = None
    frame_type: Optional[int] = None
    icon: Optional[str] = None
    width: Optional[int] = None
    """Inventory cells across, from the trade item's `w`."""
    height: Optional[int] = None
    """Inventory cells down, from the trade item's `h`."""
    item_level: Optional[int] = None
    properties: list[str]
    requirements: Optional[str] = None
    sections: list[Poe2ModSection]
    corrupted: bool
    note: Optional[str] = None
    dps: Optional[float] = None
    pdps: Optional[float] = None
    edps: Optional[float] = None
    score: Optional[float] = None
    """The weighted-sum score when the search ranked by weights."""
    price_amount: Optional[float] = None
    price_currency: Optional[str] = None
    seller: str
    indexed: Optional[str] = None
    """ISO 8601."""
    online: bool
    instant_buyout: bool
    whisper: Optional[str] = None
    league: Optional[str] = None
    saved_at: Optional[float] = None
    """Unix time it was bookmarked."""


class Poe2SearchRequest(BaseModel):
    spec: Poe2SearchSpec
    league: Optional[str] = None
    """None: the league from the settings."""


class Poe2SearchResult(BaseModel):
    query_id: str
    total: int
    results: list[Poe2ItemView]
    has_more: bool
    league: str
    web_url: str
    """The same search on the trade website."""


class Poe2MoreRequest(BaseModel):
    query_id: str


class Poe2ContactRequest(BaseModel):
    listing_id: str
    hideout: bool
    """Travel to the seller's hideout (instant buyout) instead of a whisper."""


class Poe2ContactResult(BaseModel):
    outcome: Poe2ContactOutcome
    whisper: Optional[str] = None
    """The whisper text for the user to paste in game (outcome COPY)."""


class Poe2SavedSearch(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    name: str
    spec: Poe2SearchSpec
    league: str
    live: bool = False
    created: float = Field(default_factory=time.time)
    live_state: Optional[str] = None
    """"connecting", "live" or why it failed; None while live is off. Set by Core."""


class Poe2SaveSearchRequest(BaseModel):
    name: Optional[str] = None
    """None: a summary of the search."""
    spec: Poe2SearchSpec
    league: Optional[str] = None
    live: bool = False


class Poe2SavedSearchUpdate(BaseModel):
    """Renames a saved search and/or replaces its search; id, live switch and
    creation time stay."""

    name: Optional[str] = None
    """None: the name stays."""
    spec: Optional[Poe2SearchSpec] = None
    """None: the search stays. A new one restarts a running live search."""


class Poe2LiveRequest(BaseModel):
    live: bool


class Poe2BuildMod(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    display: str
    """As shown in the guide, ranges kept: "(40-49)% increased Physical Damage"."""
    tier: Optional[str] = None
    """"P1", "S3"... None for implicits."""
    stat_id: Optional[str] = None
    stat_text: Optional[str] = None
    low: Optional[float] = None
    """Lower end of the guide's roll range."""
    key: Optional[bool] = None
    """Must-have for the slot. None: Core's default."""
    name: str
    """Short name without numbers."""
    is_key: bool
    """The effective must-have flag."""
    mod_id: Optional[str] = None
    """The game's mod id with its tier, e.g. "IncreasedLife4" (Mobalytics,
    Maxroll, Path of Building). None for mods read from text."""
    kind: Optional[str] = None
    """"prefix", "suffix", "implicit", "unique", "corrupted", "explicit"
    (an affix of unknown kind) or "enchant". None for text imports, where
    `tier` says it."""
    high: Optional[float] = None
    """Upper end of the roll range, when known."""


class Poe2BuildItem(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    name: str
    item_class: str
    category: Optional[str] = None
    unique_name: Optional[str] = None
    mods: list[Poe2BuildMod]
    slot: Optional[str] = None
    """"weapon", "offhand", "weapon_swap", "offhand_swap", "helmet", "body",
    "gloves", "boots", "amulet", "ring1", "ring2", "ring3", "belt",
    "flask1", "flask2", "charm1".."charm3". None for text imports."""
    base: Optional[str] = None
    """Base type, e.g. "Solar Amulet"."""
    rarity: Optional[str] = None
    """"normal", "magic", "rare" or "unique", when the source says."""
    item_level: Optional[int] = None
    requirements: list[str] = Field(default_factory=list)
    """As the source lists them: "Level 48", "Str 102"."""
    trade_query: Optional[dict] = None
    """A ready trade search body from the source (Mobalytics'
    `poe2TradeRequest`), for /api/trade2/search as is."""


class Poe2BuildSkill(BaseModel):
    name: str
    """The skill gem, e.g. "Earthshatter"."""
    level: Optional[int] = None
    supports: list[str] = Field(default_factory=list)
    """Its support gems' names, in the guide's order."""
    weapon_set: Optional[int] = None
    """1 or 2 when the skill belongs to one weapon set."""


class Poe2PassiveNode(BaseModel):
    id: int
    """GGG's node id, as in the official tree export."""
    name: Optional[str] = None
    """The node's name when the source has it (Mobalytics' priority list)."""


class Poe2BuildPassives(BaseModel):
    """The guide's passive tree, for the passive tree coach (phase 4)."""

    allocated: list[int] = Field(default_factory=list)
    """Node ids of the main tree. Maxroll and Path of Building: in the order
    the guide takes them; Mobalytics: as the page lists them."""
    priority: list[Poe2PassiveNode] = Field(default_factory=list)
    """The order to take nodes in: Mobalytics' priority list (with names) or
    Maxroll's allocation history (without)."""
    ascendancy: list[Poe2PassiveNode] = Field(default_factory=list)
    """Ascendancy nodes, in priority order when the source has one."""
    weapon_sets: list[list[int]] = Field(default_factory=list)
    """Nodes only for weapon set 1 and 2 (index 0 and 1)."""


class Poe2BuildStage(BaseModel):
    """One stage of a guide, e.g. "Early Maps" or "Endgame"."""

    id: str
    name: str


class Poe2BuildProfile(BaseModel):
    url: str
    title: str
    items: list[Poe2BuildItem]
    stats: list[str]
    """The guide's character totals as plain lines, e.g. "Life: 2985"."""
    fetched: float
    # Phase 2 fields: defaults, so a build.json from before still loads.
    source: Poe2BuildSource = Poe2BuildSource.TEXT
    class_name: Optional[str] = None
    """E.g. "Warrior"."""
    ascendancy: Optional[str] = None
    """E.g. "Titan"."""
    level: Optional[int] = None
    skills: list[Poe2BuildSkill] = Field(default_factory=list)
    passives: Optional[Poe2BuildPassives] = None
    stages: list[Poe2BuildStage] = Field(default_factory=list)
    """The guide's stages (Maxroll profiles, Path of Building tree specs).
    Empty when the source has only one."""
    stage: Optional[str] = None
    """The id of the stage this profile shows; `PUT /poe2/build/stage` picks another."""


class Poe2BuildKeyRequest(BaseModel):
    key: bool
    """Must-have for the slot (both rings when it is a ring)."""


class Poe2BuildRequest(BaseModel):
    url: str
    title: str
    text: str
    """The page's rendered text (document.body.innerText), tooltips open.
    The fallback when `data` is missing; Path of Building links in it
    (pobb.in, pastebin) are imported instead when there are any."""
    data: Optional[dict] = None
    """Mobalytics: the `character.build` object of the page's
    `window.__PRELOADED_STATE__` (keys `equipment`, `squireEquipment`,
    `skillGems`, `passiveTree`), plus `meta` = {name, class, ascendancy,
    level} when the page has them."""


class Poe2BuildImportRequest(BaseModel):
    source: str
    """A Maxroll build guide or planner link, a pobb.in or pastebin link, or
    a Path of Building export code."""
    stage: Optional[str] = None
    """The stage to show (id or name, e.g. "Endgame"). None: the guide's own
    choice."""


class Poe2BuildStageRequest(BaseModel):
    stage: str
    """A stage id or name from `Poe2BuildProfile.stages`."""


class Poe2Build(BaseModel):
    """One build guide of a character."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    title: str
    source_kind: Poe2BuildSource
    """The site: mobalytics, maxroll, pob (a code or pobb.in/pastebin link),
    icyveins or text (another page's text)."""
    source_url: Optional[str] = None
    """The link it came from; None for a pasted Path of Building code."""
    stage: Optional[str] = None
    """The id of the stage shown (`profile.stage`)."""
    stages: list[Poe2BuildStage] = Field(default_factory=list)
    profile: Poe2BuildProfile
    added_at: float = Field(default_factory=time.time)


class Poe2CharacterTree(BaseModel):
    """A character's passive tree as far as Core knows it (details:
    GET /poe2/tree/current while it is active)."""

    allocated: list[int] = Field(default_factory=list)
    confirmed: list[int] = Field(default_factory=list)
    imported_from: Optional[str] = None
    """"mobalytics", "maxroll" or "pob"; None while nothing is imported."""
    imported_at: Optional[float] = None
    quest_points: int = 0


class Poe2Character(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    name: str
    class_name: Optional[str] = None
    """The base class, e.g. "Duelist"."""
    ascendancy: Optional[str] = None
    """E.g. "Master at Arms"."""
    level: Optional[int] = None
    """Live from Client.txt's level-ups, else the import's."""
    league: Optional[str] = None
    """The trade league its searches go to; set to the current trade league
    when the character is added."""
    source: Poe2CharacterSource = Poe2CharacterSource.MANUAL
    archived: bool = False
    active_build_id: Optional[str] = None
    builds: list[Poe2Build] = Field(default_factory=list)
    tree: Poe2CharacterTree = Field(default_factory=Poe2CharacterTree)


class Poe2Characters(BaseModel):
    characters: list[Poe2Character]
    active_character_id: Optional[str] = None


class Poe2ActiveCharacter(BaseModel):
    """The active character in a line, for the status."""

    id: str
    name: str
    class_name: Optional[str] = None
    ascendancy: Optional[str] = None
    level: Optional[int] = None
    league: Optional[str] = None
    build_title: Optional[str] = None
    stage: Optional[str] = None
    """The active build's stage by name (e.g. "Endgame")."""


Poe2Status.model_rebuild()


class Poe2CharacterCreateRequest(BaseModel):
    name: str
    class_name: Optional[str] = None
    """A class or ascendancy name; an ascendancy sets both."""
    league: Optional[str] = None
    """None: the current trade league."""


class Poe2CharacterUpdateRequest(BaseModel):
    """Fields left out stay as they are."""

    name: Optional[str] = None
    class_name: Optional[str] = None
    league: Optional[str] = None
    archived: Optional[bool] = None


class Poe2CharacterBuildRequest(BaseModel):
    """Either `source` (a link or Path of Building code Core fetches, as
    POST /poe2/build/import) or the page the client loaded (`url`, `title`,
    `text`, `data`, as POST /poe2/build)."""

    source: Optional[str] = None
    stage: Optional[str] = None
    """With `source`: the stage to show (id or name)."""
    url: Optional[str] = None
    title: Optional[str] = None
    text: Optional[str] = None
    data: Optional[dict] = None


class Poe2TreeNode(BaseModel):
    """A passive tree node as GGG's tree export has it, as the character
    sees it (some classes see another passive on a node)."""

    id: int
    """GGG's node id."""
    name: str
    kind: Poe2TreeNodeKind
    stats: list[str]
    """Its stat lines, e.g. "10% increased Spell Damage"."""
    x: int
    y: int
    """Position in tree units; y grows downward, as on screen."""
    ascendancy: Optional[str] = None
    """The ascendancy's name for ascendancy nodes, None on the main tree."""


class Poe2TreeLandmark(BaseModel):
    """A node the player already has, to find a target from."""

    node: Poe2TreeNode
    direction: str
    """Where the target lies from it on screen: "up", "up-right", "right",
    "down-right", "down", "down-left", "left", "up-left"."""
    distance: int
    """Straight-line distance in tree units."""


class Poe2TreeTarget(BaseModel):
    """The next node of the guide the player does not have, and the way there."""

    node: Poe2TreeNode
    path: list[Poe2TreeNode]
    """The points to spend, in order, the target last: from the node next to
    `from_node` to the target. Earlier targets of the same answer count as
    taken."""
    from_node: Optional[Poe2TreeNode] = None
    """The allocated node the path starts at."""
    landmark: Optional[Poe2TreeLandmark] = None
    """The nearest notable, keystone, jewel socket or class start the player
    has (the target's own ascendancy for ascendancy nodes)."""
    description: str
    """"Brutal (notable), 3 points up-right of Blade Flurry; on the way:
    Strength, Attack Speed" (English, for the Wingman)."""


class Poe2TreePoints(BaseModel):
    """Passive points: level - 1 plus the quest points the player set. Weapon
    set points are not counted."""

    level: Optional[int] = None
    level_source: Optional[str] = None
    """"client_log" (the game's log, live) or "import" (the imported
    character), None when neither knows."""
    quest_points: int
    total: Optional[int] = None
    spent: int
    """Main tree nodes allocated, the class start not counted."""
    available: Optional[int] = None
    """total - spent, never below 0; None without a level."""
    character_name: Optional[str] = None
    """The character Client.txt's level is from, when it is used."""
    note: Optional[str] = None
    """Said to the player when the level is unknown: Client.txt has no
    level-up of this character (name, else the guide's class) and no
    imported character gives one."""


class Poe2TreeState(BaseModel):
    """The player's current tree, as far as Core knows it: an imported
    character (or build code) plus the points the player confirmed since."""

    source: Optional[str] = None
    """"mobalytics", "maxroll", "pob", or None while nothing is imported."""
    url: Optional[str] = None
    title: Optional[str] = None
    imported_at: Optional[float] = None
    class_name: Optional[str] = None
    ascendancy: Optional[str] = None
    level: Optional[int] = None
    """The imported character's level."""
    character_name: Optional[str] = None
    """The imported character's name (Mobalytics character pages give one);
    Client.txt's level counts only for this character then."""
    allocated: list[int]
    """Every node the character has: main tree, ascendancy and weapon set
    nodes, imported and confirmed."""
    confirmed: list[int]
    """Nodes the player confirmed since the import (POST /poe2/tree/allocate)."""
    can_undo: bool
    quest_points: int
    points: Poe2TreePoints


class Poe2TreeNext(BaseModel):
    """Where the next points go: the guide's next nodes the player lacks."""

    targets: list[Poe2TreeTarget]
    """Main tree, in the guide's order."""
    ascendancy: Optional[Poe2TreeTarget] = None
    """The next ascendancy node of the guide, if any is missing."""
    remaining: int
    """Main tree nodes of the guide still missing."""
    class_name: Optional[str] = None
    ascendancy_name: Optional[str] = None
    guide_title: str
    known_tree: bool
    """False while Core knows nothing of the character's tree (no import, no
    confirmed points): the paths then start at the class start."""
    points: Poe2TreePoints


class Poe2TreeViewNode(Poe2TreeNode):
    allocated: bool
    target: bool
    """In the guide."""
    next: bool
    """One of the next targets (GET /poe2/tree/next with count 3)."""
    path: bool
    """On the way to a next target (the target included)."""


class Poe2TreeEdge(BaseModel):
    a: int
    b: int
    arc: Optional[list[int]] = None
    """[cx, cy]: the game draws this edge as the shorter arc around that
    centre; None for a straight line."""
    allocated: bool
    """Both ends allocated."""


class Poe2TreeView(BaseModel):
    """A section of the tree for the overlay to draw."""

    center_x: int
    center_y: int
    radius: int
    center_node: Optional[int] = None
    nodes: list[Poe2TreeViewNode]
    """Every node within the radius, plus the far ends of their edges."""
    edges: list[Poe2TreeEdge]
    credit: str
    """"Passive tree data © Grinding Gear Games ..." to show with it."""


class Poe2TreeCurrentRequest(BaseModel):
    """The player's character as the current tree: Mobalytics' character
    page JSON (`data`, the same `character.build` object as for
    POST /poe2/build, with `meta`), or in `url` a Maxroll planner, a pobb.in
    or pastebin link or a Path of Building code."""

    url: Optional[str] = None
    title: Optional[str] = None
    data: Optional[dict] = None


class Poe2TreeAllocateRequest(BaseModel):
    node_ids: list[int]
    allocated: bool = True
    """False takes the nodes away (a respec)."""


class Poe2TreePointsRequest(BaseModel):
    quest_points: int
    """Passive points from quests so far."""


class Poe2KeyBinding(BaseModel):
    command: str
    """The Wingman command, e.g. "OpenInventory"."""
    action: str
    """The game's action in its preferences file, e.g. "open_inventory_panel"."""
    hotkey: Optional[str] = None
    """Wingman's hotkey string, e.g. "ctrl+u". None: not bound to a key (the
    command is removed), or bound to a mouse button."""
    mouse_button: Optional[str] = None
    """"left", "right", "middle", "x1" or "x2" when the game binds a mouse
    button; the command is then left as it is."""


class Poe2KeyBindings(BaseModel):
    found: bool
    """Whether a preferences file was found (or the given path exists)."""
    path: Optional[str] = None
    mode: Optional[Poe2InputMode] = None
    bindings: list[Poe2KeyBinding] = Field(default_factory=list)
    imported_at: Optional[float] = None
    """When the last import rewrote the Wingmen (Unix seconds). None: never
    imported."""
    imported_mode: Optional[Poe2InputMode] = None
    """The game's input mode at the last import."""
    imported_count: Optional[int] = None
    """Comfort commands the last import changed (key set, removed or added),
    counted once even if both Wingmen have them."""


class Poe2RateLimitError(BaseModel):
    """The body of a 429 from /poe2: the trade site's limit blocks."""

    detail: str
    retry_after: int
    """Seconds until the trade site takes the next request (also in the
    Retry-After header)."""


class Poe2KeyBindingsImportRequest(BaseModel):
    path: Optional[str] = None
    """The game's poe2_production_Config.ini. None: Core looks in the usual places."""


class Poe2TradeWhisper(BaseModel):
    name: str
    message: str
    incoming: bool
    """True: someone wants to buy from the user."""
    at: float


class Poe2LiveHit(BaseModel):
    search_id: str
    search_name: str
    item: Poe2ItemView
    at: float


class Poe2HistoryEntry(BaseModel):
    """A search that ran, kept in poe2/history.json (latest first, 50)."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    at: float
    """Unix seconds of the last run. The same search run again right after
    keeps its entry and gets the new time."""
    league: str
    spec: Poe2SearchSpec
    summary: str
    """E.g. "Ring · +80 total maximum Life · ≤ 2 divine"."""
    total: int
    """Listings the trade site found on the last run."""


class Poe2View(BaseModel):
    """What the overlay shows, for the Wingman's prompt."""

    screen: str
    """The overlay's screen; "results" for the search results."""
    listing_ids: list[str] = Field(default_factory=list)
    """The listings in view on the results screen, top to bottom (6 at most count)."""


class Poe2PurchaseRequest(BaseModel):
    listing_id: str
    """A listing of a search's results or a bookmark."""


class Poe2Purchase(BaseModel):
    """An item the user says they bought, kept in poe2/purchases.json."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    at: float
    """Unix seconds."""
    item: Poe2ItemView
    price_amount: Optional[float] = None
    price_currency: Optional[str] = None
    search_summary: Optional[str] = None
    """The search it was found with; None for a bookmark or a live hit."""


class Poe2RegexRequest(BaseModel):
    """What the vendor search string should find (POST /poe2/regex)."""

    request: Optional[str] = None
    """Wanted things in English shorthand: "boots 30 ms fire res life",
    "rare ring ilvl 65", "2 sockets"; "all of" / "each" makes every stat
    required instead of any one."""
    from_build: bool = False
    """Add the key mods of the loaded build (of `slot`, else of every slot)."""
    slot: Optional[str] = None
    """A trade category ("armour.boots") or a slot word ("boots"): only items
    of that class."""


class Poe2RegexPart(BaseModel):
    label: str
    """What the fragment finds, e.g. "#% increased Movement Speed 30+"."""
    fragment: str
    """Its piece of the regex, e.g. "^\\+?[3-9]\\d.*vement speed$"."""


class Poe2Regex(BaseModel):
    """A search string for the game's vendor or stash search field."""

    regex: str
    length: int
    limit: int
    """The game's search field takes this many characters (250)."""
    parts: list[Poe2RegexPart]
    dropped: list[str] = Field(default_factory=list)
    """Wanted things left out: no wording of their own, or over the limit."""
    unrecognized: list[str] = Field(default_factory=list)
    """Words of the request the parser could not place."""


class Poe2VendorPageRequest(BaseModel):
    page: int
    """0-based."""


class Poe2VendorPage(BaseModel):
    """One page of the vendor view (immersive mode): the best few listings of
    the Wingman's current search."""

    query_id: str
    summary: str
    """The search in words."""
    page: int
    """0-based."""
    page_size: int
    total: int
    """Listings the trade site found (it hands out the first 100)."""
    has_next: bool
    """Another page can be shown."""
    items: list[Poe2ItemView]
