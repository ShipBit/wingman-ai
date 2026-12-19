"""Which build offers a feature: internal is before unstable, unstable before production."""

import pytest

from services import build_channel, features


@pytest.mark.parametrize(
    ("released_on", "channel", "offered"),
    [
        (("internal",), "internal", True),
        (("internal",), "unstable", False),
        (("internal",), "production", False),
        (("unstable",), "internal", True),
        (("unstable",), "unstable", True),
        (("unstable",), "production", False),
        (None, "production", True),
    ],
)
def test_internal_offers_what_unstable_offers_and_what_is_only_for_internal(
    monkeypatch, released_on, channel, offered
):
    monkeypatch.setattr(build_channel, "CHANNEL", channel)
    monkeypatch.setattr(features, "RELEASED_ON", {} if released_on is None else {"some_feature": released_on})

    assert features.released("some_feature") is offered


def test_a_source_checkout_offers_everything_that_is_built():
    assert build_channel.CHANNEL == "internal"
