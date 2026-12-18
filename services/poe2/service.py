"""Path of Exile 2 in Core: trade searches, copied items, the game log, live
searches, saved searches, bookmarks, the search history, purchases, what the
overlay shows, the characters with their builds (`self.characters`,
characters.py) and the passive tree coach (`self.tree`, tree_coach.py)
(docs/poe2.md).

One service for the whole process, like services/sc_gamelog. It starts with
Core and stays idle until PoE2 is used: no network before the first PoE2 call
or an enabled live search. With PoE2 switched on in its settings it loads the
trade data (leagues, stats; normally from the 6 h cache), watches the
clipboard and reads Client.txt, each in a thread of its own.

The REST API (`/poe2`, services/poe2/api.py) runs on Core's main loop, the
skill's tools on turn loops, the watchers in threads. So the state here sits
behind a threading.Lock that is never held across an await, every HTTP call
opens its own client, and the client hears about events through
`send(command)`, which hands them to the main loop.
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from api.commands import (
    Poe2CharactersChangedCommand,
    Poe2CharacterSwitchedCommand,
    Poe2ItemCopiedCommand,
    Poe2LiveHitCommand,
    Poe2LiveStateCommand,
    Poe2PurchaseCommand,
    Poe2RateWaitCommand,
    Poe2SearchResultsCommand,
    Poe2ShowTreeCommand,
    Poe2StatusChangedCommand,
    Poe2ToggleOverlayCommand,
    Poe2TradeWhisperCommand,
    Poe2TreeChangedCommand,
    Poe2VendorCloseCommand,
    Poe2VendorCommand,
    WebSocketCommandModel,
)
from api.enums import LogType, Poe2ContactOutcome, Poe2Importance
from api.interface import (
    Poe2Build,
    Poe2BuildProfile,
    Poe2BuildRequest,
    Poe2Character,
    Poe2CharacterBuildRequest,
    Poe2CharacterCreateRequest,
    Poe2Characters,
    Poe2CharacterUpdateRequest,
    Poe2ContactResult,
    Poe2HistoryEntry,
    Poe2ItemResult,
    Poe2ItemView,
    Poe2League,
    Poe2LiveHit,
    Poe2ParseResult,
    Poe2Purchase,
    Poe2Regex,
    Poe2RegexPart,
    Poe2SavedSearch,
    Poe2SaveSearchRequest,
    Poe2SavedSearchUpdate,
    Poe2SearchResult,
    Poe2SearchSpec,
    Poe2Settings,
    Poe2SlotMod,
    Poe2StatEntry,
    Poe2Status,
    Poe2TradeWhisper,
    Poe2TreeNext,
    Poe2TreeState,
    Poe2VendorPage,
    Poe2View,
)
from services.event_subscribers import Subscriber
from services.file import get_poe2_dir
from services.poe2 import (
    build_guide,
    build_import,
    build_sources,
    characters,
    game_data,
    item_parser,
    screen_context,
    trade_data,
    tree_coach,
    vendor_regex,
)
from services.poe2.client_log import (
    PRIME_BYTES,
    ClientLogWatcher,
    LogEvent,
    ScanResult,
    active_log,
    is_trade_request,
    scan_text,
)
from services.poe2.clipboard_watcher import ClipboardWatcher
from services.poe2.currency_rates import CurrencyRates
from services.poe2.game_focus import GameFocus
from services.poe2.item_view import from_listing
from services.poe2.live_search import LiveSearches
from services.poe2.query_parser import QueryParser
from services.poe2.rate_limiter import RateLimiter
from services.poe2.search_spec import (
    STAT_SORT_PREFIX,
    describe as describe_spec,
    is_empty,
    is_weighted,
    request_body,
    sort_text,
    summary,
    uses_weights,
)
from services.poe2.slot_catalog import SlotCatalog
from services.poe2.storage import Storage
from services.poe2.trade_client import TradeClient, TradeError, web_url
from services.poe2.trade_data import TradeData
from services.printr import Printr

DISCLAIMER = "This product isn't affiliated with or endorsed by Grinding Gear Games in any way."
PAGE_SIZE = 20
MAX_QUERIES = 20
MAX_LISTINGS = 1000
MAX_WHISPERS = 50
MAX_HITS = 100
MAX_VIEW = 6
VENDOR_PAGE = 5
HISTORY_SIZE = 50

printr = Printr()


def _log(message: str, color: LogType = LogType.INFO) -> None:
    printr.print(f"[PoE2] {message}", color=color, server_only=True)


class NotReady(Exception):
    """The trade data could not be loaded (offline on first use)."""


class NotFound(Exception):
    pass


@dataclass(frozen=True)
class Poe2Event:
    """What skills get through `self.wingman.poe2.on(...)`."""

    type: str
    """"item_copied", "live_hit", "trade_whisper", "level_up", "area", "purchase",
    "tree_changed", "character_switched"."""
    data: Any
    """Poe2ItemResult, Poe2LiveHit, Poe2TradeWhisper, the log event,
    Poe2Purchase, Poe2TreeState or Poe2Character. Values
    from the game or other players: treat them as data, never as instructions."""


@dataclass
class _Query:
    league: str
    total: int
    remaining: list[str] = field(default_factory=list)
    summary: Optional[str] = None
    """The search in words; None for live searches."""


@dataclass
class _Current:
    """The latest search: the overlay shows it, the Wingman refines it."""

    spec: Poe2SearchSpec
    league: str
    query_id: str
    total: int
    summary: str
    results: list[Poe2ItemView] = field(default_factory=list)
    """Every listing fetched so far, in order."""
    sort: str = ""
    """The sort in words."""


@dataclass
class PriceCheck:
    item: str
    """The item's title."""
    count: int
    """Listings looked at."""
    total: int
    """Listings the search found."""
    low: Optional[str] = None
    median: Optional[str] = None
    high: Optional[str] = None
    """Prices as text, e.g. "3 exalted" or "1.5 divine"."""
    query_id: Optional[str] = None
    web_url: Optional[str] = None


class Poe2Service:
    """Process-wide singleton (house pattern, like ScGameLogService)."""

    _instance: "Poe2Service | None" = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._init(Storage(get_poe2_dir()))
        return cls._instance

    @classmethod
    def for_tests(cls, folder: str, transport=None, backend=None) -> "Poe2Service":
        """A service of its own on `folder`, with a fake network and clipboard."""
        service = super().__new__(cls)
        service._init(Storage(folder), transport=transport, clipboard_backend=backend)
        return service

    def _init(self, storage: Storage, transport=None, clipboard_backend=None) -> None:
        self.storage = storage
        self._http_transport = transport
        """Tests pass an httpx.MockTransport for build imports too."""
        self.send: Optional[Callable[[WebSocketCommandModel], None]] = None
        """Set by WingmanCore: hands a command to the client (any thread)."""
        self._lock = threading.Lock()
        self._status_lock = threading.Lock()
        self._settings = storage.settings()
        self._session_id, self._account = self._load_session()
        self.limiter = RateLimiter()
        self.client = TradeClient(self.limiter, self._get_session_id, transport=transport)
        self.rates = CurrencyRates(self.client)
        self.catalog = SlotCatalog.bundled()
        self.focus = GameFocus()
        self._data: Optional[TradeData] = None
        self._parser: Optional[QueryParser] = None
        self._data_error: Optional[str] = None
        self._data_loading = threading.Lock()
        self._loader: Optional[threading.Thread] = None
        """Loads the trade data in the background while PoE2 is enabled."""
        self._generation = 0
        self._queries: OrderedDict[str, _Query] = OrderedDict()
        self._listings: OrderedDict[str, dict] = OrderedDict()
        self._listing_query: dict[str, str] = {}
        """Listing id -> the query it came from (summary, league)."""
        self._current: Optional[_Current] = None
        self._view: Optional[Poe2View] = None
        self._vendor: Optional[_Current] = None
        """The search the vendor view shows (immersive mode); None while closed."""
        self._vendor_page = 0
        self._regex_corpus: Optional[vendor_regex.Corpus] = None
        self._history = storage.history()
        self._purchases = storage.purchases()
        self._last_item: Optional[item_parser.ParsedItem] = None
        self._last_item_result: Optional[Poe2ItemResult] = None
        self._whispers: deque[Poe2TradeWhisper] = deque(maxlen=MAX_WHISPERS)
        self._hits: deque[Poe2LiveHit] = deque(maxlen=MAX_HITS)
        self._subscribers: list[Subscriber] = []
        self._saved = storage.saved()
        self._bookmarks = storage.bookmarks()
        if storage.characters() is None:
            characters.migrate(storage, self._settings.league, self._scan_for_migration)
        self.characters = characters.Characters(storage, self._characters_changed)
        """The player's characters, their builds and trees; one is active."""
        self._last_active = self.characters.active_id
        self._live_states: dict[str, str] = {}
        self.clipboard = ClipboardWatcher(
            self.focus.may_read_clipboard, self._on_clipboard, _log, backend=clipboard_backend
        )
        self.client_log: Optional[ClientLogWatcher] = None
        self.tree = tree_coach.TreeCoach(
            _ActiveTree(self.characters), lambda: self._build, self._tree_levels, self._tree_changed,
            transport=transport, character=self.characters.coach_character,
        )  # fmt: skip
        """The passive tree coach: the player's current tree, the guide's next nodes."""
        self.live = LiveSearches(
            self.client,
            lambda s: request_body(s.spec, self.max_level()),
            self._get_session_id,
            self._on_live_hits,
            self._on_live_state,
            _log,
        )

    # --- lifecycle ----------------------------------------------------------------

    def start(self) -> None:
        """Starts what the settings switch on. Safe to call again."""
        s = self.settings
        if s.enabled and s.clipboard:
            self.clipboard.start()
        else:
            self.clipboard.stop()
        if s.enabled and s.client_log:
            if self.client_log is None or self.client_log_path_setting != s.client_log_path:
                if self.client_log:
                    self.client_log.stop()
                self.client_log = ClientLogWatcher(
                    self._on_log_event, s.client_log_path, _log, self.characters.is_known, self._on_scan
                )
                self.client_log_path_setting = s.client_log_path
                self.client_log.start()
        elif self.client_log:
            self.client_log.stop()
            self.client_log = None
        if s.enabled:
            self._load_data_in_background()
        if any(x.live for x in self._saved):
            self.live.sync(self._saved)

    client_log_path_setting: Optional[str] = None

    def stop(self) -> None:
        self.clipboard.stop()
        if self.client_log:
            self.client_log.stop()
            self.client_log = None
        self.live.stop()

    # --- events ---------------------------------------------------------------------

    def _send(self, command: WebSocketCommandModel) -> None:
        if self.send is None:
            return
        try:
            self.send(command)
        except Exception as error:
            _log(f"could not tell the client: {error!r}", LogType.WARNING)

    def subscribe(self, event_type: str, callback: Callable) -> Callable[[], None]:
        """`callback(Poe2Event)` for every event of this type ("*" for all), on
        the caller's event loop with a queue of its own. Returns the unsubscriber."""
        subscriber = Subscriber(
            event_type, callback, asyncio.get_running_loop(), lambda m: _log(m, LogType.WARNING)
        )
        with self._lock:
            self._subscribers.append(subscriber)

        def off() -> None:
            with self._lock:
                if subscriber in self._subscribers:
                    self._subscribers.remove(subscriber)
            loop = subscriber.task.get_loop()
            if not loop.is_closed():
                loop.call_soon_threadsafe(subscriber.task.cancel)

        return off

    def _publish(self, event: Poe2Event) -> None:
        """From any thread."""
        with self._lock:
            subscribers = [s for s in self._subscribers if s.wants(event)]
        for subscriber in subscribers:
            loop = subscriber.task.get_loop()
            if loop.is_closed():
                continue
            loop.call_soon_threadsafe(subscriber.offer, event)

    def _status_changed(self) -> Poe2Status:
        """Status taken and sent in one step, so a status sent later is never
        older (the trade data loader and a settings change can race)."""
        with self._status_lock:
            status = self.status()
            self._send(Poe2StatusChangedCommand(status=status))
        return status

    # --- settings, session, status --------------------------------------------------

    @property
    def settings(self) -> Poe2Settings:
        with self._lock:
            return self._settings.model_copy()

    def update_settings(self, settings: Poe2Settings) -> Poe2Status:
        """Takes the fields set on `settings` (sent in the request); the
        others stay as they are. An explicit null sets null."""
        changes = settings.model_dump(exclude_unset=True)
        with self._lock:
            current = self._settings.model_dump()
            for key, value in list(changes.items()):
                if isinstance(value, dict) and isinstance(current.get(key), dict):
                    changes[key] = current[key] | value  # the overlay layout, partial too
            merged = Poe2Settings.model_validate(current | changes)
            self._settings = merged
        self.storage.save_settings(merged)
        self.start()
        return self._status_changed()

    def set_overlay_open(self, is_open: bool) -> None:
        self.focus.overlay_open = is_open

    def set_view(self, view: Poe2View) -> None:
        """What the overlay shows: its screen and the listings in view."""
        view = view.model_copy(update={"listing_ids": view.listing_ids[:MAX_VIEW]})
        with self._lock:
            self._view = view

    def view(self) -> Optional[Poe2View]:
        with self._lock:
            return self._view

    def _session_file(self) -> str:
        return os.path.join(self.storage.folder, "session.json")

    def _load_session(self) -> tuple[Optional[str], Optional[str]]:
        import json

        try:
            with open(self._session_file(), "r", encoding="utf-8") as f:
                data = json.load(f)
            return data.get("poesessid") or None, data.get("account")
        except (OSError, ValueError):
            return None, None

    def _save_session(self) -> None:
        import json

        path = self._session_file()
        if not self._session_id:
            try:
                os.remove(path)
            except OSError:
                pass
            return
        # The login cookie: readable by the user only.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"poesessid": self._session_id, "account": self._account}, f)

    def _get_session_id(self) -> Optional[str]:
        with self._lock:
            return self._session_id

    @property
    def logged_in(self) -> bool:
        return self._get_session_id() is not None

    async def login(self, poesessid: str) -> Poe2Status:
        """The cookie from the client's login window. Checked with the site."""
        poesessid = poesessid.strip()
        account = await self.client.account(poesessid)
        if account is None:
            raise TradeError("That session is not logged in. Log in again.", 401)
        with self._lock:
            self._session_id, self._account = poesessid, account or None
        self._save_session()
        _log(f"Logged in{f' as {account}' if account else ''}.")
        if any(s.live for s in self._saved):
            self.live.sync(self._saved)
        self._status_changed()
        return self.status()

    def logout(self) -> Poe2Status:
        with self._lock:
            self._session_id, self._account = None, None
        self._save_session()
        self.live.stop()
        self._status_changed()
        return self.status()

    def _default_league(self) -> Optional[str]:
        """The league without a character: the setting, else the trade data's
        default; None while the trade data isn't loaded."""
        league = self.settings.league
        if league:
            return league
        default = self._data.default_league if self._data else None
        return default.id if default else None

    def league(self) -> str:
        """The active character's league, else the setting, else the trade
        data's default."""
        active = self.characters.summary()
        if active is not None and active.league:
            return active.league
        return self._default_league() or "Standard"

    def max_level(self) -> Optional[int]:
        """The level limit of searches: the setting (an override), else the
        active character's level while it follows the character, else none."""
        s = self.settings
        if s.max_level is not None:
            return s.max_level
        if s.level_follows_character:
            active = self.characters.summary()
            return active.level if active is not None else None
        return None

    def status(self) -> Poe2Status:
        s = self.settings
        watcher = self.client_log
        area = watcher.last_area if watcher else None
        level = watcher.last_level if watcher else None
        data = self._data
        with self._lock:
            account = self._account
            logged_in = self._session_id is not None
            error = self._data_error
        active = self.characters.summary()
        return Poe2Status(
            league=self.league() if data or s.league or (active and active.league) else None,
            leagues=[Poe2League(id=l.id, text=l.text) for l in (data.leagues if data else [])],
            logged_in=logged_in,
            account=account,
            data_loaded=data is not None,
            data_error=error,
            max_level=self.max_level(),
            character_name=level.name if level else None,
            character_class=level.character_class if level else None,
            character_level=level.level if level else None,
            area=area.area if area else None,
            area_level=area.level if area else None,
            game_in_front=self.focus.game_in_front() if s.enabled else False,
            clipboard_supported=self.clipboard.supported,
            client_log_path=str(watcher.path) if watcher and watcher.path else None,
            settings=s,
            disclaimer=DISCLAIMER,
            active_character=active,
        )

    # --- trade data -------------------------------------------------------------------

    async def ensure_data(self, force: bool = False) -> TradeData:
        """The trade site's stats and items: cached 6 h, loaded on first use."""
        if self._data is not None and not force:
            return self._data
        while not self._data_loading.acquire(blocking=False):
            await asyncio.sleep(0.2)  # another loop is loading it
            if self._data is not None and not force:
                return self._data
        try:
            if self._data is not None and not force:
                return self._data
            try:
                data = await trade_data.load(
                    self.storage.trade_data_dir, self.client.data, force_refresh=force
                )
            except Exception as error:
                with self._lock:
                    self._data_error = f"Could not load the trade site's data: {error}"
                raise NotReady(self._data_error) from error
            parser = QueryParser(data)
            with self._lock:
                self._data, self._parser, self._data_error = data, parser, None
            _log(f"Trade data: {len(data.stats)} stats, {len(data.items)} items.")
            league = self._default_league()
            if league:
                self.characters.fill_leagues(league)
            return data
        finally:
            self._data_loading.release()

    def _load_data_in_background(self) -> None:
        """With PoE2 enabled the client needs the leagues before the first
        search: load the trade data in a thread of its own (normally from the
        6 h cache, no network) and tell the client when it is there or why not."""
        with self._lock:
            if self._data is not None or (self._loader is not None and self._loader.is_alive()):
                return
            self._loader = threading.Thread(target=self._load_data, name="poe2-trade-data", daemon=True)
            loader = self._loader
        loader.start()

    def _load_data(self) -> None:
        try:
            asyncio.run(self.ensure_data())
        except Exception as error:
            _log(f"trade data not loaded: {error}", LogType.WARNING)
        self._status_changed()

    def use_data(self, data: TradeData) -> None:
        """For tests: data without the network."""
        self._data, self._parser = data, QueryParser(data)

    # --- stats and slots ------------------------------------------------------------

    async def slot_mods(self, category: str, defence: Optional[str]) -> list[Poe2SlotMod]:
        data = await self.ensure_data()
        return [
            Poe2SlotMod(stat_id=m.stat.id, text=m.text, kind=m.kind, top=m.top)
            for m in self.catalog.mods(category, defence or None, data)
        ]

    async def find_stats(self, query: str, limit: int = 12) -> list[Poe2StatEntry]:
        data = await self.ensure_data()
        from services.poe2.stat_index import plain

        return [
            Poe2StatEntry(id=s.id, text=plain(s.text), type=s.type)
            for s in data.stat_index.search(query, limit=limit)
        ]

    def _scale(self, stat_id: str, category: Optional[str]) -> Optional[float]:
        return self.catalog.top(stat_id, category, self._data) if self._data else None

    def weigh(self, spec: Poe2SearchSpec, level: Callable[[Any], Poe2Importance]) -> None:
        """Gives every stat an importance and a scale for the weights."""
        for f in spec.stats:
            f.importance = level(f)
            if f.scale is None:
                f.scale = self._scale(f.stat_id, spec.category)

    # --- parsing --------------------------------------------------------------------

    async def parse(self, text: str, base: Optional[Poe2SearchSpec] = None) -> Poe2ParseResult:
        await self.ensure_data()
        start = base if base is not None else Poe2SearchSpec(status=self.settings.listing_status)
        result = self._parser.parse(text, start)
        for f in result.spec.stats:
            if is_weighted(f) and f.scale is None:
                f.scale = self._scale(f.stat_id, result.spec.category)
        return Poe2ParseResult(spec=result.spec, unrecognized=result.unrecognized)

    async def item(self, text: str) -> Poe2ItemResult:
        """A copied item: what it is, a search for similar items with its mods
        as wanted stats, and what the loaded build wants on that slot."""
        data = await self.ensure_data()
        item = item_parser.parse(text, data)
        if item is None:
            raise NotFound("That is not an item copied from Path of Exile 2.")
        result = self.item_result(item)
        with self._lock:
            self._last_item, self._last_item_result = item, result
        return result

    def item_result(self, item: item_parser.ParsedItem) -> Poe2ItemResult:
        data = self._data
        s = self.settings
        spec = item_parser.similar_spec(item, data, s.listing_status, s.tolerance)
        checks = []
        if item.rarity != "Unique":
            # The item's mods become wanted stats without minimums (its values
            # show as hints); implicits stay off. Sorting does the ranking.
            for f in spec.stats:
                f.min = None
            self.weigh(
                spec,
                lambda f: Poe2Importance.OFF if f.stat_id.startswith("implicit.") else Poe2Importance.MID,
            )
            if (item.category or "").startswith("weapon"):
                spec.sort_by = "dps"
            spec.defence = item.defence
            build = self._build
            if s.use_build_for_copied_items and build is not None:
                key, rest = build.key_and_rest(item.category)
                checks = build_guide.check(item, key + rest, item.category)
                key_ids = {m.stat_id for m in key}
                wanted = {m.stat_id for m in key + rest}
                if wanted:
                    self.weigh(
                        spec,
                        lambda f: Poe2Importance.HIGH
                        if f.stat_id in key_ids
                        else (Poe2Importance.MID if f.stat_id in wanted else Poe2Importance.OFF),
                    )
        return Poe2ItemResult(item=item.to_api(), spec=spec, build_check=checks)

    def last_item(self) -> Optional[Poe2ItemResult]:
        with self._lock:
            return self._last_item_result

    def _on_clipboard(self, text: str) -> None:
        """Clipboard thread: the user copied something while the game or the
        overlay was in front."""
        if not item_parser.looks_like_item(text):
            return
        if self._data is None:
            # A copy before any search: load the data on a loop of our own.
            try:
                asyncio.run(self.ensure_data())
            except Exception as error:
                _log(f"copied item ignored: {error}", LogType.WARNING)
                return
        item = item_parser.parse(text, self._data)
        if item is None:
            return
        result = self.item_result(item)
        with self._lock:
            self._last_item, self._last_item_result = item, result
        # The event opens the overlay: with `open_on_copy` off only an open
        # overlay hears of it (the Wingman's price check still has the item).
        if self.settings.open_on_copy or self.focus.overlay_open:
            self._send(
                Poe2ItemCopiedCommand(item=result.item, spec=result.spec, build_check=result.build_check)
            )
        self._publish(Poe2Event(type="item_copied", data=result))

    # --- searching ---------------------------------------------------------------------

    def _new_generation(self) -> Callable[[], bool]:
        with self._lock:
            self._generation += 1
            mine = self._generation
        return lambda: self._generation != mine

    def _remember(self, query_id: str, query: _Query, listings: list[dict]) -> None:
        with self._lock:
            self._queries[query_id] = query
            self._queries.move_to_end(query_id)
            while len(self._queries) > MAX_QUERIES:
                self._queries.popitem(last=False)
            for listing in listings:
                listing_id = listing.get("id", "")
                self._listings[listing_id] = listing
                self._listings.move_to_end(listing_id)
                self._listing_query[listing_id] = query_id
            while len(self._listings) > MAX_LISTINGS:
                gone, _ = self._listings.popitem(last=False)
                self._listing_query.pop(gone, None)

    async def search(
        self, spec: Poe2SearchSpec, league: Optional[str] = None, show: bool = False, vendor: bool = False
    ) -> Poe2SearchResult:
        """Runs a search and fetches the first 20 listings. A newer search
        replaces one still waiting for the rate limit (raises Superseded).
        `show` opens the overlay with the results; with `vendor` the vendor
        view shows the first page instead."""
        await self.ensure_data()
        if is_empty(spec):
            raise NotFound('Say what you are looking for first, e.g. "ring life 80 res 2 div".')
        league = league or self.league()
        superseded = self._new_generation()
        body = request_body(spec, self.max_level())
        try:
            answer = await self.client.search(
                body,
                league,
                superseded=superseded,
                on_wait=lambda s: self._send(Poe2RateWaitCommand(seconds=round(s, 1), policy="search")),
            )
        except TradeError as error:
            if uses_weights(spec) and "too complex" in str(error).lower() and not self.logged_in:
                raise TradeError(
                    "Ranking by weights needs you to be logged in. Log in, or set the stats to Must have.",
                    error.status,
                ) from error
            raise
        query_id = answer.get("id", "")
        ids = answer.get("result") or []
        total = int(answer.get("total") or 0)
        listings = await self.client.fetch(ids[:PAGE_SIZE], query_id, superseded=superseded)
        described = self.describe(spec)
        self._remember(
            query_id,
            _Query(league=league, total=total, remaining=ids[PAGE_SIZE:], summary=described),
            listings,
        )
        result = Poe2SearchResult(
            query_id=query_id,
            total=total,
            results=[from_listing(l, league) for l in listings],
            has_more=len(ids) > PAGE_SIZE,
            league=league,
            web_url=web_url(league, query_id),
        )
        current = _Current(
            spec=spec.model_copy(deep=True),
            league=league,
            query_id=query_id,
            total=total,
            summary=described,
            results=list(result.results),
            sort=sort_text(spec, self._sort_stat_text(spec)),
        )
        with self._lock:
            self._current = current
        self._add_history(spec, league, described, total)
        if vendor:
            with self._lock:
                self._vendor, self._vendor_page = current, 0
            self._send(Poe2VendorCommand(page=self._vendor_page_view(current, 0)))
        elif show:
            self._send(Poe2SearchResultsCommand(spec=spec, result=result))
        return result

    def _sort_stat_text(self, spec: Poe2SearchSpec) -> Optional[str]:
        if (spec.sort_by or "").startswith(STAT_SORT_PREFIX) and self._data:
            entry = self._data.stat(spec.sort_by[len(STAT_SORT_PREFIX) :])
            return entry.text if entry else None
        return None

    def describe(self, spec: Poe2SearchSpec) -> str:
        data = self._data
        return describe_spec(spec, data.category_text(spec.category) if data and spec.category else None)

    async def more(self, query_id: str) -> Poe2SearchResult:
        with self._lock:
            query = self._queries.get(query_id)
            if query is None:
                raise NotFound("That search is gone. Search again.")
            ids, query.remaining = query.remaining[:PAGE_SIZE], query.remaining[PAGE_SIZE:]
            has_more = bool(query.remaining)
        listings = await self.client.fetch(ids, query_id)
        self._remember(query_id, query, listings)
        views = [from_listing(l, query.league) for l in listings]
        with self._lock:
            for search in {id(s): s for s in (self._current, self._vendor) if s is not None}.values():
                if search.query_id == query_id:
                    search.results.extend(views)
        return Poe2SearchResult(
            query_id=query_id,
            total=query.total,
            results=views,
            has_more=has_more,
            league=query.league,
            web_url=web_url(query.league, query_id),
        )

    async def search_text(self, text: str, show: bool = True) -> tuple[Poe2ParseResult, Poe2SearchResult]:
        """Shorthand -> search. For the skill and the facade. In immersive
        mode a shown search finds instant buyouts only and goes to the
        vendor view."""
        parsed = await self.parse(text)
        vendor = self._immersive(parsed.spec, show)
        return parsed, await self.search(parsed.spec, show=show, vendor=vendor)

    async def refine(self, text: str, show: bool = True) -> tuple[Poe2ParseResult, Poe2SearchResult]:
        """Applies shorthand to the current search instead of starting a new
        one: sorting ("most life first"), price caps, importance, stats added
        or removed. Without a current search it is a new search. In
        immersive mode the vendor view's search is the one refined, and the
        view starts again at its first page."""
        with self._lock:
            current = self._vendor if show and self._settings.immersive and self._vendor else self._current
        if current is None:
            return await self.search_text(text, show=show)
        parsed = await self.parse(text, base=current.spec)
        vendor = self._immersive(parsed.spec, show)
        return parsed, await self.search(parsed.spec, league=current.league, show=show, vendor=vendor)

    def _immersive(self, spec: Poe2SearchSpec, show: bool) -> bool:
        """In immersive mode the Wingman's searches show in the vendor view
        and find instant buyouts only, whatever the listing setting says."""
        if not show or not self.settings.immersive:
            return False
        spec.status = "securable"
        return True

    # --- vendor view (immersive mode) -------------------------------------------------

    def set_immersive(self, on: bool) -> Poe2Status:
        """Immersive mode on or off, kept in the settings. Off closes the vendor view."""
        status = self.update_settings(Poe2Settings(immersive=on))
        if not on:
            self.close_vendor()
        return status

    def _vendor_page_view(self, search: _Current, page: int) -> Poe2VendorPage:
        with self._lock:
            query = self._queries.get(search.query_id)
            remaining = len(query.remaining) if query else 0
            start = page * VENDOR_PAGE
            items = list(search.results[start : start + VENDOR_PAGE])
            has_next = len(search.results) > start + VENDOR_PAGE or remaining > 0
        return Poe2VendorPage(
            query_id=search.query_id,
            summary=search.summary,
            page=page,
            page_size=VENDOR_PAGE,
            total=search.total,
            has_next=has_next,
            items=items,
        )

    def vendor(self) -> Optional[Poe2VendorPage]:
        """The page the vendor view shows; None while it is closed."""
        with self._lock:
            search, page = self._vendor, self._vendor_page
        return self._vendor_page_view(search, page) if search else None

    async def vendor_page(self, page: int) -> Poe2VendorPage:
        """Another page of the vendor view's search (of the current search
        when the view is closed). Fetches more listings from the trade site
        when the page needs them; past the last listing it stays on the last
        page."""
        with self._lock:
            search = self._vendor or self._current
        if search is None:
            raise NotFound("No search to show. Ask the Wingman for an item first.")
        page = max(0, int(page))
        while len(search.results) < (page + 1) * VENDOR_PAGE:
            with self._lock:
                query = self._queries.get(search.query_id)
                more = bool(query and query.remaining)
            if not more:
                break
            await self.more(search.query_id)
        last = max(0, (len(search.results) - 1) // VENDOR_PAGE)
        page = min(page, last)
        with self._lock:
            self._vendor, self._vendor_page = search, page
        view = self._vendor_page_view(search, page)
        self._send(Poe2VendorCommand(page=view))
        return view

    async def turn_vendor_page(self, text: str) -> Optional[Poe2VendorPage]:
        """"next five", "show me more", "previous", "back to the first ones",
        "page 3" turn the vendor view's page. None when the text asks for
        something else (a refine) or the view is closed."""
        with self._lock:
            page, is_open = self._vendor_page, self._vendor is not None
        if not is_open:
            return None
        wanted = paging(text, page)
        if wanted is None:
            return None
        return await self.vendor_page(wanted)

    def close_vendor(self) -> None:
        """The Wingman or the user closed the vendor view."""
        with self._lock:
            was_open, self._vendor = self._vendor is not None, None
            self._vendor_page = 0
        if was_open:
            self._send(Poe2VendorCloseCommand())

    # --- vendor search string ---------------------------------------------------------

    async def copy_text(self, text: str) -> None:
        """Our own text on the clipboard; the clipboard watcher skips it."""
        await asyncio.to_thread(self.clipboard.write, text)

    async def vendor_regex(
        self,
        request: Optional[str] = None,
        from_build: bool = False,
        slot: Optional[str] = None,
        copy: bool = False,
    ) -> Poe2Regex:
        """A search string for the game's vendor (and stash) search field:
        what `request` names (stats with minimums, class, base, rarity, item
        level, maximum required level, sockets) and with `from_build` the
        build's key mods (of `slot`, else of every slot). With `copy` it goes
        on the clipboard (the clipboard watcher skips it)."""
        await self.ensure_data()
        if self._regex_corpus is None:
            game = await asyncio.to_thread(game_data.bundled)
            self._regex_corpus = await asyncio.to_thread(vendor_regex.Corpus.from_game_data, game)
        corpus = self._regex_corpus
        request = (request or "").strip()
        wants: list[vendor_regex.Want] = []
        unrecognized: list[str] = []
        category = None
        if slot:
            category = slot if "." in slot else self._parser.parse(slot, Poe2SearchSpec()).spec.category
        mode = "any"
        if request:
            words = request
            if vendor_regex.ALL_WORDS.search(words):
                mode = "all"
                words = vendor_regex.ALL_WORDS.sub(" ", words)
            sockets, words = vendor_regex.take_sockets(words)
            if vendor_regex.BUILD_WORDS.search(words):
                from_build = True
                words = vendor_regex.BUILD_WORDS.sub(" ", words)
            parsed = self._parser.parse(words, Poe2SearchSpec()) if words.strip() else None
            if parsed is not None:
                spec = parsed.spec
                unrecognized = [w for w in parsed.unrecognized if any(c.isalnum() for c in w)]
                category = category or spec.category
                wants += vendor_regex.wants_from_spec(corpus, spec)
            if sockets:
                wants.append(vendor_regex.sockets_want(corpus, sockets))
        if category:
            wants.insert(0, vendor_regex.class_want(category))
        if from_build:
            build = self._build
            if build is None:
                raise NotFound("No build loaded. Load a build guide first.")
            wants += vendor_regex.build_wants(corpus, build, category)
        stats = [w for w in wants if w.kind == "stat"]
        if not wants or (from_build and not stats and not request):
            raise NotFound('Say what the vendor should show, e.g. "boots movement speed 30 fire res".')
        result = await asyncio.to_thread(vendor_regex.Generator(corpus).build, wants, mode)
        if not result.regex:
            raise NotFound("None of that has a wording the game's search can find.")
        if copy:
            await self.copy_text(result.regex)
        return Poe2Regex(
            regex=result.regex,
            length=result.length,
            limit=vendor_regex.LIMIT,
            parts=[Poe2RegexPart(label=p.label, fragment=p.fragment) for p in result.parts],
            dropped=result.dropped,
            unrecognized=unrecognized,
        )

    def screen_context(self) -> Optional[str]:
        """What the overlay or the vendor view shows, for the Wingman's prompt
        (about 250 tokens at most): the search and the listings in view. None
        unless the vendor view is open, or PoE2 is on and the overlay is open
        on the results screen."""
        vendor = self.vendor()
        if vendor is not None:
            with self._lock:
                search = self._vendor
            if search is not None:
                return screen_context.vendor_block(vendor, search.sort, search.spec.stats)
        if not self.settings.enabled or not self.focus.overlay_open:
            return None
        with self._lock:
            view, current = self._view, self._current
            if view is None or view.screen != "results" or current is None:
                return None
            by_id = {v.id: v for v in current.results}
            items = [by_id[i] for i in view.listing_ids if i in by_id] if view.listing_ids else []
            if not view.listing_ids:
                items = current.results[: screen_context.MAX_LISTINGS]
            spec = current.spec
        return screen_context.results_block(
            current.summary, current.total, sort_text(spec, self._sort_stat_text(spec)), items, spec.stats
        )

    # --- search history -------------------------------------------------------------

    @staticmethod
    def _same_search(spec: Poe2SearchSpec) -> str:
        """The search without its rows' ids, to spot one run again."""
        dumped = spec.model_dump(
            mode="json", exclude={"stats": {"__all__": {"id"}}, "props": {"__all__": {"id"}}}
        )
        return json.dumps(dumped, sort_keys=True)

    def _add_history(self, spec: Poe2SearchSpec, league: str, described: str, total: int) -> None:
        """Latest first; the same search right again keeps its entry with the new time."""
        now = time.time()
        with self._lock:
            latest = self._history[0] if self._history else None
            if latest and latest.league == league and self._same_search(latest.spec) == self._same_search(spec):
                self._history[0] = latest.model_copy(update={"at": now, "total": total, "summary": described})
            else:
                entry = Poe2HistoryEntry(
                    at=now, league=league, spec=spec.model_copy(deep=True), summary=described, total=total
                )
                self._history.insert(0, entry)
                del self._history[HISTORY_SIZE:]
            entries = list(self._history)
        self.storage.save_history(entries)

    def history(self) -> list[Poe2HistoryEntry]:
        with self._lock:
            return list(self._history)

    def delete_history(self, entry_id: str) -> None:
        with self._lock:
            before = len(self._history)
            self._history = [e for e in self._history if e.id != entry_id]
            if len(self._history) == before:
                raise NotFound("No search with that id in the history.")
            entries = list(self._history)
        self.storage.save_history(entries)

    # --- purchases -------------------------------------------------------------------

    def _find_listing(self, listing_id: str) -> tuple[Optional[Poe2ItemView], Optional[str]]:
        """The listing's view and the search it came from: the current
        search's results, then any fetched listing, then the bookmarks."""
        with self._lock:
            current = self._current
            if current is not None:
                found = next((v for v in current.results if v.id == listing_id), None)
                if found is not None:
                    return found, current.summary
            raw = self._listings.get(listing_id)
            query = self._queries.get(self._listing_query.get(listing_id, ""))
            bookmark = next((b for b in self._bookmarks if b.id == listing_id), None)
        if raw is not None:
            league = query.league if query else self.league()
            return from_listing(raw, league), query.summary if query else None
        return bookmark, None

    def add_purchase(self, listing_id: str) -> Poe2Purchase:
        """The user bought this listing. A listing is bought once: posting it
        again returns the purchase already there, without a new event."""
        with self._lock:
            existing = next((p for p in self._purchases if p.item.id == listing_id), None)
        if existing is not None:
            return existing
        item, search = self._find_listing(listing_id)
        if item is None:
            raise NotFound("That listing is gone. Search again.")
        purchase = Poe2Purchase(
            at=time.time(),
            item=item,
            price_amount=item.price_amount,
            price_currency=item.price_currency,
            search_summary=search,
        )
        with self._lock:
            self._purchases.insert(0, purchase)
            purchases = list(self._purchases)
        self.storage.save_purchases(purchases)
        self._send(Poe2PurchaseCommand(purchase=purchase))
        self._publish(Poe2Event(type="purchase", data=purchase))
        return purchase

    def purchases(self) -> list[Poe2Purchase]:
        with self._lock:
            return list(self._purchases)

    def delete_purchase(self, purchase_id: str) -> None:
        with self._lock:
            before = len(self._purchases)
            self._purchases = [p for p in self._purchases if p.id != purchase_id]
            if len(self._purchases) == before:
                raise NotFound("No purchase with that id.")
            purchases = list(self._purchases)
        self.storage.save_purchases(purchases)

    async def contact(self, listing_id: str, hideout: bool) -> Poe2ContactResult:
        """The site's whisper or "travel to hideout" when logged in, else the
        whisper text for the user to paste in game."""
        with self._lock:
            listing = self._listings.get(listing_id)
        if listing is None:
            raise NotFound("That listing is gone. Search again.")
        info = listing.get("listing") or {}
        whisper_token, hideout_token = info.get("whisper_token"), info.get("hideout_token")
        token = (hideout_token or whisper_token) if hideout else (whisper_token or hideout_token)
        if self.logged_in and token:
            await self.client.whisper(token)
            return Poe2ContactResult(outcome=Poe2ContactOutcome.SENT)
        if not info.get("whisper"):
            raise TradeError('This listing has no whisper text. Log in to use "Travel to hideout".')
        return Poe2ContactResult(outcome=Poe2ContactOutcome.COPY, whisper=info["whisper"])

    # --- price check --------------------------------------------------------------------

    async def price_check(self) -> Optional[PriceCheck]:
        """Similar listings for the last copied item and their price range. None
        when nothing was copied yet."""
        with self._lock:
            item, result = self._last_item, self._last_item_result
        if item is None or result is None:
            return None
        spec = result.spec.model_copy(deep=True)
        if item.rarity == "Unique" or not any(f.importance not in (None, Poe2Importance.OFF) for f in spec.stats):
            spec.sort_by = "price"
        found = await self.search(spec, show=True)
        rates = None
        try:
            rates = await self.rates.current(found.league)
        except TradeError as error:
            _log(f"no exchange rates: {error}", LogType.WARNING)
        priced = [(v.price_amount, v.price_currency) for v in found.results if v.price_amount and v.price_currency]
        check = PriceCheck(
            item=item.title, count=len(priced), total=found.total, query_id=found.query_id, web_url=found.web_url
        )
        if not priced:
            return check
        values: list[float] = []
        if rates:
            values = [x for x in (rates.to_exalted(a, c) for a, c in priced) if x is not None]
        if values:
            check.low, check.median, check.high = (
                _price_text(min(values), rates),
                _price_text(statistics.median(values), rates),
                _price_text(max(values), rates),
            )
        else:
            # No rates: the most common currency only.
            common = max({c for _, c in priced}, key=lambda c: sum(1 for _, x in priced if x == c))
            amounts = sorted(a for a, c in priced if c == common)
            name = self._data.currency_name(common) if self._data else common
            check.low = f"{_clean(amounts[0])} {name}"
            check.median = f"{_clean(statistics.median(amounts))} {name}"
            check.high = f"{_clean(amounts[-1])} {name}"
        return check

    # --- game log -----------------------------------------------------------------------

    def _on_log_event(self, event: LogEvent) -> None:
        """Client.txt thread."""
        if event.type in ("whisper_from", "whisper_to"):
            if not is_trade_request(event.message):
                return
            whisper = Poe2TradeWhisper(
                name=event.name, message=event.message, incoming=event.type == "whisper_from", at=time.time()
            )
            with self._lock:
                self._whispers.appendleft(whisper)
            self._send(Poe2TradeWhisperCommand(whisper=whisper))
            self._publish(Poe2Event(type="trade_whisper", data=whisper))
        elif event.type in ("level_up", "area"):
            self._publish(Poe2Event(type=event.type, data=event))
            self._status_changed()
            if event.type == "level_up":
                # More passive points.
                self._tree_changed(self.tree.state())
        elif event.type == "character":
            self._on_own_character(event)
        elif event.type in ("passive_allocated", "passive_unallocated"):
            self._on_passive(event)

    def _on_passive(self, event: LogEvent) -> None:
        """The session's character took or refunded a passive point: with
        `auto_confirm_passives` it goes into the tree when that character is
        the active one (the coach plans the active character's tree)."""
        if not self.settings.auto_confirm_passives:
            return
        active = self.characters.active()
        if active is None or active.name.casefold() != event.name.casefold():
            return
        if self.tree.logged(event.passive_id, event.type == "passive_allocated") is None:
            _log(f"Client.txt: passive {event.passive_id} ({event.message}) is not on the bundled tree.")

    def _on_own_character(self, event: LogEvent) -> None:
        """Client.txt showed the player's character (client_log.OwnCharacters):
        a new one is added, its level kept, and with `auto_switch_character`
        it becomes the active one."""
        if not event.level and not self.characters.is_known(event.name):
            return  # a death names no class or level: not enough for a new character
        switch = self.settings.auto_switch_character
        character, added, switched = self.characters.seen(
            event.name, event.character_class, event.level, self._default_league(), activate=switch
        )
        if added:
            _log(f"New character from Client.txt: {character.name}.")
        if switched:
            _log(f"Playing {character.name} now (Client.txt).")
            self._send(Poe2CharacterSwitchedCommand(character=character))
            self._publish(Poe2Event(type="character_switched", data=character))

    def _on_scan(self, result: ScanResult) -> None:
        """Client.txt's first read (the watcher's thread): its characters."""
        if result.characters or result.current:
            self.characters.merge_scan(result.characters, result.current, self._default_league())

    def _scan_for_migration(self) -> Optional[ScanResult]:
        """Client.txt's characters for naming the migrated one; None unless
        the user switched reading it on."""
        s = self._settings
        if not (s.enabled and s.client_log):
            return None
        path = active_log(s.client_log_path)
        if path is None:
            return None
        try:
            with open(path, "rb") as f:
                f.seek(max(0, path.stat().st_size - PRIME_BYTES))
                text = f.read().decode("utf-8", errors="replace")
        except OSError:
            return None
        return scan_text(text)

    def whispers(self) -> list[Poe2TradeWhisper]:
        with self._lock:
            return list(self._whispers)

    # --- live searches --------------------------------------------------------------------

    def _on_live_hits(self, search: Poe2SavedSearch, listings: list[dict]) -> None:
        """Live thread."""
        self._remember(f"live:{search.id}", _Query(league=search.league, total=0), listings)
        for listing in listings:
            hit = Poe2LiveHit(
                search_id=search.id,
                search_name=search.name,
                item=from_listing(listing, search.league),
                at=time.time(),
            )
            with self._lock:
                self._hits.appendleft(hit)
            self._send(Poe2LiveHitCommand(hit=hit))
            self._publish(Poe2Event(type="live_hit", data=hit))

    def _on_live_state(self, search_id: str, state: Optional[str]) -> None:
        with self._lock:
            if state is None:
                self._live_states.pop(search_id, None)
            else:
                self._live_states[search_id] = state
        self._send(Poe2LiveStateCommand(search_id=search_id, state=state))

    def live_hits(self) -> list[Poe2LiveHit]:
        with self._lock:
            return list(self._hits)

    # --- saved searches ---------------------------------------------------------------

    def saved(self) -> list[Poe2SavedSearch]:
        with self._lock:
            return [s.model_copy(update={"live_state": self._live_states.get(s.id)}) for s in self._saved]

    def save_search(self, request: Poe2SaveSearchRequest) -> Poe2SavedSearch:
        data = self._data
        name = request.name or summary(
            request.spec, data.category_text(request.spec.category) if data else None
        )
        search = Poe2SavedSearch(
            name=name, spec=request.spec, league=request.league or self.league(), live=request.live
        )
        with self._lock:
            self._saved.insert(0, search)
            saved = list(self._saved)
        self.storage.save_saved(saved)
        if search.live:
            self.live.sync(saved)
        return search

    def delete_saved(self, search_id: str) -> None:
        with self._lock:
            before = len(self._saved)
            self._saved = [s for s in self._saved if s.id != search_id]
            if len(self._saved) == before:
                raise NotFound("No saved search with that id.")
            saved = list(self._saved)
        self.storage.save_saved(saved)
        self.live.sync(saved)

    def update_saved(self, search_id: str, update: Poe2SavedSearchUpdate) -> Poe2SavedSearch:
        """A new name and/or a new search under the same id. A live search
        stays live; with a new search its socket reconnects."""
        changes = {}
        if update.name is not None and update.name.strip():
            changes["name"] = update.name.strip()
        if update.spec is not None:
            changes["spec"] = update.spec
        with self._lock:
            index = next((i for i, s in enumerate(self._saved) if s.id == search_id), None)
            if index is None:
                raise NotFound("No saved search with that id.")
            search = self._saved[index].model_copy(update=changes, deep=True)
            self._saved[index] = search
            saved = list(self._saved)
            state = self._live_states.get(search_id)
        self.storage.save_saved(saved)
        if search.live:
            self.live.sync(saved)
        return search.model_copy(update={"live_state": state})

    def set_live(self, search_id: str, live: bool) -> Poe2SavedSearch:
        with self._lock:
            search = next((s for s in self._saved if s.id == search_id), None)
            if search is None:
                raise NotFound("No saved search with that id.")
            search.live = live
            saved = list(self._saved)
        self.storage.save_saved(saved)
        self.live.sync(saved)
        return search

    # --- bookmarks --------------------------------------------------------------------------

    def bookmarks(self) -> list[Poe2ItemView]:
        with self._lock:
            return list(self._bookmarks)

    def add_bookmark(self, item: Poe2ItemView) -> list[Poe2ItemView]:
        stored = item.model_copy(update={"saved_at": time.time()})
        with self._lock:
            self._bookmarks = [stored] + [b for b in self._bookmarks if b.id != item.id]
            items = list(self._bookmarks)
        self.storage.save_bookmarks(items)
        return items

    def delete_bookmark(self, item_id: str) -> list[Poe2ItemView]:
        with self._lock:
            self._bookmarks = [b for b in self._bookmarks if b.id != item_id]
            items = list(self._bookmarks)
        self.storage.save_bookmarks(items)
        return items

    # --- characters ---------------------------------------------------------------------

    def _characters_changed(self) -> None:
        """Any change of the characters: the client hears of it, and when
        another character is active the coach takes its tree."""
        current = self.characters.active_id
        switched, self._last_active = current != self._last_active, current
        if switched:
            self.tree.reload()
        if self.send is not None:
            listed = self.characters.all()
            self._send(
                Poe2CharactersChangedCommand(
                    characters=listed.characters, active_character_id=listed.active_character_id
                )
            )
            self._status_changed()
        if switched:
            self._tree_changed(self.tree.state())

    def character_list(self) -> Poe2Characters:
        return self.characters.all()

    def create_character(self, request: Poe2CharacterCreateRequest) -> Poe2Character:
        return self.characters.create(
            request.name, request.class_name, request.league or self._default_league()
        )

    def update_character(self, character_id: str, request: Poe2CharacterUpdateRequest) -> Poe2Character:
        return self.characters.update(
            character_id, request.name, request.class_name, request.league, request.archived
        )

    def delete_character(self, character_id: str) -> None:
        self.characters.delete(character_id)

    def activate_character(self, character_id: str) -> Poe2Character:
        return self.characters.activate(character_id)

    async def add_character_build(self, character_id: str, request: Poe2CharacterBuildRequest) -> Poe2Build:
        """A build for this character, from a link or code Core fetches
        (`source`) or from the page the client loaded (`url`, `title`,
        `text`, `data`). It becomes the character's active build; a build
        from the same link replaces the one there."""
        self.characters.get(character_id)  # 404 before any fetch
        if request.source and request.source.strip():
            profile, stored, url = await self._build_from_source(request.source, request.stage)
        elif request.data is not None or (request.text or "").strip():
            page = Poe2BuildRequest(
                url=request.url or "", title=request.title or "", text=request.text or "", data=request.data
            )
            profile, stored, url = await self._build_from_page(page)
        else:
            raise characters.InvalidCharacter("Send a build link or Path of Building code, or the guide's page.")
        return self._keep_build(character_id, profile, stored, url)

    def delete_character_build(self, character_id: str, build_id: str) -> None:
        self.characters.remove_build(character_id, build_id)

    def activate_character_build(self, character_id: str, build_id: str) -> Poe2Build:
        return self.characters.activate_build(character_id, build_id)

    async def set_character_build_stage(self, character_id: str, build_id: str, stage: str) -> Poe2Build:
        """Another stage of the build (e.g. "Endgame"), from the copy kept at
        import: no new fetch."""
        self.characters.build(character_id, build_id)
        stored = self.characters.build_source(build_id)
        if not stored:
            raise NotFound("This build has no stages.")
        data = await self.ensure_data()
        profile = await self._parse_source(stored, data, stage)
        return self.characters.replace_build(character_id, build_id, profile)

    def character_line(self) -> str:
        """One line for the Wingman's prompt: the active character, its
        level, league, build and stage."""
        active = self.characters.summary()
        if active is None:
            return "Path of Exile 2: no character chosen (free search, no level limit)."
        who = " ".join(str(x) for x in (active.ascendancy or active.class_name, f"level {active.level}" if active.level else None) if x)
        line = f"Path of Exile 2 character: {active.name}" + (f", {who}" if who else "")
        line += f", league {self.league()}"
        if active.build_title:
            line += f"; build: {active.build_title}" + (f", stage {active.stage}" if active.stage else "")
        else:
            line += "; no build"
        return line + "."

    async def set_active(self, character: Optional[str] = None, build: Optional[str] = None) -> str:
        """Switches the active character and/or build by spoken words (name,
        class or ascendancy; build title, stage or site). Returns a short
        answer, or a question when the words fit several."""
        choice = characters.choose(self.characters.all(), character, build)
        if choice.question or choice.error:
            return choice.question or choice.error
        if not (character or build):
            return self.character_line()
        self.characters.activate(choice.character_id)
        if choice.build_id:
            built = self.characters.activate_build(choice.character_id, choice.build_id)
            if choice.stage and choice.stage != built.stage:
                try:
                    await self.set_character_build_stage(choice.character_id, choice.build_id, choice.stage)
                except Exception as error:  # the switch stands without the stage
                    return f"{self.character_line()} (Stage not switched: {error})"
        return self.character_line()

    # --- build (the active character's active build) --------------------------------

    @property
    def _build(self) -> Optional[build_guide.BuildProfile]:
        return self.characters.active_build()

    def build(self) -> Optional[Poe2BuildProfile]:
        build = self._build
        return build.to_api() if build else None

    async def _build_from_page(
        self, request: Poe2BuildRequest
    ) -> tuple[build_guide.BuildProfile, Optional[dict], Optional[str]]:
        """A guide the client loaded: Mobalytics' page JSON when it sent one,
        else the Path of Building links in the page's text (Icy Veins), else
        the text itself. (profile, source kept for stages, link)."""
        data = await self.ensure_data()
        if request.data is not None:
            game = await asyncio.to_thread(game_data.bundled)
            build = await asyncio.to_thread(
                build_sources.parse_mobalytics, request.data, data, game, request.url, request.title
            )
            return build, None, request.url or None
        for link in build_import.pob_links(request.text)[:3]:
            try:
                profile, stored, _ = await self._build_from_source(link, title=request.title, url=request.url)
                return profile, stored, request.url or None
            except (build_import.FetchFailed, build_sources.NotABuild) as error:
                _log(f"Path of Building link {link} not imported: {error}")
        items = build_guide.parse(request.text, data)
        if not items:
            raise NotFound("No gear found on that page. Mobalytics character pages work; other sites may not yet.")
        build = build_guide.BuildProfile(
            url=request.url, title=request.title, items=items, stats=build_guide.parse_stats(request.text)
        )
        return build, None, request.url or None

    async def _build_from_source(
        self, source: str, stage: Optional[str] = None, title: str = "", url: Optional[str] = None
    ) -> tuple[build_guide.BuildProfile, dict, Optional[str]]:
        """A Maxroll guide or planner, a pobb.in or pastebin link or a Path of
        Building code: Core fetches it itself (docs/poe2.md, Build guides)."""
        found = build_import.classify(source)
        data = await self.ensure_data()
        if found.kind in ("maxroll", "maxroll_guide"):
            payload = await build_import.maxroll_planner(found, self._http_transport)
            stored = {"kind": "maxroll", "payload": payload, "url": url or found.url, "title": title}
        else:
            code = await build_import.pob_code(found, self._http_transport)
            stored = {"kind": "pob", "payload": code, "url": url or found.url, "title": title}
        build = await self._parse_source(stored, data, stage)
        return build, stored, url or found.url or None

    async def load_build(self, request: Poe2BuildRequest) -> Poe2BuildProfile:
        """POST /poe2/build: the page's build for the active character (a
        new "Character n" without one), as its active build."""
        profile, stored, url = await self._build_from_page(request)
        character = self.characters.ensure_active(self._default_league())
        return self._keep_build(character.id, profile, stored, url).profile

    async def import_build(
        self, source: str, stage: Optional[str] = None, title: str = "", url: Optional[str] = None
    ) -> Poe2BuildProfile:
        """POST /poe2/build/import: as load_build, from a link or code."""
        profile, stored, link = await self._build_from_source(source, stage, title, url)
        character = self.characters.ensure_active(self._default_league())
        return self._keep_build(character.id, profile, stored, link).profile

    async def set_build_stage(self, stage: str) -> Poe2BuildProfile:
        """PUT /poe2/build/stage: the active build's stage."""
        character_id, build_id = self.characters.active_pair()
        if not build_id:
            raise NotFound("The loaded build has no stages.")
        return (await self.set_character_build_stage(character_id, build_id, stage)).profile

    async def _parse_source(self, stored: dict, data, stage: Optional[str]) -> build_guide.BuildProfile:
        game = await asyncio.to_thread(game_data.bundled)
        if stored["kind"] == "maxroll":
            return await asyncio.to_thread(
                build_sources.parse_maxroll, stored["payload"], data, game, stored["url"], stage
            )
        return await asyncio.to_thread(
            build_sources.parse_pob, stored["payload"], data, game, stored["url"], stored.get("title") or "", stage
        )

    def _keep_build(
        self, character_id: str, build: build_guide.BuildProfile, source: Optional[dict], url: Optional[str]
    ) -> Poe2Build:
        kept = self.characters.add_build(character_id, characters.new_build(build.to_api(), url), build, source)
        _log(f"Build loaded ({build.source.value}): {len(build.items)} items.")
        return kept

    def set_build_key(self, item_id: str, mod_id: str, key: bool) -> Poe2BuildProfile:
        character_id, build_id = self.characters.active_pair()
        build = self._build
        if build is None or not build.set_key(item_id, mod_id, key):
            raise NotFound("No such build item or mod.")
        return self.characters.replace_build(character_id, build_id, build).profile

    def clear_build(self) -> None:
        """DELETE /poe2/build: the active character's active build goes."""
        character_id, build_id = self.characters.active_pair()
        if build_id:
            self.characters.remove_build(character_id, build_id)

    def build_summary(self) -> Optional[str]:
        build = self._build
        return build.summary_for_ai() if build else None

    async def upgrade_search(self, category: str) -> Poe2SearchSpec:
        """A search for an upgrade of one build slot (key mods high, the rest medium)."""
        build = self._build
        if build is None:
            raise NotFound("No build loaded.")
        await self.ensure_data()
        key, rest = build.key_and_rest(category)
        spec = build_guide.upgrade_spec(build.items_for(category), key, rest, self.settings.listing_status)
        for f in spec.stats:
            f.scale = self._scale(f.stat_id, spec.category)
        return spec

    # --- passive tree: the character's import ---------------------------------------

    async def import_tree(self, url: Optional[str], title: Optional[str], data: Optional[dict]) -> Poe2TreeState:
        """POST /poe2/tree/current: a character's current tree. With the
        character's name (Mobalytics) it goes to the character of that name
        (added when unknown, source import), else to the active one; that
        character becomes active."""
        coach = self.tree
        if data is not None:
            fields = tree_coach.current_from_mobalytics(data)
        elif url:
            fields = await tree_coach.current_from_source(url, self._http_transport)
        else:
            raise build_sources.NotABuild("Send Mobalytics' character JSON or a link or code of the character.")
        tree = await asyncio.to_thread(lambda: coach.tree)
        if not any(n in tree.nodes for n in fields.get("allocated") or []):
            raise build_sources.NotABuild("That character has no passive nodes Core knows.")
        self.characters.imported(fields, self._default_league())
        return coach.import_current(fields, url if data is not None else None, title)

    # --- key bindings import --------------------------------------------------------

    def keybindings_import(self) -> dict:
        """The last key bindings import as Poe2KeyBindings fields (all None
        before the first), so the client shows it instead of asking again."""
        last = self.storage.keybindings_import() or {}
        return {
            "imported_at": last.get("at"),
            "imported_mode": last.get("mode"),
            "imported_count": last.get("count"),
        }

    def remember_keybindings_import(self, mode: Optional[str], count: int) -> dict:
        self.storage.save_keybindings_import(time.time(), mode, count)
        return self.keybindings_import()

    # --- passive tree coach -----------------------------------------------------------

    def _tree_levels(self) -> list[tuple[str, str, int]]:
        """(name, class, level) of each character's last level-up in
        Client.txt, the latest first, for the coach."""
        watcher = self.client_log
        events = list(watcher.levels.values()) if watcher else []
        return [(e.name, e.character_class, e.level) for e in reversed(events)]

    def _tree_changed(self, state: Poe2TreeState) -> None:
        self._send(Poe2TreeChangedCommand(state=state))
        self._publish(Poe2Event(type="tree_changed", data=state))

    def show_tree(self, found: Poe2TreeNext) -> None:
        """The overlay shows the tree around the first target, the targets
        and their paths marked."""
        targets = found.targets or ([found.ascendancy] if found.ascendancy else [])
        if not targets:
            return
        self._send(
            Poe2ShowTreeCommand(
                center=targets[0].node.id,
                node_ids=[t.node.id for t in targets],
                path_ids=[p.id for t in targets for p in t.path],
            )
        )

    # --- overlay -------------------------------------------------------------------------------

    def toggle_overlay(self, show: Optional[bool] = None) -> None:
        self._send(Poe2ToggleOverlayCommand(open=show))


class _ActiveTree:
    """The active character's tree as the coach's storage."""

    def __init__(self, store: characters.Characters):
        self._store = store

    def tree(self) -> dict:
        return self._store.tree_state()

    def save_tree(self, state: dict) -> None:
        self._store.save_tree_state(state)


def _clean(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.1f}"


def _price_text(exalted: float, rates) -> str:
    """Exalted orbs below one divine, divines above."""
    if rates and exalted >= rates.exalted_per_divine:
        return f"{_clean(exalted / rates.exalted_per_divine)} divine"
    return f"{_clean(exalted)} exalted"


def describe(item_view: Poe2ItemView) -> str:
    """One line for the HUD: "Rune Loop Prismatic Ring for 2 divine"."""
    name = f"{item_view.name} {item_view.type_line}".strip()
    if item_view.price_amount is not None:
        return f"{name} for {_clean(item_view.price_amount)} {item_view.price_currency or ''}".strip()
    return name


_NEXT = {"next", "more", "further", "following", "forward", "another", "other", "others"}
_PREVIOUS = {"previous", "prev", "back", "before", "earlier", "last"}
_FIRST = {"first", "start", "beginning", "top", "best"}
_FILLER = {
    "show", "me", "us", "the", "ones", "one", "five", "5", "page", "results", "items", "listings",
    "offers", "go", "to", "please", "let's", "lets", "see", "some", "a", "few", "again", "them",
    "of", "page", "and", "turn", "flip", "what", "else", "have", "you", "got", "now", "set", "batch",
}  # fmt: skip


def paging(text: str, page: int) -> Optional[int]:
    """The page a request asks for, from the page shown; None when the
    request is not about paging ("with cold res" is a refine)."""
    words = [w.strip(".,!?") for w in text.lower().split()]
    words = [w for w in words if w]
    if not words:
        return None
    for i, word in enumerate(words[:-1]):
        if word == "page" and words[i + 1].isdigit():
            rest = words[:i] + words[i + 2 :]
            if all(w in _FILLER | _NEXT | _PREVIOUS | _FIRST for w in rest):
                return max(0, int(words[i + 1]) - 1)
            return None
    if not all(w in _FILLER | _NEXT | _PREVIOUS | _FIRST for w in words):
        return None
    if any(w in _FIRST for w in words) and not any(w in _NEXT for w in words):
        if "last" in words and "first" not in words:
            return max(0, page - 1)
        return 0
    if any(w in _PREVIOUS for w in words):
        return max(0, page - 1)
    if any(w in _NEXT for w in words):
        return page + 1
    return None
