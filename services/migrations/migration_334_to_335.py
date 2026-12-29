"""Migration from version 3.3.4 to 3.3.5.

AI models that end in January 2027:

- Subscription: a Wingman set to a model that leaves the plans follows the plan's default model again. The backend would
  answer with that model anyway, this only keeps the settings honest.
- Own OpenAI key: our default gpt-4.1-mini ends on January 14, so the defaults get the new one from
  templates/configs/defaults.yaml. A Wingman without a model of its own follows them. A model somebody picked is theirs
  and stays: once OpenAI has switched it off, the Wingman says so and asks for another one.

The shipped ATC no longer claims to give clearances. Its commands only send a request to the game. A description the user
has changed stays.
"""

from hashlib import sha256
from os import path

from services.migrations.base_migration import BaseMigration

OUR_ENDED_DEFAULTS = {"gpt-4o-mini", "gpt-4.1-mini"}
"""What Wingman shipped as openai.conversation_model before, and OpenAI ends."""

LEFT_THE_PLANS = {"alibaba/qwen4-35b-a3b", "google/gemma-4-26b-a4b-it"}
"""Next to every model of OpenAI's."""

OLD_ATC_BACKSTORY = "0748fd391ae3921a564323ec90826bd6ec43a41e205761ad9a68589531d58ce5"
"""SHA-256 of the description ATC shipped with from 2.0.0 to 3.3.4."""

OLD_ATC_COMMANDS = {
    "Request Landing Permission": (
        "Call the tower and ask for clearance to land. A radio call; nothing on the ship moves and no landing happens by "
        "itself."
    ),
    "Request Departure": "Call the tower and ask for clearance to take off.",
}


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
        self._tower_only_asks(old)
        return old

    def _follow_the_plan(self, config: dict) -> None:
        pro = config.get("wingman_pro")
        model = str((pro.get("conversation_deployment") if isinstance(pro, dict) else "") or "")
        if model.startswith("openai/") or model in LEFT_THE_PLANS:
            pro["conversation_deployment"] = ""
            self.log(f"- {config.get('name') or 'Defaults'}: {model} left the subscription, now the plan's default model")

    def _tower_only_asks(self, wingman: dict) -> None:
        prompts = wingman.get("prompts")
        backstory = str((prompts.get("backstory") if isinstance(prompts, dict) else "") or "")
        if sha256(backstory.strip().encode()).hexdigest() != OLD_ATC_BACKSTORY:
            return
        shipped = self.shipped_template()
        if not shipped:
            return
        prompts["backstory"] = shipped["prompts"]["backstory"]
        descriptions = {c.get("name"): c.get("description") for c in shipped.get("commands") or []}
        for command in wingman.get("commands") or []:
            name = command.get("name")
            if name in OLD_ATC_COMMANDS and command.get("description") == OLD_ATC_COMMANDS[name]:
                command["description"] = descriptions.get(name) or command["description"]
        self.log(f"- {wingman.get('name')}: says that it only passes requests on to the station")
