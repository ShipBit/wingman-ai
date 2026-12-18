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
