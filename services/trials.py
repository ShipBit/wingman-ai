"""Switches for measuring one change against the version without it.

``WINGMAN_OFF=held-sentence`` runs Core as if that change were not there. For
comparisons by us, not a setting: an entry goes away once its change has been
accepted.
"""

import os

HELD_SENTENCE = "held-sentence"
"""A sentence written next to a command is said once the command ran."""

SAY = "say"
"""A command call brings its confirmation along (the `say` field)."""


def off(change: str) -> bool:
    return change in (name.strip() for name in os.environ.get("WINGMAN_OFF", "").split(","))
