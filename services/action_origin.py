"""A short-lived authority for deliberate inputs. No authority crosses an event queue."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass
class _Turn:
    active: bool = True
    confirmed: bool = False
    """The player said yes to exactly this action."""
    asks: bool = False
    """What needs the player's yes is asked when the turn is over, not in the middle of it."""
    questions: list = field(default_factory=list)


_turn: ContextVar[_Turn | None] = ContextVar("player_turn", default=None)


def player_initiated() -> bool:
    turn = _turn.get()
    return turn is not None and turn.active


def player_confirmed() -> bool:
    """The player was asked about this action and said yes."""
    turn = _turn.get()
    return turn is not None and turn.active and turn.confirmed


def ask_after_turn(command) -> bool:
    """Keep the question for the end of the player's turn that wants this command. False outside of one."""
    turn = _turn.get()
    if turn is None or not turn.active or not turn.asks:
        return False
    turn.questions.append(command)
    return True


def questions_due() -> int:
    """How many commands of this turn wait for its end to be asked about."""
    turn = _turn.get()
    return len(turn.questions) if turn else 0


def clear_authority() -> None:
    """Start an independent subscriber task, even when registered inside a turn."""
    _turn.set(None)


@contextmanager
def player_action(authorized: bool = True, *, confirmed: bool = False, asks: bool = False):
    """For a deliberate player input only. Child tasks share its expiry."""
    turn = _Turn(authorized, confirmed, asks)
    token = _turn.set(turn)
    try:
        yield turn
    finally:
        turn.active = False
        _turn.reset(token)
