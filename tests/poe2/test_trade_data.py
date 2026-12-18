"""The trade site's data: cached for 6 hours, an old copy when offline."""

import asyncio
import os
import time

import pytest

from services.poe2 import trade_data
from tests.poe2.conftest import FIXTURES


def fixture_bytes(name):
    with open(os.path.join(FIXTURES, f"{name}.json"), "rb") as f:
        return f.read()


def test_fetches_once_then_uses_the_cache(tmp_path):
    calls = []

    async def fetch(name):
        calls.append(name)
        return fixture_bytes(name)

    data = asyncio.run(trade_data.load(str(tmp_path), fetch))
    assert data.default_league.id == "Conquerors of Wraeclast"
    assert calls == list(trade_data.ENDPOINTS)
    asyncio.run(trade_data.load(str(tmp_path), fetch))
    assert len(calls) == len(trade_data.ENDPOINTS)  # fresh cache: no requests


def test_old_copy_when_offline_and_never_a_broken_answer(tmp_path):
    async def good(name):
        return fixture_bytes(name)

    asyncio.run(trade_data.load(str(tmp_path), good))
    old = time.time() - 7 * 3600
    for name in trade_data.ENDPOINTS:
        os.utime(tmp_path / f"{name}.json", (old, old))

    async def broken(name):
        return b"<html>Cloudflare</html>"

    data = asyncio.run(trade_data.load(str(tmp_path), broken))
    assert len(data.stats) > 5000
    assert (tmp_path / "stats.json").read_bytes().startswith(b"{")


def test_nothing_cached_and_offline(tmp_path):
    async def offline(name):
        raise ConnectionError("offline")

    with pytest.raises(ConnectionError):
        asyncio.run(trade_data.load(str(tmp_path), offline))
