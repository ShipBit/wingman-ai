"""Migration from version 3.3.1 to 3.3.2.

Nothing in a user's config changes yet: 3.3.1 went to the internal testers, and what comes after it goes here.
"""

from services.migrations.base_migration import BaseMigration


class Migration331To332(BaseMigration):
    """Migration from 3.3.1 to 3.3.2."""

    old_version = "3_3_1"
    new_version = "3_3_2"
