"""Migration from version 3.3.4 to 3.3.5.

AI models that end in January 2027:

- Subscription: a Wingman set to a model that leaves the plans follows the plan's default model again. The backend would
  answer with that model anyway, this only keeps the settings honest.
- Own OpenAI key: our default gpt-4.1-mini ends on January 14, so the defaults get the new one from
  templates/configs/defaults.yaml. A Wingman without a model of its own follows them. A model somebody picked is theirs
  and stays: once OpenAI has switched it off, the Wingman says so and asks for another one.
"""

from os import path

from services.migrations.base_migration import BaseMigration

OUR_ENDED_DEFAULTS = {"gpt-4o-mini", "gpt-4.1-mini"}
"""What Wingman shipped as openai.conversation_model before, and OpenAI ends."""

LEFT_THE_PLANS = {"alibaba/qwen4-35b-a3b", "google/gemma-4-26b-a4b-it"}
"""Next to every model of OpenAI's."""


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
        return old

    def _follow_the_plan(self, config: dict) -> None:
        pro = config.get("wingman_pro")
        model = str((pro.get("conversation_deployment") if isinstance(pro, dict) else "") or "")
        if model.startswith("openai/") or model in LEFT_THE_PLANS:
            pro["conversation_deployment"] = ""
            self.log(f"- {config.get('name') or 'Defaults'}: {model} left the subscription, now the plan's default model")
