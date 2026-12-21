"""3.3.0: Star Citizen telemetry on the official API is off until the player agrees in the client."""

from types import SimpleNamespace

import pytest

from services.migrations.migration_3217_to_330 import Migration3217To330


@pytest.fixture
def migration() -> Migration3217To330:
    noop = lambda *_: None  # noqa: E731
    service = SimpleNamespace(
        config_manager=None, system_manager=None, templates_dir="", log=noop,
        log_highlight=noop, log_warning=noop, err=noop,
    )
    return Migration3217To330(service)


@pytest.mark.parametrize("before", [{"enabled": True}, {"enabled": False}, None])
def test_telemetry_starts_off_so_everyone_is_asked_once(migration, before):
    old = {} if before is None else {"sc_telemetry": dict(before)}

    migrated = migration.migrate_settings(old)["sc_telemetry"]

    assert migrated == {"enabled": False, "port": 2942, "confirmation_seconds": 15, "actions": False}
