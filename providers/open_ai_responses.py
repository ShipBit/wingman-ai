"""OpenAI's Responses API behind the shape of Chat Completions.

Several OpenAI models take no tools in Chat Completions, so a wingman could
neither run commands nor use skills with them. Only those models come here
(``needs_responses_api``), and only at OpenAI itself. The rest of Core keeps
speaking Chat Completions: the history is translated with every request and the
answer is translated back.

https://developers.openai.com/api/docs/guides/migrate-to-responses
"""

import re
from collections import OrderedDict
from collections.abc import Mapping
from urllib.parse import urlparse

from openai import OpenAI
from openai.types import CompletionUsage
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionMessage,
    ChatCompletionMessageToolCall,
)
from openai.types.chat.chat_completion import Choice
from openai.types.chat.chat_completion_message_tool_call import Function
from openai.types.completion_usage import CompletionTokensDetails, PromptTokensDetails
from openai.types.responses import Response

from services.context_budget import ContextOverflowError, is_context_overflow
from services.printr import Printr

printr = Printr()

_GPT_VERSION = re.compile(r"gpt-(\d+)(?=[.-]|$)")

_TOOLS_IN_CHAT_COMPLETIONS = ("gpt-6-sol", "gpt-6-luna")
"""The only models since GPT-6 that take tools in Chat Completions, with
``reasoning_effort: none``:
https://developers.openai.com/api/docs/guides/latest-model/gpt-6-astra"""

_MAX_REMEMBERED = 100
"""How many answers with tool calls keep their reasoning, per wingman."""


def needs_responses_api(model: str | None) -> bool:
    """Whether OpenAI offers this model with tools in the Responses API only.
    A model newer than the ones we know counts as one of them."""
    version = _GPT_VERSION.match(model or "")
    if not version:
        return False
    if int(version[1]) >= 6:
        return not model.startswith(_TOOLS_IN_CHAT_COMPLETIONS)
    # Not in Chat Completions at all, with or without tools.
    return "-pro" in model or "-codex" in model


def is_openai_server(base_url) -> bool:
    """OpenAI itself, regions like ``eu.api.openai.com`` included. Whatever
    else speaks OpenAI's language may know Chat Completions only."""
    host = urlparse(str(base_url)).hostname or ""
    return host == "api.openai.com" or host.endswith(".api.openai.com")


def _lowest_effort(model: str) -> dict:
    """The least thinking a model allows: the user waits for a spoken answer."""
    if "-pro" in model:
        return {}  # Starts at "medium", and every model has its own default.
    return {"effort": "none" if model.startswith("gpt-6.1-terra") else "low"}


class OpenAiResponses:
    """One per wingman: it remembers what the model thought before a tool call."""

    def __init__(self):
        # OpenAI wants the reasoning behind a tool call back with the result of
        # the tool. It is encrypted and means nothing to anybody else, so it
        # stays out of the history, which may go to another provider next. The
        # whole output is kept, by the id of its first call: the order counts.
        self._outputs: OrderedDict[str, list[dict]] = OrderedDict()

    def create(
        self,
        client: OpenAI,
        *,
        messages: list,
        model: str,
        tools: list[dict] | None = None,
        tool_choice: str = "auto",
        **_chat_completions_only,
    ) -> ChatCompletion | None:
        """Stands in for ``client.chat.completions.create``. Never streams."""
        request = {
            "model": model,
            "input": self._to_input(messages),
            "store": False,
        }
        if reasoning := _lowest_effort(model):
            request["reasoning"] = reasoning
        if tools:
            request["tools"] = [_to_tool(tool) for tool in tools]
            request["tool_choice"] = tool_choice
        return self._to_completion(client.responses.create(**request))

    # ───────────────── Request ───────────────── #

    def _to_input(self, messages: list) -> list[dict]:
        items = []
        for message in messages:
            if not isinstance(message, Mapping):
                message = message.model_dump(exclude_none=True)
            role, content = message["role"], message.get("content")
            if role == "tool":
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": message["tool_call_id"],
                        "output": _to_content(content),
                    }
                )
            elif role == "assistant":
                items.extend(self._assistant_items(message))
            else:
                role = "developer" if role == "system" else role
                items.append({"role": role, "content": _to_content(content)})
        return items

    def _assistant_items(self, message: Mapping) -> list[dict]:
        calls = {
            call["id"]: {
                "type": "function_call",
                "call_id": call["id"],
                "name": call["function"]["name"],
                "arguments": call["function"]["arguments"],
            }
            for call in message.get("tool_calls") or []
        }
        output = self._outputs.get(next(iter(calls), None))
        if output:
            # The calls come from the history: Core corrects some of them.
            return [
                calls[item["call_id"]] if item["type"] == "function_call" else item
                for item in output
                if item["type"] != "function_call" or item["call_id"] in calls
            ]
        text = _text_of(message.get("content"))
        said = [{"role": "assistant", "content": text}] if text else []
        return said + list(calls.values())

    # ───────────────── Answer ───────────────── #

    def _to_completion(self, response: Response) -> ChatCompletion | None:
        if response.status == "failed":
            error = response.error
            message = error.message if error else "The model could not answer."
            if is_context_overflow(message):
                raise ContextOverflowError(message)
            printr.toast_error(f"OpenAI: {message}")
            return None

        texts, calls = [], []
        for item in response.output:
            if item.type == "message":
                texts.append(
                    "".join(
                        part.text if part.type == "output_text" else part.refusal
                        for part in item.content
                    )
                )
            elif item.type == "function_call":
                calls.append(
                    ChatCompletionMessageToolCall(
                        id=item.call_id,
                        type="function",
                        function=Function(name=item.name, arguments=item.arguments),
                    )
                )
        if calls:
            self._remember(calls[0].id, response)

        content = "\n".join(text for text in texts if text)
        choices = []  # The caller tells the user about an empty answer.
        if content or calls:
            choices.append(
                Choice(
                    index=0,
                    finish_reason=_finish_reason(response, bool(calls)),
                    message=ChatCompletionMessage(
                        role="assistant", content=content, tool_calls=calls or None
                    ),
                )
            )
        return ChatCompletion(
            id=response.id,
            object="chat.completion",
            created=int(response.created_at),
            model=response.model,
            choices=choices,
            usage=_to_usage(response),
        )

    def _remember(self, call_id: str, response: Response) -> None:
        self._outputs[call_id] = [item.to_dict() for item in response.output]
        while len(self._outputs) > _MAX_REMEMBERED:
            self._outputs.popitem(last=False)


def _to_tool(tool: dict) -> dict:
    # Without "strict" the Responses API tries strict mode, which rewrites the
    # schema and makes every optional parameter required.
    return {"strict": False, "parameters": None, **tool["function"], "type": "function"}


def _to_content(content) -> str | list:
    if not isinstance(content, list):
        return content or ""
    parts = []
    for part in content:
        if part["type"] == "text":
            part = {"type": "input_text", "text": part["text"]}
        elif part["type"] == "image_url":
            image = part["image_url"]
            part = {
                "type": "input_image",
                "image_url": image["url"],
                "detail": image.get("detail") or "auto",
            }
        parts.append(part)
    return parts


def _text_of(content) -> str:
    if not isinstance(content, list):
        return content or ""
    return "\n".join(part["text"] for part in content if part.get("type") == "text")


def _finish_reason(response: Response, has_calls: bool) -> str:
    if response.status == "incomplete":
        details = response.incomplete_details
        filtered = details is not None and details.reason == "content_filter"
        return "content_filter" if filtered else "length"
    return "tool_calls" if has_calls else "stop"


def _to_usage(response: Response) -> CompletionUsage | None:
    usage = response.usage
    if not usage:
        return None
    return CompletionUsage(
        prompt_tokens=usage.input_tokens,
        completion_tokens=usage.output_tokens,
        total_tokens=usage.total_tokens,
        prompt_tokens_details=PromptTokensDetails(
            cached_tokens=usage.input_tokens_details.cached_tokens
        ),
        completion_tokens_details=CompletionTokensDetails(
            reasoning_tokens=usage.output_tokens_details.reasoning_tokens
        ),
    )
