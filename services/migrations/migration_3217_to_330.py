"""Use the default Star Citizen loopback port for existing telemetry settings."""

from services.migrations.base_migration import BaseMigration


class Migration3217To330(BaseMigration):
    """Migration from 3.2.17 to 3.3.0."""

    old_version = "3_2_17"
    new_version = "3_3_0"

    def migrate_settings(self, old: dict) -> dict:
        old.setdefault("sc_telemetry", {"enabled": True}).setdefault("port", 2942)
        return old
