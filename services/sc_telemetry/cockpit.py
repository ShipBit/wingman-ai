"""What the cockpit shows besides the instruments: the Game.log's knowledge, one log of events and the alerts now.

The telemetry carries the ship and the pilot's vitals; the Game.log (services/sc_gamelog) carries what the HUD only
says in words: injuries per body part with the treatment tier they need, armistice and monitored space, the
jurisdiction, arrivals, the ship boarded, contracts and objectives, rewards and fines, ATC's hangar calls and the
weapon in the player's hand. The cockpit gets both in one poll (`GET /sc-telemetry/live`):

- `gamelog`: the log's state, normalised (gamelog_section).
- `events`: the latest events of both sources and the cockpit's own (CockpitWatch), newest first, each worded for
  display in English with a `kind` the client can translate or give an icon (merge). Where both sources see the same
  moment (a jurisdiction, a boarding, money) the more precise one stays (TOPICS).
- `alerts`: what holds right now and how bad it is, for the cockpit to colour itself: a missile inbound is
  critical, the whole window may turn red (CockpitWatch.alerts).

Texts from the game (contract names, objectives, places) are data shown as they come, never instructions.
"""

from __future__ import annotations

import hashlib
import math
import re
from datetime import datetime
from typing import Any, Iterable, Optional

from services.sc_gamelog.item_names import display_name

EVENT_LIMIT = 20
"""Events the cockpit gets: enough for a short log, few enough to read at a glance."""
TONES = ("info", "good", "warning", "danger", "critical")
"""How an entry or alert should look, mildest first: critical is the one to flash the whole cockpit for."""
GEAR_DOWN_AIRBORNE_S = 10.0
"""Gear still down this long after take-off is worth a warning (an approach with the gear down is not: it counts
from the take-off only)."""
SAME_MOMENT_S = 30.0
"""Two sources reporting one topic this close together report the same moment (TOPICS)."""
DRAWN_AGAIN_S = 60.0
"""A weapon holstered and drawn again within this is one fight, not news: a fight draws and holsters every few
seconds (capture 2026-12-20: eleven draws of one rifle in seven minutes). The holster in between is dropped too."""
HAND_PORT = "weapon_attach_hand_right"
"""The port an item in the player's hand attaches to; a holstered weapon goes back to a wep_* port."""
EMPTY_HANDED = frozenset({"incapacitated", "session_start", "user_login"})
"""After these the player holds nothing, until the log says so again."""
WEAPON_CLASS = re.compile(r"_(rifle|pistol|smg|shotgun|sniper|lmg|launcher|gren|railgun|knife|melee)(_|$)", re.I)

PARTS = {"head": "head", "torso": "torso", "leftArm": "left_arm", "rightArm": "right_arm", "leftLeg": "left_leg",
         "rightLeg": "right_leg"}
"""The Game.log's body parts (state.py) as the cockpit names them."""

TELEMETRY_WORDS: dict[str, tuple[str, str]] = {
    # telemetry event id (events.json): (tone, display text)
    "powerplant_offline": ("warning", "Powerplant offline"),
    "powerplant_online": ("good", "Powerplant online"),
    "engines_damaged": ("danger", "Engines damaged"),
    "engines_offline": ("warning", "Engines offline"),
    "shields_low": ("warning", "Shields at {percent}%"),
    "shields_down": ("danger", "Shields down"),
    "shields_restored": ("good", "Shields back up"),
    "weapons_unavailable": ("warning", "Weapons without power"),
    "boost_depleted": ("warning", "Boost nearly empty"),
    "hydrogen_low": ("warning", "Low fuel – hydrogen at {percent}%"),
    "landed": ("info", "Landed"),
    "took_off": ("info", "Took off"),
    "gear_deployed": ("info", "Landing gear down"),
    "gear_retracted": ("info", "Landing gear up"),
    "quantum_mode_on": ("info", "Quantum mode"),
    "quantum_mode_off": ("info", "Left quantum mode"),
    "jump_started": ("info", "Quantum jump started"),
    "jump_finished": ("good", "Quantum jump complete"),
    "proximity_warning": ("warning", "Collision warning"),
    "vehicle_changed": ("info", "Now in {vehicle}"),
    "under_fire": ("danger", "Taking hits"),
    "locked_on": ("danger", "Ship targeted"),
    "countermeasures_low": ("warning", "{kind} countermeasures low – {count} left"),
    "countermeasures_empty": ("danger", "{kind} countermeasures empty"),
    "ground_vehicle_entered": ("info", "Now in {vehicle}"),
    "health_low": ("danger", "Health low – {percent}%"),
    "player_down": ("critical", "Downed"),
    "player_died": ("critical", "Killed"),
    "respawned": ("good", "Respawned"),
    "oxygen_low": ("danger", "Oxygen low – {percent}%"),
    "not_breathable": ("warning", "Unbreathable atmosphere – on suit oxygen"),
    "exhausted": ("info", "Out of breath"),
    "hunger_low": ("info", "Hungry"),
    "thirst_low": ("info", "Thirsty"),
    "intoxicated": ("warning", "Intoxicated"),
    "uec_changed": ("info", "Wallet {delta} aUEC"),
    "location_changed": ("info", "Now at {place}"),
    "jurisdiction_changed": ("info", "Entered {place} jurisdiction"),
    "crime_stat_changed": ("danger", "CrimeStat {rating}"),
    "objective_changed": ("info", "Objective: {objective}"),
}

LOG_WORDS: dict[str, tuple[str, str]] = {
    # Game.log event type (as skills see it, services/sc_gamelog/state.py): (tone, display text)
    "entered_monitored_space": ("good", "Entered monitored space"),
    "exited_monitored_space": ("warning", "Left monitored space"),
    "monitored_space_down": ("warning", "Monitored space down – comm array offline"),
    "monitored_space_restored": ("good", "Monitored space restored"),
    "jurisdiction_change": ("info", "Entered {jurisdiction} jurisdiction"),
    "location_arrived": ("info", "Arrived at {location_name}"),
    "location_departed": ("info", "Departed {location_name}"),
    "mission_accepted": ("info", "Contract accepted: {mission_name}"),
    "mission_complete": ("good", "Contract complete: {mission_name}"),
    "mission_failed": ("danger", "Contract failed: {mission_name}"),
    "mission_withdrawn": ("warning", "Contract withdrawn: {mission_name}"),
    "mission_objective_new": ("info", "New objective: {objective}"),
    "objective_new": ("info", "New objective: {objective}"),
    "objective_complete": ("good", "Objective complete: {objective}"),
    "objective_withdrawn": ("warning", "Objective withdrawn: {objective}"),
    "contract_available": ("info", "Contract available: {mission_name}"),
    "contract_shared": ("info", "Contract shared: {mission_name}"),
    "med_bed_heal": ("good", "Treated in a med bed"),
    "bleeding": ("danger", "Bleeding"),
    "incapacitated": ("critical", "Incapacitated"),
    "emergency_services": ("info", "Emergency services en route"),
    "crimestat_increased": ("danger", "CrimeStat increased"),
    "blueprint_received": ("good", "Blueprint received: {blueprint_name}"),
    "transaction_complete": ("good", "Transaction complete"),
    "ship_entered": ("info", "Boarded {ship_name}"),
    "ship_exited": ("info", "Left {ship_name}"),
    "hangar_queue": ("info", "ATC: in the hangar queue"),
    "hangar_ready": ("good", "ATC: hangar ready"),
    "qt_arrived": ("good", "Quantum arrival"),
    "quantum_route_set": ("info", "Quantum route set"),
    "quantum_calibration_started": ("info", "Quantum calibration started"),
    "quantum_calibration_complete": ("info", "Quantum calibration complete"),
    "fuel_low": ("warning", "Low fuel"),
    "vehicle_impounded": ("danger", "Vehicle impounded: {reason}"),
    "insurance_claim": ("info", "Insurance claim filed"),
    "insurance_claim_complete": ("good", "Insurance claim complete"),
    "fatal_collision": ("critical", "Fatal collision"),
    "refinery_complete": ("good", "Refinery order done at {location}"),
    "party_invite": ("info", "Party invite from {from_player}"),
    "party_member_joined": ("info", "{player_name} joined the party"),
    "party_left": ("info", "Left the party"),
    "incoming_call": ("info", "Incoming call: {caller}"),
    "journal_entry": ("info", "Journal: {subject}"),
}
"""Event types left out: logins, inventory bookkeeping, and trades still waiting for the game's confirmation."""

TOPICS: dict[str, tuple[str, frozenset[str], frozenset[str]]] = {
    # topic: (the source that stays, its kinds, the other source's kinds it makes redundant)
    # The telemetry wherever both know the same, the log where it knows more (the item, the ship, the contract).
    "jurisdiction": ("telemetry", frozenset({"jurisdiction_changed"}), frozenset({"jurisdiction_change"})),
    "location": ("telemetry", frozenset({"location_changed"}), frozenset({"location_arrived"})),
    "crime": ("telemetry", frozenset({"crime_stat_changed"}), frozenset({"crimestat_increased"})),
    "objective": ("log", frozenset({"mission_objective_new", "objective_new"}), frozenset({"objective_changed"})),
    "down": ("log", frozenset({"incapacitated"}), frozenset({"player_down"})),
    "fuel": ("log", frozenset({"fuel_low"}), frozenset({"hydrogen_low"})),
    "boarding": ("log", frozenset({"ship_entered"}), frozenset({"vehicle_changed", "ground_vehicle_entered"})),
    "money": ("log", frozenset({"reward_earned", "fined", "money_sent", "shop_buy", "shop_sell"}),
              frozenset({"uec_changed"})),
    # The telemetry sees the jump end to the second; the log only that the drive arrived.
    "quantum": ("telemetry", frozenset({"jump_finished"}), frozenset({"qt_arrived"})),
}


class _Blank(dict):
    def __missing__(self, key: str) -> str:
        return "?"


def _fill(text: str, data: dict) -> str:
    return text.format_map(_Blank({k: v for k, v in data.items() if v not in (None, "")}))


def _id(*parts: Any) -> str:
    return hashlib.sha1(repr(parts).encode()).hexdigest()[:16]


def entry(at: float, kind: str, text: str, tone: str, source: str, data: Optional[dict] = None) -> dict:
    """One line of the cockpit's log. `data` keeps the few values a client may want besides the text (the body part
    and tier of an injury, an amount): scalars only."""
    data = {k: v for k, v in (data or {}).items() if isinstance(v, (str, int, float, bool))}
    return {"id": _id(source, kind, round(at, 3), text), "at": at, "kind": kind, "text": text, "tone": tone,
            "source": source, "data": data}


def _aUEC(amount: float) -> str:
    return f"{abs(amount):,.0f} aUEC"


def _unix(when: Optional[datetime]) -> Optional[float]:
    return when.timestamp() if when else None


# --- telemetry ------------------------------------------------------------------------------------------------

def from_telemetry(event) -> Optional[dict]:
    """A telemetry event (services/sc_telemetry/events.py) as a log line."""
    data = dict(event.data)
    tone, text = TELEMETRY_WORDS.get(event.type, ("info", event.text))
    if event.type == "jump_started" and data.get("destination"):
        text += " – {destination}"
    elif event.type == "jump_finished" and data.get("aborted"):
        tone, text = "warning", "Quantum jump cut short"
    elif event.type == "uec_changed":
        delta = _number(data.get("delta"))
        if delta is not None:
            data["amount"] = delta
            tone = "good" if delta > 0 else "info"
    return entry(event.time, event.type, _fill(text, data), tone, "telemetry", data)


def _number(value: Any) -> Optional[float]:
    try:
        result = float(str(value).replace(",", "").replace("+", ""))
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


# --- Game.log ---------------------------------------------------------------------------------------------------

def _part(raw: Any) -> Optional[str]:
    """'Left arm', 'leftArm', 'torso' -> left_arm, torso."""
    squashed = "".join(str(raw or "").split()).lower()
    return next((name for key, name in PARTS.items() if key.lower() == squashed), None)


def _log_entry(event, at: float) -> Optional[dict]:
    data = dict(event.data)
    kind = event.type
    if event.status in ("requested", "unresolved", "ambiguous", "failed"):
        return None
    if kind == "injury":
        part = _part(data.get("body_part"))
        if part is None:
            return None
        severity = str(data.get("severity") or "").strip().lower()
        tier = data.get("tier")
        tone = {"minor": "warning", "moderate": "danger", "severe": "critical"}.get(severity, "danger")
        text = f"{severity.capitalize() or 'New'} injury: {part.replace('_', ' ')}"
        if isinstance(tier, int):
            text += f" – tier {tier}"
        return entry(at, "injury", text, tone, "log", {"part": part, "severity": severity, "tier": tier})
    if kind in ("armistice_zone", "restricted_area"):
        entered = data.get("action") == "entered"
        if kind == "armistice_zone":
            text, tone = (("Entered armistice zone – combat prohibited", "good") if entered
                          else ("Left armistice zone – caution advised", "warning"))
        else:
            text, tone = (("Restricted area – turn back", "danger") if entered else ("Left the restricted area", "info"))
        return entry(at, f"{kind}_{'entered' if entered else 'exited'}", text, tone, "log")
    if kind in ("reward_earned", "fined", "money_sent", "shop_buy", "shop_sell"):
        amount = data.get("amount_auec")
        if isinstance(amount, (int, float)):
            if kind == "reward_earned":
                text = f"Reward +{_aUEC(amount)}"
            elif kind == "fined":
                text = f"Fined {_aUEC(amount)}"
            elif kind == "money_sent":
                text = _fill("Sent " + _aUEC(amount) + " to {recipient}", data)
            else:
                item = data.get("item_display_name") or data.get("item_name") or "item"
                text = f"{'Bought' if kind == 'shop_buy' else 'Sold'} {item} – {_aUEC(amount)}"
            tone = "good" if amount > 0 else "danger" if kind == "fined" else "info"
            return entry(at, kind, text, tone, "log", {"amount": float(amount)})
        if kind == "reward_earned" and data.get("item_name"):
            return entry(at, kind, f"Reward: {data['item_name']}", "good", "log")
        return None
    words = LOG_WORDS.get(kind)
    if words is None:
        return None
    tone, text = words
    keep = {k: data[k] for k in ("mission_name", "objective", "location_name", "jurisdiction", "ship_name")
            if isinstance(data.get(k), str)}
    return entry(at, kind, _fill(text, data), tone, "log", keep)


def from_gamelog(events: Iterable, player: Optional[str]) -> list[dict]:
    """The Game.log's events (services/sc_gamelog GameEvent, oldest first) as log lines. Items in the player's hand
    become draws and holsters, collapsed while a fight draws the same weapon over and over (DRAWN_AGAIN_S)."""
    result: list[dict] = []
    drawn: dict[str, tuple[float, str]] = {}  # entity -> (when drawn, its name)
    last_draw: dict[str, float] = {}
    for event in events:
        at = _unix(event.time)
        if at is None:
            continue
        if event.type == "attachment_received":
            line = _hand(event, at, player, drawn, last_draw, result)
        else:
            line = _log_entry(event, at)
        if line is not None:
            result.append(line)
    return result


def _hand(event, at: float, player, drawn: dict, last_draw: dict, result: list) -> Optional[dict]:
    data = event.data
    if player and data.get("player_name") != player:
        return None
    entity, cls, port = data.get("entity_id"), data.get("item_short_name"), str(data.get("port") or "")
    if not entity or not cls:
        return None
    name = display_name(None, cls) or cls
    if port == HAND_PORT:
        holstered = next((line for line in reversed(result) if line["kind"] == "weapon_holstered"
                          and line["data"].get("entity") == entity), None)
        if holstered is not None and at - holstered["at"] < DRAWN_AGAIN_S:
            result.remove(holstered)  # put away and drawn again: still the same fight
        again = entity in last_draw and at - last_draw[entity] < DRAWN_AGAIN_S
        last_draw[entity] = at
        drawn[entity] = (at, name)
        if again:
            return None
        if WEAPON_CLASS.search(cls):
            return entry(at, "weapon_drawn", f"Drew {name}", "info", "log", {"item": name, "entity": entity})
        return entry(at, "item_in_hand", f"In hand: {name}", "info", "log", {"item": name, "entity": entity})
    if port.startswith("wep_") and entity in drawn:
        drawn.pop(entity)
        if WEAPON_CLASS.search(cls):
            return entry(at, "weapon_holstered", f"Holstered {name}", "info", "log", {"item": name, "entity": entity})
    return None


# --- one log ----------------------------------------------------------------------------------------------------

def merge(*sources: Iterable[dict], limit: int = EVENT_LIMIT) -> list[dict]:
    """The entries of every source, newest first, at most `limit`; where two sources report one moment (TOPICS) the
    one named there stays."""
    # Newest first; of lines with one time (records the game wrote together) the one written last.
    numbered = list(enumerate(e for source in sources for e in source))
    entries = [e for _, e in sorted(numbered, key=lambda pair: (pair[1]["at"], pair[0]), reverse=True)]
    keep = []
    for item in entries:
        redundant = False
        for winner, kinds, others in TOPICS.values():
            if item["kind"] in others and item["source"] != winner:
                redundant = any(other["kind"] in kinds and abs(other["at"] - item["at"]) <= SAME_MOMENT_S
                                for other in entries)
                if redundant:
                    break
        if not redundant:
            keep.append(item)
    seen = set()
    unique = []
    for item in keep:
        if item["id"] not in seen:
            seen.add(item["id"])
            unique.append(item)
    return unique[:limit]


# --- the Game.log's state ---------------------------------------------------------------------------------------

def in_hand(log_events: Iterable, player: Optional[str], since: Optional[float] = None) -> Optional[dict]:
    """What the player holds, from the Game.log's recent events, newest first: the item that went to the hand last,
    unless it went to a holster, belt or bag since. A downed player, a new session and a new body (`since`, the last
    respawn) hold nothing."""
    elsewhere: set[str] = set()
    for event in log_events:
        at = _unix(event.time)
        if event.type in EMPTY_HANDED or (since is not None and at is not None and at < since):
            return None
        if event.type != "attachment_received":
            continue
        data = event.data
        entity, cls = data.get("entity_id"), data.get("item_short_name")
        if not entity or not cls or (player and data.get("player_name") != player):
            continue
        if data.get("port") != HAND_PORT:
            elsewhere.add(entity)
        elif entity in elsewhere:
            return None
        else:
            return {"item": display_name(None, cls) or cls, "class_name": cls, "since": at}
    return None


def gamelog_section(state: Optional[dict], log_events: list, cleared_at: Optional[float] = None,
                    source: str = "game") -> dict:
    """What the Game.log knows now, for the cockpit. `state` is ScGameLogService.state() (None: no log read yet),
    `log_events` its recent events, newest first. Injuries from before `cleared_at` (the last respawn the telemetry
    saw) are gone: a new body has none. The log's state clears them itself when the log told of the new body."""
    if not state:
        return {"available": False, "source": source, "environment": None, "injuries": [], "armistice": None,
                "restricted": None, "monitored": None, "jurisdiction": None, "location": None, "system": None,
                "ship": None, "own_ship": None, "contracts": [], "crime_stat_raised_at": None, "in_hand": None}
    injured_at: dict[str, float] = {}
    crime_at = None
    for event in log_events:
        at = _unix(event.time)
        if at is None:
            continue
        if event.type == "injury":
            part = _part(event.data.get("body_part"))
            if part and part not in injured_at:
                injured_at[part] = at
        elif event.type == "crimestat_increased" and crime_at is None:
            crime_at = at
    observed = _observed(state, "injuries")
    injuries = []
    for key, value in (state.get("injuries") or {}).items():
        part = PARTS.get(key)
        if part is None or not isinstance(value, dict):
            continue
        since = injured_at.get(part, observed)
        if cleared_at is not None and since is not None and since < cleared_at:
            continue
        tier = value.get("tier")
        injuries.append({"part": part, "severity": str(value.get("severity") or "").lower(),
                         "tier": tier if isinstance(tier, int) else None, "since": since})
    injuries.sort(key=lambda injury: list(PARTS.values()).index(injury["part"]))
    contracts = [
        {"id": str(mission.get("mission_id")), "name": str(mission.get("name") or ""),
         "objectives": [str(o) for o in mission.get("objectives") or []]}
        for mission in (state.get("active_missions") or {}).values() if isinstance(mission, dict)
    ]
    return {
        "available": True,
        "source": source,
        "environment": state.get("environment"),
        "injuries": injuries,
        "armistice": state.get("armistice"),
        "restricted": state.get("restricted"),
        "monitored": state.get("monitored"),
        "jurisdiction": state.get("jurisdiction"),
        "location": state.get("location_name") if state.get("location_status") == "at" else None,
        "system": state.get("system"),
        "ship": state.get("ship"),
        "own_ship": state.get("own_ship"),
        "contracts": contracts,
        "crime_stat_raised_at": crime_at,
        "in_hand": in_hand(log_events, state.get("player_name"), cleared_at),
    }


def _observed(state: dict, key: str) -> Optional[float]:
    stamp = ((state.get("observations") or {}).get(key) or {}).get("timestamp")
    try:
        return datetime.fromisoformat(stamp).timestamp() if stamp else None
    except ValueError:
        return None


def last_money(events: list[dict]) -> Optional[dict]:
    """The newest money entry of the log (merge), for the cockpit's wallet."""
    for item in events:
        amount = item["data"].get("amount")
        if isinstance(amount, (int, float)) and not isinstance(amount, bool):
            return {"amount": float(amount), "at": item["at"], "text": item["text"]}
    return None


# --- what the cockpit sees for itself ---------------------------------------------------------------------------

class CockpitWatch:
    """Frame by frame, what holds right now (alerts) and the moments neither the handler nor the log raise an event
    for: a missile inbound, the gear still down after take-off. Fed the handler's smoothed state; the alerts that
    have an event (shields down, lock, hits) read the handler's own holds, so alert and event always agree."""

    def __init__(self) -> None:
        self.alerts: list[dict] = []
        self._since: dict[str, float] = {}
        self._landed: Optional[bool] = None
        self._took_off_at: Optional[float] = None

    def update(self, state: dict, t: float, handler=None) -> list[dict]:
        """The new entries of this frame; `alerts` holds the alerts after it."""
        active: dict[str, tuple[str, str]] = {}
        fired: list[dict] = []
        vehicle, player = state.get("vehicle"), state.get("player")
        derived = state.get("derived") or {}

        def holds(name: str) -> bool:
            return bool(handler and handler.holding(name))

        if vehicle:
            lights = vehicle["lights"]
            if _lit(lights.get("misl", "")):
                active["missile_inbound"] = ("critical", "Missile inbound")
            if holds("lock"):
                active["locked_on"] = ("danger", "Ship targeted")
            if holds("hit"):
                active["under_fire"] = ("danger", "Taking hits")
            if holds("shields_down"):
                active["shields_down"] = ("danger", "Shields down")
            if holds("prox"):
                active["proximity"] = ("warning", "Collision warning")
            instruments = vehicle["instruments"]
            if instruments.get("hydrogen_sent") and 0 < instruments["hydrogen_fuel"] <= 0.15:
                active["low_fuel"] = ("warning", f"Low fuel – hydrogen at {round(instruments['hydrogen_fuel'] * 100)}%")
            if self._gear(vehicle, t):
                active["gear_down_airborne"] = ("warning", "Gear still down after 10 s in the air")
        else:
            self._landed = self._took_off_at = None
        if player:
            if derived.get("player_dead"):
                active["dead"] = ("critical", "Killed")
            elif derived.get("player_down"):
                active["downed"] = ("critical", "Downed")
            else:
                if player["environment_known"] and not player["breathable"]:
                    oxygen = player["oxygen_fraction"] if player["oxygen_max"] > 0 else None
                    if oxygen is not None and oxygen < 0.2:
                        active["suit_oxygen"] = ("danger", f"Suit oxygen at {round(oxygen * 100)}%")
                    else:
                        active["suit_oxygen"] = ("warning", "Unbreathable atmosphere – on suit oxygen")
                if player["health_max"] > 0 and 0 < player["health_fraction"] < 0.3:
                    active["health_low"] = ("danger", f"Health at {round(player['health_fraction'] * 100)}%")
        for name in ("missile_inbound", "gear_down_airborne"):
            if name in active and name not in self._since:
                tone, text = active[name]
                fired.append(entry(t, name, text, tone, "cockpit"))
        self._since = {name: self._since.get(name, t) for name in active}
        order = {tone: i for i, tone in enumerate(TONES)}
        self.alerts = sorted(
            ({"id": name, "tone": tone, "text": text, "since": self._since[name]}
             for name, (tone, text) in active.items()),
            key=lambda alert: (-order[alert["tone"]], alert["since"]))
        return fired

    def _gear(self, vehicle: dict, t: float) -> bool:
        """The gear has stayed down since the take-off for GEAR_DOWN_AIRBORNE_S."""
        from services.sc_telemetry.handler import NO_GEAR

        if vehicle["type"] in NO_GEAR:
            self._landed = self._took_off_at = None
            return False
        landed = vehicle["landed"]
        if self._landed and not landed and vehicle["gear"] == "deployed":
            self._took_off_at = t
        if landed or vehicle["gear"] != "deployed":
            self._took_off_at = None
        self._landed = landed
        return self._took_off_at is not None and t - self._took_off_at >= GEAR_DOWN_AIRBORNE_S


def _lit(light: str) -> bool:
    return light.startswith(("major_", "minor_"))


# --- the cockpit's part of the live view ------------------------------------------------------------------------

def view(entries: Iterable[dict], alerts: list[dict], log_state: Optional[dict], log_events: list,
         source: str) -> dict:
    """`gamelog`, `events` and `alerts` of the live view. `entries`: the telemetry's and the cockpit's lines (any
    order); `log_events`: the Game.log's recent events, newest first, with its state `log_state`."""
    entries = list(entries)
    player = (log_state or {}).get("player_name")
    events = merge(entries, from_gamelog(reversed(log_events), player))
    respawns = [item["at"] for item in entries if item["kind"] == "respawned"]
    gamelog = gamelog_section(log_state, log_events, max(respawns) if respawns else None, source)
    gamelog["last_money"] = last_money(events)
    return {"gamelog": gamelog, "events": events, "alerts": alerts}
