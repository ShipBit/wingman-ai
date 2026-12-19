"""Star Citizen telemetry on the official API: the default loopback port, and off until the player agrees.

Telemetry was on by default up to 3.2.17. From 3.3.0 the player switches it on in the client after reading that
game data may go to their cloud models and speech services, and the backend keeps that consent. Everyone starts
off once, so everyone sees the question.

The shipped Computer's commands that a Star Citizen action can do (the power, gear, VTOL, decoupled and light
switches) get that action next to their key. With game actions allowed it goes through the game; otherwise the key
is pressed, as before. The key the user set stays: a key moved to another button was moved in the game too, and the
action is still right. A sequence gets its actions only while its steps are still the shipped ones: one the user
changed is left alone, as is a command the user renamed or rebuilt."""

from services.migrations.base_migration import BaseMigration


class Migration3217To330(BaseMigration):
    """Migration from 3.2.17 to 3.3.0."""

    old_version = "3_2_17"
    new_version = "3_3_0"

    def migrate_settings(self, old: dict) -> dict:
        old.setdefault("sc_telemetry", {}).setdefault("port", 2942)
        old["sc_telemetry"]["enabled"] = False
        old["sc_telemetry"].setdefault("confirmation_seconds", 15)
        old["sc_telemetry"].setdefault("actions", False)
        return old

    def migrate_wingman(self, old: dict) -> dict:
        for command in old.get("commands") or []:
            for action in command.get("actions") or []:
                if isinstance(action, dict):
                    action.setdefault("sc_action", None)
        template = self.shipped_template()
        if template:
            shipped = {c.get("name"): c for c in template.get("commands") or [] if isinstance(c, dict)}
            for command in old.get("commands") or []:
                if isinstance(command, dict) and with_game_actions(command, shipped.get(command.get("name"))):
                    self.log(f"- {old.get('name') or template.get('name')}: '{command['name']}' uses the game's action")
        return old


def _steps(actions) -> list:
    """The steps of a command without their Star Citizen actions and empty fields, to compare."""
    return [
        {key: value for key, value in action.items() if value is not None and key != "sc_action"}
        for action in actions or []
        if isinstance(action, dict)
    ]


def _tap(action: dict) -> bool:
    """One key tapped and nothing else in the step: a key for a single game action."""
    keyboard = action.get("keyboard")
    others = [key for key, value in action.items() if value is not None and key not in ("keyboard", "sc_action")]
    return (
        isinstance(keyboard, dict)
        and bool(keyboard.get("hotkey"))
        and not keyboard.get("press")
        and not keyboard.get("release")
        and not keyboard.get("hold")
        and not keyboard.get("keys")
        and not others
    )


def with_game_actions(command: dict, shipped: dict | None) -> bool:
    """Adds the shipped command's Star Citizen actions to the user's, next to their keys. True when it did."""
    if not shipped:
        return False
    theirs, ours = command.get("actions") or [], shipped.get("actions") or []
    wanted = [(i, a["sc_action"]) for i, a in enumerate(ours) if isinstance(a, dict) and a.get("sc_action")]
    if not wanted or any(isinstance(a, dict) and a.get("sc_action") for a in theirs):
        return False
    if len(ours) == 1:
        # A single switch: whatever key the user gave it.
        if len(theirs) != 1 or not isinstance(theirs[0], dict) or not _tap(theirs[0]):
            return False
    elif _steps(theirs) != _steps(ours):
        return False
    for index, action in wanted:
        theirs[index]["sc_action"] = dict(action)
    return True
