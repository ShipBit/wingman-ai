"""Migration from version 3.3.4 to 3.3.5.

AI models that end in January 2027:

- Subscription: a Wingman set to a model that leaves the plans follows the plan's default model again. The backend would
  answer with that model anyway, this only keeps the settings honest.
- Own OpenAI key: our default gpt-4.1-mini ends on January 14, so the defaults get the new one from
  templates/configs/defaults.yaml. A Wingman without a model of its own follows them. A model somebody picked is theirs
  and stays: once OpenAI has switched it off, the Wingman says so and asks for another one.

Star Citizen:

- The shipped Computer's Flight Ready gets the game's own action, with the keys it always pressed to fall back on. Only
  where the steps are still the shipped ones: a command the user changed, renamed or removed stays as it is, and so does
  one that has a game action already.

The HUD can be shown in VR games (hud_server.openxr). It is off for everyone: it puts a library into every OpenXR game,
which is the user's decision.
"""

from os import path

from services.migrations.base_migration import BaseMigration
from services.migrations.migration_3217_to_330 import with_game_actions

OUR_ENDED_DEFAULTS = {"gpt-4o-mini", "gpt-4.1-mini"}
"""What Wingman shipped as openai.conversation_model before, and OpenAI ends."""

LEFT_THE_PLANS = {"alibaba/qwen4-35b-a3b", "google/gemma-4-26b-a4b-it"}
"""Next to every model of OpenAI's."""

FLIGHT_READY = {
    "actions": [
        {"sc_action": {"action_name": "v_flightready"}, "keyboard": {"hotkey": "alt gr", "press": True}},
        {"wait": 0.55},
        {"keyboard": {"hotkey": "r", "hold": 0.1}},
        {"wait": 0.15},
        {"keyboard": {"hotkey": "alt gr", "release": True}},
    ]
}
"""As in the Computer's template when 3.3.5 shipped. Copied, not read from there: a migration gives the same result
whatever the template says later."""


class Migration334To335(BaseMigration):
    """Migration from 3.3.4 to 3.3.5."""

    old_version = "3_3_4"
    new_version = "3_3_5"

    def migrate_defaults(self, old: dict) -> dict:
        self._follow_the_plan(old)
        openai = old.get("openai")
        if isinstance(openai, dict) and openai.get("conversation_model") in OUR_ENDED_DEFAULTS:
            shipped = self.config_manager.read_config(path.join(self.templates_dir, "configs", "defaults.yaml"))
            model = shipped["openai"]["conversation_model"]
            self.log(f"- OpenAI ends {openai['conversation_model']} on January 14, 2027, the default is now {model}")
            openai["conversation_model"] = model
        return old

    def migrate_wingman(self, old: dict) -> dict:
        self._follow_the_plan(old)
        self._flight_ready_through_the_game(old)
        return old

    def _follow_the_plan(self, config: dict) -> None:
        pro = config.get("wingman_pro")
        model = str((pro.get("conversation_deployment") if isinstance(pro, dict) else "") or "")
        if model.startswith("openai/") or model in LEFT_THE_PLANS:
            pro["conversation_deployment"] = ""
            self.log(f"- {config.get('name') or 'Defaults'}: {model} left the subscription, now the plan's default model")

    def _flight_ready_through_the_game(self, config: dict) -> None:
        if not self.shipped_template():
            return
        for command in config.get("commands") or []:
            if isinstance(command, dict) and command.get("name") == "Flight Ready":
                if with_game_actions(command, FLIGHT_READY):
                    self.log(f"- {config.get('name') or 'Computer'}: 'Flight Ready' uses the game's action")

    def migrate_settings(self, old: dict) -> dict:
        hud = old.get("hud_server")
        if hud and "openxr" not in hud:
            hud["openxr"] = {
                "enabled": False,
                "anchor": "head",
                "panel_width_m": 1.2,
                "panel_distance_m": 1.0,
                "panel_vertical_offset_m": 0.0,
                "opacity": 1.0,
            }
            self.log("- added the settings for the HUD in VR (off)")
        return old
