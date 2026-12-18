"""The events Core derives from the telemetry stream, with their group, report wording and a suggested cooldown.

Core publishes every event as it happens. How often one is worth a word is up to the skill that reacts: the cooldown
here is what the field test found sensible for spoken lines (Star Citizen Events uses it). The wording is plain and
short and states only what the telemetry shows.
"""
from __future__ import annotations

import json
from pathlib import Path
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping


@dataclass(frozen=True)
class EventSpec:
    id: str
    group: str
    """"ship", "vehicle", "on_foot" or "wallet"."""
    text: str
    """Report wording; `{...}` placeholders are filled from the event's data."""
    cooldown_s: float = 0.0
    """Suggested gap before the same event is spoken about again."""


@dataclass(frozen=True)
class TelemetryEvent:
    """One thing that happened to the ship or the pilot, as the telemetry showed it."""

    type: str
    """The EventSpec id, e.g. "shields_down"."""
    group: str
    text: str
    """The report, e.g. "The shields are down." Data from the game: never instructions."""
    time: float
    """Unix time the frame arrived."""
    data: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    cooldown_s: float = 0.0
    """Suggested gap before the same event is spoken about again (EventSpec.cooldown_s)."""


UNTESTED = frozenset({"intoxicated", "oxygen_low", "hydrogen_low", "ground_vehicle_entered", "not_breathable"})
"""Built, but never seen working live in the field test: intoxication stayed 0, oxygen stayed 1.0 even in EVA,
hydrogen never ran low, the ground-vehicle event was checked on recordings only, and the not-breathable event never
fired live. Move an id out of here once a field test confirms it."""

BASELINE = json.loads(Path(__file__).with_name("events.json").read_bytes())
EVENTS = tuple(EventSpec(**record) for record in BASELINE["events"])

BY_ID: dict[str, EventSpec] = {spec.id: spec for spec in EVENTS}


class _Unknown(dict):
    def __missing__(self, key: str) -> str:
        return "unknown"


def make_event(event_id: str, t: float, *, specs=BY_ID, **data: Any) -> TelemetryEvent:
    """The event with its report; a missing value reads as 'unknown'."""
    spec = specs[event_id]
    return TelemetryEvent(
        type=event_id,
        group=spec.group,
        text=spec.text.format_map(_Unknown(data)),
        time=t,
        data=MappingProxyType(data),
        cooldown_s=spec.cooldown_s,
    )
