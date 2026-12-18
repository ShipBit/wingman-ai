"""Live searches: one trade-site websocket per saved search with "live" on.

The sockets run on an event loop of their own, in its own thread, started with
the first live search (it then idles until Core ends). Other threads only hand work
over (`asyncio.run_coroutine_threadsafe`), never touch a socket themselves
(skills/README.md, Threads and event loops).

The socket sends {"new": [listing ids]} (or {"result": token}); the listings
are fetched through the rate limiter and handed to `on_hit` on this thread.
Live searches need a login; GGG allows a limited number per account.
"""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass
from typing import Callable, Optional

from api.interface import Poe2SavedSearch
from services.poe2.trade_client import ORIGIN, TradeClient, TradeError, live_url, user_agent

MAX_SOCKETS = 20
MAX_BACKOFF_SECONDS = 300.0


@dataclass
class _Live:
    search: Poe2SavedSearch
    task: Optional[asyncio.Task] = None
    query_id: Optional[str] = None


class LiveSearches:
    def __init__(
        self,
        client: TradeClient,
        request_body: Callable[[Poe2SavedSearch], dict],
        session_id: Callable[[], Optional[str]],
        on_hit: Callable[[Poe2SavedSearch, list[dict]], None],
        on_state: Callable[[str, Optional[str]], None],
        log: Callable[[str], None] = lambda _: None,
    ):
        self._client = client
        self._request_body = request_body
        self._session_id = session_id
        self._on_hit = on_hit
        self._on_state = on_state
        """(search id, "connecting" | "live" | an error | None when off)."""
        self._log = log
        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._live: dict[str, _Live] = {}
        """Only touched on the live loop."""

    # --- called from any thread --------------------------------------------------

    def sync(self, saved: list[Poe2SavedSearch]) -> None:
        """Brings the sockets in line with the saved searches."""
        wanted = [s.model_copy(deep=True) for s in saved if s.live][:MAX_SOCKETS]
        loop = self._ensure_loop() if wanted else self._current_loop()
        if loop is None:
            return
        asyncio.run_coroutine_threadsafe(self._sync(wanted), loop)

    def stop(self) -> None:
        loop = self._current_loop()
        if loop is not None:
            asyncio.run_coroutine_threadsafe(self._sync([]), loop)

    def _current_loop(self) -> Optional[asyncio.AbstractEventLoop]:
        with self._lock:
            return self._loop

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and not self._loop.is_closed():
                return self._loop
            loop = asyncio.new_event_loop()
            self._loop = loop
        threading.Thread(target=self._run_loop, args=(loop,), name="poe2-live", daemon=True).start()
        return loop

    def _run_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        try:
            loop.run_forever()
        finally:
            loop.close()

    # --- on the live loop ----------------------------------------------------------

    async def _sync(self, wanted: list[Poe2SavedSearch]) -> None:
        wanted_ids = {s.id for s in wanted}
        for search_id in [i for i in self._live if i not in wanted_ids]:
            live = self._live.pop(search_id)
            if live.task:
                live.task.cancel()
            self._on_state(search_id, None)
        for search in wanted:
            current = self._live.get(search.id)
            if (
                current
                and current.search.spec == search.spec
                and current.search.league == search.league
            ):
                current.search = search  # a new name: the socket stays open
                continue
            if current and current.task:
                current.task.cancel()
            live = _Live(search=search)
            live.task = asyncio.get_running_loop().create_task(self._keep_open(live))
            self._live[search.id] = live

    async def _keep_open(self, live: _Live) -> None:
        failures = 0
        while True:
            try:
                await self._connect(live)
                failures = 0
                message = "Disconnected, reconnecting…"
            except asyncio.CancelledError:
                raise
            except TradeError as error:
                failures += 1
                message = str(error)
                if error.status in (400, 401, 403, 404):
                    # A 4xx is not retried in a loop: the search or the login is wrong.
                    self._on_state(live.search.id, message)
                    return
            except Exception as error:
                failures += 1
                message = f"Live search failed: {error}"
            self._on_state(live.search.id, message)
            await asyncio.sleep(min(MAX_BACKOFF_SECONDS, 5 * 2**failures))

    async def _connect(self, live: _Live) -> None:
        from websockets.asyncio.client import connect  # pylint: disable=import-outside-toplevel

        session_id = self._session_id()
        if not session_id:
            raise TradeError("Live search needs you to log in.", 401)
        self._on_state(live.search.id, "connecting")
        if live.query_id is None:
            result = await self._client.search(self._request_body(live.search), live.search.league)
            live.query_id = result["id"]
        async with connect(
            live_url(live.search.league, live.query_id),
            origin=ORIGIN,
            user_agent_header=user_agent(),
            additional_headers={"Cookie": f"POESESSID={session_id}"},
        ) as socket:
            self._on_state(live.search.id, "live")
            self._log(f"Live: {live.search.name}")
            async for raw in socket:
                ids = parse_message(raw)
                if not ids:
                    continue
                try:
                    listings = await self._client.fetch(ids, live.query_id)
                except TradeError as error:
                    self._log(f"Could not load a live listing: {error}")
                    continue
                if listings:
                    self._on_hit(live.search, listings)


def parse_message(raw) -> list[str]:
    """{"new": [ids]} or {"result": token} -> what to fetch."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    ids = [i for i in data.get("new") or [] if isinstance(i, str)]
    if isinstance(data.get("result"), str):
        ids.append(data["result"])
    return ids
