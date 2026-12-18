"""Search, fetch, whisper and the exchange against pathofexile.com/api/trade2.

Every call opens its own httpx client (skills/AGENTS.md: no async client kept on
self, the same code runs on several event loops). Every request waits for the
rate limiter first and feeds the response headers back into it. 4xx answers
are never retried in a loop; 429 blocks the policy for Retry-After.

The trade endpoints are not part of GGG's documented API (docs/poe2.md).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import quote, unquote

import httpx

from services.poe2.rate_limiter import RateLimiter

ORIGIN = "https://www.pathofexile.com"
REALM = "poe2"
TIMEOUT_SECONDS = 20.0
FETCH_CHUNK = 10
"""The fetch endpoint takes at most 10 ids."""
_PROFILE = re.compile(r"/account/view-profile/([^\"'/?#]+)")


def user_agent() -> str:
    from services.system_manager import LOCAL_VERSION

    return f"WingmanAI/{LOCAL_VERSION} (+https://www.wingman-ai.com)"


def league_path(league: str) -> str:
    return quote(league, safe="")


def web_url(league: str, query_id: str) -> str:
    return f"{ORIGIN}/trade2/search/{REALM}/{league_path(league)}/{query_id}"


def live_url(league: str, query_id: str) -> str:
    return f"wss://www.pathofexile.com/api/trade2/live/{REALM}/{league_path(league)}/{query_id}"


class TradeError(Exception):
    """The trade site said no. The message is fit for the user."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class RateLimited(TradeError):
    def __init__(self, seconds: float):
        super().__init__(
            f"Too many requests. The trade site allows the next one in {int(seconds + 0.999)} s.",
            429,
        )
        self.seconds = seconds


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.body)


class TradeClient:
    def __init__(
        self,
        limiter: RateLimiter,
        session_id: Callable[[], Optional[str]] = lambda: None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.limiter = limiter
        self._session_id = session_id
        self._transport = transport
        """Tests pass an httpx.MockTransport; None is the network."""

    # --- plumbing -----------------------------------------------------------------

    def _headers(self, session_id: Optional[str] = None) -> dict[str, str]:
        headers = {"User-Agent": user_agent(), "Accept": "application/json"}
        sid = session_id if session_id is not None else self._session_id()
        if sid:
            headers["Cookie"] = f"POESESSID={sid}"
        return headers

    async def request(
        self,
        method: str,
        path: str,
        policy: str,
        body: Any = None,
        superseded: Optional[Callable[[], bool]] = None,
        on_wait: Optional[Callable[[float], None]] = None,
        session_id: Optional[str] = None,
        follow_redirects: bool = True,
    ) -> Response:
        await self.limiter.wait_turn(policy, superseded=superseded, on_wait=on_wait)
        headers = self._headers(session_id)
        content = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            content = json.dumps(body).encode("utf-8")
        async with httpx.AsyncClient(
            base_url=ORIGIN,
            timeout=TIMEOUT_SECONDS,
            transport=self._transport,
            follow_redirects=follow_redirects,
        ) as client:
            try:
                r = await client.request(method, path, headers=headers, content=content)
            except httpx.HTTPError as error:
                raise TradeError(f"Could not reach the trade site: {error}") from error
        result = Response(status=r.status_code, headers=dict(r.headers), body=r.content)
        self.limiter.update(policy, result.headers)
        return result

    def _check(self, r: Response, policy: str) -> None:
        if r.status == 200:
            return
        if r.status == 429:
            try:
                wait = float(r.headers.get("retry-after", "60"))
            except ValueError:
                wait = 60.0
            self.limiter.block(policy, wait)
            raise RateLimited(wait)
        if r.status == 403 and ("cloudflare" in r.text.lower() or "cf-" in r.text.lower()):
            raise TradeError(
                "The trade site wants a browser check. Log in once in Wingman's PoE2 login window.",
                403,
            )
        try:
            message = r.json()["error"]["message"]
        except Exception:
            message = f"The trade site answered {r.status}: {r.text[:200]}"
        raise TradeError(message, r.status)

    # --- endpoints ----------------------------------------------------------------

    async def data(self, name: str) -> bytes:
        """/api/trade2/data/{stats,items,static,filters,leagues}."""
        r = await self.request("GET", f"/api/trade2/data/{name}", "data")
        self._check(r, "data")
        return r.body

    async def search(
        self,
        body: dict,
        league: str,
        superseded: Optional[Callable[[], bool]] = None,
        on_wait: Optional[Callable[[float], None]] = None,
    ) -> dict:
        """{"id": query id, "result": [listing ids], "total": n}."""
        r = await self.request(
            "POST",
            f"/api/trade2/search/{REALM}/{league_path(league)}",
            "search",
            body=body,
            superseded=superseded,
            on_wait=on_wait,
        )
        self._check(r, "search")
        return r.json()

    async def fetch(
        self,
        ids: list[str],
        query_id: Optional[str],
        superseded: Optional[Callable[[], bool]] = None,
    ) -> list[dict]:
        """Listings in chunks of 10, in the order asked for."""
        out: list[dict] = []
        for start in range(0, len(ids), FETCH_CHUNK):
            chunk = ids[start : start + FETCH_CHUNK]
            path = f"/api/trade2/fetch/{','.join(chunk)}?realm={REALM}"
            if query_id:
                path += f"&query={query_id}"
            r = await self.request("GET", path, "fetch", superseded=superseded)
            self._check(r, "fetch")
            out += [x for x in r.json().get("result", []) if x]
        return out

    async def whisper(self, token: str) -> None:
        """The site's own whisper or "travel to hideout" button. Needs a login."""
        r = await self.request("POST", "/api/trade2/whisper", "whisper", body={"token": token})
        if r.status != 200 and "continue" in r.text.lower():
            # The site asks to confirm (e.g. the seller is in another area).
            r = await self.request(
                "POST", "/api/trade2/whisper", "whisper", body={"token": token, "continue": True}
            )
        self._check(r, "whisper")

    async def exchange(self, league: str, have: str, want: str) -> dict:
        body = {
            "query": {"status": {"option": "online"}, "have": [have], "want": [want]},
            "sort": {"have": "asc"},
            "engine": "new",
        }
        r = await self.request(
            "POST", f"/api/trade2/exchange/{REALM}/{league_path(league)}", "exchange", body=body
        )
        self._check(r, "exchange")
        return r.json()

    async def account(self, session_id: str) -> Optional[str]:
        """The account name if the cookie belongs to a logged-in user, else None.
        (Guests get a POESESSID too: /my-account redirects them to /login.)"""
        r = await self.request(
            "GET", "/my-account", "account", session_id=session_id, follow_redirects=False
        )
        location = r.headers.get("location", "")
        if r.status in (301, 302, 303, 307, 308) or "/login" in location:
            return None
        if r.status != 200:
            raise TradeError(f"The trade site answered {r.status} to the login check.", r.status)
        m = _PROFILE.search(r.text)
        return unquote(m.group(1)) if m else ""
