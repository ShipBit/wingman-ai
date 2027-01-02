"""The voice of the subscription, as it comes over the network (providers/wingman_subscription.py)."""

import asyncio
from types import SimpleNamespace

import numpy as np
import pytest

from providers.wingman_subscription import WingmanSubscription


@pytest.mark.parametrize("sizes", [[2048, 1, 2047, 2048], [1, 1, 1, 1, 4092], [2048, 2048], [2048, 1]])
def test_a_voice_that_arrives_in_odd_pieces_is_heard_to_its_end(monkeypatch, sizes):
    """The network cuts where it likes. A single byte is no sample yet, and no end either."""
    sound = (np.arange(sum(sizes) // 2 + 1) % 1000 + 1).astype(np.int16).tobytes()[: sum(sizes)]

    class Response:
        status_code, headers = 200, {}

        def raise_for_status(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def iter_content(self, chunk_size):
            at = 0
            for size in sizes:
                yield sound[at : at + size]
                at += size

    heard = bytearray()

    class Speakers:
        async def stream_with_effects(self, buffer_callback, **_):
            buffer = bytearray(2048)
            while filled := buffer_callback(buffer):
                heard.extend(buffer[:filled])

    monkeypatch.setattr("providers.wingman_subscription.backend_http.post", lambda **_: Response())
    subscription = WingmanSubscription.__new__(WingmanSubscription)
    subscription.settings, subscription.timeout = SimpleNamespace(base_url=""), 1
    monkeypatch.setattr(WingmanSubscription, "_get_headers", lambda _self: {})
    asyncio.run(subscription._stream_speech({}, None, Speakers(), "Computer", 24000, strip_riff_header=True))
    assert bytes(heard) == sound[: len(heard)] and len(sound) - len(heard) < 2
