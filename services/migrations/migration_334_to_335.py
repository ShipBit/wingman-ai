"""Migration from version 3.3.4 to 3.3.5.

Three commands of the shipped Computer that only pressed keys get the game's own action, with those keys to fall back
on: Flight Ready, Toggle Light Amplification and Toggle Hardpoint Lock. Only where the steps are still the shipped
ones: a command the user changed, renamed or removed stays as it is, and so does one that has a game action already.
"""

from services.migrations.base_migration import BaseMigration
from services.migrations.migration_3217_to_330 import with_game_actions


def _alt_gr(action: str, key: str, before: float, hold: float, after: float) -> dict:
    """A command that presses Alt Gr and a key, with the game action in front of it."""
    return {
        "actions": [
            {"sc_action": {"action_name": action}, "keyboard": {"hotkey": "alt gr", "press": True}},
            {"wait": before},
            {"keyboard": {"hotkey": key, "hold": hold}},
            {"wait": after},
            {"keyboard": {"hotkey": "alt gr", "release": True}},
        ]
    }


# As in the Computer's template when 3.3.5 shipped. Copied, not read from there: a migration gives the same result
# whatever the template says later.
GAME_ACTIONS = {
    "Flight Ready": _alt_gr("v_flightready", "r", 0.55, 0.1, 0.15),
    "Toggle Light Amplification": _alt_gr("v_light_amplification_toggle", "l", 0.25, 0.15, 0.2),
    "Toggle Hardpoint Lock": _alt_gr("v_toggle_all_portlocks", "k", 0.35, 0.1, 0.1),
}


class Migration334To335(BaseMigration):
    """Migration from 3.3.4 to 3.3.5."""

    old_version = "3_3_4"
    new_version = "3_3_5"

    def migrate_wingman(self, old: dict) -> dict:
        template = self.shipped_template()
        if template:
            for command in old.get("commands") or []:
                if isinstance(command, dict) and with_game_actions(command, GAME_ACTIONS.get(command.get("name"))):
                    self.log(f"- {old.get('name') or template.get('name')}: '{command['name']}' uses the game's action")
        return old
