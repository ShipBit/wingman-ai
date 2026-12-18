"""Build imports Core fetches itself: Maxroll planners and Path of Building
codes from pobb.in or pastebin (docs/poe2.md, Build guides).

Only the link the user pasted is fetched, once per import, with Wingman's
honest User-Agent; every call opens its own httpx client (skills/AGENTS.md).
Mobalytics and Icy Veins sit behind Cloudflare: the client loads those in a
webview and posts them to POST /poe2/build instead.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Optional

import httpx

from services.poe2.build_sources import looks_like_pob_code
from services.poe2.trade_client import user_agent

TIMEOUT_SECONDS = 20.0
MAX_BYTES = 8 * 1024 * 1024
MAXROLL_PLANNER = "https://planners.maxroll.gg/profiles/poe2/{id}"

SUPPORTED = (
    "Paste a Maxroll build guide or planner link (maxroll.gg/poe2/...), a pobb.in or "
    "pastebin.com link, or a Path of Building code. Mobalytics and Icy Veins guides "
    "load through the build guide loader."
)

_MAXROLL_PLANNER = re.compile(r"maxroll\.gg/poe2/planner/([A-Za-z0-9]+)", re.I)
_MAXROLL_GUIDE = re.compile(r"maxroll\.gg/poe2/build-guides/[^\s\"'<>]+", re.I)
_MAXROLL_PROFILE = re.compile(r"data-poe2-profile=[\"']([A-Za-z0-9]+)")
_POBB = re.compile(r"pobb\.in/(?:u/[^/\s]+/)?([A-Za-z0-9_\-]{4,})", re.I)
_PASTEBIN = re.compile(r"pastebin\.com/(?:raw/)?([A-Za-z0-9]{4,})", re.I)


class UnsupportedSource(Exception):
    """Not a source Core can import. The message says which ones work."""


class FetchFailed(Exception):
    """The source answered with an error or nothing usable. The message is fit for the user."""


@dataclass(frozen=True)
class Source:
    kind: str
    """"maxroll", "maxroll_guide" or "pob"."""
    url: str
    """What the user pasted, a link we show later."""
    fetch: Optional[str] = None
    """The URL Core loads; None for a pasted code."""
    code: Optional[str] = None
    """A pasted Path of Building code."""


def classify(text: str) -> Source:
    s = (text or "").strip()
    if not s:
        raise UnsupportedSource(SUPPORTED)
    if m := _MAXROLL_PLANNER.search(s):
        return Source("maxroll", s, MAXROLL_PLANNER.format(id=m.group(1)))
    if _MAXROLL_GUIDE.search(s):
        url = s if s.lower().startswith("http") else "https://" + s
        return Source("maxroll_guide", s, url.split("#", 1)[0])
    if m := _POBB.search(s):
        return Source("pob", s, f"https://pobb.in/{m.group(1)}/raw")
    if m := _PASTEBIN.search(s):
        return Source("pob", s, f"https://pastebin.com/raw/{m.group(1)}")
    if looks_like_pob_code(s):
        return Source("pob", "", code=s)
    raise UnsupportedSource(f"This link or text can't be imported. {SUPPORTED}")


def pob_links(text: str) -> list[str]:
    """pobb.in and pastebin links in a page's text (Icy Veins guides)."""
    found = []
    for pattern, fmt in ((_POBB, "https://pobb.in/{}"), (_PASTEBIN, "https://pastebin.com/{}")):
        for m in pattern.finditer(text or ""):
            link = fmt.format(m.group(1))
            if link not in found:
                found.append(link)
    return found


async def get(url: str, transport: Optional[httpx.AsyncBaseTransport] = None) -> str:
    headers = {"User-Agent": user_agent()}
    try:
        async with httpx.AsyncClient(
            timeout=TIMEOUT_SECONDS, follow_redirects=True, transport=transport
        ) as client:
            r = await client.get(url, headers=headers)
    except httpx.HTTPError as error:
        raise FetchFailed(f"Could not reach {httpx.URL(url).host}: {error}") from error
    if r.status_code == 404:
        raise FetchFailed("That build doesn't exist (any more).")
    if r.status_code >= 400:
        raise FetchFailed(f"{httpx.URL(url).host} answered {r.status_code}.")
    if len(r.content) > MAX_BYTES:
        raise FetchFailed("That build is too large.")
    return r.text


async def maxroll_planner(source: Source, transport=None) -> dict:
    """The planner JSON; a guide page first gives its planner id."""
    url = source.fetch
    if source.kind == "maxroll_guide":
        page = await get(url, transport)
        m = _MAXROLL_PROFILE.search(page)
        if not m:
            raise FetchFailed("This Maxroll guide has no planner in it.")
        url = MAXROLL_PLANNER.format(id=m.group(1))
    try:
        planner = json.loads(await get(url, transport))
    except ValueError as error:
        raise FetchFailed("Maxroll's planner answer is unreadable.") from error
    if not isinstance(planner, dict):
        raise FetchFailed("Maxroll's planner answer is unreadable.")
    return planner


async def pob_code(source: Source, transport=None) -> str:
    if source.code:
        return source.code
    text = (await get(source.fetch, transport)).strip()
    if not looks_like_pob_code(text):
        raise FetchFailed("That link holds no Path of Building code.")
    return text
