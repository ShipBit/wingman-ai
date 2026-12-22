"""Wingman's mark on a cockpit outside the app: on the free plan, never on a paid one."""

import pytest

from services.attribution import SIGN_IN_GRACE, cockpit_attribution

LATER = SIGN_IN_GRACE + 1


@pytest.mark.parametrize(
    "plan, signed_in, was_signed_in, uptime, shown",
    [
        ("Free", True, True, 1, True),
        ("Pro", True, True, LATER, False),
        ("ultra", True, True, LATER, False),
        # The overlay is up before the app has signed in: a paying streamer never sees the mark.
        ("Free", False, False, 1, False),
        # Not signing in, or signing out, does not take it away.
        ("Free", False, False, LATER, True),
        ("Free", False, True, 1, True),
    ],
)
def test_who_carries_the_mark(plan, signed_in, was_signed_in, uptime, shown):
    assert cockpit_attribution(plan, signed_in, was_signed_in, uptime) is shown
