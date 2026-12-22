"""Whether a cockpit shown outside the app (on a tablet, in OBS) carries Wingman's mark: on the free plan it does."""

PAID_PLANS = ("pro", "ultra")
SIGN_IN_GRACE = 90.0
"""Seconds after Core's start in which nobody signed in yet means "not known", not "free": a paying streamer's
overlay is up before the app has signed in."""


def cockpit_attribution(plan: str, signed_in: bool, was_signed_in: bool, uptime: float) -> bool:
    """`was_signed_in`: somebody signed in since Core started. Signing out does not take the mark away."""
    if signed_in:
        return plan.lower() not in PAID_PLANS
    return was_signed_in or uptime > SIGN_IN_GRACE
