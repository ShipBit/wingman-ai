"""Migration from version 3.3.4 to 3.3.5.

The HUD can be shown in VR games (hud_server.openxr). It is off for everyone: it puts a DLL into every OpenXR game,
which is the user's decision."""

from services.migrations.base_migration import BaseMigration


class Migration334To335(BaseMigration):
    """Migration from 3.3.4 to 3.3.5."""

    old_version = "3_3_4"
    new_version = "3_3_5"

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
