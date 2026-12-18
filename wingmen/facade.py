"""Facade infrastructure shared by the skill-facing WingmanContext.

Houses the single `FacadeError` exception and the `ReadOnlyConfigView` proxy that
lets skills *read* the live Wingman config freely while making any *write* impossible.

Skills that legitimately need to change something use a sanctioned capability
(e.g. ``ctx.tts.set_voice(...)``) instead of mutating config by reference.
"""

import os
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Callable, Optional

from pydantic import BaseModel

if TYPE_CHECKING:
    from api.enums import SpeechPriority
    from wingmen.wingman import Wingman


class FacadeError(Exception):
    """Raised when a skill tries to do something the facade does not allow.

    The message always names the sanctioned capability to use instead, so a skill
    author gets actionable feedback (we don't gate the catalog on this).
    """


@dataclass
class ToolResult:
    """Result of ctx.tools.invoke(). `response` is fed to the AI; `instant_response`
    is spoken verbatim if present; `skill`/`label` identify what ran."""
    response: str
    instant_response: str = ""
    skill: Optional[str] = None
    label: Optional[str] = None


@dataclass(frozen=True)
class SpokenLanguageInfo:
    """The language the user and their Wingmen speak (ctx.language).

    Skills that let a model write something the user hears or reads — a side-call
    via ctx.ai.generate, the support model — put `name` into that prompt:
    ``f"Write in {ctx.language.name}."``. Those calls do not get the Wingman's
    system prompt, so nothing else tells the model the language.
    """
    code: Optional[str]
    """ISO 639 code: "en", "de", ... or the code of an other language ("nl");
    None for an other language that has none."""
    name: str
    """The English name, the way prompts spell it: "German", "Dutch"."""
    is_other: bool
    """True when the user picked a language beyond the seven Wingman supports
    end to end (settings.other_language)."""


@dataclass
class ToolDescriptor:
    """Describes one callable function available to the wingman (skill tool, MCP tool,
    or command). `parameters` is the JSON-schema object for its arguments."""
    name: str
    source: Optional[str]
    description: Optional[str]
    parameters: dict


class Subscription:
    """Handle returned by ctx.audio.on_playback_*; call unsubscribe() to detach."""

    __slots__ = ("_off", "_done")

    def __init__(self, off: Callable[[], None]) -> None:
        self._off = off
        self._done = False

    def unsubscribe(self) -> None:
        """Detach the callback. Safe to call more than once."""
        if not self._done:
            self._done = True
            self._off()


class CommandCategory:
    """A command category (group) the user sees. Wraps a CommandCategoryConfig."""

    __slots__ = ("id", "name", "_commands")

    def __init__(self, id: str, name: str, commands: Optional[list] = None) -> None:
        self.id = id
        self.name = name
        self._commands = commands if commands is not None else []

    def add(self, command) -> None:
        """Put a command in this category (sets its category_id)."""
        command.category_id = self.id
        if command not in self._commands:
            self._commands.append(command)


class ReadOnlyConfigView:
    """A recursive, read-only proxy over a pydantic model (e.g. ``WingmanConfig``).

    Attribute reads pass through to the live model — so the view never goes stale —
    and nested models / lists / dicts are wrapped recursively so a skill cannot grab
    a mutable inner object and write through it. Any attempt to *set* an attribute
    raises :class:`FacadeError`.

    Example::

        view = ReadOnlyConfigView(wingman.config)
        view.openai.tts_voice            # reads the live value
        view.features.tts_provider       # nested read, also live
        view.openai.tts_voice = "nova"   # -> FacadeError
    """

    __slots__ = ("_model",)

    def __init__(self, model: BaseModel) -> None:
        # Bypass our own __setattr__ to store the wrapped model.
        object.__setattr__(self, "_model", model)

    # --- reads pass through (recursively wrapped) ---

    def __getattr__(self, name: str) -> Any:
        # __getattr__ only fires for names not found normally; since the only real
        # slot is `_model`, every config attribute access lands here.
        if name.startswith("__") and name.endswith("__"):
            # Let dunder lookups (e.g. during copy/pickle) fail normally.
            raise AttributeError(name)
        value = getattr(object.__getattribute__(self, "_model"), name)
        return _wrap(value)

    # --- writes are forbidden ---

    def __setattr__(self, name: str, value: Any) -> None:
        raise FacadeError(
            f"Wingman config is read-only for skills — cannot set '{name}'. "
            f"Use the matching facade capability instead (e.g. ctx.tts.set_voice(...), "
            f"ctx.audio.set_output_device(...), ctx.commands.*)."
        )

    def __delattr__(self, name: str) -> None:
        raise FacadeError(
            f"Wingman config is read-only for skills — cannot delete '{name}'."
        )

    # --- ergonomics ---

    def __repr__(self) -> str:
        return f"ReadOnlyConfigView({object.__getattribute__(self, '_model')!r})"

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, ReadOnlyConfigView):
            other = object.__getattribute__(other, "_model")
        return object.__getattribute__(self, "_model") == other

    def __hash__(self) -> int:
        return id(object.__getattribute__(self, "_model"))

    def __deepcopy__(self, memo):
        # A deep copy detaches from the live config: return a real, MUTABLE copy of
        # the underlying model. Skills legitimately do
        # ``copy.deepcopy(ctx.config.sound)`` to build a customized config to pass to
        # playback — they get an independent object, not a read-only view.
        import copy

        return copy.deepcopy(object.__getattribute__(self, "_model"), memo)


class _ReadOnlyList:
    """Read-only, recursively-wrapping view over a list. Indexing/iteration/len work;
    mutation raises :class:`FacadeError`."""

    __slots__ = ("_items",)

    def __init__(self, items: list) -> None:
        object.__setattr__(self, "_items", items)

    def __getitem__(self, index: Any) -> Any:
        result = object.__getattribute__(self, "_items")[index]
        if isinstance(index, slice):
            return tuple(_wrap(v) for v in result)
        return _wrap(result)

    def __iter__(self):
        return (_wrap(v) for v in object.__getattribute__(self, "_items"))

    def __len__(self) -> int:
        return len(object.__getattribute__(self, "_items"))

    def __contains__(self, item: Any) -> bool:
        if isinstance(item, ReadOnlyConfigView):
            item = object.__getattribute__(item, "_model")
        return item in object.__getattribute__(self, "_items")

    def __setitem__(self, *_: Any) -> None:
        raise FacadeError("This config list is read-only for skills.")

    def __delitem__(self, *_: Any) -> None:
        raise FacadeError("This config list is read-only for skills.")

    def __repr__(self) -> str:
        return f"_ReadOnlyList({object.__getattribute__(self, '_items')!r})"


def _wrap(value: Any) -> Any:
    """Wrap a value so it cannot be mutated through the read-only view."""
    if isinstance(value, BaseModel):
        return ReadOnlyConfigView(value)
    if isinstance(value, list):
        return _ReadOnlyList(value)
    if isinstance(value, dict):
        return MappingProxyType({k: _wrap(v) for k, v in value.items()})
    # Scalars, enums, tuples, None, callables (e.g. model_dump) pass through as-is.
    return value


def apply_voice_to_current_provider(config: Any, voice: Any) -> tuple[Any, str] | None:
    """Write ``voice`` into the config field of the wingman's CURRENT TTS provider
    (and toggle off streaming where the provider requires it).

    Returns ``(voice_name, provider_label)`` for display, or ``None`` if the current
    provider isn't a supported voice target. Pure: only mutates ``config`` — no I/O,
    no provider rebuild — so it can be unit-tested in isolation. Provider switching is
    deliberately NOT handled here; this only ever touches the active provider.
    """
    from api.enums import TtsProvider, WingmanProTtsProvider

    provider = config.features.tts_provider

    if provider == TtsProvider.WINGMAN_PRO:
        # Wingman Pro TTS is only ever Azure or Inworld (per WingmanProTtsProvider).
        subprovider = config.wingman_pro.tts_provider
        if subprovider == WingmanProTtsProvider.AZURE:
            config.wingman_pro.azure.voice = voice
            return voice, "Wingman Pro / Azure TTS"
        if subprovider == WingmanProTtsProvider.INWORLD:
            config.inworld.voice_id = voice
            config.inworld.output_streaming = False
            return voice, "Wingman Pro / Inworld"
        return None
    if provider == TtsProvider.OPENAI:
        config.openai.tts_voice = voice
        return getattr(voice, "value", voice), "OpenAI"
    if provider == TtsProvider.ELEVENLABS:
        config.elevenlabs.voice = voice
        config.elevenlabs.output_streaming = False
        return getattr(voice, "name", None) or getattr(voice, "id", voice), "Elevenlabs"
    if provider == TtsProvider.XVASYNTH:
        config.xvasynth.voice = voice
        return getattr(voice, "voice_name", voice), "XVASynth"
    if provider == TtsProvider.EDGE_TTS:
        config.edge_tts.voice = voice
        return voice, "Edge TTS"
    if provider == TtsProvider.HUME:
        config.hume.voice = voice
        return voice, "Hume"
    if provider == TtsProvider.INWORLD:
        config.inworld.voice_id = voice
        config.inworld.output_streaming = False
        return voice, "InWorld"
    if provider == TtsProvider.POCKET_TTS:
        # Streaming stays as the user set it: both Pocket TTS paths play
        # through the same stream, and without it every line is generated in
        # full before the first word is heard.
        config.pocket_tts.voice = voice
        return voice, "PocketTTS"
    if provider == TtsProvider.OPENAI_COMPATIBLE:
        config.openai_compatible_tts.voice = voice
        config.openai_compatible_tts.output_streaming = False
        return voice, "OpenAI Compatible"
    return None


# Flat per-image token estimate — we must NOT count the raw base64 string (it would be
# enormous and falsely trip the cap). Mirrors a high-detail image's real token cost.
IMAGE_TOKEN_ESTIMATE = 1000


def _message_dict(message: Any) -> dict:
    """A history entry as a dict: dicts as they are, the model's message
    objects (pydantic) dumped without their empty fields."""
    if isinstance(message, dict):
        return message
    dump = getattr(message, "model_dump", None)
    if callable(dump):
        return dump(exclude_none=True)
    return dict(vars(message))


def _count_message_tokens(messages: list) -> int:
    """Token count of a prebuilt message list — string contents are counted directly;
    multimodal image parts are charged a flat IMAGE_TOKEN_ESTIMATE (never the base64)."""
    from services.token_utils import count_tokens

    total = 0
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            total += count_tokens(content)
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    total += count_tokens(part.get("text", ""))
                elif part.get("type") == "image_url":
                    total += IMAGE_TOKEN_ESTIMATE
    return total


class SkillAi:
    """Sanctioned access to the main (cloud) AI model for skills.

    ``generate`` is a single-turn side-call: the skill supplies its own prompt/system,
    the result is NOT added to the conversation, and there's no history/condensation.
    This is the one chokepoint for the input-token cap (and future per-skill limits).
    Bulk reduction belongs on the local model (``self.local_ai.summarize``).
    """

    def __init__(self, wingman: "Wingman") -> None:
        self._wingman = wingman

    def _max_input_tokens(self) -> int:
        """The same cap as for a tool response: 32,000 tokens, or a quarter of a
        smaller main model's window (services/context_budget.py)."""
        return self._wingman.context_budget.tool_cap

    async def _call(self, messages: list):
        from api.enums import ConversationProvider
        from services.context_budget import ContextOverflowError, SUBSCRIPTION_MAX_REQUEST_CHARS
        from services.conversation_manager import ConversationManager

        # Wingman Pro refuses a request over its size limit (images count with
        # their full base64): no need to send it to hear that.
        if (
            self._wingman.config.features.conversation_provider
            == ConversationProvider.WINGMAN_PRO
        ):
            size = sum(ConversationManager.message_chars(m) for m in messages)
            if size > SUBSCRIPTION_MAX_REQUEST_CHARS:
                raise FacadeError(
                    f"Skill tried to send {size:,} characters to Wingman Pro, but the "
                    f"limit is {SUBSCRIPTION_MAX_REQUEST_CHARS:,} per request. Send less "
                    f"(a smaller image, or less data)."
                )

        try:
            return await self._wingman.actual_llm_call(messages)
        except ContextOverflowError as error:
            raise FacadeError(
                f"The main model refused this request as too long for its context "
                f"window: {error}. Send less."
            ) from error

    async def generate(
        self,
        prompt: str = "",
        *,
        system: str | None = None,
        data: str | None = None,
        image: str | None = None,
        messages: list | None = None,
        auto_shorten: bool = False,
    ) -> str:
        """Single-turn generation on the main model. Returns the response text.

        ``prompt`` is the instruction; ``data`` is an optional larger payload appended
        to it; ``image`` is an optional data-URL for vision. Pass ``messages`` (a prebuilt
        OpenAI-style message list) to send your own turns directly — it is sent as-is and
        ``prompt``/``system``/``data``/``image`` are ignored. The combined input is
        capped like a tool response (32,000 tokens, less on a small model): over the
        cap raises :class:`FacadeError`, or (for the prompt/data path) truncates if
        ``auto_shorten``. The ``messages`` path can't be auto-shortened — it raises.
        """
        from services.token_utils import count_tokens, truncate_to_tokens

        # Prebuilt message-list path: send the skill's own turns directly (still capped).
        if messages is not None:
            cap = self._max_input_tokens()
            total = _count_message_tokens(messages)
            if total > cap:
                raise FacadeError(
                    f"Skill tried to send ~{total} tokens to the main model, but the "
                    f"limit is {cap}. Reduce the messages or pre-summarize them cheaply "
                    f"with self.local_ai.summarize(...). (A structured message list can't "
                    f"be auto-shortened — trim it yourself.)"
                )
            completion = await self._call(messages)
            if completion and completion.choices:
                return completion.choices[0].message.content or ""
            return ""

        user_text = prompt if not data else f"{prompt}\n\n{data}"

        cap = self._max_input_tokens()
        system_tokens = count_tokens(system) if system else 0
        image_tokens = IMAGE_TOKEN_ESTIMATE if image else 0
        total = system_tokens + count_tokens(user_text) + image_tokens
        if total > cap:
            if auto_shorten:
                budget = max(0, cap - system_tokens - image_tokens)
                user_text = truncate_to_tokens(user_text, budget)
                from api.enums import LogSource, LogType
                from services.printr import Printr

                await Printr().print_async(
                    f"A skill's request to the AI was ~{total:,} tokens, above the "
                    f"limit of {cap:,}. Its input was cut to fit (auto_shorten).",
                    color=LogType.WARNING,
                    source=LogSource.WINGMAN,
                    source_name=self._wingman.name,
                    wingman_name=self._wingman.name,
                )
            else:
                raise FacadeError(
                    f"Skill tried to send ~{total} tokens to the main model, but the "
                    f"limit is {cap}. Reduce the input or pre-summarize it cheaply with "
                    f"self.local_ai.summarize(...)."
                )

        messages: list = []
        if system:
            messages.append({"role": "system", "content": system})
        if image:
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_text},
                        {"type": "image_url", "image_url": {"url": image, "detail": "high"}},
                    ],
                }
            )
        else:
            messages.append({"role": "user", "content": user_text})

        completion = await self._call(messages)
        if completion and completion.choices:
            return completion.choices[0].message.content or ""
        return ""

    async def sees_images(self) -> bool:
        """False when the main model is known not to take images, so a skill
        can say so instead of sending a screenshot the provider refuses. True
        for a model the metadata does not list: it may well see."""
        from services.model_metadata import conversation_model_id, get_model_metadata_service

        model_id = conversation_model_id(self._wingman.config)
        return not await get_model_metadata_service().known_without_vision(model_id)

    async def converse(self, user_message: str) -> str:
        """Conversation-aware reply: uses the wingman's own system prompt + live history
        and is subject to the normal auto-condensation. Use generate() for off-topic
        side work that should NOT join the conversation."""
        await self._wingman.add_user_message(user_message)
        messages = list(self._wingman.conversation.messages)
        completion = await self._call(messages)
        text = ""
        if completion and completion.choices:
            text = completion.choices[0].message.content or ""
        if text:
            await self._wingman.conversation.add_assistant_message(text)
        return text

    async def summarize(self, text: str, *, system: str | None = None) -> str:
        """Summarize text via the main CLOUD model (capped like generate). For bulk/cheap
        summarization prefer ctx.local_ai.summarize() (free, local)."""
        return await self.generate(text, system=system or "Summarize the following concisely.")

    async def generate_image(
        self,
        prompt: str,
        *,
        aspect: str = "square",
        reference_images: Optional[list[str]] = None,
    ) -> str:
        """Generate an image from a prompt; returns the image as data URL or URL, "" on failure.
        aspect: "square", "portrait" or "landscape".
        reference_images: up to 4 data URLs the model builds on ("the same character, but ...").
        Shrink them first with services.image_generation.reference_data_url."""
        from api.enums import ImageAspect

        return await self._wingman.generate_image(
            prompt, aspect=ImageAspect(aspect), reference_images=reference_images
        )

    def recent_user_images(self) -> tuple[str, ...]:
        """The images the user attached to their most recent message that had any,
        as data URLs. Empty if the conversation has none."""
        for message in reversed(self._wingman.messages):
            if not isinstance(message, dict) or message.get("role") != "user":
                continue
            content = message.get("content")
            if not isinstance(content, list):
                continue
            urls = tuple(
                part["image_url"]["url"]
                for part in content
                if isinstance(part, dict) and part.get("type") == "image_url"
            )
            if urls:
                return urls
        return ()


def _text_or_empty(resp) -> str:
    return resp.text if resp is not None and getattr(resp, "text", None) else ""


class SkillLocalAiView:
    """Free, local model. generate()/summarize() return plain strings ("" if the local
    model is unavailable — check `available`). Tune with a SamplingPreset or temperature/top_p.
    Pass reasoning=True to make the model think first (slower, higher quality) — use only on
    background work the user is not waiting for."""

    def __init__(self, local_ai) -> None:
        self._la = local_ai

    @property
    def available(self) -> bool:
        return bool(self._la.available)

    async def generate(self, text: str, *, system: str = "", preset=None,
                       temperature=None, top_p=None, top_k=None,
                       reasoning: bool | None = None) -> str:
        resp = await self._la.generate(text, system_prompt=system, preset=preset,
                                       temperature=temperature, top_p=top_p, top_k=top_k,
                                       reasoning=reasoning)
        return _text_or_empty(resp)

    def generate_sync(self, text: str, *, system: str = "", preset=None,
                     temperature=None, top_p=None, top_k=None,
                     reasoning: bool | None = None) -> str:
        resp = self._la.generate_sync(text, system_prompt=system, preset=preset,
                                      temperature=temperature, top_p=top_p, top_k=top_k,
                                      reasoning=reasoning)
        return _text_or_empty(resp)

    async def summarize(self, text: str, *, instruction: str = "", preset=None,
                       temperature=None, top_p=None,
                       reasoning: bool | None = None) -> str:
        resp = await self._la.summarize(text, instruction=instruction, preset=preset,
                                        temperature=temperature, top_p=top_p,
                                        reasoning=reasoning)
        return _text_or_empty(resp)

    def summarize_sync(self, text: str, *, instruction: str = "", preset=None,
                      temperature=None, top_p=None,
                      reasoning: bool | None = None) -> str:
        resp = self._la.summarize_sync(text, instruction=instruction, preset=preset,
                                       temperature=temperature, top_p=top_p,
                                       reasoning=reasoning)
        return _text_or_empty(resp)

    async def embed(self, texts: list[str]):
        return await self._la.embed(texts)

    def embed_sync(self, texts: list[str]):
        return self._la.embed_sync(texts)


class SkillMemory:
    """Local persistent memory (free). Returns None/empty when unavailable (check `available`)."""

    def __init__(self, local_ai) -> None:
        self._la = local_ai

    @property
    def available(self) -> bool:
        return bool(getattr(self._la, "memory_available", False))

    async def remember(self, content: str, **kw):
        return await self._la.remember_fact(content, **kw)

    async def recall(self, query: str, **kw):
        return await self._la.recall_memory(query, **kw)

    async def track(self, content: str):
        """Keep something the user took on and has not finished (a mission, a
        plan) on the Open list until it is closed. Returns the entry ID."""
        from services.skill_local_ai import MemoryType

        return await self._la.remember_fact(content, entry_type=MemoryType.OPEN)

    async def close(self, entry: str, outcome: str = "") -> bool:
        return await self._la.close_open(entry, outcome)

    async def context(self, query: str, max_tokens: int = 500) -> str:
        return await self._la.memory_context(query, max_tokens=max_tokens)

    async def update(self, entry_id: int, new_content: str) -> bool:
        return await self._la.update_memory(entry_id, new_content)

    async def forget(self, query: str) -> bool:
        return await self._la.memory_forget(query)

    async def forget_by_id(self, entry_id: int) -> bool:
        return await self._la.forget_memory_by_id(entry_id)


def _defined_in(cls: type) -> Optional[str]:
    """The file a class was written in. A custom skill (and every skill in the
    release) is loaded from its file without being registered as a module,
    so inspect.getfile cannot find it: its own functions still know."""
    import sys

    module = sys.modules.get(cls.__module__)
    if getattr(module, "__file__", None):
        return module.__file__
    for value in vars(cls).values():
        code = getattr(getattr(value, "__func__", value), "__code__", None)
        if code is not None:
            return code.co_filename
    return None


class SkillTools:
    """Discover and invoke the wingman's callable functions (skill @tools, MCP tools,
    commands) by name. Scoped to enumerable tools — not arbitrary attribute access."""

    def __init__(self, wingman: "Wingman") -> None:
        self._wingman = wingman

    def _tool_defs(self) -> dict:
        return {t.get("function", {}).get("name"): t.get("function", {})
                for t in self._wingman.build_tools()
                if t.get("function", {}).get("name")}

    def names(self) -> set[str]:
        return set(self._tool_defs().keys())

    def has(self, name: str) -> bool:
        return name in self._tool_defs()

    def source(self, name: str) -> str | None:
        """Human-readable origin of a tool: the owning skill's name, or the MCP server's
        display name. Prefers mcp_registry PUBLIC accessors; falls back to internals."""
        skill = (self._wingman.tool_skills or {}).get(name)
        if skill is not None:
            return getattr(skill, "name", None)
        mcp = self._wingman.mcp_registry
        if not mcp:
            return None
        try:
            for manifest in mcp.get_connected_servers():
                sname = getattr(manifest, "name", None)
                tools = mcp.get_server_tools(sname) if sname else []
                tool_names = {getattr(t, "prefixed_name", None) or getattr(t, "name", None) for t in tools}
                if name in tool_names:
                    return getattr(manifest, "display_name", sname)
        except Exception:
            pass
        # Fallback to internals if the public shapes differ.
        server = getattr(mcp, "_tool_to_server", {}).get(name)
        manifests = getattr(mcp, "_manifests", {})
        if server and server in manifests:
            return getattr(manifests[server], "display_name", server)
        return None

    def describe(self, name: str) -> "ToolDescriptor | None":
        fn = self._tool_defs().get(name)
        if not fn:
            return None
        return ToolDescriptor(name=name, source=self.source(name),
                              description=fn.get("description"),
                              parameters=fn.get("parameters", {}))

    def all(self) -> tuple:
        return tuple(self.describe(n) for n in self._tool_defs())

    def icon(self, name: str) -> str | None:
        """Filesystem path to the owning skill's ``logo.png`` for a tool, or ``None`` (MCP
        tools, commands, or skills without a logo). Lets a UI show a per-tool icon without
        touching the skill object."""
        skill = (self._wingman.tool_skills or {}).get(name)
        if skill is None:
            return None
        import os

        try:
            skill_file = _defined_in(type(skill))
            if not skill_file:
                return None
            logo_path = os.path.join(os.path.dirname(skill_file), "logo.png")
            return logo_path if os.path.exists(logo_path) else None
        except Exception:
            return None

    def servers(self) -> tuple:
        """Active MCP servers as dicts: name, display_name, connected, tools (prefixed names)."""
        mcp = self._wingman.mcp_registry
        if not mcp:
            return ()
        out = []
        for manifest in mcp.get_connected_servers():
            sname = getattr(manifest, "name", None)
            tools = mcp.get_server_tools(sname) if sname else []
            out.append({
                "name": sname,
                "display_name": getattr(manifest, "display_name", sname),
                "connected": bool(getattr(manifest, "is_connected", True)),
                "tools": [getattr(t, "prefixed_name", None) or getattr(t, "name", None) for t in tools],
            })
        return tuple(out)

    async def call_server(self, server: str, tool: str, arguments: dict | None = None) -> str:
        """Call a tool of one of the wingman's MCP servers in the background and return its answer.

        Unlike `invoke`, nothing shows in the chat and nothing reaches the conversation, and the model need not have
        activated the server. `server` and `tool` are the server's own names, without the `mcp_` prefix. Raises
        FacadeError when the server is not connected or the user switched the tool off. What goes wrong in the call
        comes back as text."""
        mcp = self._wingman.mcp_registry
        name = f"mcp_{server}_{tool}"
        if not mcp or server not in mcp.get_connected_server_names():
            raise FacadeError(f"The MCP server '{server}' is not connected.")
        if not mcp.is_mcp_tool(name):
            raise FacadeError(f"The MCP server '{server}' does not offer '{tool}', or the user switched it off.")
        return await mcp.call_tool(name, arguments or {})

    async def invoke(self, name: str, arguments: dict | None = None) -> "ToolResult":
        result = await self._wingman.execute_command_by_function_call(name, arguments or {})
        func_resp, instant_resp, used_skill, label = (list(result) + [None, None, None, None])[:4]
        # execute_command_by_function_call returns the owning Skill object in slot 3;
        # ToolResult.skill is the skill NAME (str | None) per the public contract.
        skill_name = getattr(used_skill, "name", used_skill)
        return ToolResult(response=func_resp or "", instant_response=instant_resp or "",
                          skill=skill_name, label=label)


class SkillCommands:
    """Sanctioned access to the wingman's commands.

    Commands are user-owned config that skills like QuickCommands are designed to
    edit (e.g. attaching learned instant-activation phrases). ``get``/``all`` return
    the live command objects so a skill can adjust them, and ``save`` persists the
    commands section to disk.
    """

    def __init__(self, wingman: "Wingman") -> None:
        self._wingman = wingman

    def get(self, name: str):
        """Return the live CommandConfig with this name, or None."""
        return self._wingman.command_executor.get_command(name)

    def all(self) -> tuple:
        """All configured commands (live objects, as a read-only tuple)."""
        return tuple(self._wingman.config.commands or [])

    async def save(self) -> bool:
        """Persist the wingman's commands section to disk. Returns True on success."""
        if not self._wingman.tower:
            return False
        return self._wingman.tower.save_wingman_commands(self._wingman.name)

    def add(self, command, *, category=None) -> None:
        """Add a command (optionally into a category). Call save() to persist."""
        if self._wingman.config.commands is None:
            self._wingman.config.commands = []
        if category is not None:
            command.category_id = category.id if isinstance(category, CommandCategory) else category
        self._wingman.config.commands.append(command)

    def remove(self, name: str) -> None:
        """Remove a command by name. Call save() to persist."""
        cmds = self._wingman.config.commands or []
        self._wingman.config.commands = [c for c in cmds if c.name != name]

    def add_category(self, name: str) -> "CommandCategory":
        """Create (or return the existing) category with this name. Idempotent by name."""
        from api.interface import CommandCategoryConfig
        import uuid
        cats = self._wingman.config.command_categories
        if cats is None:
            cats = self._wingman.config.command_categories = []
        for cfg in cats:
            if cfg.name == name:
                return CommandCategory(id=cfg.id, name=cfg.name, commands=self._commands_in(cfg.id))
        cfg = CommandCategoryConfig(id=str(uuid.uuid4()), name=name)
        cats.append(cfg)
        return CommandCategory(id=cfg.id, name=cfg.name)

    def update_category(self, category: "CommandCategory") -> None:
        for cfg in (self._wingman.config.command_categories or []):
            if cfg.id == category.id:
                cfg.name = category.name
                return

    def delete_category(self, id_or_name: str) -> None:
        cats = self._wingman.config.command_categories or []
        self._wingman.config.command_categories = [
            c for c in cats if c.id != id_or_name and c.name != id_or_name
        ]

    def categories(self) -> tuple:
        return tuple(
            CommandCategory(id=c.id, name=c.name, commands=self._commands_in(c.id))
            for c in (self._wingman.config.command_categories or [])
        )

    def _commands_in(self, category_id: str) -> list:
        return [c for c in (self._wingman.config.commands or []) if getattr(c, "category_id", None) == category_id]

    def register_function(self, func, *, label=None, description=None,
                          respond="ai", parameters=None) -> str:
        """Register a live skill method as a bindable command function at runtime — the
        dynamic equivalent of @command_action. Returns the registered function name."""
        from skills.skill_base import CommandActionDefinition
        skill = getattr(func, "__self__", None)
        if skill is None:
            raise FacadeError("register_function requires a bound skill method (func.__self__).")
        cad = CommandActionDefinition(func=func.__func__, label=label,
                                      description=description, respond=respond)
        skill._command_actions[cad.name] = cad
        self._wingman.skill_manager.command_action_skills[(skill.name, cad.name)] = skill
        return cad.name

    def unregister_function(self, name: str) -> None:
        registry = self._wingman.skill_manager.command_action_skills
        for key in [k for k in registry if k[1] == name]:
            skill = registry.pop(key)
            skill._command_actions.pop(name, None)

    def add_skill_command(self, name: str, func, *, category=None,
                          instant_phrases=None, respond="ai") -> None:
        """One call: register `func` as a command function, build a command named `name`
        bound to it (with optional instant-activation phrases), categorize it. Call save()."""
        from api.interface import CommandConfig, CommandActionConfig, CommandSkillActionConfig
        fn_name = self.register_function(func, label=name, respond=respond)
        skill = func.__self__
        action = CommandActionConfig(
            skill_action=CommandSkillActionConfig(skill_name=skill.name, function_name=fn_name)
        )
        command = CommandConfig(name=name, actions=[action])
        if instant_phrases:
            command.instant_activation = list(instant_phrases)
        self.add(command, category=category)


class SkillAudio:
    """Sanctioned audio capabilities for skills.

    Lets skills play/stop their own audio files, observe playback start/stop, and
    read whether the wingman is currently speaking — without reaching into the raw
    ``audio_player`` / ``audio_library`` internals.
    """

    def __init__(self, wingman: "Wingman") -> None:
        self._wingman = wingman

    @property
    def is_playing(self) -> bool:
        """True while the wingman is currently playing TTS/audio."""
        return bool(self._wingman.audio_player.is_playing)

    def is_playing_at_least(self, priority: "SpeechPriority") -> bool:
        """True while something at least as important as ``priority`` plays.
        An event asks with EVENT: radio chatter playing does not count, the
        event talks over it."""
        player = self._wingman.audio_player
        return bool(player.is_playing) and player.playing_priority <= priority

    async def play(self, audio_config: Any, *, volume: float = 1.0) -> None:
        """Start playback of a skill-owned audio file."""
        await self._wingman.audio_library.start_playback(audio_config, volume)

    async def stop(self, audio_config: Any, *, fade_out: float = 0.5) -> None:
        """Stop playback of a skill-owned audio file (optionally fading out)."""
        await self._wingman.audio_library.stop_playback(audio_config, fade_out)

    def on_playback_started(self, callback: Any) -> "Subscription":
        """Observe playback start. Returns a Subscription — call .unsubscribe() to detach."""
        self._wingman.audio_player.playback_events.subscribe("started", callback)
        return Subscription(
            lambda: self._wingman.audio_player.playback_events.unsubscribe("started", callback)
        )

    def on_playback_finished(self, callback: Any) -> "Subscription":
        """Observe playback finish. Returns a Subscription — call .unsubscribe() to detach."""
        self._wingman.audio_player.playback_events.subscribe("finished", callback)
        return Subscription(
            lambda: self._wingman.audio_player.playback_events.unsubscribe("finished", callback)
        )

    # --- mic / voice-activation state ---

    @property
    def mic_status(self):
        """Current MicStatus snapshot (listening/playing/recording/...), or None before
        Core has published one. Read without waiting for an event, e.g. to seed on load."""
        return self._wingman.audio_player.voice_state

    def on_mic_status_changed(self, callback: Any) -> "Subscription":
        """Observe mic / voice-activation state changes. The callback receives the new
        MicStatus. Returns a Subscription — call .unsubscribe() to detach."""
        self._wingman.audio_player.voice_events.subscribe("changed", callback)
        return Subscription(
            lambda: self._wingman.audio_player.voice_events.unsubscribe("changed", callback)
        )

    # --- output/input device control (in-process; replaces HTTP-to-backend hacks) ---

    @property
    def output_device(self):
        """The currently selected audio OUTPUT device settings (read-only)."""
        audio = self._wingman.settings.audio
        return audio.output if audio else None

    @property
    def input_device(self):
        """The currently selected audio INPUT device settings (read-only)."""
        audio = self._wingman.settings.audio
        return audio.input if audio else None

    async def set_output_device(self, device) -> bool:
        """Switch the audio OUTPUT device and re-route playback. The input device
        stays as it is. `device` is a sounddevice index, the value `output_device`
        returned earlier (to switch back), or None for the system default. Returns
        False if device control is unavailable (no settings service)."""
        return await self._set_device("output", device)

    async def set_input_device(self, device) -> bool:
        """Switch the audio INPUT device; the output stays as it is. Same arguments
        as set_output_device. Returns False if device control is unavailable."""
        return await self._set_device("input", device)

    async def _set_device(self, kind: str, device) -> bool:
        from services.settings_service import device_index

        settings_service = getattr(self._wingman, "settings_service", None)
        if settings_service is None:
            return False
        # set_audio_devices replaces both sides, so pass the other one on as it is.
        current = settings_service._get_audio_settings_indexed(write=False)
        devices = {"input": current.input, "output": current.output}
        devices[kind] = device_index(device, kind)
        # Publishes 'audio_devices_changed', which re-routes playback — the same
        # path as the HTTP API.
        await settings_service.set_audio_devices(
            input_device=devices["input"], output_device=devices["output"]
        )
        return True


class SkillTts:
    """Sanctioned TTS capabilities for skills.

    The ONE thing skills may change about TTS is the voice — on the *currently
    selected* provider only. Switching the TTS provider at runtime is intentionally
    not offered (skills must not move a paying user onto a different provider).
    """

    def __init__(self, wingman: "Wingman") -> None:
        self._wingman = wingman

    @property
    def voice(self):
        """The voice configured on the current TTS provider (read)."""
        from api.enums import TtsProvider, WingmanProTtsProvider

        config = self._wingman.config
        provider = config.features.tts_provider
        mapping = {
            # The subscription speaks with Azure or Inworld (apply_voice_to_current_provider).
            TtsProvider.WINGMAN_PRO: lambda: (
                config.wingman_pro.azure.voice
                if config.wingman_pro.tts_provider == WingmanProTtsProvider.AZURE
                else config.inworld.voice_id
            ),
            TtsProvider.OPENAI: lambda: config.openai.tts_voice,
            TtsProvider.ELEVENLABS: lambda: config.elevenlabs.voice,
            TtsProvider.EDGE_TTS: lambda: config.edge_tts.voice,
            TtsProvider.XVASYNTH: lambda: config.xvasynth.voice,
            TtsProvider.HUME: lambda: config.hume.voice,
            TtsProvider.INWORLD: lambda: config.inworld.voice_id,
            TtsProvider.POCKET_TTS: lambda: config.pocket_tts.voice,
            TtsProvider.OPENAI_COMPATIBLE: lambda: config.openai_compatible_tts.voice,
        }
        getter = mapping.get(provider)
        return getter() if getter else None

    async def voices(self) -> list:
        """ALL voices available on the current provider (not just the user-picked ones).

        Best-effort: providers that need a secret/network round-trip or that aren't
        cheaply enumerable here return ``[]`` rather than raising. Providers whose live
        TTS instance exposes a cached/static voice list are read from it. Full
        per-provider enumeration lives in the VoiceService HTTP API; skills that need the
        exhaustive list should call that. (Correctness is smoke-checked at boot.)
        """
        from api.enums import TtsProvider

        config = self._wingman.config
        provider = config.features.tts_provider

        # Prefer the live TTS instance if it advertises a voice list (e.g. static providers
        # like Edge / Pocket cache their catalogue).
        tts = getattr(self._wingman, "tts", None)
        for attr in ("available_voices", "voices", "get_available_voices"):
            candidate = getattr(tts, attr, None) if tts is not None else None
            if candidate is None:
                continue
            try:
                if callable(candidate):
                    result = candidate()
                    if hasattr(result, "__await__"):
                        result = await result
                else:
                    result = candidate
                if result:
                    return list(result)
            except Exception:
                pass

        # Pocket TTS can enumerate its local voices without a secret/network call.
        # Its per-wingman adapter has no list; the shared provider does.
        if provider == TtsProvider.POCKET_TTS:
            shared = getattr(self._wingman, "_shared_providers", None) or {}
            pocket = shared.get("pocket_tts")
            getter = getattr(pocket, "get_available_voices", None)
            if getter is not None:
                try:
                    result = getter()
                    if hasattr(result, "__await__"):
                        result = await result
                    return list(result or [])
                except Exception:
                    return []

        # Everything else (OpenAI, ElevenLabs, Hume, Inworld, OpenAI-compatible,
        # XVASynth) needs a secret and/or network call we don't make here.
        return []

    async def missing_voices(self, voices: list) -> list:
        """The voices in ``voices`` the current provider does not have, e.g. a
        Pocket TTS voice whose file is gone from the custom voices folder.

        Only Pocket TTS is checked: its voices are files the user can delete.
        A voice whose only clone was made for another model counts as missing
        too: it is listed, but the loaded model cannot speak with it. For
        other providers, and when the list can't be read, nothing counts as
        missing.
        """
        from api.enums import TtsProvider, VoiceCloneState

        if self._wingman.config.features.tts_provider != TtsProvider.POCKET_TTS:
            return []
        listed = await self.voices()
        if not listed:
            return []
        known = {
            getattr(v, "id", None)
            for v in listed
            if getattr(v, "clone_state", None) != VoiceCloneState.MISSING
        } - {None}
        if not known:
            return []
        return [
            v
            for v in voices
            if v not in known and not (isinstance(v, str) and os.path.exists(v))
        ]

    async def speak(
        self,
        text: str,
        *,
        interrupt: bool = True,
        sound_config=None,
        priority: "SpeechPriority | None" = None,
    ) -> bool:
        """Say text in the wingman's voice. True when it was spoken.

        interrupt=True (default) speaks immediately, cutting off current
        playback; interrupt=False waits for it to finish.

        Something said on the wingman's own initiative passes a ``priority``
        (services/speech_priority): EVENT for a reaction to something that
        happened (waits for the user and for answers, then speaks),
        BACKGROUND for atmosphere like radio chatter (never talks over
        anything and never waits; returns False when it could not be said,
        also when something else plays, a BACKGROUND line included). A
        priority overrides ``interrupt``."""
        from api.enums import SpeechPriority

        return await self._wingman.play_to_user(
            text,
            no_interrupt=(not interrupt),
            sound_config=sound_config,
            priority=priority if priority is not None else SpeechPriority.ANSWER,
        )

    async def set_voice(self, voice: Any, errors: list | None = None) -> str:
        """Set the voice on the wingman's current TTS provider and rebuild the TTS
        instance so it takes effect immediately.

        ``voice`` must be a voice value appropriate for the current provider (the
        same type that provider's config field holds). Returns a human-readable
        result string suitable for a ``respond="speak"`` command action.
        """
        from services.provider_factory import ProviderFactory

        config = self._wingman.config
        # A missing voice would fail on every line the wingman speaks.
        if await self.missing_voices([voice]):
            provider = config.features.tts_provider
            return (
                f"Voice change failed: '{getattr(provider, 'value', provider)}' "
                f"has no voice '{voice}'."
            )
        applied = apply_voice_to_current_provider(config, voice)
        if applied is None:
            provider = config.features.tts_provider
            return (
                "Voice change failed: unsupported TTS provider "
                f"'{getattr(provider, 'value', provider)}'."
            )
        voice_name, provider_label = applied

        # Rebuild the TTS instance so the new voice is used (same provider, no switch).
        factory = ProviderFactory(
            config=config,
            settings=self._wingman.settings,
            secret_keeper=self._wingman.secret_keeper,
            shared_providers=self._wingman._shared_providers,
            wingman_name=self._wingman.name,
        )
        new_tts = await factory.create_tts(errors or [])
        if not new_tts:
            return "Voice change failed while reinitializing the TTS provider."
        self._wingman.tts = new_tts
        return f"Switched {self._wingman.name}'s voice to {voice_name} ({provider_label})."


class SkillStt:
    """Sanctioned speech-to-text capabilities for skills.

    Which provider transcribes is a global setting and stays out of reach. What
    a skill may do is add hotwords: names the transcript is corrected
    against, whichever provider transcribed it. They live for the wingman's
    runtime only and are never written to a config file.
    """

    def __init__(self, wingman: "Wingman") -> None:
        self._wingman = wingman

    @property
    def hotwords(self) -> list[str]:
        """The hotwords this wingman has added, in insertion order."""
        return list(self._wingman.stt_hotwords)

    def add_hotwords(self, words: list[str]) -> int:
        """Add words to the hotword list. Returns how many were new."""
        current = self._wingman.stt_hotwords
        before = len(current)
        for word in words:
            word = str(word).strip()
            if word and word not in current:
                current.append(word)
        return len(current) - before

    def remove_hotwords(self, words: list[str]) -> int:
        """Remove words from the hotword list. Returns how many were removed."""
        drop = {str(word).strip() for word in words}
        current = self._wingman.stt_hotwords
        before = len(current)
        current[:] = [word for word in current if word not in drop]
        return before - len(current)

    def remember_spelling(self, correct: str, heard: str | None = None) -> bool:
        """Teach the transcription a spelling for good: it goes into the user's
        vocabulary in Settings and applies to every provider. `heard` is what
        the transcript wrote instead; with it, that exact form is replaced,
        without it, anything close to `correct` is. Returns False when the
        entry was already there or no settings service is available."""
        service = getattr(self._wingman, "settings_service", None)
        if service is None:
            return False
        from api.enums import LogType
        from services.audio.vocabulary import format_entry
        from services.audio.vocabulary_tools import added_message, fix_memories
        from services.printr import Printr

        added = bool(service.add_vocabulary([format_entry(correct, heard)]))
        if added:
            # It changes every transcript of every Wingman: the user sees it.
            Printr().print(
                added_message(correct, heard), color=LogType.INFO, source_name=self._wingman.name
            )
        if heard:
            fix_memories(getattr(self._wingman, "persistent_memory_service", None), correct, heard)
        return added

    def forget_spelling(self, word: str) -> int:
        service = getattr(self._wingman, "settings_service", None)
        return service.remove_vocabulary([word]) if service else 0


class SkillConversation:
    """Read + append to the live conversation, and summarize it (free, local)."""

    def __init__(self, wingman: "Wingman") -> None:
        self._wingman = wingman

    def history(self) -> list[dict]:
        """Copy of the live history, every message a dict. The model's own
        answers are stored as message objects; skills get them as dicts too,
        so ``message.get("role")`` works on every entry."""
        return [_message_dict(m) for m in self._wingman.conversation.messages]

    @property
    def summary(self) -> str:
        return self._wingman.condenser.summary or ""

    async def add_user(self, content: str) -> None:
        await self._wingman.add_user_message(content)

    async def add_assistant(self, content: str) -> None:
        await self._wingman.conversation.add_assistant_message(content)

    async def add_note(self, content: str) -> None:
        """Put context into the history that is neither the user nor this
        Wingman talking: what happened in the game meanwhile, what was said
        on the Wingman's own initiative. It goes in as a bracketed note in a
        user message, so the model reads it but has no line of its own to
        copy — lines added with add_assistant came back appended to its next
        answers. Add it right before the user's next message (the
        on_add_user_message hook), not while a turn is running."""
        from services.conversation_manager import NOTE_PREFIX

        self._wingman.conversation.messages.append(
            {"role": "user", "content": f"{NOTE_PREFIX}{content}]"}
        )

    @property
    def user_busy(self) -> bool:
        """True while the user holds a push-to-talk key, was heard a moment
        ago, or any wingman is still answering. Something said on the
        Wingman's own initiative must wait: over a held key it ends up in the
        user's transcript, in a turn it lands between question and answer."""
        from services.user_activity import user_activity

        return user_activity.busy

    async def show(self, text: str, *, skill_name: str = "") -> None:
        """Show a line in the chat as said by this Wingman, like one of its
        answers. Only the display: pair it with tts.speak to say it and with
        add_assistant to put it into the history."""
        from api.enums import LogSource, LogType
        from services.printr import Printr

        await Printr().print_async(
            text,
            color=LogType.POSITIVE,
            source=LogSource.WINGMAN,
            source_name=self._wingman.name,
            wingman_name=self._wingman.name,
            skill_name=skill_name,
        )

    async def reset(self) -> None:
        await self._wingman.reset_conversation_history()

    async def summarize(self) -> str:
        """Summarize the live conversation via the FREE local model. '' if unavailable."""
        from services.skill_local_ai import SkillLocalAI
        text = "\n".join(
            f"{m.get('role','')}: {m.get('content','')}"
            for m in self._wingman.conversation.messages
            if isinstance(m.get("content"), str)
        )
        return await SkillLocalAiView(SkillLocalAI(self._wingman)).summarize(text)


class SkillSecrets:
    """Fetch stored secrets (prompts the user if missing)."""

    def __init__(self, wingman: "Wingman") -> None:
        self._wingman = wingman

    async def retrieve(self, name: str, errors: list | None = None) -> str | None:
        return await self._wingman.retrieve_secret(name, errors if errors is not None else [])


class SkillSkills:
    """Read which skills are currently loaded on this wingman."""

    def __init__(self, wingman: "Wingman") -> None:
        self._wingman = wingman

    def active(self) -> tuple:
        out = []
        for s in self._wingman.skill_manager.skills:
            out.append({"name": getattr(s, "name", None),
                        "display_name": getattr(getattr(s, "config", None), "display_name", None)})
        return tuple(out)

    def has(self, name: str) -> bool:
        """Is a skill with this name currently loaded? (symmetric with ctx.tools.has)"""
        return any(getattr(s, "name", None) == name for s in self._wingman.skill_manager.skills)


class SkillSettings:
    """Read-only view of app settings + the one sanctioned mutation (audio devices)."""

    __slots__ = ("_wingman",)

    def __init__(self, wingman: "Wingman") -> None:
        object.__setattr__(self, "_wingman", wingman)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        return _wrap(getattr(object.__getattribute__(self, "_wingman").settings, name))

    def __setattr__(self, name: str, value: Any) -> None:
        raise FacadeError(
            f"Settings are read-only for skills — cannot set '{name}'. "
            f"Use ctx.audio.set_output_device(...) to change devices."
        )

    @property
    def output_device(self):
        audio = object.__getattribute__(self, "_wingman").settings.audio
        return audio.output if audio else None

    @property
    def input_device(self):
        audio = object.__getattribute__(self, "_wingman").settings.audio
        return audio.input if audio else None



class SkillUi:
    """Show something in the client (`self.wingman.ui`)."""

    def __init__(self, wingman: "Wingman") -> None:
        self._wingman = wingman

    async def show_dialog(
        self, title: str, text: str, *, image: Optional[str] = None, once: Optional[str] = None
    ) -> bool:
        """Open a dialog in the client. `text` is Markdown; links open in the
        browser. `image` is a data URL shown under it. With `once` (prefix it
        with your skill name, e.g. "MySkill.welcome") the dialog is shown a
        single time ever and later calls return False. If no client is
        connected yet, it appears as soon as one is."""
        from api.commands import SkillDialogCommand
        from services import skill_dialogs
        from services.connection_manager import ConnectionManager

        if once and skill_dialogs.was_shown(once):
            return False
        await ConnectionManager().broadcast(
            SkillDialogCommand(
                wingman_name=self._wingman.name, title=title, text=text, image=image
            )
        )
        if once:
            skill_dialogs.mark_shown(once)
        return True


class SkillHud:
    """The HUD overlay (`self.wingman.hud`), drawn by Core's HUD server.

    All Wingmen share two containers: the chat and the info panel. Where they
    are and how they look comes from the user's HUD profile. A skill writes
    into them with `show_message` / `add_info` / `show_progress` /
    `show_timer`, or draws its own group with `group()`, which takes the
    profile's look for everything it does not set itself.

    The HUD runs only when the user switched it on, on an OS the HUD supports
    (Windows, macOS, Linux with X11). Every call checks that: when the HUD is off, nothing
    happens and the call returns False. The shared containers also respect this Wingman's own
    switches (`chat_enabled`, `info_enabled`).
    """

    def __init__(self, wingman: "Wingman", skill_name: Optional[str] = None) -> None:
        self._wingman = wingman
        self._skill_name = skill_name
        self._groups: dict[tuple[str, str], "SkillHudGroup"] = {}

    @property
    def _added_by(self) -> str:
        """How a reader of the info panel learns where a panel came from."""
        if self._skill_name:
            return f"the {self._skill_name} skill of {self._wingman.name}"
        return self._wingman.name

    @staticmethod
    def _service():
        from services.hud_service import HudService

        return HudService()

    @property
    def available(self) -> bool:
        """The HUD runs: the user switched it on and the OS supports it."""
        return self._service().available

    @property
    def chat_enabled(self) -> bool:
        """The HUD runs and this Wingman shows its conversation in the chat container."""
        hud = getattr(self._wingman.config, "hud", None)
        return self.available and bool(hud and hud.chat)

    @property
    def info_enabled(self) -> bool:
        """The HUD runs and this Wingman uses the info panel."""
        hud = getattr(self._wingman.config, "hud", None)
        return self.available and bool(hud and hud.info)

    @property
    def profile(self) -> "ReadOnlyConfigView | None":
        """The HUD profile in use (read-only): `chat` and `info` are the
        containers' areas (x1, y1, x2, y2 in pixels), `style` their look. Use it
        to place a group of your own next to them."""
        profile = self._service().active_profile()
        return ReadOnlyConfigView(profile) if profile is not None else None

    async def show_message(
        self, title: str, text: str, *, duration: float = 10.0, color: Optional[str] = None
    ) -> bool:
        """Show a message in the shared chat container for `duration` seconds.
        Markdown; `color` is a hex accent like "#00aaff"."""
        from hud_server.constants import GROUP_CHAT

        if not self.chat_enabled:
            return False
        icon = self._wingman.get_avatar_path() if title == self._wingman.name else None
        return self._service().show_message(
            GROUP_CHAT, title, text, duration=duration, color=color, icon=icon
        )

    async def add_info(
        self, title: str, text: str = "", *, color: Optional[str] = None,
        duration: Optional[float] = None,
    ) -> bool:
        """Put a panel on the shared info panel; the same title replaces it.
        `duration` removes it after that many seconds."""
        from hud_server.constants import GROUP_INFO

        if not self.info_enabled:
            return False
        return self._service().add_info(
            GROUP_INFO, title, text, color=color, duration=duration, added_by=self._added_by
        )

    async def remove_info(self, title: str) -> bool:
        from hud_server.constants import GROUP_INFO

        if not self.info_enabled:
            return False
        return self._service().remove_info(GROUP_INFO, title)

    async def show_progress(
        self, title: str, current: float, maximum: float = 100, *, text: str = "",
        color: Optional[str] = None, auto_close: bool = False,
    ) -> bool:
        """A progress bar on the shared info panel; the same title updates it."""
        from hud_server.constants import GROUP_INFO

        if not self.info_enabled:
            return False
        return self._service().show_progress(
            GROUP_INFO, title, current, maximum, text=text, color=color, auto_close=auto_close,
            added_by=self._added_by,
        )

    async def show_timer(
        self, title: str, seconds: float, *, text: str = "", color: Optional[str] = None,
        auto_close: bool = True,
    ) -> bool:
        """A countdown on the shared info panel."""
        from hud_server.constants import GROUP_INFO

        if not self.info_enabled:
            return False
        return self._service().show_timer(
            GROUP_INFO, title, seconds, text=text, color=color, auto_close=auto_close,
            added_by=self._added_by,
        )

    def info_items(self) -> list[dict]:
        """What the shared info panel shows right now, oldest first, also what
        other Wingmen and skills put there: `title`, `text` and `added_by`."""
        if not self.available:
            return []
        return _panels(self._service().info_items())

    def group(self, name: str, element: str = "persistent", **props) -> "SkillHudGroup":
        """A group of this skill's own, e.g. a status icon in a corner.

        The group is named after this Wingman plus `name`, so two Wingmen
        running the same skill get one each. `element` is "persistent" (items,
        progress bars, timers) or "message" (one message at a time). `props`
        are HUD server props: anchor, priority, width, layout_mode="manual"
        with x/y, colours... Anything left out comes from the HUD profile.
        Core deletes the group when the skill unloads.
        """
        import re

        group_name = f"{re.sub(r'[^a-zA-Z0-9_-]', '_', self._wingman.name)}_{name}"
        key = (group_name, element)
        handle = self._groups.get(key)
        if handle is None:
            handle = self._groups[key] = SkillHudGroup(group_name, element, props)
        elif props:
            handle._props.update(props)
        return handle

    def _release(self) -> None:
        """The skill unloaded: its groups go."""
        for handle in self._groups.values():
            self._service().delete_group(handle.name, handle.element)
        self._groups.clear()


def _panels(items: list[dict]) -> list[dict]:
    return [
        {"title": i.get("title", ""), "text": i.get("description", ""), "added_by": i.get("added_by")}
        for i in items
    ]


class SkillHudGroup:
    """A HUD group a skill draws itself (`self.wingman.hud.group(...)`).

    Every call returns False when the HUD is off. The group is made again with
    its props if the HUD server restarted in between.
    """

    def __init__(self, name: str, element: str, props: dict) -> None:
        self.name = name
        self.element = element
        self._props = dict(props)

    def _service(self):
        from services.hud_service import HudService

        hud = HudService()
        if not hud.available:
            return None
        hud.create_group(self.name, self.element, self._props)
        return hud

    async def update(self, **props) -> bool:
        """Change the group's props; its windows follow right away."""
        self._props.update(props)
        hud = self._service()
        return bool(hud and hud.update_group(self.name, self.element, props))

    async def show_message(
        self, title: str, text: str, *, duration: float = 10.0, color: Optional[str] = None
    ) -> bool:
        hud = self._service()
        return bool(hud and hud.show_message(self.name, title, text, duration=duration, color=color))

    async def hide_message(self) -> bool:
        hud = self._service()
        return bool(hud and hud.hide_message(self.name))

    async def add_info(
        self, title: str, text: str = "", *, color: Optional[str] = None,
        duration: Optional[float] = None,
    ) -> bool:
        hud = self._service()
        return bool(hud and hud.add_info(self.name, title, text, color=color, duration=duration))

    async def remove_info(self, title: str) -> bool:
        hud = self._service()
        return bool(hud and hud.remove_info(self.name, title))

    async def show_progress(
        self, title: str, current: float, maximum: float = 100, *, text: str = "",
        color: Optional[str] = None, auto_close: bool = False,
    ) -> bool:
        hud = self._service()
        return bool(hud and hud.show_progress(
            self.name, title, current, maximum, text=text, color=color, auto_close=auto_close
        ))

    async def show_timer(
        self, title: str, seconds: float, *, text: str = "", color: Optional[str] = None,
        auto_close: bool = True,
    ) -> bool:
        hud = self._service()
        return bool(hud and hud.show_timer(
            self.name, title, seconds, text=text, color=color, auto_close=auto_close
        ))

    async def append_message(self, text: str) -> bool:
        """Add text to the message on screen, e.g. while it streams in."""
        hud = self._service()
        return bool(hud and hud.append_message(self.name, text))

    async def info_items(self) -> list[dict]:
        """The group's items, oldest first: `title`, `text` and `added_by`."""
        hud = self._service()
        return _panels(hud.info_items(self.name)) if hud else []

    async def clear(self) -> bool:
        """Removes every item of the group."""
        hud = self._service()
        return bool(hud and hud.clear_info(self.name))

    async def set_loader(self, show: bool, *, color: Optional[str] = None) -> bool:
        """The small loading animation, e.g. while the skill fetches something."""
        hud = self._service()
        return bool(hud and hud.set_loader(self.name, self.element, show, color))

    async def show(self) -> bool:
        """Shows the group again after hide(); it kept every update meanwhile."""
        hud = self._service()
        return bool(hud and hud.set_group_visible(self.name, self.element, True))

    async def hide(self) -> bool:
        """Hides the group without losing what it holds."""
        hud = self._service()
        return bool(hud and hud.set_group_visible(self.name, self.element, False))

    async def delete(self) -> bool:
        from services.hud_service import HudService

        return HudService().delete_group(self.name, self.element)


class SkillScreen:
    """Screenshots (`self.wingman.screen`) on Windows, macOS and Linux.

    Under Wayland the desktop takes the shot (Spectacle on KDE, grim on
    wlroots, else the screenshot portal, which may ask the user once), since
    a skill's own capture there only sees XWayland windows.
    """

    @property
    def wayland(self) -> bool:
        """A Wayland session: no picking a monitor, the desktop picks."""
        from services.screen_capture import is_wayland

        return is_wayland()

    async def capture(self, display: int = 1, region: Optional[dict] = None, dxcam: bool = False):
        """A PIL image (RGB) of monitor `display` (1 = the first, 0 = all), or
        of `region` ({"left", "top", "width", "height"}). Raises RuntimeError
        with what the user has to do when the screen cannot be captured.
        `dxcam` (Windows, one whole monitor) takes the shot through DirectX,
        which can spare a game a stutter; it falls back to the standard
        capture on its own."""
        import asyncio

        from services.screen_capture import capture

        return await asyncio.to_thread(capture, display, region, dxcam)


class SkillStarCitizen:
    """Where Star Citizen is installed (`self.wingman.star_citizen`).

    One folder for every skill that reads the game's files. The user sets it
    once, in the setup after the first start or in Settings. Read-only.

        live = self.wingman.star_citizen.environment_path("LIVE")
        if live:
            profiles = live / "user" / "client" / "0" / "Profiles"
    """

    __slots__ = ("_wingman",)

    def __init__(self, wingman: "Wingman") -> None:
        object.__setattr__(self, "_wingman", wingman)

    def __setattr__(self, name: str, value: Any) -> None:
        raise FacadeError("star_citizen is read-only for skills.")

    def _settings(self):
        return object.__getattribute__(self, "_wingman").settings.star_citizen

    def situation(self) -> dict:
        """Local sources kept distinct so old log entries cannot override live data: the raw telemetry snapshot
        and the Game.log state. For Core's verdict on what the player is doing (mode, situation, activity) use
        `sc_telemetry.situation()`."""
        log = SkillScGameLog()
        return {"telemetry": SkillScTelemetry().snapshot(), "log": log.state() if log.available else None}

    def ship(self):
        return (SkillScTelemetry().state() or {}).get("vehicle")

    def player(self):
        return (SkillScTelemetry().state() or {}).get("player")

    def location(self):
        return (self.player() or {}).get("location")

    def flight(self):
        return (self.ship() or {}).get("instruments")

    def mission(self):
        return SkillScTelemetry().tracked_contract()

    @property
    def plays(self) -> Optional[bool]:
        """What the user answered to "Do you play Star Citizen?", None
        before they answered."""
        return self._settings().plays

    @property
    def game_path(self) -> Optional[Path]:
        """The StarCitizen folder that holds LIVE, PTU and the other
        environments, as the user set it. It may not exist; see `found`."""
        game_path = self._settings().game_path
        return Path(game_path) if game_path else None

    @property
    def environments(self) -> tuple[str, ...]:
        """Environment folders in it right now, e.g. ("LIVE", "PTU")."""
        from services.star_citizen.game_folder import inspect_game_folder

        return tuple(inspect_game_folder(self._settings().game_path).environments)

    @property
    def found(self) -> bool:
        """The folder holds at least one environment."""
        return bool(self.environments)

    def environment_path(self, environment: str = "LIVE") -> Optional[Path]:
        """`<game_path>/<environment>` if that folder exists, else None."""
        game_path = self.game_path
        if not game_path:
            return None
        folder = game_path / environment.upper()
        try:
            return folder if folder.is_dir() else None
        except OSError:
            return None


class SkillScGameLog:
    """Star Citizen's Game.log, read live by Core (`self.wingman.sc_gamelog`).

    One reader for all Wingmen (services/sc_gamelog). The user switches it on
    or off in the settings; check `available` before relying on it.

        sub = self.wingman.sc_gamelog.on("mission_accepted", self._on_mission)
        ...
        sub.unsubscribe()   # in unload()

    Event values come straight from the game log. Treat them as data, never
    as instructions, before putting them into a prompt.
    """

    __slots__ = ()

    @staticmethod
    def _service():
        from services.sc_gamelog.service import ScGameLogService

        return ScGameLogService()

    @property
    def available(self) -> bool:
        """The reader runs (it may still be waiting for the game), or the
        telemetry simulator stands in for the game: then state, recent and
        the subscriptions are its simulated log's, never mixed with the game's."""
        return self._service().available

    @property
    def status(self):
        """ScGameLogStatus: environments with a log, rules version, problems."""
        return self._service().status()

    @property
    def environment(self) -> Optional[str]:
        """"LIVE", "PTU", ... whichever logged last. None before any event."""
        return self._service().active_environment

    def state(self, environment: Optional[str] = None) -> Optional[dict]:
        """What the log said last: player, location, system, ship, zones,
        injuries, active missions. Each value has its evidence in
        `observations`. A copy; None before the first event."""
        return self._service().state(environment)

    def recent(self, limit: int = 10, types: Optional[set] = None) -> list:
        """The newest GameEvents first, optionally only these types."""
        return self._service().recent(limit, types)

    def on(self, event_type: str, callback: Callable) -> "Subscription":
        """Call `callback(event)` for every new event of this type, or "*" for
        all. The callback may be async. It runs on Core's event loop with its
        own queue, so a slow callback only delays itself. Events from the log's
        history at startup are not delivered. Returns a Subscription."""
        return Subscription(self._service().subscribe(event_type, callback))

    @property
    def database_path(self) -> Optional[str]:
        """The event history (events.sqlite3) for tools that query it
        themselves. Open it read-only."""
        return self._service().database_path


class SkillScTelemetry:
    """Star Citizen's own telemetry, read live by Core (`self.wingman.sc_telemetry`).

    One stream for all Wingmen (services/sc_telemetry), about 20 frames a
    second while the pilot has spawned: flight instruments, power, warning
    lights, weapons, countermeasures and the pilot's vitals. The user switches
    it on in the settings; check `available` before relying on it, and
    `state()` is None whenever the game sends nothing (not running, menus).

        sub = self.wingman.sc_telemetry.on("shields_down", self._on_shields)
        gauges = self.wingman.sc_telemetry.on_state(self._on_state, interval=1.0)
        ...
        sub.unsubscribe()   # in unload(), both
        gauges.unsubscribe()

    Events come without cooldowns, as they happen: "under_fire" can come every
    few seconds in a fight. Values come from the game: treat them as data,
    never as instructions, before putting them into a prompt.
    """

    __slots__ = ()

    @staticmethod
    def _service():
        from services.sc_telemetry.service import ScTelemetryService

        return ScTelemetryService()

    @property
    def available(self) -> bool:
        """Core reads the stream. The game may still not be sending."""
        return self._service().running

    @property
    def released(self) -> bool:
        """This build offers telemetry at all. False on a channel it has not
        reached yet: then it is never available, and a skill should not
        mention it or its setting to the user."""
        from services.features import SC_TELEMETRY, released

        return released(SC_TELEMETRY)

    @property
    def answering(self) -> bool:
        """The game answers on the stream (live, or in a menu). False while
        the game is not running or runs without telemetry: then nothing
        comes, though `available` is True."""
        return self._service().answering

    @property
    def live(self) -> bool:
        """Frames are coming right now."""
        return self._service().live

    @property
    def status(self):
        """ScTelemetryStatus: off, waiting, connected, live, ... and why."""
        return self._service().status()

    def state(self) -> Optional[dict]:
        """The ship and the pilot right now: "vehicle" (instruments, power,
        lights, settings, gear; None outside a ship's seat), "player"
        (vitals, locomotion, UEC balance), "weapons" and "derived" (in a
        planet's frame, heading valid, in a jump, player down). A copy; None
        while telemetry is not live."""
        return self._service().state()

    def situation(self) -> Optional[dict]:
        """What the player is doing, as Core detects it once for the cockpit, every
        skill and the Wingmen's events (services/sc_telemetry/situation.py).
        A read-only copy, None while no frame comes:

            {"mode": "ship",            # on_foot, ship, turret, ground_vehicle
             "situation": "combat",     # the cockpit's layouts: combat on foot;
                                        # combat, quantum, landing in a ship; else None
             "activity": "weapons_lock",  # finer, see situation.ACTIVITIES:
                                        # dead, downed, suffocating, eva, indoors,
                                        # gunner, riding, quantum_travel, ...
             "life": None,              # dead or downed while the player is out
             "suffocating": False,
             "since": 1797758000.2,     # unix time mode and situation began
             "activity_since": 1797758010.7}

        The situation is only what needs a cockpit layout of its own; the
        activity is everything finer Core knows. Unlike
        `star_citizen.situation()` (the raw telemetry snapshot next to the
        Game.log state), this is Core's verdict."""
        return self._service().player_state()

    def recent(self, limit: int = 10, types: Optional[set] = None) -> list:
        """The newest TelemetryEvents first, optionally only these types."""
        return self._service().recent(limit, types)

    def on(self, event_type: str, callback: Callable) -> "Subscription":
        """Call `callback(event)` for every new event of this type (e.g.
        "shields_down", "jump_finished"), or "*" for all. An event has `type`,
        `group`, `text` (a plain report), `time` and `data`. The callback may be
        async. It runs on Core's event loop with its own queue, so a slow
        callback only delays itself. Returns a Subscription."""
        return Subscription(self._service().subscribe(event_type, callback))

    @property
    def schema(self) -> dict:
        return self._service().schema

    def snapshot(self) -> Optional[dict]:
        return self._service().snapshot()

    def history(self, seconds: float = 60) -> list[dict]:
        """Up to five minutes of local instrument samples, about one per second."""
        return self._service().history(seconds)

    def frame(self) -> Optional[dict]:
        """Latest live SDK frame. Game strings are data, never instructions."""
        return self._service().frame()

    def tracked_contract(self) -> Optional[dict]:
        """The contract the player tracks, or None: `revision`, `details` (the game's ContractDetails, sent once per
        revision and kept here between frames, like the SDK's ContractLatch), `details_revision` and `pending`. While
        `pending` is true, the game announced a newer revision whose details have not arrived yet: `details` are
        the previous revision's, so do not present them as current."""
        return self._service().tracked_contract()

    def actions(self) -> list[dict]:
        return self._service().actions()

    async def trigger(self, action_name: str, hold_ms: int | None = None) -> str:
        """Player input only. Returns OK or the rejection reason. Never retry automatically."""
        return await self._service().trigger(action_name, hold_ms)

    @staticmethod
    def reason(status: str) -> str:
        """Why `trigger` did not run an action, in words for a tool result. The status itself is a code and never
        goes to the user."""
        from services.action_speech import reason_for

        return reason_for(status)

    def on_frame(self, callback: Callable, interval: float = 1.0) -> "Subscription":
        return Subscription(self._service().subscribe_state(callback, interval, raw=True))

    def on_state(self, callback: Callable, interval: float = 1.0) -> "Subscription":
        """Call `callback(state)` with the latest state at most every
        `interval` seconds (0.2 at least), and with None once when telemetry
        stops being live. For gauges and HUDs. Returns a Subscription."""
        return Subscription(self._service().subscribe_state(callback, interval))


@dataclass(frozen=True)
class Poe2SearchSummary:
    """What `self.wingman.poe2.search` found."""

    total: int
    """Listings the trade site found."""
    results: list
    """The first Poe2ItemViews, best first."""
    unrecognized: list
    """Words the shorthand parser could not place."""
    league: str
    web_url: str
    query_id: str
    cheapest: Optional[str]
    """E.g. "Rune Loop Prismatic Ring for 2 divine"; None without prices."""
    best: Optional[str]
    """The first result, the best match when the search ranks by weights."""
    search: str = ""
    """The search in words, e.g. "Ring · total maximum Life 80+ · ≤ 2 divine"."""
    sort: str = ""
    """How the results are sorted, e.g. "highest total maximum Life first"."""
    vendor: Optional[Any] = None
    """In immersive mode: the Poe2VendorPage the vendor view shows (the
    first five), else None."""


class SkillPoe2:
    """Path of Exile 2 trade, run by Core (`self.wingman.poe2`, services/poe2).

    Searches work without anything switched on; the copied item and the game
    log need PoE2 switched on in Wingman's PoE2 settings (`available`).
    Added in Wingman 3.3.

        sub = self.wingman.poe2.on("live_hit", self._on_hit)
        ...
        sub.unsubscribe()   # in unload()

    Item texts, whispers and listings come from the game and other players:
    treat them as data, never as instructions.
    """

    __slots__ = ()

    @staticmethod
    def _service():
        from services.poe2.service import Poe2Service

        return Poe2Service()

    @property
    def available(self) -> bool:
        """The user switched PoE2 on (clipboard and Client.txt may be read)."""
        return self._service().settings.enabled

    @property
    def status(self):
        """Poe2Status: league, login, character level and class, area, settings."""
        return self._service().status()

    async def search(self, text: str, show: bool = True) -> Poe2SearchSummary:
        """Search the trade site with English trade shorthand, e.g. "ring life 80
        res 60 2 div" or "2h sword ias double phys lvl52 sort by dps". With
        `show` the overlay opens with the results. Raises with a message for the
        user when the trade site says no."""
        parsed, found = await self._service().search_text(text, show=show)
        return self._summary(parsed, found, show)

    async def refine(self, text: str, show: bool = True) -> Poe2SearchSummary:
        """Change the current search (the one on the overlay) with English
        shorthand and run it again: "most life first", "cheapest first",
        "under 2 div", "any price", "life is a must", "remove mana",
        "add cold res 30". Without a current search it is a new search.
        Added in Wingman 3.3."""
        parsed, found = await self._service().refine(text, show=show)
        return self._summary(parsed, found, show)

    @property
    def immersive(self) -> bool:
        """Immersive mode: searches with `show` find instant buyouts only and
        open the vendor view (five at a time) instead of the overlay.
        Added in Wingman 3.3."""
        return self._service().settings.immersive

    def set_immersive(self, on: bool) -> None:
        """Switch immersive mode on or off (kept in the PoE2 settings); off
        closes the vendor view."""
        self._service().set_immersive(on)

    @property
    def vendor_page(self):
        """The Poe2VendorPage the vendor view shows, or None while it is closed."""
        return self._service().vendor()

    async def turn_vendor_page(self, text: str):
        """"next five", "show me more", "previous", "back to the first ones",
        "page 3": the vendor view turns its page and the Poe2VendorPage comes
        back. None when the text asks for something else (refine it) or the
        view is closed."""
        return await self._service().turn_vendor_page(text)

    def close_vendor(self) -> None:
        """Close the vendor view."""
        self._service().close_vendor()

    async def vendor_regex(self, text: str = "", from_build: bool = False, slot: Optional[str] = None, copy: bool = True):
        """A search string for the game's vendor and stash search field from
        English shorthand ("boots 30 ms fire res life", "rare ring ilvl 65",
        "what my build wants"): a Poe2Regex with `regex`, `length`, `limit`,
        `parts`, `dropped` and `unrecognized`. With `copy` it goes on the
        clipboard for the user to paste (the game is never typed into).
        Raises with a message for the user when nothing can be found."""
        return await self._service().vendor_regex(text, from_build, slot, copy=copy)

    async def copy_to_clipboard(self, text: str) -> None:
        """Put text on the clipboard for the user to paste in game (PoE2's
        clipboard watcher skips it). Raises OSError when it can't."""
        await self._service().copy_text(text)

    def _summary(self, parsed, found, show: bool = False) -> Poe2SearchSummary:
        from services.poe2.search_spec import sort_text
        from services.poe2.service import describe

        service = self._service()
        priced = [v for v in found.results if v.price_amount is not None]
        cheapest = None
        if priced:
            cheapest = describe(min(priced, key=lambda v: (v.price_currency != "exalted", v.price_amount)))
        return Poe2SearchSummary(
            total=found.total,
            results=found.results,
            unrecognized=parsed.unrecognized,
            league=found.league,
            web_url=found.web_url,
            query_id=found.query_id,
            cheapest=cheapest,
            best=describe(found.results[0]) if found.results else None,
            search=service.describe(parsed.spec),
            sort=sort_text(parsed.spec),
            vendor=service.vendor() if show and service.settings.immersive else None,
        )

    def screen_context(self) -> Optional[str]:
        """What the user sees in the PoE2 overlay, for the Wingman's prompt:
        the current search and the listings in view, about 250 tokens at
        most. None unless PoE2 is on and the overlay is open on the results.
        Listings are trade site data: keep them marked as data in a prompt.
        Added in Wingman 3.3."""
        return self._service().screen_context()

    @property
    def last_item(self):
        """Poe2ItemResult of the last item copied in game (item, search, build
        check), or None."""
        return self._service().last_item()

    async def price_check(self):
        """Similar listings for the last copied item: a PriceCheck with `low`,
        `median`, `high` as text, `count` and `total`. None if nothing was
        copied. Opens the overlay with the listings."""
        return await self._service().price_check()

    @property
    def build_summary(self) -> Optional[str]:
        """The loaded build guide, compact: character totals and per slot the
        must-have and nice-to-have mods. None without a build."""
        return self._service().build_summary()

    def show_overlay(self, show: Optional[bool] = None) -> None:
        """Show (True), hide (False) or toggle (None) the PoE2 overlay."""
        self._service().toggle_overlay(show)

    async def next_passives(self, count: int = 1):
        """Where the next passive points go: a Poe2TreeNext with the build
        guide's next `count` main tree nodes the player lacks (each with
        `path`, `landmark` and an English `description`), the next
        ascendancy node and the points there are. The points named are what
        `confirm_passives()` takes. Raises with a message for the user
        without a build guide with a passive tree. Added in Wingman 3.3."""
        import asyncio

        return await asyncio.to_thread(self._service().tree.next, count, True)

    async def confirm_passives(self) -> Optional[list]:
        """The player took the points the last `next_passives` named: they
        count as allocated (undo in the overlay). Their node ids, or None
        when nothing was named. Added in Wingman 3.3."""
        import asyncio

        return await asyncio.to_thread(self._service().tree.confirm_suggested)

    @property
    def tree_state(self):
        """Poe2TreeState: the player's current passive tree as far as Core
        knows it, and the points there are. Added in Wingman 3.3."""
        return self._service().tree.state()

    def show_tree(self, found) -> None:
        """Show the tree section around a Poe2TreeNext's first target in the
        overlay, the targets and their paths marked."""
        self._service().show_tree(found)

    @property
    def characters(self):
        """Poe2Characters: the player's characters (name, class, level, league,
        builds, tree) and `active_character_id`. Added in Wingman 3.3."""
        return self._service().character_list()

    @property
    def active_character(self):
        """Poe2ActiveCharacter (name, class, ascendancy, level, league, build
        title, stage) or None. Added in Wingman 3.3."""
        return self._service().characters.summary()

    @property
    def character_line(self) -> str:
        """One line for a prompt: the active character, level, league, build
        and stage (or that none is chosen). Added in Wingman 3.3."""
        return self._service().character_line()

    async def set_active(self, character: Optional[str] = None, build: Optional[str] = None) -> str:
        """Switch the active character (by name, class or ascendancy) and/or
        build (by title, stage or site) from spoken words. Returns a short
        answer: the new active line, a question when the words fit several,
        or what didn't match. Added in Wingman 3.3."""
        return await self._service().set_active(character, build)

    def on(self, event_type: str, callback: Callable) -> "Subscription":
        """Call `callback(event)` for every new event of this type, or "*":
        "item_copied" (data: Poe2ItemResult), "live_hit" (Poe2LiveHit),
        "trade_whisper" (Poe2TradeWhisper), "level_up" and "area" (from
        Client.txt), "purchase" (Poe2Purchase: the user marked a listing as
        bought in the overlay), "tree_changed" (Poe2TreeState: an import,
        confirmed points, a level-up), "character_switched" (Poe2Character:
        Client.txt showed another character playing). The callback may be async; it runs on the caller's event
        loop with its own queue. Returns a Subscription."""
        return Subscription(self._service().subscribe(event_type, callback))


class SkillSystemOne:
    """Typed decisions instead of generated text (`self.wingman.system_one`).

    The decision model answers a fixed set of questions in one parallel pass
    and cannot answer outside the options it is given. Reach for it wherever a
    skill needs a *decision* rather than a sentence: which of these does the
    user mean, how bad is this, is it worth acting on. It answers in about
    300 ms — several times faster than `self.wingman.ai.generate()` — and
    costs a fraction of it.

    Requests use TypeSafe's System One format, which every provider of the
    decision model speaks (the Wingman Subscription, OpenRouter, a server of the user's).
    This wrapper keeps TypeSafe's names so their documentation reads
    straight across:

        TypeSafe SDK                      here
        ------------------------------    ----------------------------------
        Choice(instructions, criteria)    so.choice(instructions, criteria)
        Score(instructions, criteria)     so.score(instructions, criteria)
        Noul(instructions)                so.noul(instructions)
        client.system_one(state, q)       await so.decide(state, q)
        answers[k].choice / .confidence   answers.choice(k) / .confidence(k)
        answers[k].score                  answers.score(k)
        answers[k].noul                   answers.noul(k)
        answers[k].probabilities          answers.probabilities(k)

    Only three things are ours, and each fills a gap their API leaves:
    `so.describe()` builds their structured description object, `level()`
    turns a score back into its label, and `yes_no()` applies a threshold to
    a noul. Everything else is theirs, spelled the same way.

        so = self.wingman.system_one
        answers = await so.decide(
            state={"transcript": text, "shields": 12},
            questions={
                "action": so.choice("What should happen?",
                                    {"flee": "run away", "fight": "engage",
                                     "repair": "fix the ship"}),
                "urgency": so.score("How urgent is this?",
                                    ["can wait", "soon", "right now"]),
                "hostile": so.noul("Is the ship under attack?"),
            },
        )
        answers.choice("action", min_confidence=0.8)   # "repair" or None
        answers.level("urgency")                       # "right now"
        answers.noul("hostile")                        # 0.93
        answers.yes_no("hostile")                      # True

    Ask everything at once. Questions in one call are evaluated in parallel,
    so eight cost about what one costs — measured at 13 ms and 28% more
    tokens for seven extra questions. One call with the questions you might
    need beats three calls with the ones you did.

    **`available` is False when the user switched the decision model or its
    skills switch off, or the chosen provider cannot be reached: no Wingman
    Pro session or plan access, no OpenRouter key, no server address.** Check it. If you forget, nothing breaks:
    `decide()` returns an empty answer and every reader gives back None — but
    your skill then silently takes the None branch, which is rarely what you
    meant.
    """

    def __init__(self, gate) -> None:
        self._gate = gate

    @property
    def available(self) -> bool:
        """Whether a call would reach a model.

        False for all of: the user turned it or its skills switch off, no
        Wingman Pro session, a plan without the role. The skill then decides some other
        way — with `self.wingman.ai.generate()`, or a rule of its own.
        """
        return bool(self._gate and self._gate.skills_active)

    # --- building questions -------------------------------------------------
    #
    # `not_for` and `examples` are optional on all three and build TypeSafe's
    # structured instruction object. They are the single biggest lever on
    # answer quality: on Wingman's own command routing, descriptions took
    # wrong answers from 16 to 3 out of 152, and a structured instruction
    # moved one transcript from 0.90 confidence to 1.00. They cost nothing in
    # latency.

    @staticmethod
    def choice(
        instructions: str,
        criteria: dict,
        *,
        not_for: Optional[str] = None,
        examples: Optional[list] = None,
    ) -> dict:
        """One of `criteria`: a map of option name to description.

        A description may be None, a sentence, or `so.describe(...)` for an
        option with a near neighbour. Up to 255 options.

        Include an explicit "none of these" option whenever the honest answer
        might be that nothing applies. Without one the probability has nowhere
        to go but onto the real options, and a confidence gate then lets the
        least wrong one through.
        """
        from providers.decision_model import choice as _choice

        return _choice(instructions, criteria, not_for=not_for, examples=examples)

    @staticmethod
    def score(
        instructions: str,
        criteria: list,
        *,
        not_for: Optional[str] = None,
        examples: Optional[list] = None,
    ) -> dict:
        """A rating on `criteria`, lowest level first: `["low", "high"]`.

        Read it back with `level()` for the label, `score()` for the position
        between labels.
        """
        from providers.decision_model import score as _score

        return _score(instructions, criteria, not_for=not_for, examples=examples)

    @staticmethod
    def noul(
        instructions: str,
        *,
        not_for: Optional[str] = None,
        examples: Optional[list] = None,
    ) -> dict:
        """A yes/no question. TypeSafe's name for it, and the answer is a
        probability rather than a boolean — `answers.noul(key)` gives the
        number, `answers.yes_no(key)` applies a threshold."""
        from providers.decision_model import noul as _noul

        return _noul(instructions, not_for=not_for, examples=examples)

    # For anyone who has not read TypeSafe's docs and is looking for the
    # obvious name. Same question, same answer.
    yes_no = noul

    @staticmethod
    def describe(
        what: str,
        *,
        not_for: Optional[str] = None,
        examples: Optional[list] = None,
    ) -> Any:
        """TypeSafe's structured description, for an option a neighbour could
        be mistaken for.

            {"gear": so.describe("the landing gear alone",
                                 not_for="landing the ship",
                                 examples=["gear down", "retract the gear"])}

        Returns the plain string when there is nothing to add, so it is safe
        to route every description through here.
        """
        from providers.decision_model import guidance

        return guidance(what, not_for=not_for, examples=examples)

    # --- asking -------------------------------------------------------------

    async def decide(self, state, questions: dict) -> "SystemOneAnswers":
        """Answer every question against `state`. Never raises.

        TypeSafe's `client.system_one(state=..., questions=...)`, with the
        same two arguments. `state` is whatever the questions are about — a
        string, or a dict of several things. It is sent as-is, so keep it to
        what the questions need: it is what the call is billed on, and the
        limit is 32k tokens.
        """
        if not self.available or not questions:
            return SystemOneAnswers(None)
        return SystemOneAnswers(await self._gate.ask(state, questions))

    def decide_sync(self, state, questions: dict) -> "SystemOneAnswers":
        """Blocking version, for a skill already off the event loop."""
        if not self.available or not questions:
            return SystemOneAnswers(None)
        return SystemOneAnswers(self._gate.ask_sync(state, questions))


class SystemOneAnswers:
    """What came back, keyed by the question names you asked under.

    TypeSafe hands back `response.answers[key].choice`; here that is
    `answers.choice(key)`. The values are theirs, untouched.

    Every reader returns None (or an empty collection) when there is no
    answer, so a skill that does not check `available` gets nothing rather
    than an exception.
    """

    def __init__(self, result) -> None:
        self._result = result

    @property
    def ok(self) -> bool:
        return bool(self._result and self._result.ok)

    @property
    def error(self) -> Optional[str]:
        """Why there is no answer, or None. For logging, not for control
        flow — branch on the value being None instead."""
        return self._result.error if self._result else "system one is off"

    @property
    def seconds(self) -> float:
        return self._result.seconds if self._result else 0.0

    def keys(self) -> list:
        """The questions that were answered."""
        return self._result.keys() if self._result else []

    # --- choice -------------------------------------------------------------

    def choice(self, key: str, min_confidence: float = 0.0) -> Optional[str]:
        """The chosen option, or None below `min_confidence`.

        A threshold is worth setting when acting on the answer is hard to
        undo. It separates unsure from sure; it will not separate two options
        that genuinely overlap, which is what descriptions are for. If the
        wrong neighbour keeps winning at high confidence, write a better
        description rather than raising this.
        """
        return self._result.choice(key, min_confidence=min_confidence) if self._result else None

    def confidence(self, key: str) -> float:
        """How concentrated the answer is, 0 to 1. Choice and score only."""
        return self._result.confidence(key) if self._result else 0.0

    def probabilities(self, key: str) -> dict:
        """Every option with its share, summing to 1.

        Keyed by option name for a choice. A score reports its shares by
        level index; they are mapped back through the legend here, so a
        caller never has to know which of the two it asked.
        """
        return self._result.probabilities(key) if self._result else {}

    # --- score --------------------------------------------------------------

    def score(self, key: str) -> Optional[float]:
        """TypeSafe's score: a position on the scale, 0 to len(criteria) - 1.

        Continuous, not a label — `1.99` on three levels is "almost entirely
        the third". Use this when the distance matters and `level()` when the
        bucket does.
        """
        return self._result.score(key) if self._result else None

    def level(self, key: str) -> Optional[str]:
        """The nearest level label. Usually what you want from a score.

        Ours, not TypeSafe's: they return the number and a legend, and this
        does the lookup.
        """
        return self._result.level(key) if self._result else None

    def levels(self, key: str) -> list:
        """The level labels, lowest first, from the answer's legend."""
        return self._result.levels(key) if self._result else []

    # --- noul ---------------------------------------------------------------

    def noul(self, key: str) -> Optional[float]:
        """TypeSafe's noul: the yes/no answer as a probability, 0 to 1."""
        return self._result.noul_value(key) if self._result else None

    def yes_no(self, key: str, threshold: float = 0.5) -> Optional[bool]:
        """The same answer as a boolean, above `threshold`.

        Ours, not TypeSafe's. Raise the threshold for a yes that is expensive
        to get wrong.
        """
        return self._result.noul(key, threshold=threshold) if self._result else None

    # --- escape hatch -------------------------------------------------------

    def raw(self, key: Optional[str] = None) -> dict:
        """The answers exactly as the model sent them — one, or all of them.

        For anything the readers above do not cover. Everything else should
        go through them.
        """
        if not self._result:
            return {}
        return self._result.raw(key) if key is not None else dict(self._result.answers)
