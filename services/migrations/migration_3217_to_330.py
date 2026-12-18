"""Use the default Star Citizen loopback port for existing telemetry settings."""

from services.migrations.base_migration import BaseMigration


class Migration3217To330(BaseMigration):
    """Migration from 3.2.17 to 3.3.0."""

    old_version = "3_2_17"
    new_version = "3_3_0"

    def migrate_settings(self, old: dict) -> dict:
        old.setdefault("sc_telemetry", {"enabled": True}).setdefault("port", 2942)
        old["sc_telemetry"].setdefault("confirmation_seconds", 15)
        return old

    def migrate_wingman(self, old: dict) -> dict:
        for command in old.get("commands") or []:
            for action in command.get("actions") or []:
                if isinstance(action, dict):
                    action.setdefault("sc_action", None)
        return old
