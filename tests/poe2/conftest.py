"""Path of Exile 2 tests run on a copy of the trade site's data (fixtures/), never
on the network."""

import os

import pytest

from services.poe2.trade_data import ENDPOINTS, TradeData

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def fixture_text(name: str) -> str:
    with open(os.path.join(FIXTURES, name), "r", encoding="utf-8") as f:
        return f.read()


@pytest.fixture(scope="session")
def data() -> TradeData:
    blobs = {}
    for name in ENDPOINTS:
        with open(os.path.join(FIXTURES, f"{name}.json"), "rb") as f:
            blobs[name] = f.read()
    return TradeData.from_blobs(blobs)


@pytest.fixture(scope="session")
def parser(data):
    from services.poe2.query_parser import QueryParser

    return QueryParser(data)


class FakeTradeSite:
    """pathofexile.com's trade API as an httpx.MockTransport. Every listing of
    the fixture comes back for every search; prices and whisper tokens are set
    per test."""

    def __init__(self):
        import copy
        import json

        with open(os.path.join(FIXTURES, "listings.json"), "rb") as f:
            listings = json.load(f)["result"]
        self.listings = []
        for i in range(25):  # more than one page
            listing = copy.deepcopy(listings[i % len(listings)])
            listing["id"] = f"listing{i}"
            listing["listing"]["price"] = {"type": "~b/o", "amount": i + 1, "currency": "exalted"}
            listing["listing"]["whisper"] = f"@Seller{i} Hi, I would like to buy your item"
            listing["listing"]["whisper_token"] = f"token{i}"
            self.listings.append(listing)
        self.requests = []
        self.searches = []
        self.whispers = []
        self.status_for = {}
        """path prefix -> (status, body, headers) to answer instead."""
        self.logged_in = True
        self.offline = False

    def transport(self):
        import httpx

        return httpx.MockTransport(self.handle)

    def handle(self, request):
        import json

        import httpx

        path = request.url.path
        self.requests.append(request)
        if self.offline:
            raise httpx.ConnectError("offline", request=request)
        for prefix, (status, body, headers) in self.status_for.items():
            if path.startswith(prefix):
                return httpx.Response(status, json=body, headers=headers)
        limits = {"X-Rate-Limit-Rules": "Ip", "X-Rate-Limit-Ip": "30:10:60", "X-Rate-Limit-Ip-State": "1:10:0"}
        if path.startswith("/api/trade2/search/"):
            body = json.loads(request.content)
            self.searches.append(body)
            ids = [l["id"] for l in self.listings]
            return httpx.Response(200, json={"id": "Q1", "result": ids, "total": len(ids)}, headers=limits)
        if path.startswith("/api/trade2/fetch/"):
            wanted = path.rsplit("/", 1)[-1].split(",")
            by_id = {l["id"]: l for l in self.listings}
            return httpx.Response(200, json={"result": [by_id.get(i) for i in wanted]}, headers=limits)
        if path == "/api/trade2/whisper":
            self.whispers.append(json.loads(request.content))
            return httpx.Response(200, json={"success": True}, headers=limits)
        if path.startswith("/api/trade2/exchange/"):
            want = json.loads(request.content)["query"]["want"][0]
            rate = 400.0 if want == "divine" else 0.2
            offers = {
                str(n): {"listing": {"offers": [{"exchange": {"amount": rate * 2}, "item": {"amount": 2}}]}}
                for n in range(3)
            }
            return httpx.Response(200, json={"result": offers}, headers=limits)
        if path == "/my-account":
            if not self.logged_in:
                return httpx.Response(302, headers={"Location": "https://www.pathofexile.com/login"})
            return httpx.Response(200, text='<a href="/account/view-profile/Tester%231234">me</a>')
        return httpx.Response(404, json={"error": {"code": 2, "message": "Unknown path"}})


@pytest.fixture
def trade_site():
    return FakeTradeSite()


@pytest.fixture
def service(tmp_path, data, trade_site):
    """A PoE2 service of its own: app data in tmp_path, the fake trade site, no
    clipboard, events collected in `service.sent`."""
    from services.poe2.service import Poe2Service

    svc = Poe2Service.for_tests(str(tmp_path / "poe2"), transport=trade_site.transport())
    svc.use_data(data)
    svc.sent = []
    svc.send = svc.sent.append
    yield svc
    svc.stop()
