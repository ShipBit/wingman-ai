"""Client-side rate limiting that follows the limits GGG announces.

Every trade response carries "X-Rate-Limit-Rules: Ip,Account" and per rule
"X-Rate-Limit-Ip: hits:period:penalty,..." plus "X-Rate-Limit-Ip-State:
hits:period:active_penalty,...". Requests wait instead of being sent into a
block; the state headers also count requests other programs sent on the same
connection. "Retry-After" blocks the policy for that long.

The limiter is used from Core's main loop (REST), from turn loops (skill
tools) and from the live-search thread, so its state sits behind a
threading.Lock that is never held across an await.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass
from typing import Callable, Mapping, Optional

HEADROOM_SECONDS = 0.25
SLEEP_SLICE_SECONDS = 0.5
"""A waiting search looks this often whether a newer one replaced it."""


class Superseded(Exception):
    """A newer search replaced this one while it waited; nothing was sent."""

    def __init__(self, message: str = "A newer search replaced this one."):
        super().__init__(message)


@dataclass(frozen=True)
class Rule:
    hits: int
    period: float


# Conservative until the server tells us better.
DEFAULTS: dict[str, list[Rule]] = {
    "search": [Rule(4, 10), Rule(12, 60), Rule(25, 300)],
    "fetch": [Rule(10, 4), Rule(14, 12), Rule(45, 300)],
    "whisper": [Rule(1, 2)],
    "exchange": [Rule(4, 10), Rule(12, 60)],
    "data": [Rule(8, 10)],
    "account": [Rule(2, 10)],
}


def parse_rules(header: str) -> list[Rule]:
    """"5:10:60,15:60:300" -> [Rule(5, 10), Rule(15, 60)]."""
    rules = []
    for part in (header or "").split(","):
        numbers = []
        for n in part.split(":"):
            try:
                numbers.append(int(n.strip()))
            except ValueError:
                pass
        if len(numbers) >= 2:
            rules.append(Rule(numbers[0], float(numbers[1])))
    return rules


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._rules: dict[str, list[Rule]] = {k: list(v) for k, v in DEFAULTS.items()}
        self._history: dict[str, list[float]] = {}
        self._blocked_until: dict[str, float] = {}
        self._reported: dict[str, dict[float, list[float]]] = {}
        """Per policy and window length: hits the server counted beyond ours (other
        programs on this IP). Each count applies only to its own window: 66 hits in the
        6-hour window must not fill the 5-minute window."""

    # --- reading ------------------------------------------------------------------

    def delay(self, policy: str, now: Optional[float] = None) -> float:
        """Seconds before the next request of this kind may go out."""
        with self._lock:
            return self._delay(policy, self._clock() if now is None else now)

    def _delay(self, policy: str, now: float) -> float:
        wait = max(0.0, self._blocked_until.get(policy, 0.0) - now)
        past = self._history.get(policy, [])
        for rule in self._rules.get(policy, []):
            # Keep one hit of headroom per window.
            allowed = max(1, rule.hits - 1)
            extra = self._reported.get(policy, {}).get(rule.period, [])
            in_window = sorted(t for t in [*past, *extra] if now - t < rule.period)
            if len(in_window) >= allowed:
                oldest = in_window[len(in_window) - allowed]
                wait = max(wait, rule.period - (now - oldest) + HEADROOM_SECONDS)
        return wait

    def remaining_block(self, policy: str) -> float:
        with self._lock:
            return max(0.0, self._blocked_until.get(policy, 0.0) - self._clock())

    # --- waiting ------------------------------------------------------------------

    async def wait_turn(
        self,
        policy: str,
        superseded: Optional[Callable[[], bool]] = None,
        on_wait: Optional[Callable[[float], None]] = None,
    ) -> None:
        """Waits until a request may go out and counts it. Raises Superseded
        when `superseded()` turns true first, so nothing is sent for it."""
        told = False
        while True:
            if superseded and superseded():
                raise Superseded()
            with self._lock:
                now = self._clock()
                d = self._delay(policy, now)
                if d <= 0:
                    self._record(policy, now)
                    return
            if on_wait and not told and d > SLEEP_SLICE_SECONDS:
                told = True
                on_wait(d)
            await asyncio.sleep(min(d, SLEEP_SLICE_SECONDS))

    def _record(self, policy: str, now: float) -> None:
        history = self._history.setdefault(policy, [])
        history.append(now)
        longest = max((r.period for r in self._rules.get(policy, [])), default=600.0)
        self._history[policy] = [t for t in history if now - t < longest]

    # --- learning from the server -------------------------------------------------

    def update(self, policy: str, headers: Mapping[str, str]) -> None:
        """Applies a response's headers (any key case)."""
        h = {k.lower(): v for k, v in headers.items()}
        names = [n.strip().lower() for n in (h.get("x-rate-limit-rules") or "").split(",") if n.strip()]
        with self._lock:
            now = self._clock()
            merged: list[Rule] = []
            for name in names:
                merged += parse_rules(h.get(f"x-rate-limit-{name}", ""))
            if merged:
                self._rules[policy] = merged
            # What the server counted, including other programs on this
            # connection: count it as fresh hits, so we stop before it does.
            for name in names:
                state = h.get(f"x-rate-limit-{name}-state")
                if not state:
                    continue
                for part in state.split(","):
                    try:
                        hits, period, penalty = (float(x) for x in part.split(":")[:3])
                    except ValueError:
                        continue
                    if penalty > 0:
                        self._block(policy, now + penalty + 1)
                    local = sum(1 for t in self._history.get(policy, []) if now - t < period)
                    self._reported.setdefault(policy, {})[period] = [now] * max(0, int(hits - local))
            retry = h.get("retry-after")
            if retry:
                try:
                    self._block(policy, now + float(retry) + 1)
                except ValueError:
                    pass

    def block(self, policy: str, seconds: float) -> None:
        with self._lock:
            self._block(policy, self._clock() + seconds)

    def _block(self, policy: str, until: float) -> None:
        self._blocked_until[policy] = max(self._blocked_until.get(policy, 0.0), until)
