"""The /poe2 REST API the client uses, in process (no port, no network)."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services.poe2.api import create_router
from services.poe2.live_search import parse_message
from tests.poe2.test_items import RARE_RING


@pytest.fixture
def client(service):
    app = FastAPI()
    app.include_router(create_router(lambda: service))
    return TestClient(app)


def test_status_and_settings(client):
    status = client.get("/poe2/status").json()
    assert status["data_loaded"] and status["league"] == "Conquerors of Wraeclast"
    assert status["leagues"][0]["id"] == "Conquerors of Wraeclast"
    settings = status["settings"] | {"max_level": 50, "listing_status": "online"}
    assert client.put("/poe2/settings", json=settings).json()["max_level"] == 50
    partial = client.put("/poe2/settings", json={"clipboard": False}).json()["settings"]
    assert partial["max_level"] == 50 and partial["listing_status"] == "online" and not partial["clipboard"]
    cleared = client.put("/poe2/settings", json={"max_level": None}).json()["settings"]
    assert cleared["max_level"] is None and cleared["clipboard"] is False


def test_parse_search_more_contact(client, trade_site):
    parsed = client.post("/poe2/parse", json={"text": "ring life 80 2 div"}).json()
    assert parsed["spec"]["category"] == "accessory.ring" and parsed["unrecognized"] == []
    found = client.post("/poe2/search", json={"spec": parsed["spec"]}).json()
    assert found["total"] == 25 and found["has_more"]
    more = client.post("/poe2/search/more", json={"query_id": found["query_id"]}).json()
    assert len(more["results"]) == 5
    contact = client.post(
        "/poe2/contact", json={"listing_id": found["results"][0]["id"], "hideout": False}
    ).json()
    assert contact == {"outcome": "copy", "whisper": "@Seller0 Hi, I would like to buy your item"}
    assert client.post("/poe2/contact", json={"listing_id": "x", "hideout": True}).status_code == 404


def test_errors_map_to_status_codes(client, service, trade_site):
    trade_site.status_for["/api/trade2/search/"] = (429, {}, {"Retry-After": "12"})
    r = client.post("/poe2/search", json={"spec": {"category": "accessory.ring"}})
    assert r.status_code == 429 and r.headers["retry-after"] == "12"
    assert r.json()["retry_after"] == 12 and "12 s" in r.json()["detail"]
    service.limiter._blocked_until.clear()  # or the next search waits out the 12 s
    trade_site.status_for["/api/trade2/search/"] = (400, {"error": {"message": "Invalid query"}}, {})
    r = client.post("/poe2/search", json={"spec": {"category": "accessory.ring"}})
    assert r.status_code == 502 and r.json()["detail"] == "Invalid query"
    assert client.post("/poe2/item", json={"text": "not an item"}).status_code == 404
    trade_site.logged_in = False
    assert client.post("/poe2/session", json={"poesessid": "guest"}).status_code == 401


def test_item_slots_stats_saved_bookmarks(client):
    item = client.post("/poe2/item", json={"text": RARE_RING}).json()
    assert item["item"]["base_type"] == "Prismatic Ring" and item["build_check"] == []
    assert client.get("/poe2/item").json()["item"]["name"] == "Rune Loop"
    mods = client.get("/poe2/slot-mods", params={"category": "armour.gloves", "defence": "ar"}).json()
    assert mods[0] == {**mods[0], "stat_id": "pseudo.pseudo_total_life", "kind": "common"}
    stats = client.get("/poe2/stats", params={"q": "cold res"}).json()
    assert stats and "Cold Resistance" in stats[0]["text"]

    saved = client.post("/poe2/saved", json={"spec": item["spec"], "name": "My ring"}).json()
    assert client.get("/poe2/saved").json()[0]["name"] == "My ring"
    renamed = client.put(f"/poe2/saved/{saved['id']}", json={"name": "Ring for the witch"}).json()
    assert renamed["id"] == saved["id"] and renamed["spec"] == saved["spec"]
    assert client.put("/poe2/saved/nope", json={"name": "x"}).status_code == 404
    assert client.delete(f"/poe2/saved/{saved['id']}").status_code == 200
    assert client.delete(f"/poe2/saved/{saved['id']}").status_code == 404

    found = client.post("/poe2/search", json={"spec": item["spec"]}).json()
    marks = client.post("/poe2/bookmarks", json=found["results"][0]).json()
    assert len(marks) == 1 and client.get("/poe2/bookmarks").json() == marks
    assert client.delete(f"/poe2/bookmarks/{marks[0]['id']}").json() == []


def test_build_endpoints(client):
    from tests.poe2.conftest import fixture_text

    assert client.get("/poe2/build").json() is None
    build = client.post(
        "/poe2/build", json={"url": "https://example.org", "title": "Guide", "text": fixture_text("build-guide.txt")}
    ).json()
    item = next(i for i in build["items"] if i["category"] == "weapon.twosword")
    mod = next(m for m in item["mods"] if m["stat_id"])
    flipped = client.put(f"/poe2/build/{item['id']}/mods/{mod['id']}/key", json={"key": not mod["is_key"]})
    assert flipped.status_code == 200
    upgrade = client.get("/poe2/build/upgrade", params={"category": "weapon.twosword"}).json()
    assert upgrade["category"] == "weapon.twosword"
    assert client.post("/poe2/build", json={"url": "u", "title": "t", "text": "nothing"}).status_code == 404
    client.delete("/poe2/build")
    assert client.get("/poe2/build").json() is None


def test_live_messages():
    assert parse_message('{"new": ["a", "b"]}') == ["a", "b"]
    assert parse_message('{"result": "token"}') == ["token"]
    assert parse_message("not json") == [] and parse_message("[1]") == []


def test_history_view_purchases(client, service):
    found = client.post("/poe2/search", json={"spec": {"category": "accessory.ring"}}).json()
    history = client.get("/poe2/history").json()
    assert len(history) == 1 and history[0]["total"] == 25 and history[0]["summary"] == "Ring"
    assert set(history[0]) == {"id", "at", "league", "spec", "summary", "total"}
    assert client.delete(f"/poe2/history/{history[0]['id']}").status_code == 200
    assert client.get("/poe2/history").json() == []
    assert client.delete("/poe2/history/gone").status_code == 404

    ids = [r["id"] for r in found["results"][:3]]
    assert client.put("/poe2/view", json={"screen": "results", "listing_ids": ids}).status_code == 200
    assert service.view().listing_ids == ids

    bought = client.post("/poe2/purchases", json={"listing_id": ids[1]}).json()
    assert bought["item"]["id"] == ids[1] and bought["price_amount"] == 2
    assert bought["search_summary"] == "Ring"
    assert client.get("/poe2/purchases").json()[0]["id"] == bought["id"]
    assert client.post("/poe2/purchases", json={"listing_id": "nope"}).status_code == 404
    assert client.delete(f"/poe2/purchases/{bought['id']}").status_code == 200
    assert client.delete(f"/poe2/purchases/{bought['id']}").status_code == 404
    assert client.get("/poe2/purchases").json() == []
