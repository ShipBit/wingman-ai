"""The live telemetry view: every value the game sends, named and formatted for people.

Labels, units and display rules come from CIG's field catalog (proto/fields.toml, unchanged from the SDK);
the formatting below is Wingman's own and follows the rules the catalog describes in its header: a sentinel
first, then the transform, the deadband, the summary, the precision and the unit. Fields that need more than
a plain path (repeated fields, sums, lookups) are read by the extractors here, named as in the catalog.

The client polls `view()` while the live view is open; nothing is computed while nobody looks.
"""

from __future__ import annotations

import json
import math
import time
import tomllib
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Optional

from services.sc_telemetry.normalize import NO_PLANET_ALTITUDE

CATALOG = Path(__file__).with_name("proto") / "fields.toml"
NO_DATA = "—"

GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # (group id, the catalog paths and extractors that belong to it, longest prefix wins). A group is one thing a
    # player looks at, so the client can give each its own instrument and a panel can show or leave out whole
    # groups for what the player is doing (services/sc_telemetry/situation.py).
    ("flight", ("vehicle.state.flight.instruments.speed", "vehicle.state.flight.instruments.heading", "vehicle.state.flight.instruments.g_meter", "vehicle.state.flight.instruments.boost", "vehicle.state.flight.state",
                "vehicle.state.master_mode")),
    ("altitude", ("vehicle.state.flight.instruments.altitude", "vehicle.state.flight.instruments.radar_altitude", "vehicle.state.flight.instruments.vertical_speed_indicator",
                  "vehicle.state.flight.instruments.atmospheric_density")),
    ("fuel", ("vehicle.state.flight.instruments.hydrogen_fuel", "vehicle.state.flight.instruments.quantum_fuel", "vehicle.state.flight.instruments.boost.reserves")),
    # Can the ship take it: hull, shields and the lights that say something is hitting it.
    ("defense", ("vehicle.state.health", "vehicle.state.shields", "ShieldFace", "vehicle.state.annunciators.shld",
                 "vehicle.state.annunciators.hit", "vehicle.state.annunciators.misl",
                 "vehicle.state.annunciators.prox")),
    ("systems", ("vehicle.state.annunciators",)),
    ("power", ("vehicle.state.power", "AllPowerOn")),
    ("quantum", ("vehicle.state.quantum_travel",)),
    ("weapons", ("weapons", "CountermeasureAmount", "ReadyWeaponCount", "TotalWeaponCount", "ActivePresetName")),
    ("assists", ("vehicle.state.flight.settings", "FirstPresent")),
    # Which vehicle, its lights and doors: for the header, not an instrument.
    ("vehicle", ("vehicle.state",)),
    ("vitals", ("actor.vitals",)),
    # The wire format puts gravity and pressure in vitals; they describe the surroundings.
    ("environment", ("actor.environment", "actor.vitals.gravity", "actor.vitals.pressure")),
    ("location", ("LocationLocal", "LocationSystem", "LocationJurisdiction", "actor.state.location",
                  "actor.state.crime_stat")),
    # The tracked contract: Wingman's own fields (OWN_FIELDS), the catalog has none for it.
    ("contract", ("actor.state.tracked_contract", "ContractProgress", "ContractTimeLeft")),
    # Who and how: name, wallet, seat, locomotion and operator mode.
    ("player", ("actor.state",)),
    # How the game runs: the player's computer, the connection, the server. Only while the game's own option
    # "Game Telemetry Debug Info" is on, and in no panel of its own: a tile shows it where the player puts one.
    ("performance", ("game.debug", "UniverseClock")),
)
"""The groups of the view in their order. Force feedback is left out: it means nothing to a player and stays in
the raw frame."""


OWN_FIELDS: tuple[dict, ...] = (
    {"id": "contract_title", "path": "actor.state.tracked_contract.details.title", "label": "CONTRACT",
     "long_label": "Tracked Contract", "kind": "Enum"},
    {"id": "contract_giver", "path": "actor.state.tracked_contract.details.giver_name", "label": "GIVER",
     "long_label": "Contract Giver", "kind": "Enum"},
    {"id": "contract_objective", "path": "actor.state.tracked_contract.details.current_objective.text",
     "label": "OBJECTIVE", "long_label": "Current Objective", "kind": "Enum"},
    {"id": "contract_progress", "extract": "ContractProgress", "label": "PROGRESS", "long_label": "Objectives Done",
     "kind": "Enum"},
    {"id": "contract_left", "extract": "ContractTimeLeft", "label": "TIME LEFT", "long_label": "Contract Time Left",
     "kind": "Scalar", "summarize": "duration"},
    {"id": "vram_budget", "path": "game.debug.vram.budget_mb", "label": "VRAM MAX",
     "long_label": "Video Memory Budget", "unit": "MB", "kind": "Count"},
    {"id": "net_in", "path": "game.debug.network.bits_per_second_in", "label": "NET IN",
     "long_label": "Data Rate In", "unit": "kbit/s", "kind": "Scalar", "precision": 0,
     "transform": {"multiply": 0.001}},
    {"id": "net_out", "path": "game.debug.network.bits_per_second_out", "label": "NET OUT",
     "long_label": "Data Rate Out", "unit": "kbit/s", "kind": "Scalar", "precision": 0,
     "transform": {"multiply": 0.001}},
    {"id": "server_frame_min", "path": "game.debug.server.min_frame_time_ms", "label": "SRV MIN",
     "long_label": "Server Frame Time, Shortest", "unit": "ms", "kind": "Scalar", "precision": 1},
    {"id": "server_frame_max", "path": "game.debug.server.max_frame_time_ms", "label": "SRV MAX",
     "long_label": "Server Frame Time, Longest", "unit": "ms", "kind": "Scalar", "precision": 1},
    {"id": "server_hitches", "path": "game.debug.server.hitch_count", "label": "SRV HITCH",
     "long_label": "Server Hitches", "kind": "Count"},
    {"id": "universe_time", "extract": "UniverseClock", "label": "UNIVERSE", "long_label": "Universe Clock",
     "kind": "Text"},
    {"id": "shard", "path": "game.debug.shard_name", "label": "SHARD", "long_label": "Shard", "kind": "Text"},
    {"id": "shard_id", "path": "game.debug.shard_id", "label": "SHARD ID", "long_label": "Shard ID", "kind": "Text"},
)
"""Fields the SDK sends that CIG's catalog (proto/fields.toml, kept unchanged) does not list: the tracked contract,
and the debug statistics beyond the nine the catalog has. Same shape as a catalog entry; kind Text is a word or a
name shown as it comes."""


@lru_cache(maxsize=1)
def catalog() -> list[dict]:
    """The catalog's fields that belong to a group, each with its group, and Wingman's own (OWN_FIELDS)."""
    fields = []
    for field in [*tomllib.loads(CATALOG.read_text(encoding="utf-8"))["field"], *OWN_FIELDS]:
        group = group_of(field)
        if group:
            fields.append({**field, "group": group})
    return fields


def group_of(field: dict) -> Optional[str]:
    """The group whose most specific prefix matches: vehicle.state.power is power, not ship."""
    source = field.get("path") or field.get("extract", "")
    best: tuple[int, Optional[str]] = (-1, None)
    for group, prefixes in GROUPS:
        for prefix in prefixes:
            if source == prefix or source.startswith(prefix + ".") or source.startswith(prefix + "("):
                best = max(best, (len(prefix), group), key=lambda item: item[0])
    return best[1]


FULL_HEALTH = 100.0
"""The game's own health gauge reads out of 100, whatever maximum an injury leaves (normalize.py does the same)."""


# --- reading values ------------------------------------------------------------------------------------------

def at(frame: dict, path: str) -> Any:
    """The value at a dotted path of the raw frame, or None when any part is missing."""
    value: Any = frame
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _location(frame: dict, index: int) -> Optional[str]:
    hierarchy = at(frame, "actor.state.location.hierarchy") or []
    if not hierarchy:
        return None
    name = (hierarchy[index].get("display_name") or "").strip()
    return name or None


def _shield(index: int) -> Callable[[dict], Any]:
    def read(frame: dict) -> Any:
        faces = at(frame, "vehicle.state.shields.faces")
        return faces[index] if isinstance(faces, list) and index < len(faces) else None
    return read


def _countermeasures(kind: str) -> Callable[[dict], Any]:
    def read(frame: dict) -> Any:
        pods = at(frame, "weapons.countermeasures")
        if pods is None:
            return None
        return sum(int(pod.get("amount") or 0) for pod in pods if pod.get("type") == f"COUNTERMEASURE_TYPE_{kind}")
    return read


def _weapons(ready: bool) -> Callable[[dict], Any]:
    def read(frame: dict) -> Any:
        weapons = at(frame, "weapons.weapons")
        if weapons is None:
            return None
        return sum(1 for weapon in weapons if weapon.get("ready_to_fire") or not ready)
    return read


def _preset(frame: dict) -> Any:
    name = (at(frame, "weapons.preset_name") or "").strip()
    return name or None


def _all_power(frame: dict) -> Any:
    power = at(frame, "vehicle.state.power")
    return all(bool(value) for value in power.values()) if isinstance(power, dict) and power else None


def _light_amplification(frame: dict) -> Any:
    if isinstance(frame.get("turret"), dict):
        return bool(frame["turret"].get("light_amplification"))
    return at(frame, "vehicle.state.flight.settings.flight_light_amplification")


def _jurisdiction(frame: dict) -> Optional[str]:
    name = (at(frame, "actor.state.location.jurisdiction.display_name") or "").strip()
    return name or None


def _contract_progress(frame: dict) -> Optional[str]:
    details = at(frame, "actor.state.tracked_contract.details") or {}
    total = int(details.get("objectives_total") or 0)
    return f"{int(details.get('objectives_completed') or 0)} / {total}" if total else None


def _contract_left(frame: dict) -> Optional[float]:
    ends = at(frame, "actor.state.tracked_contract.details.ends_at_unix_ms")
    return max(0.0, int(ends) / 1000 - time.time()) if ends else None


def _universe_clock(frame: dict) -> Optional[str]:
    """The in-game universe's date and time, as the game's own clock counts it."""
    stamp = at(frame, "game.debug.universe_time_unix_ms")
    try:
        moment = datetime.fromtimestamp(int(stamp) / 1000, tz=timezone.utc) if stamp else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return f"{moment:%Y-%m-%d %H:%M:%S}" if moment else None


EXTRACTORS: dict[str, Callable[[dict], Any]] = {
    "UniverseClock": _universe_clock,
    "ContractProgress": _contract_progress,
    "ContractTimeLeft": _contract_left,
    "ShieldFace(FRONT)": _shield(0),
    "ShieldFace(BACK)": _shield(1),
    "ShieldFace(LEFT)": _shield(2),
    "ShieldFace(RIGHT)": _shield(3),
    "LocationLocal": lambda frame: _location(frame, -1),
    "LocationSystem": lambda frame: _location(frame, 0),
    "LocationJurisdiction": _jurisdiction,
    "CountermeasureAmount(DECOY)": _countermeasures("DECOY"),
    "CountermeasureAmount(NOISE)": _countermeasures("NOISE"),
    "ReadyWeaponCount": _weapons(True),
    "TotalWeaponCount": _weapons(False),
    "ActivePresetName": _preset,
    "AllPowerOn": _all_power,
    "FirstPresent(turret.light_amplification, vehicle.state.flight.settings.flight_light_amplification)":
        _light_amplification,
}


SOURCES: dict[str, str] = {
    "UniverseClock": "game.debug.universe_time_unix_ms",
    "ContractProgress": "actor.state.tracked_contract.details.objectives_completed / objectives_total",
    "ContractTimeLeft": "actor.state.tracked_contract.details.ends_at_unix_ms, minus now",
    "ShieldFace(FRONT)": "vehicle.state.shields.faces[0]",
    "ShieldFace(BACK)": "vehicle.state.shields.faces[1]",
    "ShieldFace(LEFT)": "vehicle.state.shields.faces[2]",
    "ShieldFace(RIGHT)": "vehicle.state.shields.faces[3]",
    "LocationLocal": "actor.state.location.hierarchy[-1].display_name",
    "LocationSystem": "actor.state.location.hierarchy[0].display_name",
    "LocationJurisdiction": "actor.state.location.jurisdiction.display_name",
    "CountermeasureAmount(DECOY)": "sum of weapons.countermeasures[type=COUNTERMEASURE_TYPE_DECOY].amount",
    "CountermeasureAmount(NOISE)": "sum of weapons.countermeasures[type=COUNTERMEASURE_TYPE_NOISE].amount",
    "ReadyWeaponCount": "count of weapons.weapons[ready_to_fire]",
    "TotalWeaponCount": "count of weapons.weapons",
    "ActivePresetName": "weapons.preset_name",
    "AllPowerOn": "all of vehicle.state.power",
    "FirstPresent(turret.light_amplification, vehicle.state.flight.settings.flight_light_amplification)":
        "turret.light_amplification, else vehicle.state.flight.settings.flight_light_amplification",
}
"""What each extractor reads, in the frame's own names, so the view can say where a derived value comes from."""


def source_of(field: dict) -> str:
    """The frame path of a field, or what its extractor reads."""
    if "extract" in field:
        return SOURCES.get(field["extract"], field["extract"])
    return field["path"]


def raw_of(value: Any) -> str:
    """The value as the frame carries it, in JSON."""
    return json.dumps(value, ensure_ascii=False, default=str)


def value_of(field: dict, frame: dict) -> Any:
    if "extract" in field:
        reader = EXTRACTORS.get(field["extract"])
        return reader(frame) if reader else None
    return at(frame, field["path"])


# --- formatting --------------------------------------------------------------------------------------------

def _fixed(value: float, precision: int, group: bool = False) -> str:
    text = f"{value:,.{precision}f}" if group else f"{value:.{precision}f}"
    # No "-0" or "-0.0": a value that rounds to zero has no sign.
    return text.lstrip("-") if float(text.replace(",", "")) == 0 else text


def _duration(seconds: float) -> str:
    total = max(0, math.ceil(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes}:{secs:02}"


def _distance(metres: float) -> str:
    metres = max(0.0, metres)
    for limit, unit in ((1e9, "Gm"), (1e6, "Mm"), (1e3, "km")):
        if metres >= limit:
            return f"{metres / limit:.{1 if unit == 'km' else 2}f} {unit}"
    return f"{metres:.0f} m"


def _numeric(field: dict, raw: float) -> str:
    if raw == 0 and field.get("zero_sentinel"):
        return field["zero_sentinel"]
    sentinel = field.get("sentinel")
    if sentinel:
        if sentinel.get("also_non_finite") and not math.isfinite(raw):
            return sentinel["render"]
        if "abs_ge" in sentinel and abs(raw) >= sentinel["abs_ge"]:
            return sentinel["render"]
    if not math.isfinite(raw):
        return NO_DATA
    if field.get("levels"):
        levels = field["levels"]
        return levels[min(max(int(math.floor(raw)), 0), len(levels) - 1)]
    value = raw * (field.get("transform") or {}).get("multiply", 1)
    if abs(value) < field.get("deadband", 0):
        value = 0.0
    precision = field.get("precision", 0)
    suffix = ""
    summarize = field.get("summarize")
    if summarize == "duration":
        return _duration(value)
    if summarize == "distance":
        return _distance(value)
    if isinstance(summarize, dict) and abs(value) >= summarize["threshold"]:
        value /= summarize["divisor"]
        suffix = summarize["suffix"]
        precision = summarize["precision"]
    text = _fixed(value, precision, group=field.get("kind") == "Count" and not suffix) + suffix
    unit = field.get("unit")
    if unit and not suffix:
        text += unit if unit.startswith(("°", "%")) else f" {unit}"
    return text


def format_value(field: dict, value: Any) -> str:
    """The value as the view shows it; NO_DATA when there is none."""
    if value is None:
        return NO_DATA
    if isinstance(value, dict):
        if "current" in value:  # A gauge: current of max.
            return _numeric(field, float(value.get("current") or 0))
        if "enabled" in value:  # An availability: not installed, or off/on.
            return ("ON" if value.get("active") else "OFF") if value.get("enabled") else "N/I"
        return NO_DATA
    if isinstance(value, bool):
        return (field.get("words") or {}).get("on" if value else "off", "ON" if value else "OFF")
    if field.get("kind") == "Text":
        # A name, as it comes: a shard called "042" is no number.
        return str(value).strip() or NO_DATA
    if isinstance(value, (int, float)) or (isinstance(value, str) and _is_number(value)):
        return _numeric(field, float(value))
    text = str(value).strip()
    if not text:
        return field.get("zero_sentinel") or NO_DATA
    words = field.get("words") or {}
    if field.get("kind") == "Enum" and text.isupper() and "_" in text:
        # A proto enum: its state name, e.g. VEHICLE_COMPONENT_DEPLOYMENT_STATE_DEPLOYED.
        for name, word in words.items():
            if text.endswith("_" + name) or text == name:
                return word
        if text.endswith("_UNSPECIFIED"):
            return field.get("zero_sentinel") or NO_DATA
        return _state_name(text).replace("_", " ")
    return text


def _is_number(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False


def _state_name(text: str) -> str:
    """VEHICLE_COMPONENT_DEPLOYMENT_STATE_DEPLOYED -> DEPLOYED: what follows the enum's prefix. Proto enum
    values carry their type as the prefix, which ends at STATE_, TYPE_, MODE_ or ROLE_ in this schema."""
    for marker in ("_STATE_", "_TYPE_", "_MODE_", "_ROLE_", "_LEVEL_"):
        if marker in text:
            return text.rsplit(marker, 1)[1]
    return text


# --- the view ------------------------------------------------------------------------------------------------

def _has_heading(frame: dict) -> bool:
    """Whether the heading means anything: only inside a planet's frame, where the game sends an altitude. In space
    it stands still at the last one (18.4° for a whole flight in the recording of 2026-12-19). As normalize.py."""
    altitude = at(frame, "vehicle.state.flight.instruments.altitude")
    return altitude is not None and float(altitude) < NO_PLANET_ALTITUDE


def view(frame: Optional[dict]) -> list[dict]:
    """The groups of the live view with their fields, in catalog order; only fields the frame carries, and the
    heading only where there is one."""
    if not frame:
        return []
    groups: dict[str, list[dict]] = {group: [] for group, _ in GROUPS}
    for field in catalog():
        value = value_of(field, frame)
        if value is None or (field["id"] == "heading" and not _has_heading(frame)):
            continue
        number, ratio = numbers(field, value)
        groups[field["group"]].append({
            "id": field["id"],
            "label": field["long_label"],
            "value": format_value(field, value),
            "level": level(field, value),
            "number": number,
            "ratio": ratio,
            "source": source_of(field),
            "raw": raw_of(value),
        })
    return [{"id": group, "fields": fields} for group, fields in groups.items() if fields]


def numbers(field: dict, value: Any) -> tuple[Optional[float], Optional[float]]:
    """For gauges and dials: the value in the units shown, and where it stands from 0 to 1 (a ratio field, or a
    gauge's current of its max). None where the value is no number or the catalog says it is unknown."""
    if field.get("kind") == "Text":
        return None, None
    current, maximum = value, None
    if isinstance(value, dict) and "current" in value:
        current, maximum = value.get("current"), value.get("max")
    if isinstance(current, str) and _is_number(current):
        current = float(current)
    if not isinstance(current, (int, float)) or isinstance(current, bool) or not math.isfinite(current):
        return None, None
    if format_value(field, value) in (NO_DATA, field.get("zero_sentinel")) or (
            field.get("sentinel") and format_value(field, value) == field["sentinel"]["render"]):
        return None, None
    shown = float(current) * (field.get("transform") or {}).get("multiply", 1)
    if field.get("kind") == "Ratio01":
        return shown, min(max(float(current), 0.0), 1.0)
    if isinstance(maximum, (int, float)) and maximum:
        # An injury lowers the maximum health the game sends (95.16 with an injured arm); its own gauge still
        # reads out of 100, so 51.8 is 51%, not 54%.
        if source_of(field) == "actor.vitals.health" and 0 < maximum < FULL_HEALTH:
            maximum = FULL_HEALTH
        return shown, min(max(float(current) / float(maximum), 0.0), 1.0)
    return shown, None


def level(field: dict, value: Any) -> Optional[str]:
    """warning, danger or critical when a gauge's default threshold trips (in the units shown), else None."""
    if isinstance(value, dict):
        value = value.get("current")
    if isinstance(value, str) and _is_number(value):
        value = float(value)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    shown = value * (field.get("transform") or {}).get("multiply", 1)
    for side, trips in (("low", lambda limit: shown <= limit), ("high", lambda limit: shown >= limit)):
        limits = field.get(side) or {}
        for name in ("critical", "danger", "warning"):
            if name in limits and trips(limits[name]):
                return name
    return None
