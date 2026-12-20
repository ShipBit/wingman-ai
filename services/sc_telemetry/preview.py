"""Sample telemetry for each mode and situation, for building cockpits without the game.

The cockpit editor needs believable values in every state, also when Star Citizen is not running, on a Mac, or for
a user who never switched dev mode on. Each state takes one moment of a simulator scenario (simulator.py), so the
values are shaped and timed like the live game's, and renders it the way the reader would deliver it. Nothing here
touches the telemetry service: a preview is a pure function of the state asked for.
"""

from __future__ import annotations

from typing import Optional

from services.sc_telemetry.simulator import render, timeline
from services.sc_telemetry.situation import MODES, SITUATIONS

# (mode, situation) -> (scenario, beat, how far into the beat). Each is a moment that shows that state at its most
# typical; the simulator's controller plays the same beat over and over for that state (simulator_control.show).
MOMENTS: dict[tuple[str, Optional[str]], tuple[str, int, float]] = {
    ("on_foot", None): ("demo", 1, 0.5),             # walking to the hangar, contract tracked
    ("on_foot", "combat"): ("on-foot-combat", 3, 0.5),  # hit again, health falling
    ("ship", None): ("demo", 12, 0.5),               # cruising over Area18
    ("ship", "landing"): ("demo", 18, 0.5),          # gear deploying on approach
    ("ship", "quantum"): ("transit", 3, 0.3),        # quantum travel with distance and ETA
    ("ship", "combat"): ("combat", 7, 0.5),          # shields down, hull hit
    ("turret", None): ("turret", 4, 0.5),            # firing from the top turret, locked on
    ("ground_vehicle", None): ("hover-bike", 5, 0.5),  # full throttle on a hover bike
}
DELAY = 8.0


def states() -> list[tuple[str, Optional[str]]]:
    """Every mode and situation the cockpit has, in the order the dock shows them."""
    return [(mode, situation) for mode in MODES for situation in (None, *SITUATIONS[mode])]


def frame(mode: str, situation: Optional[str] = None) -> dict:
    """The frame the game sends in a typical moment of this mode and situation. ValueError for an unknown state."""
    try:
        scenario, beat, fraction = MOMENTS[(mode, situation or None)]
    except KeyError:
        raise ValueError(f"no preview for {mode} / {situation}") from None
    line = timeline(scenario, DELAY)
    start, duration, *_ = line.spans[beat]
    t = start + duration * fraction
    return render(line.at(t), None)


def gamelog(mode: str, situation: Optional[str] = None) -> tuple[dict, list]:
    """The Game.log of the same moment: the scenario's records up to its beat, dated as if it played up to now
    (simulator_control.SimulatedGameLog). ValueError for an unknown state."""
    import time

    from services.sc_telemetry.simulator_control import SimulatedGameLog

    try:
        scenario, beat, fraction = MOMENTS[(mode, situation or None)]
    except KeyError:
        raise ValueError(f"no preview for {mode} / {situation}") from None
    line = timeline(scenario, DELAY)
    start, duration, *_ = line.spans[beat]
    moment, now = start + duration * fraction, time.time()
    log = SimulatedGameLog()
    for begin, _, item, _, _ in line.spans[: beat + 1]:
        for record in item.records:
            log.write(record, now - (moment - begin))
    return log.state(), log.recent()
