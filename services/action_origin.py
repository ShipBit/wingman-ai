"""A short-lived authority for deliberate inputs. No authority crosses an event queue."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass
class _Turn:
    active: bool = True


_turn: ContextVar[_Turn | None] = ContextVar("player_turn", default=None)


def player_initiated() -> bool:
    turn = _turn.get()
    return turn is not None and turn.active


def clear_authority() -> None:
    """Start an independent subscriber task, even when registered inside a turn."""
    _turn.set(None)


@contextmanager
def player_action(authorized: bool = True):
    """For a deliberate player input only. Child tasks share its expiry."""
    turn = _Turn(authorized)
    token = _turn.set(turn)
    try:
        yield
    finally:
        turn.active = False
        _turn.reset(token)
