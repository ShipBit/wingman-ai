"""The Path of Exile 2 step of the first-start setup (docs/poe2.md, Phase 3 in Core: decisions).

The client asks once whether the user plays Path of Exile 2. Yes switches on,
in one go, the PoE2 service (`Poe2Settings.enabled`: clipboard, Client.txt,
the overlay and Alt+T in the client) with clipboard reading and Client.txt
reading, and the PoE2 skill on the Wingmen Wingman ships for the game (Trader
and Guide), the passive tree coach on the Guide. No switches the service and the skill off. After that the step
lists those features with a switch each; the switches are the normal
endpoints (PUT /poe2/settings, the Wingman skill toggle).

Wingmen the user made are left alone, as in the Star Citizen step
(services/star_citizen/setup.py), which this follows.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional

from api.enums import LogType, Poe2FeatureKind
from api.interface import (
    ConfigDirInfo,
    Poe2Feature,
    Poe2Settings,
    Poe2Setup,
    Poe2SetupWingman,
    SkillBase,
    WingmanConfigFileInfo,
)
from services.module_manager import ModuleManager
from services.platform_utils import normalize_platform
from services.poe2 import keybindings
from services.poe2.client_log import active_log
from services.poe2.service import DISCLAIMER, Poe2Service
from services.printr import Printr

if TYPE_CHECKING:
    from services.config_service import ConfigService

CONFIG_NAME = keybindings.CONFIG_NAME
ALL_WINGMEN = None


@dataclass(frozen=True)
class _Feature:
    kind: Poe2FeatureKind
    name: str
    on_for: tuple[str, ...] | None
    """The shipped Wingmen it is switched on for when the user plays the
    game; None for all of them, () for none."""


FEATURES = (
    _Feature(Poe2FeatureKind.SKILL, "PathOfExile2", ALL_WINGMEN),
    _Feature(Poe2FeatureKind.SKILL, "PathOfExile2Coach", ("Guide",)),
)


def on_by_default(feature: _Feature, wingman_name: str) -> bool:
    return feature.on_for is None or wingman_name in feature.on_for


class Poe2SetupService:
    def __init__(self, config_service: Optional["ConfigService"], poe2: Poe2Service):
        self.config_service = config_service
        self.poe2 = poe2
        self.printr = Printr()

    # GET /poe2/setup
    def get_setup(self) -> Poe2Setup:
        status = self.poe2.status()
        found = keybindings.find()
        available = self._available()
        last = self.poe2.keybindings_import()
        characters, builds = self.poe2.characters.counts()
        watcher = self.poe2.client_log
        log_found = bool(watcher and watcher.path) or active_log(status.settings.client_log_path) is not None
        return Poe2Setup(
            plays=status.settings.plays,
            settings=status.settings,
            clipboard_supported=status.clipboard_supported,
            logged_in=status.logged_in,
            account=status.account,
            keybindings_found=found is not None,
            keybindings_path=str(found) if found else None,
            keybindings_imported_at=last["imported_at"],
            keybindings_imported_mode=last["imported_mode"],
            keybindings_imported_count=last["imported_count"],
            disclaimer=DISCLAIMER,
            characters=characters,
            builds=builds,
            client_log_found=log_found,
            wingmen=[
                Poe2SetupWingman(
                    config_dir=config_dir,
                    wingman_file=wingman_file,
                    features=self._features(config_dir, wingman_file, available),
                )
                for config_dir, wingman_file in self._shipped_wingmen()
            ],
        )

    # POST /poe2/plays
    async def apply_answer(self, plays: bool) -> Poe2Setup:
        """Yes switches the service with clipboard and Client.txt on and the
        features on that are on by default; the rest stays as the user had
        it. No switches the service and every feature off (clipboard and
        Client.txt keep their switches: they do nothing while the service is
        off)."""
        changes = {"plays": plays, "enabled": plays}
        if plays:
            changes |= {"clipboard": True, "client_log": True}
        # Off the loop: switching on starts the watchers, the status may run xprop.
        await asyncio.to_thread(self.poe2.update_settings, Poe2Settings(**changes))

        available = self._available()
        changed = False
        for config_dir, wingman_file in self._shipped_wingmen():
            try:
                changed |= self._switch_features(config_dir, wingman_file, available, plays)
            except Exception as error:
                self.printr.print(
                    f"Path of Exile 2 features not switched for {wingman_file.name}: {error}",
                    color=LogType.ERROR,
                    server_only=True,
                )

        # One reload for all Wingmen instead of one per feature.
        if changed and self._poe2_is_current():
            try:
                await self.config_service.load_config(self.config_service.current_config_dir)
            except Exception as error:
                self.printr.print(
                    f"Path of Exile 2 config not reloaded: {error}",
                    color=LogType.ERROR,
                    server_only=True,
                )

        self.printr.print(
            f"Path of Exile 2 features switched {'on' if plays else 'off'}.",
            server_only=True,
        )
        return await asyncio.to_thread(self.get_setup)

    def _switch_features(
        self,
        config_dir: ConfigDirInfo,
        wingman_file: WingmanConfigFileInfo,
        available: dict,
        plays: bool,
    ) -> bool:
        """Write the new skill and MCP lists of one Wingman straight to its
        file. True if anything changed."""
        manager = self.config_service.config_manager
        config = manager.load_wingman_config(config_dir=config_dir, wingman_file=wingman_file)
        skills = list(config.discoverable_skills or [])
        mcps = list(config.discoverable_mcps or [])
        for feature in FEATURES:
            if (feature.kind, feature.name) not in available:
                continue
            if plays and not on_by_default(feature, wingman_file.name):
                continue
            names = skills if feature.kind == Poe2FeatureKind.SKILL else mcps
            if plays and feature.name not in names:
                names.append(feature.name)
            elif not plays and feature.name in names:
                names.remove(feature.name)
        if skills == list(config.discoverable_skills or []) and mcps == list(config.discoverable_mcps or []):
            return False
        # Assigned, not mutated in place, so the fields count as set.
        config.discoverable_skills = skills
        config.discoverable_mcps = mcps
        manager.save_wingman_config(config_dir=config_dir, wingman_file=wingman_file, wingman_config=config)
        return True

    def _poe2_is_current(self) -> bool:
        current = self.config_service.current_config_dir
        return bool(current) and current.name == CONFIG_NAME

    def _shipped_wingmen(self) -> list[tuple[ConfigDirInfo, WingmanConfigFileInfo]]:
        if self.config_service is None:
            return []
        return keybindings.shipped_wingmen(self.config_service.config_manager)

    def _available(self) -> dict[tuple[Poe2FeatureKind, str], str]:
        """Display name of every feature installed here."""
        available: dict[tuple[Poe2FeatureKind, str], str] = {}
        platform = normalize_platform()
        skills: dict[str, SkillBase] = {skill.name: skill for skill in ModuleManager.read_available_skills()}
        mcp_config = self.config_service.config_manager.mcp_config if self.config_service else None
        servers = {server.name: server for server in (mcp_config.servers if mcp_config else [])}
        for feature in FEATURES:
            if feature.kind == Poe2FeatureKind.SKILL:
                skill = skills.get(feature.name)
                if not skill:
                    continue
                if skill.config.platforms and platform not in skill.config.platforms:
                    continue
                available[(feature.kind, feature.name)] = skill.config.display_name
            elif feature.name in servers:
                server = servers[feature.name]
                available[(feature.kind, feature.name)] = server.display_name or server.name
        return available

    def _features(
        self,
        config_dir: ConfigDirInfo,
        wingman_file: WingmanConfigFileInfo,
        available: dict,
    ) -> list[Poe2Feature]:
        config = self.config_service.config_manager.load_wingman_config(
            config_dir=config_dir, wingman_file=wingman_file
        )
        skills = set(config.discoverable_skills or [])
        mcps = set(config.discoverable_mcps or [])
        features = []
        for feature in FEATURES:
            display_name = available.get((feature.kind, feature.name))
            if display_name is None:
                continue
            features.append(
                Poe2Feature(
                    kind=feature.kind,
                    name=feature.name,
                    display_name=display_name,
                    enabled=feature.name in (skills if feature.kind == Poe2FeatureKind.SKILL else mcps),
                    on_by_default=on_by_default(feature, wingman_file.name),
                )
            )
        return features
