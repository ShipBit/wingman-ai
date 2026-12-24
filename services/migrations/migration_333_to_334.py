"""Migration from version 3.3.3 to 3.3.4.

Nothing changes in a user's config: 3.3.4 is 3.3.3 for every channel, with Star Citizen's telemetry released everywhere.
"""

from services.migrations.base_migration import BaseMigration


class Migration333To334(BaseMigration):
    """Migration from 3.3.3 to 3.3.4."""

    old_version = "3_3_3"
    new_version = "3_3_4"
