import re
from typing import TYPE_CHECKING
from google import genai
from google.genai import types
from openai import APIStatusError, OpenAI
from api.enums import ConversationProvider
from providers.interfaces import LlmInterface, llm_provider
from services import error_reporting
from services.printr import Printr

if TYPE_CHECKING:
    from api.interface import WingmanConfig

printr = Printr()


class GoogleGenAI:
    def __init__(self, api_key: str):
        self._api_key = api_key
        self.openai_client = OpenAI(
            api_key=api_key,
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        )

    async def aclose(self):
        """Nothing to close: the genai client lives only inside
        get_available_models. Kept for callers."""

    def _handle_key_error(self):
        printr.toast_error(
            "The Gemini API key you provided is invalid. Please check the GUI settings or your 'secrets.yaml'"
        )

    def _handle_api_error(self, api_response):
        printr.toast_error(
            f"The OpenAI API sent the following error code {api_response.status_code} ({api_response.type})"
        )
        m = re.search(
            r"'message': (?P<quote>['\"])(?P<message>.+?)(?P=quote)",
            api_response.message,
        )
        if m is not None:
            message = m["message"].replace(". ", ".\n")
            printr.toast_error(message)
        elif api_response.message:
            printr.toast_error(api_response.message)
        else:
            printr.toast_error("The API did not provide further information.")

    def get_minimal_reasoning_by_model(self, model_name: str) -> dict:
        """Return minimal allowed OpenAI `reasoning_effort` for Gemini models.

        Gemini models support thinking controls that map to OpenAI's `reasoning_effort`.
        We always send the lowest allowed value to minimize latency.

                Rules (practical constraints from Gemini's OpenAI-compatible endpoint):
                - Gemini 2.5 Flash-family: supports `reasoning_effort="none"` (fastest).
                - Gemini 2.5 Pro-family: do not disable thinking; use the lowest supported value.
                - Gemini 3-family: does NOT accept `"minimal"` (e.g. gemini-3-flash-preview).
                    The lowest supported value is `"low"`.

                For non-Gemini models and unknown/legacy Gemini aliases, we omit the parameter
                to avoid sending unsupported values.
        """

        if not model_name:
            return {}

        normalized = model_name.lower()

        # Only apply to Gemini models; don't risk sending unknown params to other providers.
        if "gemini" not in normalized:
            return {}

        # Gemini 2.5 models
        if "2.5" in normalized:
            # Reasoning cannot be turned off for 2.5 Pro.
            if "pro" in normalized:
                return {"reasoning_effort": "low"}
            # Flash and other non-Pro 2.5 variants allow disabling thinking.
            return {"reasoning_effort": "none"}

        # Gemini 3 models
        if "-3-" in normalized:
            if "pro" in normalized:
                return {"reasoning_effort": "low"}
            return {"reasoning_effort": "minimal"}

        # Gemini 3.1 models
        if "3.1" in normalized:
            if "pro" in normalized:
                return {"reasoning_effort": "low"}
            return {"reasoning_effort": "minimal"}

        # Other Gemini aliases (e.g. gemini-flash-latest / gemini-pro-latest) may vary.
        # Don't send reasoning_effort unless we know it's supported.
        return {}

    def ask(
        self,
        messages: list[dict[str, str]],
        model: str,
        stream: bool = False,
        tools: list[dict[str, any]] = None,
        tool_choice: str = "auto",
    ):
        try:
            reasoning_params = self.get_minimal_reasoning_by_model(model)
            if not tools:
                completion = self.openai_client.chat.completions.create(
                    stream=stream,
                    messages=messages,
                    model=model,
                    **reasoning_params,
                )
            else:
                completion = self.openai_client.chat.completions.create(
                    stream=stream,
                    messages=messages,
                    model=model,
                    tools=tools,
                    tool_choice=tool_choice,
                    **reasoning_params,
                )
            return completion
        except APIStatusError as e:
            error_reporting.note_model(e, model)
            self._handle_api_error(e)
            return None
        except UnicodeEncodeError:
            self._handle_key_error()
            return None

    def get_available_models(self):
        """Only the model list needs the genai client; conversations go
        through the OpenAI-compatible endpoint. The client is made and closed
        here: one kept on every Google wingman was garbage collected when the
        Tower unloaded, and its __del__ left a pending aclose() task behind
        ("Task was destroyed but it is pending")."""
        client = genai.Client(
            api_key=self._api_key,
            http_options=types.HttpOptions(api_version="v1alpha"),
        )
        try:
            # Google lists some models without saying what they support. One of
            # them used to fail the whole list.
            return [
                model
                for model in client.models.list()
                if "generateContent" in (model.supported_actions or [])
            ]
        finally:
            client.close()


@llm_provider(ConversationProvider.GOOGLE)
class GoogleLlm(LlmInterface):
    def __init__(self, google_instance: "GoogleGenAI", config: "WingmanConfig"):
        self._google = google_instance
        self._config = config

    async def ask(self, messages, tools=None, tool_choice="auto"):
        return self._google.ask(
            messages=messages, tools=tools, tool_choice=tool_choice,
            model=self._config.google.conversation_model,
        )
