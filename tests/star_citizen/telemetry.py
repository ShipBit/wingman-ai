"""Helpers for the Star Citizen telemetry tests: recorded moments, a replay and a fake game.

The moments in sc_telemetry_fixtures/ were cut from live field tests (Star Citizen 4.10.2, 2026-10-26 to
2026-10-28): one line per frame, {"t": unix time, "frame": the frame as JSON}. They hold ship and weapon instance
ids, seat names and a UEC balance, no player names.
"""

import gzip
import json
import os
import threading
from concurrent import futures
from os import path

import grpc
from google.protobuf.json_format import ParseDict

from services.sc_telemetry.handler import Handler
from services.sc_telemetry.schema import SERVICE, message_classes

FIXTURES = path.join(path.dirname(__file__), "sc_telemetry_fixtures")
FLOAT_MAX = 3.4028234663852886e38
"""The game sends 3.4028235e38 for "no planet altitude", a hair above what ParseDict takes for a float."""


def load_frames(name: str) -> list[tuple[float, dict]]:
    with gzip.open(path.join(FIXTURES, f"{name}.gz"), "rt", encoding="utf-8") as handle:
        return [(row["t"], row["frame"]) for row in map(json.loads, handle)]


def replay(frames: list):
    handler = Handler()
    events, states = [], []
    for t, frame in frames:
        events.extend(handler.update(frame, t))
        states.append((t, handler.state))
    return handler, events, states


def leaf_paths(value, path: str = "") -> set[str]:
    """Every field path of a frame, a list's items as `name[]`, as in the fake game's LIVE_PATHS."""
    if isinstance(value, dict):
        return set().union(*(leaf_paths(item, f"{path}.{key}" if path else key) for key, item in value.items()))
    if isinstance(value, list):
        return set().union(*(leaf_paths(item, path + "[]") for item in value))
    return {path}


def recorded_paths() -> set[str]:
    """Every field path in the recordings of the live game."""
    names = [name[:-3] for name in os.listdir(FIXTURES) if name.endswith(".jsonl.gz")]
    return set().union(*(leaf_paths(frame) for name in names for _, frame in load_frames(name)))


def ids(events) -> list[str]:
    return [event.type for event in events]


def _clamped(value):
    if isinstance(value, dict):
        return {key: _clamped(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clamped(item) for item in value]
    if isinstance(value, float) and value > FLOAT_MAX:
        return FLOAT_MAX
    return value


def to_message(frame: dict):
    return ParseDict(_clamped(frame), message_classes()[1]())


class FakeGame:
    """A game on a free local port. It streams what `send` gets to every caller and keeps the stream open in
    between, like the game in its menus, until `close_stream` or `stop`. With `telemetry=False` it answers like a
    game without the service (a patch that renamed it)."""

    def __init__(self, telemetry: bool = True, port: int = 0) -> None:
        self._frames: list[dict] = []
        self._new = threading.Condition()
        self._closed = False
        self.passphrase = "test"
        self.calls = 0
        self.triggered = []
        self.holds = []
        """Per trigger, the hold the game was asked for; None when the request had none."""
        self.probes = 0
        self.probe_error = None
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
        if telemetry:
            request_cls, _ = message_classes()
            handler = grpc.method_handlers_generic_handler(SERVICE, {
                "TriggerGameAction": grpc.unary_unary_rpc_method_handler(self._trigger),
                "ListTriggerableActions": grpc.unary_unary_rpc_method_handler(self._probe),
                "TelemetryStream": grpc.unary_stream_rpc_method_handler(
                    self._stream, request_deserializer=request_cls.FromString,
                    response_serializer=lambda message: message.SerializeToString())})
            self.server.add_generic_rpc_handlers((handler,))
        self.port = self.server.add_insecure_port(f"127.0.0.1:{port}")
        self.address = f"127.0.0.1:{self.port}"
        self.server.start()

    @staticmethod
    def free_port() -> int:
        """A port nothing listens on right now, for a game that starts later."""
        import socket

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            return probe.getsockname()[1]

    def send(self, *frames: dict) -> None:
        with self._new:
            self._frames.extend(frames)
            self._new.notify_all()

    def close_stream(self) -> None:
        with self._new:
            self._closed = True
            self._new.notify_all()

    def open_stream(self) -> None:
        """Takes streams again after `close_stream`."""
        with self._new:
            self._closed = False

    def stop(self) -> None:
        self.close_stream()
        self.server.stop(0)

    def _authorize(self, context):
        if dict(context.invocation_metadata()).get("authorization") != f"Bearer {self.passphrase}":
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "invalid passphrase")

    def _probe(self, request, context):
        self.probes += 1
        if self.probe_error:
            context.abort(self.probe_error, "probe failed")
        self._authorize(context)
        from services.sc_telemetry.schema import message_class
        reply = message_class("ListTriggerableActionsResponse")()
        reply.actions.add(action_name="lights", category="ship")
        return reply.SerializeToString()

    def _trigger(self, request, context):
        from services.sc_telemetry.schema import message_class
        self._authorize(context)
        triggered = message_class("TriggerGameActionRequest").FromString(request)
        self.triggered.append(triggered.action_name)
        self.holds.append(triggered.hold_ms if triggered.HasField("hold_ms") else None)
        return message_class("TriggerGameActionResponse")(status=4).SerializeToString()

    def _stream(self, request, context):
        self._authorize(context)
        self.calls += 1
        with self._new:
            sent = len(self._frames)  # a new caller gets what comes from now on
        while context.is_active():
            with self._new:
                while sent >= len(self._frames) and not self._closed and context.is_active():
                    self._new.wait(0.1)
                if self._closed or not context.is_active():
                    return
                frames = self._frames[sent:]
                sent = len(self._frames)
            for frame in frames:
                yield to_message(frame)
