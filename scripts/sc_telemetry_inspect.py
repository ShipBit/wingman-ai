"""Inspect a live game on loopback or replay a local JSONL recording without starting Wingman."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from getpass import getpass
import gzip
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.printr import Printr
from services.sc_telemetry.events import BASELINE
from services.sc_telemetry.field_events import EventData
from services.sc_telemetry.handler import Handler
from services.sc_telemetry.reader import TelemetryReader
from services.sc_telemetry.schema import message_classes, raw_frame
from services.sc_telemetry.updates import package


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--replay", type=Path, help="Local .jsonl.gz recording")
    source.add_argument("--record", type=Path, help="New .jsonl.gz file. Includes private in-game data.")
    parser.add_argument("--port", type=int, default=2942)
    parser.add_argument("--events", type=Path, help="Event package to test")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("invalid port")

    def log(text):
        Printr().print(text, server_only=True)

    rules = EventData(package(args.events.read_bytes()) if args.events else BASELINE, message_classes()[1])
    log(f"SDK sc-5.0.4, events revision {rules.config['revision']}, {len(rules.rules)} field rules")
    handler = Handler(rules)
    previous = None
    samples = 0

    def inspect_frame(frame, timestamp):
        nonlocal handler, previous, samples
        sequence = frame.get("header", {}).get("sequence")
        if sequence is not None:
            sequence = int(sequence)
            if sequence == previous:
                return
        menu = "game" in frame and frame["game"].get("state") != "GAME_STATE_IN_GAME"
        if menu or (sequence is not None and previous is not None and sequence < previous):
            handler = Handler(rules)
            for rule in rules.rules:
                rule.reset()
        previous = sequence
        if menu:
            return
        events = handler.update(frame, timestamp)
        state = handler.latest
        events += rules.evaluate(state, frame, timestamp)
        samples += 1
        if samples % 20 == 1 or events:
            ship = state.get("vehicle") or {}
            gauges = ship.get("instruments", {})
            # Keep player handles, objectives, balances and other free text out of diagnostic logs.
            log(
                f"Frame {sequence or samples} | speed {gauges.get('speed')} | shields "
                f"{(ship.get('shields') or {}).get('level')} | jump {state['derived']['in_jump']} | "
                f"events {', '.join(e.type for e in events) or '-'}"
            )

    if args.replay:
        with gzip.open(args.replay, "rt", encoding="utf-8") as file:
            for line in file:
                row = json.loads(line)
                inspect_frame(row["frame"], row["t"])
        log(f"Replayed {samples} frames")
        return

    with ExitStack() as stack:
        secret = getpass("Game passphrase: ")
        recording = None
        if args.record:
            log("Recording raw game data locally. Keep this file private.")
            file = stack.enter_context(open(args.record, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)))
            recording = stack.enter_context(gzip.GzipFile(fileobj=file, mode="wb"))

        def receive(message):
            frame, timestamp = raw_frame(message), time.time()
            if recording:
                recording.write((json.dumps({"frame": frame, "t": timestamp}) + "\n").encode())
            inspect_frame(frame, timestamp)

        def status(state, detail):
            log(f"{state} {detail or ''}")
            if state == "connected":
                log(f"{len(reader.actions)} actions available")

        reader = TelemetryReader(
            receive, status, lambda e: log(type(e).__name__), secret, f"127.0.0.1:{args.port}"
        )
        reader.start()
        try:
            while reader.alive:
                time.sleep(0.25)
        except KeyboardInterrupt:
            pass
        finally:
            reader.stop()


if __name__ == "__main__":
    main()
