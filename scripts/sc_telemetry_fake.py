"""Plays a short Star Citizen flight into Wingman's telemetry, for testing without the game.

Runs a fake game on 127.0.0.1:2942 that streams telemetry the way Star Citizen does, 20 frames a second.
Set SC_FAKE_PASSPHRASE to the same test passphrase as Wingman. In
Wingman, say you play Star Citizen and switch on telemetry (Settings > Star Citizen), then run from the repo root:

    python scripts/sc_telemetry_fake.py                  # one step every 10 s
    python scripts/sc_telemetry_fake.py --delay 12
    python scripts/sc_telemetry_fake.py --with-gamelog   # the game log too, for both sources at once
    python scripts/sc_telemetry_fake.py --replay tests/star_citizen/sc_telemetry_fixtures/combat_2026-10-28.jsonl.gz

--with-gamelog writes a new Game.log into ~/SC-Fake/LIVE (set Settings > Star Citizen > game folder to ~/SC-Fake)
with the lines the game writes at the same moments: the telemetry service registering, a reward, low fuel and going
down. Those are the moments both sources see; Star Citizen Events says each once, from the source picked in its
settings. Keep a step at 10 s or more: a quantum jump only counts as over 8 s after it ended, and a wallet change
5 s after the balance settled.
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import threading
import time
from concurrent import futures
from dataclasses import dataclass, replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

FRAMES_PER_SECOND = 20
FLOAT_MAX = 3.4028234663852886e38
NO_PLANET = 3.4e38
"""The game sends 3.4028235e38 outside a planet's frame; this is the largest value a float field takes here."""


@dataclass(frozen=True)
class Pilot:
    """What the fake game shows: a pilot in a Drake Cutter."""

    seated: bool = True
    power: bool = False
    landed: bool = True
    gear: str = "DEPLOYED"
    shields: str = "NOMINAL"
    hit: str = "OFF"
    radar: str = "NOMINAL"
    thrusters: str = "NOMINAL"
    g: float = 1.0
    altitude: float = 1200.0
    speed: float = 0.0
    hydrogen: float = 0.8
    health: float = 100.0
    balance: int = 25_000
    place: str = "Orison"

    def location(self) -> dict:
        """Where the pilot is, as the game names it: outermost first, the jurisdiction apart."""
        places = {
            "Orison": (["Stanton", "Crusader", "Orison"], "Crusader Industries", True),
            "New Babbage": (["Stanton", "microTech", "New Babbage"], "microTech", True),
        }
        hierarchy, jurisdiction, armistice = places.get(self.place, places["Orison"])
        return {
            "hierarchy": [{"id": name.lower().replace(" ", "_"), "display_name": name} for name in hierarchy],
            "jurisdiction": {"id": jurisdiction.lower().replace(" ", "_"), "display_name": jurisdiction},
            "armistice_zone": armistice and self.landed,
        }

    def frame(self, t: float | None = None) -> dict:
        """`t`: seconds of play, for values that drift the way they do in flight (heading, speed, heart rate),
        so a live view moves. None (the tests) keeps every value still."""
        import math

        wobble = (lambda period, size: size * math.sin((t or 0.0) / period)) if t is not None else (lambda *_: 0.0)
        actor = {
            "state": {
                "locomotion": "ACTOR_LOCOMOTION_STATE_SEATED" if self.seated else "ACTOR_LOCOMOTION_STATE_ON_FOOT",
                "crew_role": "ACTOR_CREW_ROLE_PILOT" if self.seated else "ACTOR_CREW_ROLE_UNSPECIFIED",
                "seat_name": "DRAK_Cutter_SCItem_Seat_Pilot_907038284576" if self.seated else "",
                "uec_balance": str(self.balance),
                "operator_mode": "ACTOR_OPERATOR_MODE_FLIGHT" if self.seated else "ACTOR_OPERATOR_MODE_INACTIVE",
                "player_name": "MacPilot",
                "crime_stat": 0,
                "location": self.location(),
            },
            "vitals": {
                "health": {"current": self.health, "max": 100.0},
                "oxygen": {"current": 1.0, "max": 1.0},
                "hunger": {"current": 80.0, "max": 100.0},
                "thirst": {"current": 75.0, "max": 100.0},
                "heart_rate": (72.0 if self.hit == "OFF" else 118.0) + wobble(3.0, 3.0),
                "gravity": self.g,
                "body_temperature": {"current": 36.8, "max": 42.0},
                "pressure": 1.0,
                "intoxication_level": 0,
            },
            "environment": {"external_temperature": 21.0, "breathable_atmosphere": True,
                            "ambient_radiation_rate": 0.02},
        }
        if not self.seated:
            return {"actor": actor}
        planet = self.altitude < NO_PLANET
        jumping = self.g == 0.0
        shield = 0.0 if self.shields == "MAJOR_ON" else (0.86 if self.power else 0.0)
        light = "ANNUNCIATOR_STATE_"
        vehicle = {
            "state": {
                "name": "DRAK_Cutter_907038284543",
                "class_name": "DRAK_Cutter",
                "type": "VEHICLE_TYPE_SPACESHIP",
                "manufacturer": "Drake Interplanetary",
                "health": 0.97 if self.hit == "OFF" else 0.81,
                "shields": {"level": shield, "faces": [shield, max(0.0, shield - 0.1)]},
                "master_mode": {"mode": "VEHICLE_MASTER_MODE_SCM" if self.radar != "NOMINAL" else
                                "VEHICLE_MASTER_MODE_NAVIGATION", "spooled": self.power},
                "lights_enabled": self.power,
                "doors": {"open_state": "DOOR_OPEN_STATE_CLOSED", "lock_state": "DOOR_LOCK_STATE_LOCKED"},
                "quantum_travel": {
                    "state": "QUANTUM_TRAVEL_STATE_TRAVELING" if jumping else
                    "QUANTUM_TRAVEL_STATE_IDLE" if self.power else "QUANTUM_TRAVEL_STATE_OFF",
                    "spool_ratio": 1.0 if jumping else 0.0,
                    "calibration_ratio": 1.0 if jumping else 0.0,
                    "destination": {"id": "new_babbage", "display_name": "New Babbage"},
                    "eta_seconds": 42.0 if jumping else 0.0,
                    "remaining_distance_m": 18_400_000_000.0 if jumping else 0.0,
                },
                "power": {
                    flag: self.power
                    for flag in ("powerplants", "engines", "weapons", "coolers", "life_support", "sensors",
                                 "shield_generators", "shield_emitters", "gravity_generators")
                },
                "annunciators": {
                    "pwr": light + ("NOMINAL" if self.power else "OFF"),
                    "shld": light + self.shields,
                    "hit": light + self.hit,
                    "radr": light + self.radar,
                    "thr": light + self.thrusters,
                    "wpn": light + ("NOMINAL" if self.power else "OFF"),
                    "cool": light + ("NOMINAL" if self.power else "OFF"),
                    "qdrv": light + ("NOMINAL" if jumping else "OFF"),
                    "prox": light + "NOMINAL",
                    "misl": light + ("MAJOR_FLASHING" if self.radar == "MAJOR_ON" else "NOMINAL"),
                },
                "flight": {
                    "state": {"is_landed": self.landed, "gear": f"VEHICLE_COMPONENT_DEPLOYMENT_STATE_{self.gear}",
                              "vtol": "VEHICLE_COMPONENT_DEPLOYMENT_STATE_RETRACTED",
                              "transformation": "VEHICLE_COMPONENT_DEPLOYMENT_STATE_UNSPECIFIED"},
                    "settings": {
                        **{name: {"enabled": True, "active": active} for name, active in (
                            ("ifcs_coupled", True), ("ifcs_esp", True), ("ifcs_gravity_compensation", True),
                            ("ifcs_g_safe", True), ("ifcs_cruise_mode", False), ("ifcs_speed_limiter", True),
                            ("ifcs_proximity_assist", False), ("ifcs_proximity_assist_landing", self.landed),
                            ("ifcs_stability", True), ("ifcs_core", True), ("ifcs_wind_compensation", True),
                            ("ifcs_command_behaviour", True))},
                        "ifcs_spacebreak_enables_boost": True, "advanced_hud_enabled_scm": True,
                        "advanced_hud_enabled_nav": True, "advanced_hud_labels": True, "course_prediction": True,
                        "ifcs_g_safe_disabled_by_boost": False, "flight_light_amplification": False,
                    },
                    "instruments": {
                        "speed": self.speed + (wobble(2.0, 1.5) if self.speed else 0.0),
                        "altitude": self.altitude,
                        "radar_altitude": self.altitude - 40.0 if planet else self.altitude,
                        "heading": (90.0 + (wobble(9.0, 25.0) if not self.landed else 0.0)) % 360,
                        "vertical_speed_indicator": 0.0 if self.landed else 2.5,
                        "atmospheric_density": 1.18 if planet else 0.0,
                        "g_meter": {"current": self.g, "max": 5.0},
                        "hydrogen_fuel": self.hydrogen,
                        "quantum_fuel": 0.62 if self.place == "New Babbage" else 0.94,
                        "boost": {"reserves": 1.0, "output": 0.0, "engaged": False, "critical": False},
                    },
                },
            }
        }
        weapons = {
            "settings": {"gimbals_locked": False, "staggered_fire": True, "precision_lines": True,
                         "use_single_pips": False, "use_lag_pips": True, "use_fading_pips": True, "magnified_ui": False},
            "preset_name": "All guns",
            "weapons": [
                {"name": "KLWE_LaserRepeater_S2_907038284578", "is_powered": self.power, "ready_to_fire": self.power},
                {"name": "KLWE_LaserRepeater_S2_907038284579", "is_powered": self.power, "ready_to_fire": self.power},
            ],
            "countermeasures": [
                {"type": "COUNTERMEASURE_TYPE_DECOY", "amount": 24},
                {"type": "COUNTERMEASURE_TYPE_NOISE", "amount": 12},
            ],
        }
        return {"actor": actor, "vehicle": vehicle, "weapons": weapons}


STEPS: tuple[tuple[str, dict, str | None], ...] = (
    # (what happens, what changes, the game log's HUD notification at the same moment)
    ("Sitting in a Drake Cutter, power off. The first frames are the baseline: quiet", {}, None),
    ("Powerplant on", {"power": True}, None),
    ("Take off, gear up", {"landed": False, "gear": "RETRACTED", "speed": 120.0, "altitude": 1500.0}, None),
    ("Something locks on", {"radar": "MAJOR_ON"}, None),
    ("Taking hits, shields down", {"hit": "MAJOR_FLASHING", "shields": "MAJOR_ON"}, None),
    ("Shields back up", {"hit": "OFF", "shields": "NOMINAL", "radar": "NOMINAL"}, None),
    ("Quantum jump", {"thrusters": "MAJOR_ON", "g": 0.0, "altitude": NO_PLANET, "speed": 0.0}, None),
    ("Arrived", {"thrusters": "NOMINAL", "g": 1.0, "altitude": 2000.0, "speed": 80.0, "place": "New Babbage"}, None),
    ("Reward of 12500 aUEC", {"balance": 37_500}, "Awarded 12500 aUEC:"),
    ("Hydrogen low", {"hydrogen": 0.1}, "Low Fuel"),
    ("Landing, gear down", {"landed": True, "gear": "DEPLOYED", "speed": 0.0}, None),
    ("Pilot down", {"health": 0.0}, "Incapacitated"),
    ("Respawned at a station", {"health": 100.0, "seated": False}, None),
)


def session(delay: float) -> list[tuple[float, Pilot, str, str | None]]:
    """(seconds from the start, what the game shows from then on, label, HUD notification) per step."""
    pilot = Pilot()
    steps = []
    for index, (label, changes, notification) in enumerate(STEPS):
        pilot = replace(pilot, **changes)
        steps.append((index * delay, pilot, label, notification))
    return steps


def frames(delay: float, start: float = 0.0) -> list[tuple[float, dict]]:
    """The whole session as (time, frame) at 20 frames a second, for the tests: what the server streams."""
    steps = session(delay)
    end = steps[-1][0] + delay
    result = []
    for tick in range(int(end * FRAMES_PER_SECOND)):
        t = tick / FRAMES_PER_SECOND
        pilot = [step[1] for step in steps if step[0] <= t][-1]
        result.append((start + t, pilot.frame()))
    return result


class FakeGame:
    """Streams the current frame 20 times a second to everyone who asks."""

    def __init__(self) -> None:
        self.frame: dict = Pilot().frame()
        self.stopped = threading.Event()
        self.last = {}
        self.menu = True
        self.auth_error = None

    def actions(self, request, context):
        from services.sc_telemetry.schema import message_class
        self.authenticate(request, context)
        response = message_class("ListTriggerableActionsResponse")()
        response.actions.add(action_name="lights", category="Ship")
        response.actions.add(action_name="ping", category="Ship", holdable=True)
        return response.SerializeToString()

    def trigger(self, request, context):
        from services.sc_telemetry.schema import message_class
        self.authenticate(request, context)
        action = message_class("TriggerGameActionRequest").FromString(request)
        name = action.action_name
        now = time.monotonic()
        if name not in ("lights", "ping"):
            status = 2
        elif action.hold_ms and name != "ping":
            status = 6
        elif self.menu:
            status = 7
        elif now < self.last.get(name, 0):
            status = 4
        else:
            status = 1
            self.last[name] = now + max(0.2, min(10, action.hold_ms / 1000))
        return message_class("TriggerGameActionResponse")(status=status).SerializeToString()

    def authenticate(self, request, context):
        import grpc
        import os

        if self.auth_error:
            context.abort(getattr(grpc.StatusCode, self.auth_error), "simulated failure")
        secret = os.environ.get("SC_FAKE_PASSPHRASE")
        if not secret:
            context.abort(grpc.StatusCode.UNAVAILABLE, "set SC_FAKE_PASSPHRASE")
        if dict(context.invocation_metadata()).get("authorization") != f"Bearer {secret}":
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "wrong passphrase")
        return b""

    def stream(self, request, context):
        self.authenticate(request, context)
        from google.protobuf.json_format import ParseDict

        from services.sc_telemetry.schema import message_classes

        response_cls = message_classes()[1]
        print("  Wingman connected")
        sequence = 0
        while context.is_active() and not self.stopped.is_set():
            if self.menu:
                time.sleep(0.05)
                continue
            sequence += 1
            frame = ParseDict(_clamped(self.frame), response_cls())
            frame.header.sequence = sequence
            frame.game.state = 3
            if "actor" in self.frame and "tracked_contract" not in self.frame["actor"].get("state", {}):
                contract = frame.actor.state.tracked_contract
                contract.revision = 1 + (sequence - 1) // 400
                if sequence % 400 == 1:
                    contract.details.title = f"Test flight {contract.revision}"
            yield frame
            time.sleep(1 / FRAMES_PER_SECOND)


def _clamped(value):
    if isinstance(value, dict):
        return {key: _clamped(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clamped(item) for item in value]
    if isinstance(value, float) and value > FLOAT_MAX:
        return FLOAT_MAX
    return value


def serve(game: FakeGame):
    import grpc

    from services.sc_telemetry.schema import SERVICE, message_classes

    request_cls, _ = message_classes()
    handler = grpc.method_handlers_generic_handler(SERVICE, {
        "ListTriggerableActions": grpc.unary_unary_rpc_method_handler(game.actions),
        "TriggerGameAction": grpc.unary_unary_rpc_method_handler(game.trigger),
        "TelemetryStream": grpc.unary_stream_rpc_method_handler(
            game.stream, request_deserializer=request_cls.FromString,
            response_serializer=lambda message: message.SerializeToString())})
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
    server.add_generic_rpc_handlers((handler,))
    server.add_insecure_port("127.0.0.1:2942")
    server.start()
    return server


def _game_log(folder: str) -> Path:
    import sc_gamelog_fake  # next to this script

    log = Path(folder).expanduser() / "LIVE" / "Game.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    stamp = sc_gamelog_fake._stamp
    log.write_text(
        f"{stamp()}Log started on {time.strftime('%a %b %d %H:%M:%S %Y', time.gmtime())}\n"
        f"{stamp()}User Login Success Handle[MacPilot]\n"
        f"{stamp()}[Notice] <Register Service> Service 'sc.game.telemetry.v1.GameTelemetryService' registered "
        "[Team_OnlineTech][gRPC]\n",
        encoding="utf-8",
    )
    print(f"Game folder for Wingman: {log.parent.parent}")
    return log


def _write_notice(log: Path, text: str) -> None:
    import sc_gamelog_fake

    with log.open("a", encoding="utf-8") as stream:
        stream.write(sc_gamelog_fake._stamp() + sc_gamelog_fake._hud(text) + "\n")


def _replay(game: FakeGame, file: str) -> None:
    with gzip.open(file, "rt", encoding="utf-8") as handle:
        recorded = [(row["t"], row["frame"]) for row in map(json.loads, handle)]
    print(f"Replaying {len(recorded)} recorded frames, again and again. Ctrl+C stops.")
    while True:
        previous = recorded[0][0]
        for t, frame in recorded:
            time.sleep(max(0.0, min(t - previous, 1.0)))
            previous = t
            game.frame = frame
        print("  (from the start)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--delay", type=float, default=10.0, help="seconds between steps")
    parser.add_argument("--with-gamelog", action="store_true", help="also write the matching Game.log lines")
    parser.add_argument("--folder", default=str(Path.home() / "SC-Fake"), help="game folder for --with-gamelog")
    parser.add_argument("--replay", help="stream a recorded moment (.jsonl.gz) instead of the flight")
    parser.add_argument("--auth-error", choices=["UNAVAILABLE", "UNAUTHENTICATED", "RESOURCE_EXHAUSTED", "UNIMPLEMENTED"])
    args = parser.parse_args()

    game = FakeGame()
    game.auth_error = args.auth_error
    server = serve(game)
    print("Fake Star Citizen telemetry on 127.0.0.1:2942. Waiting a few seconds for Wingman to connect.")
    try:
        time.sleep(5)
        game.menu = False
        if args.replay:
            _replay(game, args.replay)
            return
        log = _game_log(args.folder) if args.with_gamelog else None
        for _, pilot, label, notification in session(args.delay):
            game.frame = pilot.frame()
            print(f"  {label}" + (f"  (Game.log: {notification})" if log and notification else ""))
            if log and notification:
                _write_notice(log, notification)
            # The values drift in between, a few times a second, as they do in flight.
            until = time.monotonic() + args.delay
            while time.monotonic() < until:
                time.sleep(0.25)
                game.frame = pilot.frame(time.monotonic())
        print("Done. Run it again for another flight.")
    except KeyboardInterrupt:
        pass
    finally:
        game.stopped.set()
        server.stop(0)


if __name__ == "__main__":
    main()
