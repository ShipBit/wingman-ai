"""Migration from version 3.3.0 to 3.3.1.

Internal 1 shipped as 3.3.0; what came after it lives here, so a config already migrated to 3.3.0 gets it too.

A toggle of the shipped Computer becomes the two commands that name the state ("Toggle Shields": "Shields On" and
"Shields Off"), each with the game's action for that state and the toggle's key to fall back on. "Shields on" by
toggle switched them off when they were on, and the Wingman then reported the wrong state. A toggle the user gave
spoken phrases, more steps or another kind of input stays as it is, and so does one next to a command the user
already named like the new ones.

The shipped commands that are game actions only (flight assists, gun sight, doors, helmet) are added. They are
offered to the model once game actions are allowed.

OpenRouter dropped google/gemini-2.5-flash, our default there, on 2026-12-01. Configs that still name it get the
successor Google recommends; any other model stays."""

from copy import deepcopy

from services.migrations.base_migration import BaseMigration
from services.migrations.migration_3217_to_330 import with_game_actions

STATED = {
    "Toggle Landing System": ("Landing Gear Down", "Landing Gear Up"),
    "Toggle VToL": ("VToL On", "VToL Off"),
    "Toggle Quantum or Navigation or SCM or Master Mode": ("Switch to NAV Mode", "Switch to SCM Mode"),
    "Toggle Weapon Gimbals": ("Lock Weapon Gimbals", "Unlock Weapon Gimbals"),
    "Toggle Main Power On or Off": ("Main Power On", "Main Power Off"),
    "Toggle Thrusters": ("Thrusters On", "Thrusters Off"),
    "Toggle Shields": ("Shields On", "Shields Off"),
    "Toggle Weapons": ("Weapons On", "Weapons Off"),
    "Toggle Headlights": ("Headlights On", "Headlights Off"),
}
"""The Computer's toggles up to 3.2.17 and the two shipped commands that replace each."""

RETIRED_OPENROUTER_MODEL = "google/gemini-2.5-flash"
OPENROUTER_MODEL = "google/gemini-3.5-flash-lite"



class Migration330To331(BaseMigration):
    """Migration from 3.3.0 to 3.3.1."""

    old_version = "3_3_0"
    new_version = "3_3_1"

    def migrate_defaults(self, old: dict) -> dict:
        self._replace_retired_openrouter_model(old)
        return old

    def _replace_retired_openrouter_model(self, config: dict) -> None:
        openrouter = config.get("openrouter")
        if isinstance(openrouter, dict) and openrouter.get("conversation_model") == RETIRED_OPENROUTER_MODEL:
            openrouter["conversation_model"] = OPENROUTER_MODEL
            self.log(f"- OpenRouter model {RETIRED_OPENROUTER_MODEL} is gone, now {OPENROUTER_MODEL}")

    def migrate_wingman(self, old: dict) -> dict:
        self._replace_retired_openrouter_model(old)
        for command in old.get("commands") or []:
            for action in command.get("actions") or []:
                if isinstance(action, dict):
                    action.setdefault("sc_action", None)
        template = self.shipped_template()
        if template:
            wingman = old.get("name") or template.get("name")
            shipped = {c.get("name"): c for c in template.get("commands") or [] if isinstance(c, dict)}
            commands = [c for c in old.get("commands") or [] if isinstance(c, dict)]
            for command in commands:
                if with_game_actions(command, shipped.get(command.get("name"))):
                    self.log(f"- {wingman}: '{command['name']}' uses the game's action")
            names = {c.get("name") for c in commands}
            migrated = []
            for command in old.get("commands") or []:
                pair = stated_pair(command, shipped, names) if isinstance(command, dict) else None
                if pair:
                    self.log(f"- {wingman}: '{command['name']}' is now '{pair[0]['name']}' and '{pair[1]['name']}'")
                migrated += pair or [command]
            names = {c.get("name") for c in migrated if isinstance(c, dict)}
            added = [deepcopy(c) for name, c in shipped.items() if name not in names and game_actions_only(c)
                     and not c.get("confirm")]  # Those came with 3.3.2.
            if added:
                self.log(f"- {wingman}: {len(added)} commands that are Star Citizen game actions added")
            if migrated or added:
                old["commands"] = migrated + added
        return old



def _one_key(action) -> bool:
    """One key and nothing else in the step, tapped or held."""
    if not isinstance(action, dict):
        return False
    keyboard = action.get("keyboard")
    others = [key for key, value in action.items() if value is not None and key not in ("keyboard", "sc_action")]
    return (
        isinstance(keyboard, dict)
        and bool(keyboard.get("hotkey"))
        and not keyboard.get("press")
        and not keyboard.get("release")
        and not others
    )


def stated_pair(command: dict, shipped: dict, names: set) -> list[dict] | None:
    """The two shipped commands that replace this toggle, with the key the user gave it. None when it stays."""
    pair = STATED.get(command.get("name"))
    actions = command.get("actions") or []
    if (
        not pair
        or any(name not in shipped or name in names for name in pair)
        or command.get("instant_activation")
        or len(actions) != 1
        or not _one_key(actions[0])
    ):
        return None
    stated = [deepcopy(shipped[name]) for name in pair]
    for new in stated:
        steps = new.get("actions") or []
        if len(steps) != 1 or not isinstance(steps[0], dict) or not steps[0].get("sc_action"):
            return None
        steps[0]["keyboard"] = deepcopy(actions[0]["keyboard"])
    return stated


def game_actions_only(command: dict) -> bool:
    """A step is a Star Citizen action without a key or click: the command runs through the game or not at all."""
    return any(
        isinstance(action, dict) and action.get("sc_action") and not action.get("keyboard") and not action.get("mouse")
        for action in command.get("actions") or []
    )
