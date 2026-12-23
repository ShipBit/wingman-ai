"""Migration from version 3.3.2 to 3.3.3.

3.3.3 fixes 3.3.2 and changes nothing in a user's config.

Every `migrate_*` method is optional: the base class returns the config
unchanged, so an empty migration is a valid one. Override only what you need.
"""

from services.migrations.base_migration import BaseMigration


class Migration332To333(BaseMigration):
    """Migration from 3.3.2 to 3.3.3."""

    old_version = "3_3_2"
    new_version = "3_3_3"
