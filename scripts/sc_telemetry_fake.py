"""Plays Star Citizen situations into Wingman's telemetry, for testing without the game.

Runs a fake game on 127.0.0.1:2942 that streams telemetry the way Star Citizen does, 20 frames a second.
Set SC_FAKE_PASSPHRASE to the same test passphrase as Wingman. In
Wingman, say you play Star Citizen and switch on telemetry (Settings > Star Citizen), then run from the repo root:

    python scripts/sc_telemetry_fake.py                       # the tour: every moment Core has an event for
    python scripts/sc_telemetry_fake.py --scenario demo --loop  # a pilot's ordinary round, in real time, forever
    python scripts/sc_telemetry_fake.py --scenario combat     # one situation (see --help for the list)
    python scripts/sc_telemetry_fake.py --scenario transit --loop
    python scripts/sc_telemetry_fake.py --live                # only what the live game was seen sending
    python scripts/sc_telemetry_fake.py --delay 6             # faster: --delay is the length of one beat
    python scripts/sc_telemetry_fake.py --with-gamelog        # the game log too, for both sources at once
    python scripts/sc_telemetry_fake.py --replay tests/star_citizen/sc_telemetry_fixtures/combat_2026-10-28.jsonl.gz

demo is the one to leave running while working on the cockpit: walk to the hangar, board, power the systems up one
by one, take off, fly a lap over Area18, land, power down, walk back, and again. It ignores --delay.

Scenarios: demo, on-foot, eva, flight, combat, transit, power-restart, and tour (the default), which runs on foot in
Area18, a Drake Cutter out of the atmosphere, a quantum jump to ARC-L1, a fight there, the landing, an EVA that ends
badly and the respawn.

Each scenario is a list of beats; values glide from one beat to the next and drift a little in between, so the
view moves the way it does in the game. Shapes, enums and magnitudes follow the recordings of the live game in
tests/star_citizen/sc_telemetry_fixtures (October 2026): speed in m/s, 3.4e38 for an altitude outside a planet's
frame, 1.0003 g of ship gravity, vitals as {current, max}, no vehicle or weapons at all on foot, no gravity in
EVA, and frozen instruments during a quantum jump.

Without --live the frames carry every field the SDK defines, so a view can be designed for them. The live game
has NOT been seen sending these (none of them is in any recording): the ship's hull health, shields and shield
faces, quantum travel (state, spool, calibration, destination, ETA, distance), quantum fuel, the location
(hierarchy, jurisdiction, armistice zone), the operator mode, the master mode, the manufacturer, lights, doors,
the CrimeStat, the player name, radiation, intoxication and a few settings. --live leaves all of them out
(LIVE_PATHS lists what stays); a quantum jump then shows only as the thruster light and zero g, as in the game.

--with-gamelog writes a new Game.log into ~/SC-Fake/LIVE (set Settings > Star Citizen > game folder to ~/SC-Fake)
with the lines the game writes at the same moments: the telemetry service registering, a reward, low fuel and going
down. Keep --delay at 8 s or more with it: a wallet change only counts 5 s after the balance settled.
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import threading
import time
from concurrent import futures
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# The scenarios live in Core, where the dev-mode simulator plays them too.
from services.sc_telemetry.simulator import (  # noqa: E402
    FLOAT_MAX, FRAMES_PER_SECOND, LIVE_PATHS, NO_PLANET, PLACES, POWER_ORDER, QUANTUM_SPEED, SCENARIOS, SHIP_GRAVITY,
    SHIPS, START, Beat, Timeline, _clamped, beat, board, frames, render, timeline,
)


class FakeGame:
    """Streams the current frame 20 times a second to everyone who asks."""

    def __init__(self) -> None:
        self.frame: dict = render(timeline().at(0.0))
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
    parser.add_argument("--scenario", choices=SCENARIOS, default="tour", help="what to play (default: tour)")
    parser.add_argument("--delay", type=float, default=10.0, help="seconds per beat (a quantum jump keeps its length)")
    parser.add_argument("--live", action="store_true", help="send only the fields the live game was seen sending")
    parser.add_argument("--loop", action="store_true", help="play the scenario again and again")
    parser.add_argument("--with-gamelog", action="store_true", help="also write the matching Game.log lines")
    parser.add_argument("--folder", default=str(Path.home() / "SC-Fake"), help="game folder for --with-gamelog")
    parser.add_argument("--replay", help="stream a recorded moment (.jsonl.gz) instead of a scenario")
    parser.add_argument("--auth-error", choices=["UNAVAILABLE", "UNAUTHENTICATED", "RESOURCE_EXHAUSTED", "UNIMPLEMENTED"])
    args = parser.parse_args()

    line = timeline(args.scenario, args.delay)
    game = FakeGame()
    game.auth_error = args.auth_error
    game.frame = render(line.at(0.0), 0.0, args.live)
    server = serve(game)
    print("Fake Star Citizen telemetry on 127.0.0.1:2942. Waiting a few seconds for Wingman to connect.")
    try:
        time.sleep(5)
        game.menu = False
        if args.replay:
            _replay(game, args.replay)
            return
        log = _game_log(args.folder) if args.with_gamelog else None
        print(f"Playing '{args.scenario}' ({line.duration:.0f} s){' with live fields only' if args.live else ''}.")
        while True:
            beats = line.beat_starts()
            began = time.monotonic()
            while (elapsed := time.monotonic() - began) < line.duration:
                while beats and beats[0][0] <= elapsed:
                    _, item = beats.pop(0)
                    print(f"  {item.label}" + (f"  (Game.log: {item.notice})" if log and item.notice else ""))
                    if log and item.notice:
                        _write_notice(log, item.notice)
                game.frame = render(line.at(elapsed), elapsed, args.live)
                time.sleep(1 / FRAMES_PER_SECOND)
            if not args.loop:
                break
            print("  (from the start)")
        print("Done. Run it again for another round, or use --loop.")
    except KeyboardInterrupt:
        pass
    finally:
        game.stopped.set()
        server.stop(0)


if __name__ == "__main__":
    main()
