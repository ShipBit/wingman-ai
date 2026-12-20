"""Sample telemetry for each view and focus, for building cockpits without the game.

The cockpit editor needs believable values in every state, also when Star Citizen is not running, on a Mac, or for
a user who never switched dev mode on. Each state takes one moment of a simulator scenario (simulator.py), so the
values are shaped and timed like the live game's, and renders it the way the reader would deliver it. Nothing here
touches the telemetry service: a preview is a pure function of the state asked for.
"""

from __future__ import annotations

from typing import Optional

from services.sc_telemetry.simulator import render, timeline
from services.sc_telemetry.situation import FOCUSES, VIEWS

# (view, focus) -> (scenario, beat, how far into the beat). Each is a moment that shows that state at its most typical.
MOMENTS: dict[tuple[str, Optional[str]], tuple[str, int, float]] = {
    ("on_foot", None): ("demo", 1, 0.5),       # walking to the hangar, contract tracked
    ("on_foot", "eva"): ("eva", 2, 0.5),       # drifting along the hull
    ("on_foot", "combat"): ("tour", 36, 0.4),  # suit breach, health falling
    ("on_foot", "downed"): ("tour", 37, 0.5),  # incapacitated
    ("ship", None): ("demo", 12, 0.5),         # cruising over Area18
    ("ship", "landing"): ("demo", 18, 0.5),    # gear deploying on approach
    ("ship", "quantum"): ("transit", 3, 0.3),  # quantum travel with distance and ETA
    ("ship", "combat"): ("combat", 7, 0.5),    # shields down, hull hit
}
DELAY = 8.0


def states() -> list[tuple[str, Optional[str]]]:
    """Every view and focus the cockpit has, in the order the dock shows them."""
    return [(view, focus) for view in VIEWS for focus in (None, *FOCUSES[view])]


def frame(view: str, focus: Optional[str] = None) -> dict:
    """The frame the game sends in a typical moment of this view and focus. ValueError for an unknown state."""
    try:
        scenario, beat, fraction = MOMENTS[(view, focus or None)]
    except KeyError:
        raise ValueError(f"no preview for {view} / {focus}") from None
    line = timeline(scenario, DELAY)
    start, duration, *_ = line.spans[beat]
    t = start + duration * fraction
    return render(line.at(t), None)
