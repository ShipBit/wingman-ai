"""The "Base URL" of the OpenAI conversation provider: a proxy or a server of
the user's own. It was read until the provider factory came (3.2.9) and then
ignored, so requests meant for a proxy went to OpenAI."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.enums import ConversationProvider
from services.provider_factory import ProviderFactory


def asked_server(base_url):
    secret_keeper = MagicMock()
    secret_keeper.retrieve = AsyncMock(return_value="sk-test")
    factory = ProviderFactory(
        config=SimpleNamespace(
            features=SimpleNamespace(conversation_provider=ConversationProvider.OPENAI),
            openai=SimpleNamespace(
                conversation_model="gpt-4.1-mini", organization=None, base_url=base_url
            ),
        ),
        settings=MagicMock(),
        secret_keeper=secret_keeper,
        shared_providers={},
        wingman_name="test",
    )
    llm = asyncio.run(factory.create_llm([]))
    return str(llm._openai.client.base_url).rstrip("/")


def test_requests_go_to_the_address_the_user_set():
    assert asked_server(" http://localhost:4000/v1 ") == "http://localhost:4000/v1"


@pytest.mark.parametrize("empty", [None, "", "  "])
def test_without_an_address_requests_go_to_openai(empty, monkeypatch):
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    assert asked_server(empty) == "https://api.openai.com/v1"
