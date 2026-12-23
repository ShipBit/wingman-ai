"""The connection to the game: one TelemetryStream call in its own thread, reconnecting until stopped.

No interpretation here. Every message goes to `on_message(message)` and every change of the connection to
`on_state(state, detail)`. States: `waiting` (nothing listens on the port: the game is not running or runs without
telemetry), `connected` (the stream is open, no frames yet: menus or loading), `live`, `incompatible` (the game
answers, but not in the shape the schema knows: a game patch changed it), `stopped`.

Authenticate on loopback before opening the potentially silent stream.
"""
from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable

import grpc

from services.sc_telemetry.game_settings import valid_passphrase
from services.sc_telemetry.schema import SERVICE, STREAM_METHOD, message_class, message_classes

ADDRESS = "127.0.0.1:2942"
CONNECT_TIMEOUT_S = 2.0
RETRY_S = (1.0, 2.0, 4.0, 8.0, 16.0, 30.0)
"""Waits between attempts on a game that answers but fails the call (backoff.rs). Reset after a session of a second."""
NOTHING_LISTENS_S = 2.0
"""Wait while nothing listens on the port. A loopback connect is cheap, and the player expects Wingman to notice the
game within seconds of switching Game Telemetry on, however long Core has been waiting."""
LAUNCH_WINDOW_S = 15.0
"""Right after the reader starts, a failing game is retried at least every 2 s (stream.rs's launch window)."""
ANSWERED = "answered"
"""Detail of WAITING when the game answered but the call failed (lockout, a quitting game): it runs."""
JOIN_TIMEOUT_S = 5.0
LOOK_AGAIN_S = 5.0
"""How often to look for a passphrase the game has not refused yet, while there is none to try."""

WAITING = "waiting"
CONNECTED = "connected"
LIVE = "live"
INCOMPATIBLE = "incompatible"
STOPPED = "stopped"

# The game answered, but the call does not fit: a renamed service or method, or messages that do not decode.
INCOMPATIBLE_CODES = frozenset({
    grpc.StatusCode.UNIMPLEMENTED,
    grpc.StatusCode.INTERNAL,
    grpc.StatusCode.UNKNOWN,
    grpc.StatusCode.DATA_LOSS,
    grpc.StatusCode.INVALID_ARGUMENT,
    grpc.StatusCode.FAILED_PRECONDITION,
})


class TelemetryReader:
    def __init__(
        self,
        on_message: Callable[[object], None],
        on_state: Callable[[str, str | None], None],
        on_error: Callable[[Exception], None],
        passphrase: str,
        address: str = ADDRESS,
        find_passphrases: Callable[[], list[str]] = lambda: [],
        on_passphrase: Callable[[str], None] = lambda passphrase: None,
    ) -> None:
        """`find_passphrases`: more to try when the game refuses `passphrase` or there is none, asked again and
        again. `on_passphrase` hears which of them the game took."""
        host, _, port = address.rpartition(":")
        if host != "127.0.0.1" or not port.isdigit():
            raise ValueError("telemetry is read from loopback only")
        self._on_message, self._on_state, self._on_error = on_message, on_state, on_error
        self._address = address
        self._passphrase = passphrase.strip() if isinstance(passphrase, str) else ""
        self._find_passphrases, self._on_passphrase = find_passphrases, on_passphrase
        self._refused: set[str] = set()
        self.actions = ()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._channel: grpc.Channel | None = None
        self._thread: threading.Thread | None = None
        self._state = ""

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="sc-telemetry", daemon=True)
        self._thread.start()

    def stop(self) -> bool:
        """Stop and wait for the thread. True when it ended in time."""
        self._stop.set()
        with self._lock:
            channel = self._channel
        if channel is not None:
            # Ends the open call at once, also while the game sends nothing (menus): the frame loop would
            # otherwise wait for the next frame. Channel.close() may be called from any thread.
            channel.close()
        if self._thread is None:
            return True
        self._thread.join(JOIN_TIMEOUT_S)
        return not self._thread.is_alive()

    def _to(self, state: str, detail: str | None = None) -> None:
        if state != self._state or state == INCOMPATIBLE or detail != getattr(self, "_detail", None):
            self._state = state
            self._detail = detail
            self._on_state(state, detail)

    def _next_passphrase(self) -> bool:
        """Takes one the game has not refused, the current one first. False when there is none."""
        try:
            found = self._find_passphrases()
        except Exception:  # noqa: BLE001 - files of the game: whatever they hold, the reader goes on
            found = []
        for candidate in (self._passphrase, *found):
            if valid_passphrase(candidate) and candidate not in self._refused:
                self._passphrase = candidate
                return True
        return False

    def _run(self) -> None:
        configured = self._passphrase
        while not self._next_passphrase():
            self._to("passphrase_wrong" if self._passphrase else "passphrase_missing")
            if self._stop.wait(LOOK_AGAIN_S):
                self._to(STOPPED)
                return
        request_cls, response_cls = message_classes()
        rejected = False
        looked_at = 0.0
        launch_until = time.monotonic() + LAUNCH_WINDOW_S
        attempt = 0
        while not self._stop.is_set():
            if rejected and time.monotonic() - looked_at >= LOOK_AGAIN_S:
                # The player may have made a new one in the game.
                looked_at = time.monotonic()
                rejected = not self._next_passphrase()
            started = None
            probing = False
            refused_now = False
            channel = grpc.insecure_channel(self._address, options=(("grpc.max_receive_message_length", 1 << 20), ("grpc.enable_retries", 0)))
            with self._lock:
                self._channel = channel
            try:
                if self._stop.is_set():
                    break
                if not self._connect(channel):
                    rejected = False
                    self._refused.clear()  # the next game may be another version, with a passphrase of its own
                    attempt = -1  # nothing listens: no backoff, the next game starts fresh
                elif not rejected:
                    probing = True
                    probe = channel.unary_unary(
                        f"/{SERVICE}/ListTriggerableActions",
                        request_serializer=lambda request: request.SerializeToString(),
                        response_deserializer=message_class("ListTriggerableActionsResponse").FromString,
                    )
                    result = probe(message_class("ListTriggerableActionsRequest")(), timeout=5, metadata=self._metadata())
                    probing = False
                    self._refused.clear()
                    if self._passphrase != configured:
                        configured = self._passphrase
                        self._on_passphrase(configured)
                    with self._lock:
                        self.actions = tuple(result.actions)
                    started = time.monotonic()
                    self._stream(channel, request_cls, response_cls)
            except grpc.RpcError as error:
                if self._stop.is_set():
                    break
                code = error.code()
                if code == grpc.StatusCode.UNAUTHENTICATED:
                    self._refused.add(self._passphrase)
                    looked_at = time.monotonic()
                    rejected = not self._next_passphrase()
                    if rejected:
                        self._to("passphrase_wrong")
                    # The game takes no call for a second after several wrong ones: one try per second.
                    refused_now = True
                elif probing and code == grpc.StatusCode.UNAVAILABLE:
                    self._to("passphrase_pending")
                elif code in INCOMPATIBLE_CODES:
                    self._to(INCOMPATIBLE, code.name)
                else:
                    self._to(WAITING, ANSWERED)
            except Exception as error:  # noqa: BLE001 - the reader outlives anything and reconnects
                if self._stop.is_set():
                    break
                self._to(INCOMPATIBLE, type(error).__name__)
            finally:
                with self._lock:
                    self._channel = None
                    self.actions = ()
                channel.close()
            if started is not None and time.monotonic() - started >= 1:
                attempt = 0
            if attempt < 0:
                wait = NOTHING_LISTENS_S
            else:
                delay = RETRY_S[min(attempt, len(RETRY_S) - 1)]
                cap = 2 if time.monotonic() < launch_until else 30
                wait = 1.0 if rejected or refused_now else min(cap, delay * random.uniform(0.8, 1.2))
            self._stop.wait(wait)
            attempt += 1
        self._to(STOPPED)

    def trigger(self, name: str, hold_ms: int | None = None) -> str:
        """One attempt on the authenticated session. Never replay a gameplay input."""
        from services.action_origin import player_initiated

        if not player_initiated():
            return "PLAYER_REQUIRED"
        with self._lock:
            channel, actions = self._channel, self.actions
        if channel is None or self._stop.is_set():
            return "DISCONNECTED"
        action = next((a for a in actions if a.action_name == name), None)
        if action is None:
            return "UNKNOWN_ACTION"
        if hold_ms is not None and (type(hold_ms) is not int or not 0 <= hold_ms <= 10000):
            return "INVALID_HOLD"
        if hold_ms and not action.holdable:
            return "HOLD_NOT_ALLOWED"
        request = message_class("TriggerGameActionRequest")(action_name=name)
        if hold_ms:
            # 0 is no hold, a plain press: older editors stored it, the game must not get it as one.
            request.hold_ms = hold_ms
        try:
            call = channel.unary_unary(
                f"/{SERVICE}/TriggerGameAction",
                request_serializer=lambda req: req.SerializeToString(),
                response_deserializer=message_class("TriggerGameActionResponse").FromString,
            )
            response = call(request, metadata=self._metadata(), timeout=5)
        except grpc.RpcError as error:
            return error.code().name
        except ValueError:  # The connection closed during dispatch.
            return "DISCONNECTED"
        status = response.DESCRIPTOR.fields_by_name["status"].enum_type.values_by_number.get(response.status)
        return status.name.removeprefix("TRIGGER_GAME_ACTION_STATUS_") if status else "UNKNOWN_STATUS"

    def _metadata(self):
        return (("authorization", f"Bearer {self._passphrase}"),)

    def _connect(self, channel: grpc.Channel) -> bool:
        """A call is lazy: only a ready channel proves the game listens."""
        try:
            grpc.channel_ready_future(channel).result(timeout=CONNECT_TIMEOUT_S)
        except grpc.FutureTimeoutError:
            if not self._stop.is_set():
                self._to(WAITING)
            return False
        return not self._stop.is_set()

    def _stream(self, channel: grpc.Channel, request_cls: type, response_cls: type) -> None:
        stream = channel.unary_stream(
            STREAM_METHOD,
            request_serializer=lambda request: request.SerializeToString(),
            response_deserializer=response_cls.FromString,
        )
        call = stream(request_cls(), wait_for_ready=False, metadata=self._metadata())
        if self._stop.is_set():  # stop() may have run before the channel had the call
            call.cancel()
            return
        self._to(CONNECTED)
        for message in call:
            if self._stop.is_set():
                return
            self._to(LIVE)
            try:
                self._on_message(message)
            except Exception as error:  # noqa: BLE001 - one bad frame, not a lost stream
                self._on_error(error)
        if not self._stop.is_set():
            self._to(WAITING)  # the game closed the stream: it quit or went back to the menu
