"""Migration from version 3.2.14 to 3.2.15.

Ensures OpenXR HUD overlay settings are added to existing configs, enabled
by default when the HUD server is active.
"""

from services.migrations.base_migration import BaseMigration


class Migration3214To3215(BaseMigration):
    """Migration from 3.2.14 to 3.2.15."""

    old_version = "3_2_14"
    new_version = "3_2_15"

    def migrate_settings(self, old: dict) -> dict:
        hud = old.get("hud_server")
        if isinstance(hud, dict) and "openxr" not in hud:
            hud["openxr"] = {
                "enabled": True,
                "panel_width_m": 0.4,
                "panel_distance_m": 0.5,
                "panel_vertical_offset_m": -0.15,
                "anchor": "head",
                "refresh_hz": 10,
                "opacity": 1.0,
            }
            self.log("- added OpenXR settings for the HUD overlay (enabled by default)")
        return old
