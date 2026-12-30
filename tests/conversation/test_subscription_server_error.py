"""When the subscription's backend answered 502 or 503, the Wingman stayed
silent and only the log said why. The user is told now."""

from types import SimpleNamespace

import pytest

import providers.wingman_subscription as subscription_module
from providers.wingman_subscription import WingmanSubscription

FALLBACK = "The Wingman server cannot answer right now. Please try again in a moment."


def no_json():
    raise ValueError("not JSON")


@pytest.mark.parametrize(
    "status, body, toast",
    [
        (
            502,
            lambda: {"message": "The model is temporarily unavailable. Please try again shortly."},
            "The model is temporarily unavailable. Please try again shortly.",
        ),
        (503, no_json, FALLBACK),
        (500, lambda: {}, FALLBACK),
        (504, lambda: ["odd"], FALLBACK),
    ],
)
def test_a_server_error_is_told_to_the_user(monkeypatch, status, body, toast):
    response = SimpleNamespace(status_code=status, text="<html>Bad Gateway</html>", json=body)
    monkeypatch.setattr(subscription_module.backend_http, "post", lambda **_: response)
    shown, logged = [], []
    ws = WingmanSubscription.__new__(WingmanSubscription)
    ws.settings = SimpleNamespace(base_url="http://backend")
    ws.secret_keeper = SimpleNamespace(secrets={})
    ws.timeout = 1
    ws.printr = SimpleNamespace(
        print=lambda text, color, server_only: logged.append((text, server_only)),
        toast_warning=shown.append,
    )

    assert ws.ask(messages=[], deployment="fast") is None
    assert shown == [toast]
    assert logged == [(f"Server Error {status}: <html>Bad Gateway</html>", True)]
