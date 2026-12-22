"""One immutable proposal per Wingman. Button and speech consume it under the same lock.

A proposal is the only way a game event leads to a game action: the Wingman asks, and the player's deliberate
answer runs it. So the answer must be one: the voice window opens only once the question has been spoken to the
end, a spoken answer must be an unambiguous yes or no, and anything else drops the proposal without running it.
"""

from __future__ import annotations

from dataclasses import dataclass
import secrets
import threading
import time

from api.interface import CommandConfig, StarCitizenAction
from services.name_match import without_name, words_of

SPEECH_GRACE_S = 0.5
"""Speech heard this soon after the question ended began before it: it answers someone else."""
LATE_S = 5.0
"""A yes or no this soon after the window closed is a late answer to it. Later it is a new request."""
MAX_ANSWER_WORDS = 6

# Unambiguous short answers in the four client languages. An answer counts when every word is in one side's
# vocabulary (core or filler) and at least one is a core word, and it holds no core word of the other side.
_YES_CORE = {
    "yes", "yeah", "yep", "yup", "sure", "ok", "okay", "affirmative", "confirm", "confirmed", "proceed", "roger",
    "ja", "jawohl", "jo", "jup", "klar", "genau", "mach", "los", "bestätigt", "positiv", "gerne", "gern",
    "oui", "ouais", "d'accord", "vas-y", "allez", "confirme", "confirmé",
    "sí", "si", "claro", "dale", "vale", "hazlo", "adelante", "afirmativo",
}
_YES_FILL = {"do", "it", "go", "ahead", "for", "das", "es", "schon", "bitte", "please", "de", "acuerdo", "now", "jetzt"}
_NO_CORE = {
    "no", "nope", "nah", "negative", "cancel", "don't", "dont", "not", "abort", "stop",
    "nein", "nee", "nö", "ne", "lass", "abbrechen", "stopp", "negativ", "nicht",
    "non", "annule", "annuler", "pas",
    "cancela", "cancelar", "negativo", "para",
}
_NO_FILL = {"do", "it", "das", "es", "thanks", "danke", "merci", "gracias", "now", "jetzt", "maintenant", "mind", "never"}
_POLITE = {"please", "bitte", "thanks", "thank", "you", "danke", "merci", "gracias", "por", "favor", "s'il", "vous", "plaît", "plait"}
_YES_PHRASES = {"do it", "do that", "go", "go ahead", "go for it", "let's go", "lets go", "make it so"}
_NO_PHRASES = {"never mind", "forget it", "vergiss es", "lieber nicht", "laisse tomber", "mejor no"}


def classify(text: str, name: str = "") -> bool | None:
    """True for an unambiguous yes, False for an unambiguous no, None for anything else."""
    words = without_name(words_of(text or ""), name) if name else words_of(text or "")
    if not words or len(words) > MAX_ANSWER_WORDS:
        return None
    meaningful = [w for w in words if w not in _POLITE] or words
    phrase = " ".join(meaningful)
    if phrase in _YES_PHRASES:
        return True
    if phrase in _NO_PHRASES:
        return False
    yes = any(w in _YES_CORE for w in meaningful)
    no = any(w in _NO_CORE for w in meaningful)
    if yes == no:
        return None
    side = (_YES_CORE | _YES_FILL) if yes else (_NO_CORE | _NO_FILL)
    if not all(w in side or w in _POLITE for w in words):
        return None
    return yes


@dataclass(frozen=True)
class Proposal:
    id: str
    question: str
    action: CommandConfig | StarCitizenAction
    target: tuple
    origin: str


EARLY = "early"
"""Heard before the question ended: ignored, the proposal stays."""
LATE = "late"
"""A yes or no just after the window closed: the player is told it is too late."""
STALE = "stale"
"""The seat, ship or session changed since the question: the player is told nothing ran."""
UNCLEAR = "unclear"
"""Something else than yes or no: the proposal is dropped and the utterance is a new request."""


class Confirmation:
    def __init__(self):
        self._lock = threading.Lock()
        self._pending = None
        self._opened = self._expires = 0.0
        self._voice = False

    def reserve(self, question, action, target, origin, replace=False):
        """`replace`: the player's own request takes the place of a question that is still open."""
        with self._lock:
            if self._pending and not replace and (not self._opened or self._expires > time.monotonic()):
                return None
            self._opened = self._expires = 0.0
            self._voice = False
            self._pending = Proposal(secrets.token_hex(16), question, action.model_copy(deep=True), target, origin)
            return self._pending

    def open(self, proposal, seconds, voice=True):
        """Open the answer window once the question is out. `voice`: it was spoken to the end, so a spoken answer
        counts; otherwise only the button does."""
        with self._lock:
            if self._pending is not proposal:
                return False
            self._opened = time.monotonic()
            self._expires = self._opened + seconds
            self._voice = bool(voice)
            return True

    def cancel(self, proposal):
        with self._lock:
            if self._pending is proposal:
                self._pending = None

    @property
    def waiting(self) -> bool:
        """A question is on its way or can still be answered."""
        with self._lock:
            return bool(self._pending and (not self._opened or time.monotonic() < self._expires))

    @property
    def listening(self) -> bool:
        """A spoken yes or no would answer the open question right now."""
        with self._lock:
            return bool(self._pending and self._voice and self._opened and time.monotonic() < self._expires)

    def consume(self, target, *, answer=None, button=None, voice=False, heard_at=None, name=""):
        """Return (proposal, outcome) or None when the input has nothing to do with the proposal.

        outcome: True (approved), False (declined), or EARLY, LATE, STALE, UNCLEAR."""
        with self._lock:
            pending = self._pending
            now = time.monotonic()
            if not pending or (button is not None and pending.id != button):
                return None
            decision = bool(answer) if button is not None else classify(answer, name)
            if button is None:
                if not self._opened or not self._voice and voice:
                    # The question is not out yet, or was never spoken: speech cannot answer it.
                    return (pending, EARLY) if decision is not None and self._opened == 0.0 else None
                if voice and (heard_at if heard_at is not None else now) < self._opened + SPEECH_GRACE_S:
                    return (pending, EARLY) if decision is not None else None
            elif not self._opened:
                return None
            if now >= self._expires:
                self._pending = None
                if button is not None or (decision is not None and now < self._expires + LATE_S):
                    return pending, LATE
                return None
            if pending.target != target:
                self._pending = None
                return (pending, STALE) if decision is not None or button is not None else (pending, UNCLEAR)
            self._pending = None
            if decision is None:
                return pending, UNCLEAR
            return pending, decision
