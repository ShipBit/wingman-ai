"""The PoE2 service end to end against a fake trade site: searching, paging,
contacting sellers, logging in, copied items, price checks, saved searches,
bookmarks and builds."""

import asyncio
import os

import pytest

from api.enums import Poe2ContactOutcome, Poe2Importance
from api.interface import (
    Poe2BuildRequest,
    Poe2SaveSearchRequest,
    Poe2SavedSearchUpdate,
    Poe2SearchSpec,
    Poe2Settings,
)
from services.poe2.item_view import from_listing
from services.poe2.service import NotFound, Poe2Service
from services.poe2.trade_client import RateLimited, TradeError
from tests.poe2.conftest import fixture_text
from tests.poe2.test_items import GLOVES, MISREAD_SWORD, RARE_RING


def run(coro):
    return asyncio.run(coro)


def test_search_pages_and_max_level(service, trade_site):
    service.update_settings(Poe2Settings(max_level=60))
    parsed, result = run(service.search_text("ring life 80 2 div"))
    assert result.total == 25 and len(result.results) == 20 and result.has_more
    assert result.league == "Conquerors of Wraeclast"
    assert result.web_url.endswith("/Conquerors%20of%20Wraeclast/Q1")
    body = trade_site.searches[0]
    assert body["query"]["status"] == {"option": "securable"}
    assert body["query"]["filters"]["req_filters"]["filters"]["lvl"] == {"max": 60}
    assert [type(c).__name__ for c in service.sent].count("Poe2SearchResultsCommand") == 1
    more = run(service.more(result.query_id))
    assert len(more.results) == 5 and not more.has_more
    # Honest User-Agent on every request.
    assert all(r.headers["user-agent"].startswith("WingmanAI/") for r in trade_site.requests)
    assert all("cookie" not in r.headers for r in trade_site.requests)


def test_empty_search_is_refused(service):
    with pytest.raises(NotFound):
        run(service.search(Poe2SearchSpec()))


def test_contact_copies_without_login_and_whispers_with_it(service, trade_site):
    _, result = run(service.search_text("ring life"))
    first = result.results[0].id
    copied = run(service.contact(first, hideout=False))
    assert copied.outcome == Poe2ContactOutcome.COPY and copied.whisper.startswith("@Seller0")
    assert trade_site.whispers == []

    run(service.login(" cookie123 "))
    assert service.status().logged_in and service.status().account == "Tester#1234"
    sent = run(service.contact(first, hideout=False))
    assert sent.outcome == Poe2ContactOutcome.SENT
    assert trade_site.whispers == [{"token": "token0"}]
    assert trade_site.requests[-1].headers["cookie"] == "POESESSID=cookie123"
    with pytest.raises(NotFound):
        run(service.contact("gone", hideout=True))

    # The login survives a restart; logging out forgets it.
    again = Poe2Service.for_tests(service.storage.folder)
    assert again.logged_in
    service.logout()
    assert not Poe2Service.for_tests(service.storage.folder).logged_in


def test_guest_cookie_is_not_a_login(service, trade_site):
    trade_site.logged_in = False
    with pytest.raises(TradeError):
        run(service.login("guest"))
    assert not service.logged_in


def test_rate_limited_search(service, trade_site):
    trade_site.status_for["/api/trade2/search/"] = (429, {"error": {"message": "slow"}}, {"Retry-After": "40"})
    with pytest.raises(RateLimited) as error:
        run(service.search_text("ring life"))
    assert error.value.seconds == 40
    assert service.limiter.remaining_block("search") > 39
    assert len([r for r in trade_site.requests if "/search/" in r.url.path]) == 1  # no retry loop


def test_trade_site_errors_carry_its_message(service, trade_site):
    trade_site.status_for["/api/trade2/search/"] = (400, {"error": {"code": 2, "message": "Invalid query"}}, {})
    with pytest.raises(TradeError, match="Invalid query"):
        run(service.search_text("ring life"))


def test_copied_item_and_price_check(service, trade_site):
    assert run(service.price_check()) is None
    service._on_clipboard(RARE_RING)
    copied = [c for c in service.sent if type(c).__name__ == "Poe2ItemCopiedCommand"]
    assert copied and copied[0].item.base_type == "Prismatic Ring"
    spec = service.last_item().spec
    assert spec.category == "accessory.ring"
    life = next(f for f in spec.stats if f.stat_id == "pseudo.pseudo_total_life")
    assert life.min is None and life.item_value == 52 and life.importance == Poe2Importance.MID
    assert life.scale and life.scale > 50

    check = run(service.price_check())
    assert check.item == "Rune Loop Prismatic Ring"
    assert check.count == 20 and check.total == 25
    assert (check.low, check.median, check.high) == ("1 exalted", "10.5 exalted", "20 exalted")
    weights = trade_site.searches[-1]["query"]["stats"]
    assert any(g["type"] == "weight" for g in weights)


def test_not_an_item(service):
    service._on_clipboard("just some text")
    assert service.last_item() is None
    with pytest.raises(NotFound):
        run(service.item("hello"))


def test_copied_armour_gets_its_defence_type(service):
    result = run(service.item(GLOVES))
    assert result.spec.defence == "ar_es"


def test_build_weighs_a_copied_item(service):
    profile = run(
        service.load_build(Poe2BuildRequest(url="https://example.org/b", title="B", text=fixture_text("build-guide.txt")))
    )
    assert profile.items and profile.stats
    result = run(service.item(MISREAD_SWORD))
    assert result.spec.sort_by == "dps"
    assert any(c.has for c in result.build_check) and any(not c.has for c in result.build_check)
    phys = next(f for f in result.spec.stats if f.stat_id == "explicit.stat_1509134228")
    assert phys.importance == Poe2Importance.HIGH
    strength = next(f for f in result.spec.stats if "Strength" in f.text)
    assert strength.importance == Poe2Importance.MID  # the build has it as nice to have
    fire = next(f for f in result.spec.stats if "Fire Damage" in f.text)
    assert fire.importance == Poe2Importance.OFF  # the build doesn't want it

    upgrade = run(service.upgrade_search("weapon.twosword"))
    assert upgrade.category == "weapon.twosword" and upgrade.stats
    assert all(f.scale for f in upgrade.stats if f.stat_id.startswith("explicit."))

    item = profile.items[0]
    mod = item.mods[0]
    changed = service.set_build_key(item.id, mod.id, not mod.is_key)
    assert next(m for i in changed.items if i.id == item.id for m in i.mods if m.id == mod.id).is_key != mod.is_key
    # Kept across a restart, gone when cleared.
    assert Poe2Service.for_tests(service.storage.folder).build() == changed
    service.clear_build()
    assert Poe2Service.for_tests(service.storage.folder).build() is None


def test_saved_searches_and_bookmarks_persist(service, trade_site):
    spec = run(service.parse("ring life 80")).spec
    saved = service.save_search(Poe2SaveSearchRequest(spec=spec))
    assert saved.name == "Ring · 1 Stats" and saved.league == "Conquerors of Wraeclast"
    result = run(service.search(spec))
    service.add_bookmark(result.results[0])
    service.add_bookmark(result.results[0])  # once only

    again = Poe2Service.for_tests(service.storage.folder)
    assert [s.id for s in again.saved()] == [saved.id]
    assert len(again.bookmarks()) == 1 and again.bookmarks()[0].saved_at
    again.delete_saved(saved.id)
    again.delete_bookmark(result.results[0].id)
    assert again.saved() == [] and again.bookmarks() == []
    with pytest.raises(NotFound):
        again.delete_saved("nope")


def test_a_saved_search_is_renamed_and_changed_under_its_id(service):
    spec = run(service.parse("ring life 80")).spec
    synced = []
    service.live.sync = lambda searches: synced.append([s.spec for s in searches])
    saved = service.save_search(Poe2SaveSearchRequest(spec=spec, live=True))

    renamed = service.update_saved(saved.id, Poe2SavedSearchUpdate(name="My ring"))
    assert renamed.id == saved.id and renamed.live and renamed.spec == spec
    other = run(service.parse("ring cold res 30")).spec
    changed = service.update_saved(saved.id, Poe2SavedSearchUpdate(spec=other))
    assert changed.name == "My ring" and changed.spec == other and changed.created == saved.created
    assert synced[-1] == [other]  # the live search reconnects with the new search

    again = Poe2Service.for_tests(service.storage.folder)
    assert [(s.id, s.name, s.live) for s in again.saved()] == [(saved.id, "My ring", True)]
    with pytest.raises(NotFound):
        service.update_saved("nope", Poe2SavedSearchUpdate(name="x"))


def test_settings_persist_and_status(service):
    status = service.update_settings(Poe2Settings(league="Standard", max_level=40))
    assert status.league == "Standard" and status.max_level == 40
    assert "Grinding Gear Games" in status.disclaimer
    assert not status.game_in_front  # PoE2 is not switched on
    assert Poe2Service.for_tests(service.storage.folder).settings.max_level == 40


def _fresh(tmp_path, trade_site, cached: bool) -> Poe2Service:
    """A service without trade data loaded; with `cached` the 6 h cache holds
    the fixture's copy (no network needed)."""
    import shutil

    from services.poe2.trade_data import ENDPOINTS
    from tests.poe2.conftest import FIXTURES

    svc = Poe2Service.for_tests(str(tmp_path / "fresh"), transport=trade_site.transport())
    if cached:
        os.makedirs(svc.storage.trade_data_dir, exist_ok=True)
        for name in ENDPOINTS:
            shutil.copy(os.path.join(FIXTURES, f"{name}.json"), svc.storage.trade_data_dir)
    svc.sent = []
    svc.send = svc.sent.append
    return svc


def _wait_for_data(svc: Poe2Service) -> None:
    if svc._loader is not None:
        svc._loader.join(timeout=30)


def test_enabled_loads_the_leagues_without_a_search(tmp_path, trade_site):
    svc = _fresh(tmp_path, trade_site, cached=True)
    before = svc.status()
    assert before.leagues == [] and not before.data_loaded and before.league is None

    svc.update_settings(Poe2Settings(enabled=True, clipboard=False, client_log=False))
    _wait_for_data(svc)
    status = svc.status()
    assert status.data_loaded and status.data_error is None
    assert "Conquerors of Wraeclast" in [l.id for l in status.leagues]
    assert status.league == "Conquerors of Wraeclast"  # the default, settings.league is None
    assert status.settings.league is None
    assert trade_site.requests == []  # from the cache
    last = [c for c in svc.sent if type(c).__name__ == "Poe2StatusChangedCommand"][-1]
    assert last.status.data_loaded and last.status.leagues
    svc.stop()


def test_disabled_stays_idle(tmp_path, trade_site):
    svc = _fresh(tmp_path, trade_site, cached=True)
    svc.start()
    svc.update_settings(Poe2Settings(max_level=50))
    assert svc._loader is None and not svc.status().data_loaded


def test_loading_in_the_background_says_why_it_failed(tmp_path, trade_site):
    trade_site.offline = True
    svc = _fresh(tmp_path, trade_site, cached=False)
    svc.update_settings(Poe2Settings(enabled=True, clipboard=False, client_log=False))
    _wait_for_data(svc)
    status = svc.status()
    assert not status.data_loaded and status.leagues == []
    assert "Could not load the trade site's data" in status.data_error
    last = [c for c in svc.sent if type(c).__name__ == "Poe2StatusChangedCommand"][-1]
    assert last.status.data_error == status.data_error

    # Switched on again (e.g. back online): it tries again.
    trade_site.offline = False
    for name in ("stats", "items", "static", "filters", "leagues"):
        trade_site.status_for[f"/api/trade2/data/{name}"] = (200, _fixture_json(name), {})
    svc.start()
    _wait_for_data(svc)
    assert svc.status().data_loaded and svc.status().data_error is None
    svc.stop()


def _fixture_json(name: str):
    import json

    from tests.poe2.conftest import FIXTURES

    with open(os.path.join(FIXTURES, f"{name}.json"), "rb") as f:
        return json.load(f)


def test_trade_whispers_from_the_log(service):
    from services.poe2.client_log import parse_line

    service._on_log_event(parse_line("1 2 [INFO Client 1] @From Buyer: Hi, I would like to buy your Ring"))
    service._on_log_event(parse_line("1 2 [INFO Client 1] @From Friend: gg"))
    assert [w.name for w in service.whispers()] == ["Buyer"]
    assert [type(c).__name__ for c in service.sent] == ["Poe2TradeWhisperCommand"]


def test_events_reach_subscribers_from_other_threads(service):
    import threading

    async def main():
        got = []
        done = asyncio.Event()

        def on_event(event):
            got.append(event)
            done.set()

        off = service.subscribe("item_copied", on_event)
        threading.Thread(target=service._on_clipboard, args=(RARE_RING,)).start()
        await asyncio.wait_for(done.wait(), 5)
        off()
        return got

    got = run(main())
    assert got[0].type == "item_copied" and got[0].data.item.name == "Rune Loop"


def test_live_hits(service):
    saved = service.save_search(Poe2SaveSearchRequest(spec=Poe2SearchSpec(type="Gold Ring")))
    service._on_live_hits(saved, service_listings(service))
    hits = service.live_hits()
    assert hits and hits[0].search_name == saved.name
    assert any(type(c).__name__ == "Poe2LiveHitCommand" for c in service.sent)


def service_listings(service):
    from tests.poe2.conftest import FakeTradeSite

    return FakeTradeSite().listings[:2]


def test_item_views_from_listings(trade_site):
    from api.interface import Poe2ItemView

    views = [from_listing(l, "Test") for l in trade_site.listings[:10]]
    assert any(v.sections for v in views)
    assert all(v.price_amount is not None for v in views)
    assert views[0].type_line == "Sapphire Ring" and views[0].seller == "SellerChar"
    implicit = next(s for s in views[0].sections if s.kind == "implicit")
    assert implicit.lines[0].text == "+23% to Cold Resistance"
    # The inventory size for the vendor view's tiles (a ring is 1x1).
    assert (views[0].width, views[0].height) == (1, 1)
    assert [Poe2ItemView.model_validate_json(v.model_dump_json()) for v in views] == views


def test_unreachable_trade_site(service, trade_site):
    trade_site.offline = True
    with pytest.raises(TradeError, match="Could not reach the trade site"):
        run(service.search_text("ring life"))


# --- search history, what the overlay shows, purchases, refining ------------------


def test_search_history_persists_and_collapses_repeats(service):
    run(service.search_text("ring life 80 2 div"))
    run(service.search_text("ring life 80 2 div"))  # the same search again: one entry
    run(service.search_text("belt life"))
    history = service.history()
    assert [h.summary.split(" · ")[0] for h in history] == ["Belt", "Ring"]
    assert history[1].total == 25 and history[1].league == "Conquerors of Wraeclast"
    assert "Life 80+" in history[1].summary and "≤ 2 divine" in history[1].summary
    ring_at = history[1].at
    run(service.search_text("ring life 80 2 div"))  # not right after: a new entry
    assert len(service.history()) == 3 and service.history()[0].at >= ring_at

    again = Poe2Service.for_tests(service.storage.folder)
    assert [h.id for h in again.history()] == [h.id for h in service.history()]
    service.delete_history(history[0].id)
    assert len(Poe2Service.for_tests(service.storage.folder).history()) == 2
    with pytest.raises(NotFound):
        service.delete_history("gone")


def test_search_history_keeps_fifty(service):
    for n in range(55):  # not through the trade site: its rate limit would slow this down
        service._add_history(Poe2SearchSpec(price={"max": n + 1}), "Standard", f"search {n}", 1)
    history = service.history()
    assert len(history) == 50 and history[0].spec.price.max == 55


def test_purchases_from_results_and_bookmarks(service):
    events = []

    async def listen():
        off = service.subscribe("purchase", events.append)
        _, result = await service.search_text("ring life 80 2 div")
        bought = service.add_purchase(result.results[2].id)
        await asyncio.sleep(0.05)
        off()
        return result, bought

    result, bought = run(listen())
    assert bought.item.id == "listing2" and bought.price_amount == 3 and bought.price_currency == "exalted"
    assert "Life 80+" in bought.search_summary
    assert [e.data.id for e in events] == [bought.id]
    assert [type(c).__name__ for c in service.sent][-1] == "Poe2PurchaseCommand"
    # The same listing again: the purchase that is there, no new event.
    assert service.add_purchase("listing2").id == bought.id
    assert sum(type(c).__name__ == "Poe2PurchaseCommand" for c in service.sent) == 1

    # A listing fetched by an older search and a bookmark work too.
    old = result.results[5]
    service._current = None
    service.add_bookmark(old.model_copy(update={"id": "kept"}))
    assert service.add_purchase(old.id).search_summary == bought.search_summary
    assert service.add_purchase("kept").search_summary is None
    with pytest.raises(NotFound):
        service.add_purchase("unknown")

    stored = Poe2Service.for_tests(service.storage.folder).purchases()
    assert [p.item.id for p in stored] == ["kept", old.id, "listing2"]
    service.delete_purchase(bought.id)
    assert len(service.purchases()) == 2
    with pytest.raises(NotFound):
        service.delete_purchase(bought.id)


def test_refine_changes_the_search_on_screen(service, trade_site):
    run(service.search_text("ring life 80 cold res 20"))
    parsed, result = run(service.refine("most life first, under 50 ex"))
    body = trade_site.searches[-1]
    assert body["sort"] == {"stat.pseudo.pseudo_total_life": "desc"}
    assert body["query"]["filters"]["trade_filters"]["filters"]["price"] == {"max": 50, "option": "exalted"}
    assert len(parsed.spec.stats) == 2
    assert type(service.sent[-1]).__name__ == "Poe2SearchResultsCommand"
    # Importance gets the stat's scale for the weights.
    parsed, _ = run(service.refine("life is a must"))
    life = parsed.spec.stats[0]
    assert life.importance == Poe2Importance.MUST and life.scale
    assert trade_site.searches[-1]["sort"] == {"stat.pseudo.pseudo_total_life": "desc"}
    # Without a search on screen it is a new search.
    fresh = Poe2Service.for_tests(service.storage.folder, transport=trade_site.transport())
    fresh.use_data(service._data)
    parsed, _ = run(fresh.refine("belt life"))
    assert parsed.spec.category == "accessory.belt"


def test_screen_context_only_while_the_results_show(service):
    from api.interface import Poe2View

    _, result = run(service.search_text("ring mana cold res"))
    service.set_view(Poe2View(screen="results", listing_ids=[r.id for r in result.results[1:9]]))
    assert len(service.view().listing_ids) == 6
    assert service.screen_context() is None  # PoE2 off, overlay closed
    service.update_settings(Poe2Settings(enabled=True, clipboard=False, client_log=False))
    assert service.screen_context() is None  # overlay closed
    service.set_overlay_open(True)
    block = service.screen_context()
    lines = block.splitlines()
    assert "Ring" in lines[1] and "25 found" in lines[1] and "cheapest first" in lines[1]
    assert lines[2].startswith("1. ") and len(lines) == 2 + 5  # five listings at most
    # listing1 is in view first: its mana line is a wanted mod.
    assert "+23 to maximum Mana" in lines[2]
    service.set_view(Poe2View(screen="bookmarks"))
    assert service.screen_context() is None
    service.stop()
