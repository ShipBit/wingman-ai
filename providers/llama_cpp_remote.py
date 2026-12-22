from typing import Optional

import httpx
from openai import APIConnectionError, APITimeoutError, OpenAI

from api.enums import LogType
from api.interface import LlamaCppSettings
from services.printr import Printr
from services.provider_errors import Outage

printr = Printr()

SUPPORT_OUT = (
    "Your support model server does not answer. Memory and summaries pause until it does. Please check its address in "
    "the settings."
)


class LlamaCppRemote:
    """Remote llama.cpp client using the OpenAI-compatible API that llama-server exposes."""

    def __init__(self, settings: LlamaCppSettings):
        self.settings = settings
        self._support_client: Optional[OpenAI] = None
        self._embed_client: Optional[OpenAI] = None
        self._support_outage = Outage()
        self._init_clients()

    def _init_clients(self):
        """Initialize OpenAI clients pointing at remote llama-server endpoints.

        A malformed host or port (e.g. a host that already carries a port) makes
        the OpenAI client raise. That must not take Core down at startup: the
        user could no longer open the UI to correct it. The broken client stays
        None and its calls fail with a clear message instead.
        """
        self._support_client = self._make_client(
            "support",
            self.settings.support_remote_host,
            self.settings.support_remote_port,
        )
        self._embed_client = self._make_client(
            "embedding",
            self.settings.embed_remote_host,
            self.settings.embed_remote_port,
        )

    @staticmethod
    def _make_client(role: str, host: str, port: int) -> Optional[OpenAI]:
        url = f"{host}:{port}/v1"
        try:
            return OpenAI(base_url=url, api_key="not-needed")
        except Exception as e:
            # An address the user typed in is a warning, not a bug in Core.
            printr.print(
                f"Invalid address for the remote {role} server ({url}): {e}. "
                "Enter the host without a port (e.g. http://127.0.0.1) and the port separately.",
                color=LogType.WARNING if isinstance(e, httpx.InvalidURL) else LogType.ERROR,
                server_only=True,
            )
            return None

    @staticmethod
    def detect_context_size(host: str, port: int) -> Optional[int]:
        """Query a llama.cpp server's ``/props`` endpoint for its context window.

        Returns the server's ``n_ctx`` so Wingman can size its budgets to the
        remote model (which may be far larger than the bundled 4B default).
        Returns None if the server is unreachable, isn't a llama.cpp server, or
        doesn't expose the field. ``host`` is expected to include the scheme
        (e.g. ``http://127.0.0.1``), matching the support_remote_host setting.
        """
        import json
        import urllib.request

        url = f"{host}:{port}".rstrip("/") + "/props"
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:  # noqa: S310
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None

        # llama.cpp reports n_ctx under default_generation_settings; some builds
        # also surface it top-level. Check both.
        for path in (("default_generation_settings", "n_ctx"), ("n_ctx",)):
            node = data
            for key in path:
                node = node.get(key) if isinstance(node, dict) else None
            if isinstance(node, int) and node > 0:
                return node
        return None

    def update_settings(self, new_settings: LlamaCppSettings):
        """Update settings and reinitialize clients if endpoints changed."""
        old = self.settings
        self.settings = new_settings

        if (
            old.support_remote_host != new_settings.support_remote_host
            or old.support_remote_port != new_settings.support_remote_port
            or old.embed_remote_host != new_settings.embed_remote_host
            or old.embed_remote_port != new_settings.embed_remote_port
        ):
            self._init_clients()

    def support(
        self,
        text: str,
        system_prompt: str = "",
        max_tokens: int = 512,
        temperature: float = 1.0,
        top_p: float = 1.0,
        top_k: int = 20,
        presence_penalty: float = 2.0,
        reasoning: bool | None = None,
    ) -> "SupportResult":
        """Process text via remote llama-server support model.

        ``reasoning`` overrides thinking for this call (None = global default).
        """
        from providers.llama_cpp_provider import (
            SupportResult,
            build_support_extra_body,
            extract_reasoning_content,
            resolve_enable_thinking,
        )

        if not system_prompt:
            from services.file import get_prompt

            system_prompt = get_prompt("support-default")
        if self._support_client is None:
            self._support_outage.failed(SUPPORT_OUT, needs_the_user=True)
            return SupportResult(text=None)
        try:
            response = self._support_client.chat.completions.create(
                model="local-model",
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": text},
                ],
                max_tokens=max_tokens,
                temperature=temperature,
                top_p=top_p,
                presence_penalty=presence_penalty,
                extra_body=build_support_extra_body(
                    top_k, resolve_enable_thinking(reasoning)
                ),
            )
            message = response.choices[0].message
            self._support_outage.worked()
            raw = message.content
            cleaned = self._deduplicate_lines(raw) if raw else None
            reasoning_content = extract_reasoning_content(message)

            prompt_tokens = 0
            completion_tokens = 0
            if response.usage:
                prompt_tokens = response.usage.prompt_tokens or 0
                completion_tokens = response.usage.completion_tokens or 0

            truncated = (
                response.choices[0].finish_reason == "length"
                if response.choices
                else False
            )

            return SupportResult(
                text=cleaned,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                truncated=truncated,
                reasoning_content=reasoning_content,
            )
        except Exception as e:
            from services.token_utils import count_tokens as _count

            input_tokens = _count(system_prompt) + _count(text) if text else 0
            printr.print(
                f"Remote support model call failed (~{input_tokens} input tokens): {e}",
                color=LogType.ERROR,
                server_only=True,
            )
            # A refused connection means the server is not running; a slow answer may be the text's fault.
            self._support_outage.failed(
                SUPPORT_OUT,
                needs_the_user=isinstance(e, APIConnectionError) and not isinstance(e, APITimeoutError),
            )
            return SupportResult(text=None)

    def embed(self, texts: list[str]) -> Optional[list[list[float]]]:
        """Generate embeddings via remote llama-server."""
        # Ensure all inputs are non-empty strings (guards against multimodal content lists)
        sanitized = [t if isinstance(t, str) and t.strip() else "" for t in texts]
        if not any(sanitized) or self._embed_client is None:
            return None

        try:
            response = self._embed_client.embeddings.create(
                model="local-model",
                input=sanitized,
            )
            return [item.embedding for item in response.data]
        except Exception as e:
            printr.print(
                f"Embedding failed: {e}",
                color=LogType.ERROR,
                server_only=True,
            )
            return None

    def is_ready(self) -> bool:
        """Non-blocking connectivity check. Logs warnings but doesn't block."""
        if self._support_client is None:
            return False
        try:
            # Quick health check on support endpoint
            self._support_client.models.list()
            return True
        except Exception:
            return False

    def embed_is_ready(self) -> bool:
        """The same check against the embedding server.

        Both run on their own host and port, so one can be up while the other
        is down. Answering for embeddings by asking the support server made the
        embed test report "not ready" whenever support was unreachable, however
        healthy the embedding server was.
        """
        if self._embed_client is None:
            return False
        try:
            self._embed_client.models.list()
            return True
        except Exception:
            return False

    @staticmethod
    def _deduplicate_lines(text: str) -> str:
        """Remove duplicate lines from model output to fix small-model repetition loops."""
        seen = set()
        result = []
        for line in text.split("\n"):
            normalized = line.strip().lower()
            if not normalized or normalized not in seen:
                seen.add(normalized)
                result.append(line)
        return "\n".join(result).strip()
