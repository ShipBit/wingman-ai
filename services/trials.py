"""Switches for measuring one change against the version without it.

``WINGMAN_OFF=instant-command`` runs Core as if that change were not there. For
comparisons by us, not a setting: an entry goes away once its change has been
accepted.
"""

import os

INSTANT_COMMAND = "instant-command"
"""An instant command that breaks is told, and a long one says at once that it runs."""


def off(change: str) -> bool:
    return change in (name.strip() for name in os.environ.get("WINGMAN_OFF", "").split(","))
