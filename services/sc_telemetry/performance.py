"""How the game has been running: a short history of its debug statistics, for trends.

The game sends these statistics (frame rate and times, video memory, ping, packet loss, data rates, the server's
frame rate, frame times and hitches) only while its option "Game Telemetry Debug Info" is on
(server.game.telemetry.debug.displayinfo), and refreshes them about once a second. The live view (live.py, group
performance) shows them as they are now; this keeps one sample a second of each number, so a screen can draw how it
went, the way a task manager does.

A value the game leaves out (no GPU time, no server yet) is kept as None, never as zero: a trend shows a gap there.
The history also covers menus and loading screens, where the rest of the telemetry says nothing, and starts
again when the game does or when the statistics were gone for more than half a minute.
"""

from __future__ import annotations

import math
from collections import deque
from typing import Any, Optional

from services.sc_telemetry import live

GROUP = "performance"
INTERVAL_SECONDS = 1.0
"""The game refreshes the statistics about once a second; sampling faster would only repeat values."""
HISTORY_SECONDS = 600
MAX_MARKS = 50

REPORTING = "reporting"
"""The game sends the statistics."""
SWITCHED_OFF = "off"
"""The game sends telemetry without them: its option Game Telemetry Debug Info is off."""
NO_GAME = "no_game"
"""No telemetry at all."""
STALE_SECONDS = 5.0
"""Without a frame for this long the game is taken to be gone."""
NEW_RUN_SECONDS = 30.0
"""Statistics that come back after this long are a new run's (the game was started again, or its option was off for
a while): the history starts over, so one run's lowest and average never mix with another's. A stream that only
reconnects is back sooner."""

LIMITS = {"vram": "vram_budget"}
"""A value that has a ceiling of its own, and the value that carries it."""


def metrics() -> list[dict]:
    """The numbers of the performance group, as the catalog describes them, in its order."""
    return [field for field in live.catalog()
            if field["group"] == GROUP and "path" in field and field.get("kind") in ("Scalar", "Count")]


def _shown(field: dict, frame: dict) -> Optional[float]:
    """The value in the unit the view shows, or None where the frame has none."""
    number, _ = live.numbers(field, live.value_of(field, frame))
    return number


class PerformanceHistory:
    """One sample a second of every number, the shard changes among them, and whether the game reports at all."""

    def __init__(self, seconds: int = HISTORY_SECONDS) -> None:
        self._rows: deque[tuple[float, dict[str, Optional[float]]]] = deque(
            maxlen=int(seconds / INTERVAL_SECONDS))
        self._marks: deque[dict] = deque(maxlen=MAX_MARKS)
        self._shard: Optional[str] = None
        self._frame_at: Optional[float] = None
        self._reporting = False
        self._latest: dict = {}

    def clear(self) -> None:
        self._rows.clear()
        self._marks.clear()
        self._shard = None
        self._frame_at = None
        self._reporting = False
        self._latest = {}

    def seen(self, t: float, reporting: bool) -> None:
        """A frame came, with the statistics or without. For every frame: it costs nothing."""
        self._frame_at = t
        self._reporting = reporting

    def due(self, t: float) -> bool:
        """Whether the next sample is due; the caller then hands the frame to sample()."""
        return not self._rows or t - self._rows[-1][0] >= INTERVAL_SECONDS

    def sample(self, frame: dict, t: float) -> None:
        """Keeps this frame's statistics as the sample of this second. `frame` as schema.raw_frame gives it:
        numbers at zero are there, values the game left out are not."""
        debug = live.at(frame, "game.debug")
        self.seen(t, isinstance(debug, dict))
        if not self._reporting or not self.due(t):
            return
        if self._rows and t - self._rows[-1][0] > NEW_RUN_SECONDS:
            self._rows.clear()
            self._marks.clear()
            self._shard = None
        self._latest = {"game": {"debug": debug}}
        # The id decides: the game sends the name on its own, so it can come later, drop out or be another shard's too.
        shard = (debug.get("shard_id") or "").strip()
        if shard and shard != self._shard:
            if self._shard:
                name = (debug.get("shard_name") or "").strip()
                self._marks.append({"time": t, "kind": "shard", "text": name or shard})
            self._shard = shard
        self._rows.append((t, {field["id"]: _shown(field, self._latest) for field in metrics()}))

    def state(self, now: float) -> str:
        if self._frame_at is None or now - self._frame_at > STALE_SECONDS:
            return NO_GAME
        return REPORTING if self._reporting else SWITCHED_OFF

    def trends(self, now: float, seconds: float = 60) -> dict:
        """Every number over the last `seconds` (at most the whole history): the sample times once, and for each
        number its values at those times with what it is now and its lowest, average and highest."""
        seconds = min(float(HISTORY_SECONDS), max(INTERVAL_SECONDS, float(seconds)))
        state = self.state(now)
        rows = [row for row in self._rows if row[0] >= now - seconds]
        latest = self._latest if state == REPORTING else {}
        series = []
        for field in metrics():
            values = [row[1].get(field["id"]) for row in rows]
            known = [value for value in values if value is not None]
            current = live.value_of(field, latest) if latest else None
            number, _ = live.numbers(field, current)
            limit = _shown(_field(LIMITS[field["id"]]), latest) if field["id"] in LIMITS and latest else None
            series.append({
                "id": field["id"],
                "label": field["label"],
                "long_label": field.get("long_label") or field["label"],
                "unit": field.get("unit"),
                "precision": int(field.get("precision", 0)),
                "value": live.format_value(field, current),
                "number": number,
                "minimum": min(known) if known else None,
                "average": math.fsum(known) / len(known) if known else None,
                "maximum": max(known) if known else None,
                "limit": limit,
                "values": values,
            })
        return {
            "state": state,
            "seconds": seconds,
            "interval_seconds": INTERVAL_SECONDS,
            "now": now,
            "times": [row[0] for row in rows],
            "series": series,
            "marks": [dict(mark) for mark in self._marks if mark["time"] >= now - seconds],
            "shard": _text("shard", latest),
            "shard_id": _text("shard_id", latest),
            "universe_time": _text("universe_time", latest),
        }

    def summary(self, now: float, seconds: float = 60) -> list[dict[str, Any]]:
        """The numbers the game reports now, each with its trend figures: for a Wingman to talk about."""
        return [entry for entry in self.trends(now, seconds)["series"] if entry["number"] is not None]


def _field(field_id: str) -> dict:
    return next(field for field in live.catalog() if field["id"] == field_id)


def _text(field_id: str, frame: dict) -> Optional[str]:
    value = live.value_of(_field(field_id), frame) if frame else None
    return str(value).strip() or None if value is not None else None
