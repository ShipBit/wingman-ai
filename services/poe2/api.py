"""REST API of Path of Exile 2 in Core: /poe2/* (docs/poe2.md, REST API).

The operation ids are the function names here; the client generates its API
from them. Errors: 404 for things that are gone or not an item (also no
build guide with a tree, an unknown tree node), 409 when a newer search
replaced this one, 422 for a build source Core can't import,
429 when the trade site's limit blocks (`Poe2RateLimitError`: `detail` and
`retry_after` in seconds, also as Retry-After header), 503 while the trade data cannot be
loaded, 502 for other trade site answers and builds that could not be fetched.
"""

from __future__ import annotations

import asyncio

from typing import TYPE_CHECKING, Callable, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from api.interface import (
    Poe2Build,
    Poe2BuildImportRequest,
    Poe2BuildKeyRequest,
    Poe2BuildProfile,
    Poe2BuildRequest,
    Poe2BuildStageRequest,
    Poe2Character,
    Poe2CharacterBuildRequest,
    Poe2CharacterCreateRequest,
    Poe2Characters,
    Poe2CharacterUpdateRequest,
    Poe2ContactRequest,
    Poe2ContactResult,
    Poe2HistoryEntry,
    Poe2ItemResult,
    Poe2KeyBindings,
    Poe2KeyBindingsImportRequest,
    Poe2ItemView,
    Poe2LiveHit,
    Poe2LiveRequest,
    Poe2MoreRequest,
    Poe2OverlayState,
    Poe2ParseResult,
    Poe2Purchase,
    Poe2PurchaseRequest,
    Poe2RateLimitError,
    Poe2Regex,
    Poe2RegexRequest,
    Poe2SavedSearch,
    Poe2SaveSearchRequest,
    Poe2SavedSearchUpdate,
    Poe2SearchRequest,
    Poe2SearchResult,
    Poe2SearchSpec,
    Poe2SessionRequest,
    Poe2Settings,
    Poe2Setup,
    Poe2SlotMod,
    Poe2StatEntry,
    Poe2Status,
    Poe2TextRequest,
    Poe2TradeWhisper,
    Poe2TreeAllocateRequest,
    Poe2TreeCurrentRequest,
    Poe2TreeNext,
    Poe2TreePointsRequest,
    Poe2TreeState,
    Poe2TreeView,
    Poe2VendorPage,
    Poe2VendorPageRequest,
    Poe2View,
)
from services.poe2 import keybindings
from services.poe2.build_import import FetchFailed, UnsupportedSource
from services.poe2.build_sources import NotABuild
from services.poe2.characters import CharacterNotFound, InvalidCharacter
from services.poe2.rate_limiter import Superseded
from services.poe2.service import NotFound, NotReady, Poe2Service
from services.poe2.setup import Poe2SetupService
from services.poe2.trade_client import RateLimited, TradeError
from services.poe2.tree_coach import NoGuide, UnknownNodes

if TYPE_CHECKING:
    from services.config_service import ConfigService

TAGS = ["poe2"]


class _RateLimitedHTTP(HTTPException):
    def __init__(self, error: RateLimited):
        self.retry_after = int(error.seconds + 0.999)
        super().__init__(status_code=429, detail=str(error), headers={"Retry-After": str(self.retry_after)})


class _Poe2Route(APIRoute):
    """Answers a 429 with `retry_after` in the body next to `detail`, so the
    client needs no header or message parsing."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def route(request: Request):
            try:
                return await handler(request)
            except _RateLimitedHTTP as error:
                return JSONResponse(
                    status_code=429,
                    content=Poe2RateLimitError(detail=error.detail, retry_after=error.retry_after).model_dump(),
                    headers=error.headers,
                )

        return route


def _http_error(error: Exception) -> HTTPException:
    if isinstance(error, (NotFound, NoGuide, UnknownNodes, CharacterNotFound)):
        return HTTPException(status_code=404, detail=str(error))
    if isinstance(error, Superseded):
        return HTTPException(status_code=409, detail="A newer search replaced this one.")
    if isinstance(error, RateLimited):
        return _RateLimitedHTTP(error)
    if isinstance(error, (UnsupportedSource, NotABuild, InvalidCharacter)):
        return HTTPException(status_code=422, detail=str(error))
    if isinstance(error, FetchFailed):
        return HTTPException(status_code=502, detail=str(error))
    if isinstance(error, NotReady):
        return HTTPException(status_code=503, detail=str(error))
    if isinstance(error, TradeError):
        status = 401 if error.status == 401 else 502
        return HTTPException(status_code=status, detail=str(error))
    raise error


async def _call(coro):
    try:
        return await coro
    except (
        NotFound, Superseded, NotReady, TradeError, UnsupportedSource, NotABuild, FetchFailed, NoGuide, UnknownNodes,
        CharacterNotFound, InvalidCharacter,
    ) as error:  # fmt: skip
        raise _http_error(error) from error


def _sync(fn, *args):
    try:
        return fn(*args)
    except (NotFound, TradeError, NoGuide, UnknownNodes, CharacterNotFound, InvalidCharacter) as error:
        raise _http_error(error) from error


def create_router(
    service: Callable[[], Poe2Service] = Poe2Service,
    config_service: Callable[[], Optional["ConfigService"]] = lambda: None,
) -> APIRouter:
    """`config_service` reaches the Wingman configs for the key bindings import."""
    router = APIRouter(
        prefix="/poe2",
        tags=TAGS,
        route_class=_Poe2Route,
        responses={429: {"model": Poe2RateLimitError, "description": "The trade site's limit blocks."}},
    )

    @router.get("/status", response_model=Poe2Status)
    async def get_poe2_status() -> Poe2Status:
        # Off the loop: on Linux the window check runs xprop.
        return await asyncio.to_thread(service().status)

    @router.put("/settings", response_model=Poe2Status)
    async def put_poe2_settings(settings: Poe2Settings) -> Poe2Status:
        """A partial update: fields left out stay as they are, null sets null."""
        return service().update_settings(settings)

    @router.get("/setup", response_model=Poe2Setup)
    async def get_poe2_setup() -> Poe2Setup:
        """The Path of Exile 2 step of the first-start setup."""
        return await asyncio.to_thread(Poe2SetupService(config_service(), service()).get_setup)

    @router.post("/plays", response_model=Poe2Setup)
    async def post_poe2_plays(plays: bool) -> Poe2Setup:
        """The answer to "Do you play Path of Exile 2?": switches the PoE2
        service, clipboard, Client.txt and the shipped Wingmen's PoE2 skill
        on or off in one go."""
        return await Poe2SetupService(config_service(), service()).apply_answer(plays)

    @router.post("/session", response_model=Poe2Status)
    async def post_poe2_session(request: Poe2SessionRequest) -> Poe2Status:
        return await _call(service().login(request.poesessid))

    @router.delete("/session", response_model=Poe2Status)
    async def delete_poe2_session() -> Poe2Status:
        return service().logout()

    @router.put("/overlay", response_model=None)
    async def put_poe2_overlay(state: Poe2OverlayState) -> None:
        service().set_overlay_open(state.open)

    @router.put("/view", response_model=None)
    async def put_poe2_view(view: Poe2View) -> None:
        """The overlay's screen and the listings in view ("results" screen),
        for the Wingman's prompt."""
        service().set_view(view)

    @router.post("/regex", response_model=Poe2Regex)
    async def post_poe2_regex(request: Poe2RegexRequest) -> Poe2Regex:
        """A search string for the game's vendor and stash search field (at
        most 250 characters): what the request names and, with `from_build`,
        the build's key mods. 404 when nothing of it can be found by the
        game's search, or `from_build` without a build."""
        return await _call(service().vendor_regex(request.request, request.from_build, request.slot))

    @router.get("/vendor", response_model=Optional[Poe2VendorPage])
    async def get_poe2_vendor() -> Optional[Poe2VendorPage]:
        """The vendor view's page (immersive mode), or null while it is closed."""
        return service().vendor()

    @router.post("/vendor/page", response_model=Poe2VendorPage)
    async def post_poe2_vendor_page(request: Poe2VendorPageRequest) -> Poe2VendorPage:
        """Another page (0-based) of the vendor view's search; more listings
        are fetched as needed. 404 without a search."""
        return await _call(service().vendor_page(request.page))

    @router.delete("/vendor", response_model=None)
    async def delete_poe2_vendor() -> None:
        """The user closed the vendor view (poe2_vendor_close follows)."""
        service().close_vendor()

    @router.get("/history", response_model=list[Poe2HistoryEntry])
    async def get_poe2_history() -> list[Poe2HistoryEntry]:
        """Searches that ran, latest first (50)."""
        return service().history()

    @router.delete("/history/{entry_id}", response_model=None)
    async def delete_poe2_history(entry_id: str) -> None:
        _sync(service().delete_history, entry_id)

    @router.get("/purchases", response_model=list[Poe2Purchase])
    async def get_poe2_purchases() -> list[Poe2Purchase]:
        """Latest first."""
        return service().purchases()

    @router.post("/purchases", response_model=Poe2Purchase)
    async def post_poe2_purchase(request: Poe2PurchaseRequest) -> Poe2Purchase:
        """The user bought this listing (from the results or the bookmarks).
        404 when Core does not know the listing."""
        return _sync(service().add_purchase, request.listing_id)

    @router.delete("/purchases/{purchase_id}", response_model=None)
    async def delete_poe2_purchase(purchase_id: str) -> None:
        _sync(service().delete_purchase, purchase_id)

    @router.post("/data/refresh", response_model=Poe2Status)
    async def post_poe2_data_refresh() -> Poe2Status:
        await _call(service().ensure_data(force=True))
        return service().status()

    @router.get("/slot-mods", response_model=list[Poe2SlotMod])
    async def get_poe2_slot_mods(category: str, defence: Optional[str] = None) -> list[Poe2SlotMod]:
        return await _call(service().slot_mods(category, defence))

    @router.get("/stats", response_model=list[Poe2StatEntry])
    async def get_poe2_stats(q: str, limit: int = 12) -> list[Poe2StatEntry]:
        return await _call(service().find_stats(q, max(1, min(limit, 50))))

    @router.post("/parse", response_model=Poe2ParseResult)
    async def post_poe2_parse(request: Poe2TextRequest) -> Poe2ParseResult:
        return await _call(service().parse(request.text))

    @router.post("/item", response_model=Poe2ItemResult)
    async def post_poe2_item(request: Poe2TextRequest) -> Poe2ItemResult:
        return await _call(service().item(request.text))

    @router.get("/item", response_model=Optional[Poe2ItemResult])
    async def get_poe2_last_item() -> Optional[Poe2ItemResult]:
        return service().last_item()

    @router.post("/search", response_model=Poe2SearchResult)
    async def post_poe2_search(request: Poe2SearchRequest) -> Poe2SearchResult:
        return await _call(service().search(request.spec, request.league))

    @router.post("/search/more", response_model=Poe2SearchResult)
    async def post_poe2_search_more(request: Poe2MoreRequest) -> Poe2SearchResult:
        return await _call(service().more(request.query_id))

    @router.post("/contact", response_model=Poe2ContactResult)
    async def post_poe2_contact(request: Poe2ContactRequest) -> Poe2ContactResult:
        return await _call(service().contact(request.listing_id, request.hideout))

    @router.get("/saved", response_model=list[Poe2SavedSearch])
    async def get_poe2_saved() -> list[Poe2SavedSearch]:
        return service().saved()

    @router.post("/saved", response_model=Poe2SavedSearch)
    async def post_poe2_saved(request: Poe2SaveSearchRequest) -> Poe2SavedSearch:
        return service().save_search(request)

    @router.delete("/saved/{search_id}", response_model=None)
    async def delete_poe2_saved(search_id: str) -> None:
        _sync(service().delete_saved, search_id)

    @router.put("/saved/{search_id}", response_model=Poe2SavedSearch)
    async def put_poe2_saved(search_id: str, request: Poe2SavedSearchUpdate) -> Poe2SavedSearch:
        """Rename and/or replace the search; the id and the live switch stay."""
        return _sync(service().update_saved, search_id, request)

    @router.put("/saved/{search_id}/live", response_model=Poe2SavedSearch)
    async def put_poe2_saved_live(search_id: str, request: Poe2LiveRequest) -> Poe2SavedSearch:
        return _sync(service().set_live, search_id, request.live)

    @router.get("/live-hits", response_model=list[Poe2LiveHit])
    async def get_poe2_live_hits() -> list[Poe2LiveHit]:
        return service().live_hits()

    @router.get("/whispers", response_model=list[Poe2TradeWhisper])
    async def get_poe2_whispers() -> list[Poe2TradeWhisper]:
        return service().whispers()

    @router.get("/bookmarks", response_model=list[Poe2ItemView])
    async def get_poe2_bookmarks() -> list[Poe2ItemView]:
        return service().bookmarks()

    @router.post("/bookmarks", response_model=list[Poe2ItemView])
    async def post_poe2_bookmark(item: Poe2ItemView) -> list[Poe2ItemView]:
        return service().add_bookmark(item)

    @router.delete("/bookmarks/{item_id}", response_model=list[Poe2ItemView])
    async def delete_poe2_bookmark(item_id: str) -> list[Poe2ItemView]:
        return service().delete_bookmark(item_id)

    @router.get("/characters", response_model=Poe2Characters)
    async def get_poe2_characters() -> Poe2Characters:
        """The player's characters with their builds and trees, and the active one."""
        return service().character_list()

    @router.post("/characters", response_model=Poe2Character)
    async def post_poe2_character(request: Poe2CharacterCreateRequest) -> Poe2Character:
        """A character added by hand (source manual); a name that exists
        gives that character. The first character becomes the active one."""
        return _sync(service().create_character, request)

    @router.patch("/characters/{character_id}", response_model=Poe2Character)
    async def patch_poe2_character(character_id: str, request: Poe2CharacterUpdateRequest) -> Poe2Character:
        """Rename, change class or league, archive. 422 for a name another character has."""
        return _sync(service().update_character, character_id, request)

    @router.delete("/characters/{character_id}", response_model=None)
    async def delete_poe2_character(character_id: str) -> None:
        """With its builds and tree. The game log doesn't add it again until it plays."""
        _sync(service().delete_character, character_id)

    @router.post("/characters/{character_id}/activate", response_model=Poe2Character)
    async def post_poe2_character_activate(character_id: str) -> Poe2Character:
        return _sync(service().activate_character, character_id)

    @router.post("/characters/{character_id}/builds", response_model=Poe2Build)
    async def post_poe2_character_build(character_id: str, request: Poe2CharacterBuildRequest) -> Poe2Build:
        """A build from `source` (a link or Path of Building code Core
        fetches) or from the page the client loaded (`url`, `title`, `text`,
        `data`); it becomes the character's active build. Errors as
        POST /poe2/build/import and POST /poe2/build."""
        return await _call(service().add_character_build(character_id, request))

    @router.delete("/characters/{character_id}/builds/{build_id}", response_model=None)
    async def delete_poe2_character_build(character_id: str, build_id: str) -> None:
        _sync(service().delete_character_build, character_id, build_id)

    @router.post("/characters/{character_id}/builds/{build_id}/activate", response_model=Poe2Build)
    async def post_poe2_character_build_activate(character_id: str, build_id: str) -> Poe2Build:
        return _sync(service().activate_character_build, character_id, build_id)

    @router.put("/characters/{character_id}/builds/{build_id}/stage", response_model=Poe2Build)
    async def put_poe2_character_build_stage(
        character_id: str, build_id: str, request: Poe2BuildStageRequest
    ) -> Poe2Build:
        """Another stage of the build, from the copy kept at import. 404 for a build without stages."""
        return await _call(service().set_character_build_stage(character_id, build_id, request.stage))

    @router.get("/build", response_model=Optional[Poe2BuildProfile])
    async def get_poe2_build() -> Optional[Poe2BuildProfile]:
        return service().build()

    @router.post("/build", response_model=Poe2BuildProfile)
    async def post_poe2_build(request: Poe2BuildRequest) -> Poe2BuildProfile:
        return await _call(service().load_build(request))

    @router.post("/build/import", response_model=Poe2BuildProfile)
    async def post_poe2_build_import(request: Poe2BuildImportRequest) -> Poe2BuildProfile:
        return await _call(service().import_build(request.source, request.stage))

    @router.put("/build/stage", response_model=Poe2BuildProfile)
    async def put_poe2_build_stage(request: Poe2BuildStageRequest) -> Poe2BuildProfile:
        return await _call(service().set_build_stage(request.stage))

    @router.put("/build/{item_id}/mods/{mod_id}/key", response_model=Poe2BuildProfile)
    async def put_poe2_build_key(
        item_id: str, mod_id: str, request: Poe2BuildKeyRequest
    ) -> Poe2BuildProfile:
        return _sync(service().set_build_key, item_id, mod_id, request.key)

    @router.delete("/build", response_model=None)
    async def delete_poe2_build() -> None:
        service().clear_build()

    @router.get("/build/upgrade", response_model=Poe2SearchSpec)
    async def get_poe2_build_upgrade(category: str) -> Poe2SearchSpec:
        return await _call(service().upgrade_search(category))

    @router.get("/tree/current", response_model=Poe2TreeState)
    async def get_poe2_tree_current() -> Poe2TreeState:
        """The player's current passive tree as far as Core knows it, and the
        passive points there are."""
        return await asyncio.to_thread(service().tree.state)

    @router.post("/tree/current", response_model=Poe2TreeState)
    async def post_poe2_tree_current(request: Poe2TreeCurrentRequest) -> Poe2TreeState:
        """The player's character as the current tree (not as the guide):
        Mobalytics' character page JSON in `data`, or in `url` a Maxroll
        planner, a pobb.in or pastebin link or a Path of Building code.
        Confirmed points start over. 422 when it holds no tree."""
        return await _call(service().import_tree(request.url, request.title, request.data))

    @router.delete("/tree/current", response_model=Poe2TreeState)
    async def delete_poe2_tree_current() -> Poe2TreeState:
        """Forget the imported tree and the confirmed points (quest points stay)."""
        return service().tree.clear()

    @router.post("/tree/allocate", response_model=Poe2TreeState)
    async def post_poe2_tree_allocate(request: Poe2TreeAllocateRequest) -> Poe2TreeState:
        """The player took these nodes (`allocated` false: gave them back).
        Unknown ids are skipped; 404 when none is on the tree."""
        return await asyncio.to_thread(
            _sync, service().tree.allocate, request.node_ids, request.allocated
        )

    @router.post("/tree/undo", response_model=Poe2TreeState)
    async def post_poe2_tree_undo() -> Poe2TreeState:
        """Takes the last allocate back. 404 when there is nothing to undo."""
        state = await asyncio.to_thread(service().tree.undo)
        if state is None:
            raise HTTPException(status_code=404, detail="Nothing to undo.")
        return state

    @router.put("/tree/points", response_model=Poe2TreeState)
    async def put_poe2_tree_points(request: Poe2TreePointsRequest) -> Poe2TreeState:
        """Passive points from quests so far (counted on top of level - 1)."""
        return await asyncio.to_thread(service().tree.set_quest_points, request.quest_points)

    @router.get("/tree/next", response_model=Poe2TreeNext)
    async def get_poe2_tree_next(count: int = 3) -> Poe2TreeNext:
        """The guide's next main tree nodes the player lacks (1-10), each with
        the way there and a landmark, and the next ascendancy node. 404
        without a build guide with a passive tree."""
        return await asyncio.to_thread(_sync, service().tree.next, count)

    @router.get("/tree/view", response_model=Poe2TreeView)
    async def get_poe2_tree_view(center: Optional[int] = None, radius: int = 1500) -> Poe2TreeView:
        """The tree within `radius` tree units (100-6000) of a node (default:
        the first next target, else the class start), with allocated,
        guide, next and path flags, for the overlay to draw. 404 for an
        unknown node."""
        return await asyncio.to_thread(_sync, service().tree.view, center, radius)

    @router.get("/keybindings", response_model=Poe2KeyBindings)
    async def get_poe2_keybindings() -> Poe2KeyBindings:
        """Whether the game's preferences file is there (not read), the keys
        the PoE2 Wingmen's comfort commands use now and the last import."""

        def look() -> Poe2KeyBindings:
            path = keybindings.find()
            return Poe2KeyBindings(
                found=path is not None,
                path=str(path) if path else None,
                bindings=keybindings.current(config_service()),
                **service().keybindings_import(),
            )

        return await asyncio.to_thread(look)

    @router.post("/keybindings/import", response_model=Poe2KeyBindings)
    async def post_poe2_keybindings_import(request: Poe2KeyBindingsImportRequest) -> Poe2KeyBindings:
        """Reads the game's preferences file once and rewrites the comfort
        commands' hotkeys of the PoE2 Wingmen (docs/poe2.md, Key bindings import).
        Remembers when, the input mode and how many commands changed."""
        path = await asyncio.to_thread(keybindings.find, request.path)
        if path is None:
            return Poe2KeyBindings(found=False, path=request.path)
        try:
            result = await asyncio.to_thread(keybindings.read, path)
        except (OSError, ValueError, UnicodeError) as error:
            raise HTTPException(status_code=422, detail=f"Could not read the key bindings: {error}") from error
        configs = config_service()
        changed = 0
        if configs is not None:
            changed = len((await keybindings.write_to_wingmen(configs, result.bindings)).commands)
        mode = result.mode.value if result.mode else None
        last = await asyncio.to_thread(service().remember_keybindings_import, mode, changed)
        return Poe2KeyBindings.model_validate(result.model_dump() | last)

    return router
