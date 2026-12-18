"""One immutable proposal per Wingman. Button and speech consume it under the same lock."""

from __future__ import annotations

from dataclasses import dataclass
import secrets
import threading
import time

from api.interface import CommandConfig, StarCitizenAction


@dataclass(frozen=True)
class Proposal:
    id: str
    question: str
    action: CommandConfig | StarCitizenAction
    target: tuple
    origin: str


class Confirmation:
    def __init__(self):
        self._lock = threading.Lock()
        self._pending = None
        self._opened = self._expires = 0.0

    def reserve(self, question, action, target, origin):
        with self._lock:
            if self._pending and (not self._opened or self._expires > time.monotonic()):
                return None
            self._opened = self._expires = 0.0
            self._pending = Proposal(secrets.token_hex(16), question, action.model_copy(deep=True), target, origin)
            return self._pending

    def open(self, proposal, seconds):
        with self._lock:
            if self._pending is not proposal:
                return False
            self._opened = time.monotonic()
            self._expires = self._opened + seconds
            return True

    def cancel(self, proposal):
        with self._lock:
            if self._pending is proposal:
                self._pending = None

    def consume(self, target, *, answer=None, button=None, voice=False, heard_at=None):
        """Return (proposal, approved), or None for stale inputs and unrelated requests."""
        with self._lock:
            pending = self._pending
            now = time.monotonic()
            if not pending or (button is not None and pending.id != button):
                return None
            text = answer.casefold().strip().strip(".,!?¡¿").strip() if button is None else ""
            short = text in {"yes", "ja", "oui", "sí", "si", "no", "nein", "non"}
            if not self._opened or (voice and (heard_at if heard_at is not None else now) < self._opened + 0.5):
                return (pending, None) if short else None
            self._pending = None
            if now >= self._expires or pending.target != target:
                return (pending, None) if short else None
            if button is None:
                if text in {"yes", "ja", "oui", "sí", "si"}:
                    answer = True
                elif text in {"no", "nein", "non"}:
                    answer = False
                else:
                    return None
            return pending, answer is True
