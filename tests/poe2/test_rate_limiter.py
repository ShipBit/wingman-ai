"""GGG's rate limits: wait instead of sending into a block, count what the server
counted, honour penalties and Retry-After, drop searches a newer one replaced."""

import asyncio

import pytest

from services.poe2.rate_limiter import RateLimiter, Rule, Superseded, parse_rules


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_parse_rules():
    assert parse_rules("5:10:60,15:60:300") == [Rule(5, 10), Rule(15, 60)]
    assert parse_rules("") == []
    assert parse_rules("x:y,3:4:5") == [Rule(3, 4)]


def test_waits_with_one_hit_of_headroom():
    clock = Clock()
    limiter = RateLimiter(clock)
    limiter.update("search", {"X-Rate-Limit-Rules": "Ip", "X-Rate-Limit-Ip": "2:10:60"})
    assert limiter.delay("search") == 0
    asyncio.run(limiter.wait_turn("search"))
    # One request in a 2-per-10 s window: the next one waits.
    assert limiter.delay("search") == pytest.approx(10.25)
    clock.now += 10.3
    assert limiter.delay("search") == 0


def test_counts_the_servers_state():
    limiter = RateLimiter(Clock())
    # The server already counted 7 of 8 searches in 10 s (other programs on this connection).
    limiter.update(
        "search",
        {
            "x-rate-limit-rules": "Ip",
            "x-rate-limit-ip": "8:10:60,15:60:300",
            "x-rate-limit-ip-state": "7:10:0,7:60:0",
        },
    )
    assert limiter.delay("search") > 5
    # A penalty from the server blocks for that long.
    limiter.update(
        "fetch",
        {"x-rate-limit-rules": "Ip", "x-rate-limit-ip": "10:4:60", "x-rate-limit-ip-state": "11:4:600"},
    )
    assert limiter.delay("fetch") > 590


def test_long_windows_do_not_fill_short_ones():
    # Found on Linux: 66 searches in the 6-hour window were counted as fresh hits in
    # every window, so the next search waited 300 s.
    limiter = RateLimiter(Clock())
    limiter.update(
        "search",
        {
            "x-rate-limit-rules": "Ip",
            "x-rate-limit-ip": "5:10:60,15:60:300,30:300:1800,100:21600:3600",
            "x-rate-limit-ip-state": "1:10:0,1:60:0,2:300:0,66:21600:0",
        },
    )
    assert limiter.delay("search") == 0


def test_retry_after_blocks():
    limiter = RateLimiter(Clock())
    limiter.update("whisper", {"Retry-After": "30"})
    assert limiter.delay("whisper") == pytest.approx(31)
    assert limiter.remaining_block("whisper") == pytest.approx(31)
    assert limiter.delay("search") == 0  # other policies go on


def test_policies_count_separately():
    limiter = RateLimiter(Clock())
    limiter.update("fetch", {"x-rate-limit-rules": "Ip", "x-rate-limit-ip": "2:10:60"})
    asyncio.run(limiter.wait_turn("fetch"))
    assert limiter.delay("fetch") > 0
    assert limiter.delay("search") == 0


def test_a_newer_search_replaces_a_waiting_one():
    limiter = RateLimiter()
    limiter.block("search", 30)
    told = []

    async def run():
        replaced = {"now": False}

        async def replace_soon():
            await asyncio.sleep(0.05)
            replaced["now"] = True

        asyncio.get_running_loop().create_task(replace_soon())
        await limiter.wait_turn("search", superseded=lambda: replaced["now"], on_wait=told.append)

    with pytest.raises(Superseded):
        asyncio.run(run())
    assert told and told[0] > 29  # the client was told how long it waits
    # Nothing was counted for it.
    limiter._blocked_until.clear()
    assert limiter.delay("search") == 0
