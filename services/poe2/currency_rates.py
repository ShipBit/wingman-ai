"""Exchange rates from the trade site's currency exchange, in exalted orbs.

Used to put listings in different currencies on one scale for a price check.
Refreshed at most every 30 minutes per league.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from services.poe2.trade_client import TradeClient, TradeError

MAX_AGE_SECONDS = 1800


@dataclass
class Rates:
    exalted_per_divine: float
    per_exalted: dict[str, float] = field(default_factory=dict)
    """currency id -> value of one unit in exalted orbs."""
    at: float = field(default_factory=time.time)

    def to_exalted(self, amount: float, currency: str) -> Optional[float]:
        if currency == "exalted":
            return amount
        if currency == "divine":
            return amount * self.exalted_per_divine
        value = self.per_exalted.get(currency)
        return amount * value if value is not None else None


def median_rate(result: dict) -> Optional[float]:
    """Median exalted price of one unit over the best offers of an exchange answer."""
    prices: list[float] = []
    for entry in (result.get("result") or {}).values():
        for offer in ((entry or {}).get("listing") or {}).get("offers") or []:
            try:
                ex = float(offer["exchange"]["amount"])
                it = float(offer["item"]["amount"])
            except (KeyError, TypeError, ValueError):
                continue
            if it > 0:
                prices.append(ex / it)
    if not prices:
        return None
    prices.sort()
    # Skip the very cheapest (often bait) and take the median of the first ten.
    sample = prices[1 if len(prices) > 4 else 0 :][:10]
    return sample[len(sample) // 2]


class CurrencyRates:
    def __init__(self, client: TradeClient):
        self._client = client
        self._lock = threading.Lock()
        self._rates: dict[str, Rates] = {}

    def cached(self, league: str) -> Optional[Rates]:
        with self._lock:
            return self._rates.get(league)

    async def current(self, league: str) -> Rates:
        cached = self.cached(league)
        if cached and time.time() - cached.at < MAX_AGE_SECONDS:
            return cached
        divine = median_rate(await self._client.exchange(league, "exalted", "divine"))
        if divine is None:
            raise TradeError("No exchange rate for divine orbs right now.")
        rates = Rates(exalted_per_divine=divine, per_exalted={"divine": divine})
        try:
            chaos = median_rate(await self._client.exchange(league, "exalted", "chaos"))
            if chaos is not None:
                rates.per_exalted["chaos"] = chaos
        except TradeError:
            pass
        with self._lock:
            self._rates[league] = rates
        return rates
