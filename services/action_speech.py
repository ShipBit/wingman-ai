"""What a Wingman says about an action it needs the player for: the question before it, that it is done, and why it did
not run.

In the Wingman's character and spoken language (prompts/action-question.md, -done.md, -refused.md), written by the
support model. When that is not ready or answers with something unusable, a plain line is said instead: the player
must always hear what is asked, but never a raw status code.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Optional

from services.file import get_prompt
from services.filler_response import language_rule
from services.spoken_language import language_name
from services.printr import Printr
from services.skill_local_ai import SamplingPreset
from services.token_utils import truncate_to_tokens

if TYPE_CHECKING:
    from wingmen.wingman import Wingman

printr = Printr()

BACKSTORY_TOKENS = 300
MAX_OUTPUT_TOKENS = 48
MAX_WORDS = 24

REASONS = {
    "RATE_LIMITED": "the game refused it: it was triggered again too quickly",
    "MAP_INACTIVE": "it is not available in the player's current situation, for example a ship action while on foot",
    "FILTERED": "the game blocks it right now, for example in a menu or a cutscene",
    "UNKNOWN_ACTION": "the game does not offer this action",
    "HOLD_NOT_ALLOWED": "this action cannot be held",
    "INVALID_HOLD": "the hold time is not valid",
    "DISCONNECTED": "the game is not connected",
    "PLAYER_REQUIRED": "only the player can start it",
    "NOT_ALLOWED": "game actions are switched off in Wingman's Star Citizen settings",
    "UNAUTHENTICATED": "the game refused the telemetry passphrase",
    "UNAVAILABLE": "the game did not answer",
    "DEADLINE_EXCEEDED": "the game did not answer in time",
    "FAILED": "the game could not do it",
    "NOT_CONFIRMED": "it needs the user's yes to a question first",
    "NOT_LANDED": "the ship is not on the ground, so its power stays on",
    "late": "the question had already expired",
    "stale": "the situation changed since the question, for example the seat or the ship",
}
"""Why an action did not run, for the model to put into words. Status names come from the game's
TriggerGameActionStatus or from gRPC."""


def reason_for(status: str) -> str:
    return REASONS.get(status, "the game refused it")


def _clean(text: Optional[str], question: bool) -> Optional[str]:
    if not text:
        return None
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if not lines or "<think" in lines[0]:
        return None
    line = lines[0].strip().strip("\"'“”„«»").strip()
    if not line or len(line.split()) > MAX_WORDS:
        return None
    if question != bool(re.search(r"[?？¿]", line)):
        return None
    return line


async def _write(wingman: "Wingman", template: str, user: str, question: bool, **values) -> Optional[str]:
    local_ai = getattr(wingman, "local_ai_service", None)
    if not local_ai or not local_ai.is_ready():
        return None
    settings = wingman.settings
    system = get_prompt(template).format(
        name=wingman.name,
        backstory=truncate_to_tokens(wingman.config.prompts.backstory or "", BACKSTORY_TOKENS).strip()
        or "A helpful assistant.",
        language_rule=language_rule(settings.spoken_language, settings.other_language),
        **values,
    )
    cue = f"{user}\n\nYour line, in {language_name(settings.spoken_language, settings.other_language)}:"
    try:
        result = await asyncio.to_thread(
            local_ai.support,
            cue,
            system,
            preset=SamplingPreset.BALANCED,
            reasoning=False,
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )
    except Exception as error:  # The model may be down; the plain line is said instead.
        printr.print(f"Action line not written: {error!r}", server_only=True)
        return None
    return _clean(result.text if result else None, question)


async def question(wingman: "Wingman", action: str, description: str = "", requested: bool = False) -> str:
    """The yes/no question before an action the player has to confirm. `requested`: the player asked for it, so the
    question makes sure instead of offering something."""
    occasion = (
        "The user asked for this, and you must make sure before you do it"
        if requested else "Something just happened, and you want to do this for the user"
    )
    line = await _write(
        wingman, "action-question", "Ask the question.", True,
        action=action, description=description or action, occasion=occasion,
    )
    return line or f"{action}?"


async def done(wingman: "Wingman", action: str, note: str = "") -> Optional[str]:
    """That an action the player said yes to was done; None when the support model has no line for it. `note`: what
    must not be claimed (command_executor.KEY_FALLBACK_NOTE)."""
    return await _write(
        wingman, "action-done", "Tell the user.", False,
        action=action, note=f" {note}" if note else "",
    )


async def refused(wingman: "Wingman", action: str, status: str = "", reason: str = "") -> str:
    """Why an action the player wanted did not run: a status (REASONS), or the reason itself."""
    reason = reason or reason_for(status)
    line = await _write(wingman, "action-refused", "Tell the user.", False, action=action, reason=reason)
    return line or f"{action}: {reason}."
