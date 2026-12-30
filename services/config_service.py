import asyncio
import os
import shutil
from os import path
from typing import Optional
from fastapi import APIRouter, HTTPException
from api.enums import LogSource, LogType, McpAuthType
from api.interface import (
    EventSkillWingman,
    SharedEventSwitch,
    ConfigDirInfo,
    ConfigWithDirInfo,
    ConfigsInfo,
    DuplicateConfigRequest,
    DuplicateWingmanRequest,
    DuplicateWingmanResult,
    InputBinding,
    McpConfig,
    McpConnectResult,
    McpOAuthStartResult,
    McpOAuthStatus,
    McpServerConfig,
    McpServerState,
    MissingSkillInfo,
    NestedConfig,
    NewWingmanTemplate,
    CommandCategoryConfig,
    SkillConfig,
    SkillBase,
    SkillVerdictInfo,
    WingmanConfig,
    WingmanConfigFileInfo,
    WingmanSkillState,
)
from services.binding_owners import announce, take_from_settings, wingman_owner
from services.config_manager import ConfigManager
from services.input_bindings import added_bindings, without_bindings
from services.mcp_oauth import get_oauth_service
from services.config_migration_service import ConfigMigrationService
from services.file import get_custom_skills_dir
from services.module_manager import ModuleManager
from services.printr import Printr
from services.skill_catalog import SkillCatalog
from services.skill_copies import module_folder
from services.pub_sub import PubSub
from services.system_manager import SystemManager
from services.tower import Tower
from services.wingman_default_voices import (
    apply_default_voices,
    forget_elevenlabs_voice,
    restore_voice_defaults,
)


class ConfigService:
    def __init__(self, config_manager: ConfigManager):
        self.printr = Printr()
        self.config_manager = config_manager
        self.config_events = PubSub()
        self.source_name = "Config Service"

        self.current_config_dir: ConfigDirInfo = (
            self.config_manager.find_default_config()
        )
        self.tower: Tower = None
        self.current_config = None

        self.router = APIRouter()
        tags = ["config"]
        self.router.add_api_route(
            methods=["GET"],
            path="/configs",
            endpoint=self.get_config_dirs,
            response_model=ConfigsInfo,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/configs/templates",
            endpoint=self.get_config_templates,
            response_model=list[ConfigDirInfo],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/config",
            endpoint=self.get_config,
            response_model=ConfigWithDirInfo,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/config-dir-path",
            endpoint=self.get_config_dir_path,
            response_model=str,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"], path="/config", endpoint=self.load_config, tags=tags
        )
        self.router.add_api_route(
            methods=["DELETE"], path="/config", endpoint=self.delete_config, tags=tags
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/config/wingmen",
            endpoint=self.get_wingmen_config_files,
            response_model=list[WingmanConfigFileInfo],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/config/new-wingman",
            endpoint=self.get_new_wingmen_template,
            response_model=NewWingmanTemplate,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/config/new-wingman",
            endpoint=self.add_new_wingman,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/config/wingman/default",
            endpoint=self.set_default_wingman,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["DELETE"],
            path="/config/wingman",
            endpoint=self.delete_wingman_config,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/config/wingman/duplicate",
            endpoint=self.duplicate_wingman,
            response_model=DuplicateWingmanResult,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/config/wingman/restore-defaults",
            endpoint=self.restore_wingman_defaults,
            response_model=ConfigWithDirInfo,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/config/wingman/restore-voice-defaults",
            endpoint=self.restore_wingman_voice_defaults,
            response_model=ConfigWithDirInfo,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/config/wingman/can-restore-defaults",
            endpoint=self.can_restore_wingman_defaults,
            response_model=bool,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/config/create",
            endpoint=self.create_config,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/config/duplicate",
            endpoint=self.duplicate_config,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/config/rename",
            endpoint=self.rename_config,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/config/default",
            endpoint=self.set_default_config,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/config/save-wingman",
            endpoint=self.save_wingman_config,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/config/save-commands",
            endpoint=self.save_commands,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/available-skills",
            endpoint=self.get_available_skills,
            response_model=list[SkillBase],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/wingman-skills",
            endpoint=self.get_wingman_skills,
            response_model=list[WingmanSkillState],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/wingman-skills/shared-switches",
            endpoint=self.get_shared_event_switches,
            response_model=list[SharedEventSwitch],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/wingman-skills/event-wingmen",
            endpoint=self.get_event_skill_wingmen,
            response_model=list[EventSkillWingman],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/wingman-skills/missing",
            endpoint=self.get_missing_wingman_skills,
            response_model=list[MissingSkillInfo],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/skill-verdicts",
            endpoint=self.get_skill_verdicts,
            response_model=list[SkillVerdictInfo],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/wingman-skills/toggle",
            endpoint=self.toggle_wingman_skill,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/wingman-command-actions",
            endpoint=self.get_wingman_command_actions,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["DELETE"],
            path="/custom-skills",
            endpoint=self.uninstall_skill,
            tags=tags,
        )
        # MCP server endpoints
        self.router.add_api_route(
            methods=["GET"],
            path="/wingman-mcps",
            endpoint=self.get_wingman_mcps,
            response_model=list[McpServerState],
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/wingman-mcps/toggle",
            endpoint=self.toggle_wingman_mcp,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/wingman-mcps/connect",
            endpoint=self.connect_wingman_mcp,
            response_model=McpConnectResult,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/mcp-servers",
            endpoint=self.save_mcp_server,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["DELETE"],
            path="/mcp-servers",
            endpoint=self.delete_mcp_server,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/mcp-servers/tools/toggle",
            endpoint=self.toggle_mcp_server_tool,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/mcp-servers/oauth/authorize",
            endpoint=self.authorize_mcp_server,
            response_model=McpOAuthStartResult,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/mcp-servers/oauth/status",
            endpoint=self.get_mcp_oauth_status,
            response_model=McpOAuthStatus,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["DELETE"],
            path="/mcp-servers/oauth",
            endpoint=self.revoke_mcp_oauth,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["GET"],
            path="/config/defaults",
            endpoint=self.get_defaults_config,
            response_model=NestedConfig,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/config/defaults",
            endpoint=self.save_defaults_config,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["POST"],
            path="/config/wingman/command-category",
            endpoint=self.add_command_category,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["PATCH"],
            path="/config/wingman/command-category",
            endpoint=self.update_command_category,
            tags=tags,
        )
        self.router.add_api_route(
            methods=["DELETE"],
            path="/config/wingman/command-category",
            endpoint=self.delete_command_category,
            tags=tags,
        )

    def set_tower(self, tower: Tower):
        self.tower = tower

    # GET /available-skills
    def get_available_skills(self):
        try:
            skills = ModuleManager.read_available_skills()
        except Exception as e:
            self.printr.toast_error(str(e))
            raise e

        return skills

    # GET /wingman-skills/shared-switches
    async def get_shared_event_switches(self, config_name: str, skill_name: str) -> list[SharedEventSwitch]:
        """Reaction switches of a skill that are on for more than one Wingman of the config: each reacts."""
        from services.skill_overlap import find_shared_switches

        return find_shared_switches(self.config_manager, config_name, skill_name)

    # GET /wingman-skills/event-wingmen
    async def get_event_skill_wingmen(self, config_name: str, skill_name: str) -> list[EventSkillWingman]:
        """The active Wingmen of the config and which services' events each speaks about with the skill."""
        from services.skill_overlap import find_event_wingmen

        return find_event_wingmen(self.config_manager, config_name, skill_name)

    # GET /wingman-skills
    async def get_wingman_skills(
        self,
        config_name: str,
        wingman_name: str,
    ) -> list[WingmanSkillState]:
        """Get all skills with their enabled/disabled state for a specific wingman."""
        from services.platform_utils import normalize_platform

        try:
            # Get all available skills
            all_skills = ModuleManager.read_available_skills()

            # Get the wingman's config to check discoverable_skills
            config_dir = self.config_manager.get_config_dir(config_name)
            wingman_files = self.config_manager.get_wingmen_configs(config_dir)

            # Find the wingman file
            wingman_file = next(
                (f for f in wingman_files if f.name == wingman_name), None
            )
            if not wingman_file:
                self.printr.toast_error(f"Wingman '{wingman_name}' not found.")
                return []

            # Load the wingman config
            wingman_config = self.config_manager.load_wingman_config(
                config_dir=config_dir, wingman_file=wingman_file
            )

            discoverable_skills = wingman_config.discoverable_skills

            normalized_platform = normalize_platform()

            # Build response with enabled state
            result = []
            skipped_platform = []
            for skill in all_skills:
                # Check platform compatibility
                platforms = skill.config.platforms
                if platforms and normalized_platform not in platforms:
                    skipped_platform.append(skill.name)
                    continue  # Skip platform-incompatible skills

                is_enabled = skill.name in discoverable_skills and not skill.duplicate_of
                result.append(WingmanSkillState(skill=skill, is_enabled=is_enabled))

            if skipped_platform:
                self.printr.print(
                    f"Skills not available on {normalized_platform}: {', '.join(skipped_platform)}",
                    color=LogType.WARNING,
                    server_only=True,
                )

            return result

        except Exception as e:
            self.printr.toast_error(str(e))
            raise e

    # GET /wingman-command-actions
    async def get_wingman_command_actions(
        self, config_name: str, wingman_name: str
    ) -> list[dict]:
        """List available @command_action functions for skills enabled on a wingman.

        Sourced from the live wingman's prepared skills (so only enabled + eligible skills
        appear). Returns [] if the wingman isn't currently active.
        """
        try:
            actions: list[dict] = []
            wingman = (
                self.tower.get_wingman_by_name(wingman_name) if self.tower else None
            )
            if not wingman:
                return []
            for skill in wingman.skill_manager.skills:
                actions.extend(skill.list_command_actions())
            return actions
        except Exception as e:
            self.printr.toast_error(str(e))
            return []

    # GET /wingman-skills/missing
    async def get_missing_wingman_skills(
        self,
        config_name: str,
        wingman_name: str,
    ) -> list[MissingSkillInfo]:
        """Skills this Wingman is switched on for that are not installed here.

        They cannot appear in /wingman-skills: that list is built from the
        installed manifests, and Core knows nothing about a skill whose folder
        is missing. Without this the skill just vanishes from the UI and the
        user has no way to find out why.

        The Wingman file is read raw on purpose - merge_configs drops
        uninstalled skills, so the merged config no longer shows them.
        """
        try:
            config_dir = self.config_manager.get_config_dir(config_name)
            wingman_files = self.config_manager.get_wingmen_configs(config_dir)
            wingman_file = next(
                (f for f in wingman_files if f.name == wingman_name), None
            )
            if not wingman_file:
                return []

            raw = (
                self.config_manager.read_config(
                    path.join(
                        self.config_manager.config_dir,
                        config_dir.directory,
                        wingman_file.file,
                    )
                )
                or {}
            )

            installed_names = {
                skill.name for skill in ModuleManager.read_available_skills()
            }

            # A skill name ('SC_LogReader') and its folder ('sc_log_reader') only
            # match once case and underscores are out of the way. Only entries
            # whose skill is actually missing are considered.
            def squash(value: str) -> str:
                return value.replace("_", "").lower()

            modules_by_key = {}
            for entry in raw.get("skills") or []:
                if not isinstance(entry, dict) or not entry.get("module"):
                    continue
                if self.config_manager.find_skill_default_config_path(entry["module"]):
                    continue
                folder = self.config_manager._skill_dir_from_module(entry["module"])
                modules_by_key[squash(folder)] = entry["module"]

            missing = []
            for name in raw.get("discoverable_skills") or []:
                if name in installed_names:
                    continue
                missing.append(
                    MissingSkillInfo(name=name, module=modules_by_key.get(squash(name)))
                )
            return missing
        except Exception as e:
            self.printr.print(
                f"get_missing_wingman_skills failed for '{config_name}/{wingman_name}': {e}",
                color=LogType.ERROR,
                server_only=True,
            )
            return []

    # GET /skill-verdicts
    async def get_skill_verdicts(self) -> list[SkillVerdictInfo]:
        """What Core decided about every skill on this boot.

        Core broadcasts the same records once while the tower initializes. A
        client that reloads afterwards misses them and would show an
        incompatible skill as plainly switched off, with nothing saying why.
        Empty while the tower has not initialized yet (the catalog is scanned
        there); the client asks again with the skill list.
        """
        try:
            return [
                SkillVerdictInfo(**record) for record in SkillCatalog().current_records()
            ]
        except Exception as e:
            self.printr.print(
                f"get_skill_verdicts failed: {e}",
                color=LogType.ERROR,
                server_only=True,
            )
            return []

    # POST /wingman-skills/toggle
    async def toggle_wingman_skill(
        self,
        config_dir: ConfigDirInfo,
        wingman_file: WingmanConfigFileInfo,
        skill_name: str,
        enabled: bool,
    ):
        """Enable or disable a skill for a specific wingman.

        Uses incremental skill toggle to avoid reinitializing all skills,
        which improves performance and prevents resource accumulation.
        """
        try:
            # Load the wingman config
            wingman_config = self.config_manager.load_wingman_config(
                config_dir=config_dir, wingman_file=wingman_file
            )

            # The new list is ASSIGNED, never appended to in place. save_wingman_config
            # merges a partial payload over what is on disk and keeps the disk value
            # for any field the caller did not set. Pydantic only counts a field as
            # set when it is assigned or was present in the parsed YAML - mutating
            # the list in place marks nothing, so for a Wingman whose file has no
            # `discoverable_skills` yet the toggle was written to memory, the skill
            # really ran, and the next time the menu opened it read the old file and
            # showed the switch as off again.
            discoverable_skills = list(wingman_config.discoverable_skills or [])

            if enabled:
                if skill_name not in discoverable_skills:
                    discoverable_skills.append(skill_name)
            else:
                if skill_name in discoverable_skills:
                    discoverable_skills.remove(skill_name)

            wingman_config.discoverable_skills = discoverable_skills

            # Save the config WITHOUT reinitializing all skills
            if not await self.save_wingman_config(
                config_dir=config_dir,
                wingman_file=wingman_file,
                wingman_config=wingman_config,
                silent=True,  # We'll show our own message
            ):
                return

            # Incrementally toggle just this skill on the active wingman
            wingman = (
                self.tower.get_wingman_by_name(wingman_file.name)
                if self.tower
                else None
            )
            if wingman:
                if enabled:
                    success, message = await wingman.enable_skill(skill_name)
                else:
                    success, message = await wingman.disable_skill(skill_name)

                if not success:
                    self.printr.toast_error(message)
                    return

            action = "enabled" if enabled else "disabled"
            self.printr.print(
                f"Skill '{skill_name}' {action} for {wingman_file.name}.",
                server_only=True,
            )

        except Exception as e:
            self.printr.toast_error(str(e))
            raise e

    async def disable_ineligible_skills(
        self,
        ineligible_skill_names: set[str],
        ineligible_skill_folders: set[str] | None = None,
    ) -> None:
        """Remove legacy/incompatible skills from every Wingman and persist.

        Called once at startup (after the SkillCatalog scan). The catalog already refuses to LOAD
        these skills; this keeps the saved config honest so the UI shows them disabled. Skills that
        are merely platform-incompatible are NOT in this set (the catalog marks them eligible), so
        they are left untouched.

        Every config is cleaned, not just the one that happens to be open. A user
        with several configs (Xul has nine) would otherwise keep seeing the skill
        switched on in every config until he opens it, and the switch would do
        nothing.

        The skill's stored settings go too (`ineligible_skill_folders`): a skill
        that has to be rewritten for the v3 API gets new properties anyway, so
        keeping the old values only leaves dead weight in the file. Skills that
        are merely NOT INSTALLED are untouched here - they are still listed in
        the Wingman and come back with the skill.
        """
        if not ineligible_skill_names and not ineligible_skill_folders:
            return
        try:
            config_dirs = self.config_manager.get_config_dirs()
        except Exception as e:
            self.printr.print(
                f"disable_ineligible_skills: could not enumerate configs: {e}",
                color=LogType.ERROR,
                server_only=True,
            )
            return
        for config_dir in config_dirs:
            self._disable_ineligible_skills_in_config(
                config_dir, ineligible_skill_names, ineligible_skill_folders or set()
            )

    def _disable_ineligible_skills_in_config(
        self,
        config_dir: ConfigDirInfo,
        ineligible_skill_names: set[str],
        ineligible_skill_folders: set[str],
    ) -> None:
        """Remove ineligible skills from every Wingman of one config."""
        try:
            wingman_files = self.config_manager.get_wingmen_configs(config_dir)
        except Exception as e:
            self.printr.print(
                f"disable_ineligible_skills: could not enumerate wingmen in "
                f"'{config_dir.name}': {e}",
                color=LogType.ERROR,
                server_only=True,
            )
            return
        for wingman_file in wingman_files:
            try:
                wingman_config = self.config_manager.load_wingman_config(
                    config_dir=config_dir, wingman_file=wingman_file
                )
                if not wingman_config:
                    continue
                to_remove = [
                    name
                    for name in (wingman_config.discoverable_skills or [])
                    if name in ineligible_skill_names
                ]
                settings_to_remove = [
                    skill
                    for skill in (wingman_config.skills or [])
                    if self.config_manager._skill_dir_from_module(skill.module)
                    in ineligible_skill_folders
                ]
                if not to_remove and not settings_to_remove:
                    continue
                for name in to_remove:
                    wingman_config.discoverable_skills.remove(name)
                for skill in settings_to_remove:
                    wingman_config.skills.remove(skill)
                # Pure disk write (config_manager, not config_service): this runs during
                # initialize_tower BEFORE the tower exists, so the tower-gated
                # config_service.save_wingman_config would reject it. We only need to persist
                # the discoverable_skills change; no live-wingman reinit is needed (the
                # per-Wingman eligibility gate already prevents loading these skills).
                self.config_manager.save_wingman_config(
                    config_dir=config_dir,
                    wingman_file=wingman_file,
                    wingman_config=wingman_config,
                )
                removed = to_remove or [skill.name for skill in settings_to_remove]
                self.printr.print(
                    f"Removed incompatible skill(s) {removed} from wingman "
                    f"'{config_dir.name}/{wingman_file.name}', including their "
                    "settings. The skill needs an update from its developer and "
                    "has to be installed again.",
                    color=LogType.WARNING,
                    server_only=True,
                )
            except Exception as e:
                self.printr.print(
                    f"disable_ineligible_skills: failed for '{getattr(wingman_file, 'name', '?')}': {e}",
                    color=LogType.ERROR,
                    server_only=True,
                )

    # DELETE /custom-skills
    async def uninstall_skill(self, skill_name: str):
        """Uninstall a custom skill globally: disable it on all wingmen, remove all
        custom property overrides from every wingman config, and delete the skill
        directory from custom_skills.

        Args:
            skill_name: The skill's folder name in custom_skills (e.g. 'heads_up'),
                        NOT the internal class name (e.g. 'HeadsUp').

        This is a cross-wingman, cross-config operation designed to allow users to
        cleanly remove a custom skill version before installing a new one.

        With another copy of the skill installed (#597), the Wingmen keep it: a
        copy that does not run is only deleted, and for the one that runs the
        other steps in, with the settings the user made.
        """
        # 1. Verify the skill is actually a custom skill
        custom_skills_dir = get_custom_skills_dir()
        skill_dir_path = os.path.join(custom_skills_dir, skill_name)

        if not os.path.isdir(skill_dir_path):
            msg = f"Custom skill '{skill_name}' not found in custom_skills directory."
            self.printr.toast_error(msg)
            raise HTTPException(status_code=404, detail=msg)

        self.printr.print(
            f"Starting uninstall of custom skill '{skill_name}'...",
            color=LogType.WARNING,
            source=LogSource.SYSTEM,
            source_name=self.source_name,
            server_only=True,
        )

        try:
            # 2. Determine the skill's internal name from its default_config.yaml
            skill_internal_name = skill_name  # fallback to folder name
            default_config_path = os.path.join(skill_dir_path, "default_config.yaml")
            if os.path.isfile(default_config_path):
                try:
                    skill_default_config = self.config_manager.read_config(
                        default_config_path
                    )
                    if skill_default_config and "name" in skill_default_config:
                        skill_internal_name = skill_default_config["name"]
                except Exception:
                    pass  # use folder name as fallback

            skill_module_prefix = f"skills.{skill_name}.main"
            affected_wingmen = []
            stopped_on = []

            copies = {
                skill.folder_name: skill
                for skill in ModuleManager.read_available_skills()
                if skill.name == skill_internal_name
            }
            this_copy = copies.pop(skill_name, None)
            if this_copy and this_copy.duplicate_of:
                self._delete_skill_folder(skill_dir_path)
                SkillCatalog().rescan_folder(skill_name)
                self.printr.toast(
                    f"Removed the copy '{skill_name}' of the custom skill "
                    f"'{skill_internal_name}'. '{this_copy.duplicate_of}' stays."
                )
                return
            other_copy_uses_settings = any(
                copy.config.module == skill_module_prefix for copy in copies.values()
            )

            # 3. Disable on all active wingmen in the tower (runtime)
            if self.tower:
                for wingman in self.tower.wingmen:
                    skill_was_active = any(
                        s.config.name == skill_internal_name for s in wingman.skills
                    )
                    if skill_was_active:
                        try:
                            success, msg = await wingman.disable_skill(
                                skill_internal_name
                            )
                            stopped_on.append(wingman)
                            self.printr.print(
                                f"  Runtime disable '{skill_internal_name}' on '{wingman.name}': {msg}",
                                server_only=True,
                            )
                        except Exception as e:
                            self.printr.print(
                                f"  Warning: could not runtime-disable '{skill_internal_name}' on '{wingman.name}': {e}",
                                color=LogType.WARNING,
                                server_only=True,
                            )

            # 4. Remove skill from ALL wingman configs across ALL config dirs
            for config_dir in self.config_manager.get_config_dirs():
                wingman_files = self.config_manager.get_wingmen_configs(config_dir)
                for wingman_file in wingman_files:
                    try:
                        wingman_config = self.config_manager.load_wingman_config(
                            config_dir=config_dir, wingman_file=wingman_file
                        )
                    except Exception as e:
                        self.printr.print(
                            f"  Warning: could not load config for '{wingman_file.name}' in '{config_dir.name}': {e}",
                            color=LogType.WARNING,
                            server_only=True,
                        )
                        continue

                    modified = False

                    # Remove from discoverable_skills list
                    if (
                        not copies
                        and wingman_config.discoverable_skills
                        and skill_internal_name in wingman_config.discoverable_skills
                    ):
                        wingman_config.discoverable_skills.remove(skill_internal_name)
                        modified = True
                        self.printr.print(
                            f"  Removed '{skill_internal_name}' from discoverable_skills of '{wingman_file.name}' in '{config_dir.name}'.",
                            server_only=True,
                        )

                    # Remove skill overrides from skills list (match by name OR module)
                    if wingman_config.skills and not other_copy_uses_settings:
                        original_count = len(wingman_config.skills)
                        wingman_config.skills = [
                            s
                            for s in wingman_config.skills
                            if (s.name != skill_internal_name or copies)
                            and s.module != skill_module_prefix
                        ]
                        if len(wingman_config.skills) < original_count:
                            modified = True
                            self.printr.print(
                                f"  Removed skill config overrides for '{skill_internal_name}' from '{wingman_file.name}' in '{config_dir.name}'.",
                                server_only=True,
                            )
                        if not wingman_config.skills:
                            wingman_config.skills = None

                    if modified:
                        affected_wingmen.append(
                            f"{wingman_file.name} ({config_dir.name})"
                        )
                        # Save the cleaned config (wrapped in try/except so one failure
                        # doesn't prevent cleanup of remaining configs)
                        try:
                            self.config_manager.save_wingman_config(
                                config_dir=config_dir,
                                wingman_file=wingman_file,
                                wingman_config=wingman_config,
                            )
                        except Exception as e:
                            self.printr.print(
                                f"  Warning: failed to save cleaned config for '{wingman_file.name}' in '{config_dir.name}': {e}",
                                color=LogType.WARNING,
                                server_only=True,
                            )

            # 5. Delete the custom skill directory
            self._delete_skill_folder(skill_dir_path)
            SkillCatalog().rescan_folder(skill_name)

            # 6. The other copy steps in
            if copies:
                self._move_copy_into_place(skill_internal_name, skill_name)
                for wingman in stopped_on:
                    success, msg = await wingman.enable_skill(skill_internal_name)
                    if not success:
                        self.printr.toast_error(msg)

            # 7. Summary logging and toast
            if copies:
                self.printr.toast(
                    f"Removed the copy '{skill_name}' of the custom skill "
                    f"'{skill_internal_name}'. The other copy runs now."
                )
            elif affected_wingmen:
                affected_list = ", ".join(affected_wingmen)
                self.printr.print(
                    f"Custom skill '{skill_internal_name}' uninstalled. Affected Wingmen: {affected_list}",
                    color=LogType.WARNING,
                    server_only=True,
                )
                self.printr.toast(
                    f"Custom skill '{skill_internal_name}' uninstalled. Cleaned up configs for: {affected_list}"
                )
            else:
                self.printr.print(
                    f"Custom skill '{skill_internal_name}' uninstalled. No Wingman configs were affected.",
                    color=LogType.WARNING,
                    server_only=True,
                )
                self.printr.toast(
                    f"Custom skill '{skill_internal_name}' uninstalled successfully."
                )

        except HTTPException:
            raise
        except Exception as e:
            self.printr.toast_error(f"Failed to uninstall skill '{skill_name}': {e}")
            raise HTTPException(
                status_code=500,
                detail=f"Failed to uninstall skill '{skill_name}': {e}",
            ) from e

    def _delete_skill_folder(self, skill_dir_path: str) -> None:
        try:
            shutil.rmtree(skill_dir_path)
        except Exception as e:
            msg = f"Failed to delete skill directory '{skill_dir_path}': {e}"
            self.printr.toast_error(msg)
            raise HTTPException(status_code=500, detail=msg) from e
        self.printr.print(
            f"  Deleted custom skill directory: {skill_dir_path}",
            color=LogType.WARNING,
            server_only=True,
        )

    def _move_copy_into_place(self, skill_internal_name: str, freed_folder: str) -> None:
        """A copy in a folder of another name looks for its code and settings
        in the folder its `module` names. That one is free now."""
        copy = next(
            (
                skill
                for skill in ModuleManager.read_available_skills()
                if skill.name == skill_internal_name and not skill.duplicate_of
            ),
            None,
        )
        if (
            not copy
            or not copy.is_custom
            or copy.folder_name == freed_folder
            or module_folder(copy.config.module) != freed_folder
        ):
            return
        custom_skills_dir = get_custom_skills_dir()
        try:
            os.rename(
                os.path.join(custom_skills_dir, copy.folder_name),
                os.path.join(custom_skills_dir, freed_folder),
            )
        except OSError as e:
            self.printr.toast_error(
                f"Could not rename the skill folder '{copy.folder_name}' to "
                f"'{freed_folder}'. Please do it yourself and restart Wingman AI: {e}"
            )
            return
        SkillCatalog().rescan_folder(copy.folder_name)
        SkillCatalog().rescan_folder(freed_folder)

    # GET /wingman-mcps
    async def get_wingman_mcps(
        self,
        config_name: str,
        wingman_name: str,
    ) -> list[McpServerState]:
        """Get all MCP servers with their enabled/connected state for a specific wingman."""
        try:
            # Get the wingman's config
            config_dir = self.config_manager.get_config_dir(config_name)
            wingman_files = self.config_manager.get_wingmen_configs(config_dir)

            # Find the wingman file
            wingman_file = next(
                (f for f in wingman_files if f.name == wingman_name), None
            )
            if not wingman_file:
                self.printr.toast_error(f"Wingman '{wingman_name}' not found.")
                return []

            # Load the wingman config
            wingman_config = self.config_manager.load_wingman_config(
                config_dir=config_dir, wingman_file=wingman_file
            )

            # Get MCP servers from central mcp.yaml
            mcp_config = self.config_manager.mcp_config
            mcp_servers = mcp_config.servers if mcp_config else []
            discoverable_mcps = wingman_config.discoverable_mcps

            # Get connection state and tools from the active wingman if available
            wingman = (
                self.tower.get_wingman_by_name(wingman_name) if self.tower else None
            )
            registry = None
            if wingman and hasattr(wingman, "mcp_registry") and wingman.mcp_registry:
                registry = wingman.mcp_registry

                # Brief wait for MCP connections to complete if wingman just initialized
                # MCPs connect asynchronously, so we give them a moment to finish
                if registry.server_count == 0:
                    await asyncio.sleep(0.5)

            # Build response with enabled/connected state, tools, and errors
            result = []
            for mcp_server in mcp_servers:
                # Determine if enabled: if in discoverable_mcps whitelist, it's enabled
                # Otherwise it's disabled (the server's default discoverable_by_default state only affects
                # initial wingman creation, not runtime state)
                is_enabled = mcp_server.name in discoverable_mcps

                is_connected = False
                tools = None
                error = None
                not_running = False

                if registry:
                    is_connected = (
                        mcp_server.name in registry.get_connected_server_names()
                    )
                    if is_connected:
                        tools = registry.get_server_tools(mcp_server.name)
                    else:
                        not_running = registry.is_not_running(mcp_server.name)
                        if not not_running:
                            error = registry.get_server_error(mcp_server.name)

                # Only OAuth servers carry a status. For everything else it stays
                # None, so the UI has nothing to render and nothing to explain.
                oauth = None
                if mcp_server.auth == McpAuthType.OAUTH:
                    oauth = get_oauth_service().status(mcp_server)

                result.append(
                    McpServerState(
                        config=mcp_server,
                        is_enabled=is_enabled,
                        is_connected=is_connected,
                        tools=tools,
                        error=error,
                        not_running=not_running,
                        oauth=oauth,
                    )
                )

            return result

        except Exception as e:
            self.printr.toast_error(str(e))
            raise e

    # POST /wingman-mcps/toggle
    async def toggle_wingman_mcp(
        self,
        config_dir: ConfigDirInfo,
        wingman_file: WingmanConfigFileInfo,
        mcp_name: str,
        enabled: bool,
    ):
        """Enable or disable an MCP server for a specific wingman.

        Uses incremental MCP toggle to avoid reinitializing all MCP connections,
        which improves performance and prevents unnecessary disconnections.
        """
        try:
            # Load the wingman config
            wingman_config = self.config_manager.load_wingman_config(
                config_dir=config_dir, wingman_file=wingman_file
            )

            # Assigned, not mutated in place — same reason as the skill toggle above.
            discoverable_mcps = list(wingman_config.discoverable_mcps or [])

            if enabled:
                if mcp_name not in discoverable_mcps:
                    discoverable_mcps.append(mcp_name)
            else:
                if mcp_name in discoverable_mcps:
                    discoverable_mcps.remove(mcp_name)

            wingman_config.discoverable_mcps = discoverable_mcps

            # Save the config WITHOUT reinitializing all MCPs
            if not await self.save_wingman_config(
                config_dir=config_dir,
                wingman_file=wingman_file,
                wingman_config=wingman_config,
                silent=True,  # We'll show our own message
            ):
                return

            # Incrementally toggle just this MCP on the active wingman
            wingman = (
                self.tower.get_wingman_by_name(wingman_file.name)
                if self.tower
                else None
            )
            if wingman:
                if enabled:
                    if hasattr(wingman, "enable_mcp"):
                        success, message = await wingman.enable_mcp(mcp_name)
                    else:
                        # Fallback for wingmen without incremental MCP support
                        if hasattr(wingman, "init_mcps"):
                            await wingman.init_mcps()
                        success, message = True, f"MCP server '{mcp_name}' enabled."
                else:
                    if hasattr(wingman, "disable_mcp"):
                        success, message = await wingman.disable_mcp(mcp_name)
                    else:
                        # Fallback for wingmen without incremental MCP support
                        if hasattr(wingman, "init_mcps"):
                            await wingman.init_mcps()
                        success, message = True, f"MCP server '{mcp_name}' disabled."

                if not success:
                    self.printr.toast_error(message)
                    return

            action = "enabled" if enabled else "disabled"
            self.printr.print(
                f"MCP server '{mcp_name}' {action}.",
                server_only=True,
                source_name=wingman_file.name,
            )

        except Exception as e:
            self.printr.toast_error(str(e))
            raise e

    # POST /mcp-servers
    async def save_mcp_server(self, mcp_server: McpServerConfig):
        """Save an MCP server to the central mcp.yaml and refresh all active wingmen."""
        try:
            mcp_config = self.config_manager.mcp_config
            if not mcp_config:
                mcp_config = McpConfig(servers=[])
                self.config_manager.mcp_config = mcp_config

            # Check if server already exists (update) or is new (add)
            existing_index = next(
                (
                    i
                    for i, s in enumerate(mcp_config.servers)
                    if s.name == mcp_server.name
                ),
                None,
            )

            if existing_index is not None:
                # Update existing server
                mcp_config.servers[existing_index] = mcp_server
                self.printr.print(
                    f"Updated MCP server '{mcp_server.name}' in mcp.yaml",
                    server_only=True,
                )
            else:
                # Add new server
                mcp_config.servers.append(mcp_server)
                self.printr.print(
                    f"Added MCP server '{mcp_server.name}' to mcp.yaml",
                    server_only=True,
                )

            # Save to file
            self.config_manager.save_mcp_config()

            # Refresh MCPs on all active wingmen so they can use the new/updated server
            if self.tower:
                for wingman in self.tower.wingmen:
                    if hasattr(wingman, "init_mcps"):
                        await wingman.init_mcps()

            self.printr.toast(
                f"MCP server '{mcp_server.display_name or mcp_server.name}' saved."
            )

        except Exception as e:
            self.printr.toast_error(str(e))
            raise e

    # DELETE /mcp-servers
    async def delete_mcp_server(self, mcp_name: str):
        """Delete an MCP server from the central mcp.yaml and refresh all active wingmen."""
        try:
            mcp_config = self.config_manager.mcp_config
            if not mcp_config or not mcp_config.servers:
                self.printr.toast_error(f"MCP server '{mcp_name}' not found.")
                return

            # Find and remove the server
            original_count = len(mcp_config.servers)
            mcp_config.servers = [s for s in mcp_config.servers if s.name != mcp_name]

            if len(mcp_config.servers) == original_count:
                self.printr.toast_error(f"MCP server '{mcp_name}' not found.")
                return

            # Save to file
            self.config_manager.save_mcp_config()

            # Refresh MCPs on all active wingmen to disconnect from removed server
            if self.tower:
                for wingman in self.tower.wingmen:
                    if hasattr(wingman, "init_mcps"):
                        await wingman.init_mcps()

            self.printr.toast(f"MCP server '{mcp_name}' deleted.")

        except Exception as e:
            self.printr.toast_error(str(e))
            raise e

    def _find_mcp_server(self, mcp_name: str) -> Optional[McpServerConfig]:
        """The configured server by name, or None."""
        mcp_config = self.config_manager.mcp_config
        if not mcp_config or not mcp_config.servers:
            return None
        return next((s for s in mcp_config.servers if s.name == mcp_name), None)

    # POST /mcp-servers/tools/toggle
    async def toggle_mcp_server_tool(
        self, mcp_name: str, tool_name: str, enabled: bool
    ):
        """Switch one of a server's tools on or off for the model.

        The list lives on the server in mcp.yaml, so it applies to every wingman
        using that server. Live connections are updated in place rather than
        reconnected: one switch must not tear down every server of every wingman.
        """
        mcp_server = self._find_mcp_server(mcp_name)
        if not mcp_server:
            self.printr.toast_error(f"MCP server '{mcp_name}' not found.")
            return

        disabled = [t for t in (mcp_server.disabled_tools or []) if t != tool_name]
        if not enabled:
            disabled.append(tool_name)
        mcp_server.disabled_tools = disabled or None
        self.config_manager.save_mcp_config()

        if self.tower:
            for wingman in self.tower.wingmen:
                registry = getattr(wingman, "mcp_registry", None)
                if registry:
                    await registry.set_disabled_tools(mcp_name, disabled)

    # POST /mcp-servers/oauth/authorize
    async def authorize_mcp_server(self, mcp_name: str) -> McpOAuthStartResult:
        """Begin an OAuth flow and hand back the consent page to open.

        This returns as soon as there is a URL to show. The flow itself keeps
        running in Core, waiting for the browser to come back to
        `/mcp/oauth/callback`, and announces its outcome with an
        `mcp_oauth_state_changed` command.
        """
        mcp_server = self._find_mcp_server(mcp_name)
        if not mcp_server:
            return McpOAuthStartResult(
                success=False,
                server_name=mcp_name,
                error=f"MCP server '{mcp_name}' not found.",
            )

        result = await get_oauth_service().start_authorization(mcp_server)
        if not result.success and result.error:
            self.printr.toast_error(result.error)
        return result

    # GET /mcp-servers/oauth/status
    async def get_mcp_oauth_status(self, mcp_name: str) -> McpOAuthStatus:
        """Whether Wingman holds a token for this server. Touches no network."""
        mcp_server = self._find_mcp_server(mcp_name)
        if not mcp_server:
            return McpOAuthStatus(server_name=mcp_name, is_authorized=False)
        return get_oauth_service().status(mcp_server)

    # DELETE /mcp-servers/oauth
    async def revoke_mcp_oauth(self, mcp_name: str):
        """Forget the stored token and reconnect every wingman using this server.

        Reconnecting matters: without it a wingman keeps a live connection built
        on the token that was just discarded, and the server looks authorized
        until the next restart.
        """
        mcp_server = self._find_mcp_server(mcp_name)
        if not mcp_server:
            self.printr.toast_error(f"MCP server '{mcp_name}' not found.")
            return

        await get_oauth_service().revoke(mcp_server)
        await self.reconnect_wingmen_using_mcp(mcp_name)

        self.printr.toast(
            f"Signed out of '{mcp_server.display_name or mcp_server.name}'."
        )

    async def reconnect_wingmen_using_mcp(self, mcp_name: str) -> None:
        """Rebuild the MCP connections of every wingman that has this server enabled.

        Called after a token is stored or discarded. A wingman that failed to
        connect at boot because the server was not yet authorized is not in the
        registry at all, and one that connected on a token just revoked still
        is; either way the state it shows is wrong until it connects again.
        Wingmen that do not use the server are left alone, so their other
        servers are not torn down for nothing.
        """
        if not self.tower:
            return
        for wingman in self.tower.wingmen:
            discoverable = getattr(wingman.config, "discoverable_mcps", None) or []
            if mcp_name in discoverable and hasattr(wingman, "init_mcps"):
                await wingman.init_mcps()

    # POST /wingman-mcps/connect
    async def connect_wingman_mcp(
        self,
        config_dir: ConfigDirInfo,
        wingman_file: WingmanConfigFileInfo,
        mcp_name: str,
    ) -> McpConnectResult:
        """Connect (or reconnect) to a specific MCP server and return immediate feedback."""
        try:
            wingman = (
                self.tower.get_wingman_by_name(wingman_file.name)
                if self.tower
                else None
            )
            if not wingman:
                return McpConnectResult(
                    success=False,
                    server_name=mcp_name,
                    error=f"Wingman '{wingman_file.name}' not found or not active.",
                )

            if not hasattr(wingman, "mcp_registry") or not wingman.mcp_registry:
                return McpConnectResult(
                    success=False,
                    server_name=mcp_name,
                    error="MCP registry not available on this wingman.",
                )

            # Find the MCP config from central mcp.yaml
            mcp_config = self.config_manager.mcp_config
            server_config = None
            if mcp_config and mcp_config.servers:
                for cfg in mcp_config.servers:
                    if cfg.name == mcp_name:
                        server_config = cfg
                        break

            if not server_config:
                return McpConnectResult(
                    success=False,
                    server_name=mcp_name,
                    error=f"MCP server '{mcp_name}' not found in mcp.yaml.",
                )

            # Like the switch in the MCP settings: with the secrets, and a server
            # on this computer that does not run yet is connected once it does.
            _, message = await wingman.enable_mcp(mcp_name)
            if mcp_name not in wingman.mcp_registry.get_connected_server_names():
                return McpConnectResult(
                    success=False, server_name=mcp_name, error=message
                )
            tools = wingman.mcp_registry.get_server_tools(mcp_name)
            self.printr.print(
                f"🌐 MCP '{server_config.display_name}' connected with {len(tools)} tools.",
                source_name=wingman_file.name,
                server_only=True,
            )
            return McpConnectResult(success=True, server_name=mcp_name, tools=tools)

        except Exception as e:
            self.printr.toast_error(str(e))
            return McpConnectResult(
                success=False,
                server_name=mcp_name,
                error=str(e),
            )

    # GET /configs
    def get_config_dirs(self):
        return ConfigsInfo(
            config_dirs=self.config_manager.get_config_dirs(),
            current_config_dir=self.current_config_dir,
        )

    # GET /configs/templates
    def get_config_templates(self):
        return self.config_manager.get_config_template_dirs()

    # GET /config
    async def get_config(self, config_name: Optional[str] = "") -> ConfigWithDirInfo:
        # No name (or an unknown one) loads the default config.
        config_dir = None
        if config_name:
            config_dir = self.config_manager.get_config_dir(config_name)

        loaded_config_dir, config = self.config_manager.parse_config(config_dir)
        return ConfigWithDirInfo(config=config, config_dir=loaded_config_dir)

    # GET /config-dir-path
    def get_config_dir_path(self, config_name: Optional[str] = ""):
        return self.config_manager.get_config_dir_path(config_name)

    # POST /config
    async def load_config(
        self, config_dir: Optional[ConfigDirInfo] = None
    ) -> ConfigWithDirInfo:
        try:
            loaded_config_dir, config = self.config_manager.parse_config(config_dir)
        except Exception as e:
            self.printr.toast_error(str(e))
            raise e

        self.current_config_dir = loaded_config_dir
        self.current_config = config

        config_dir_info = ConfigWithDirInfo(config=config, config_dir=loaded_config_dir)
        await self.config_events.publish("config_loaded", config_dir_info)

        await self.printr.print_async(
            f"Loaded config: {loaded_config_dir.name}.",
            color=LogType.STARTUP,
            source_name=self.source_name,
            command_tag="config_loaded",
        )

        return config_dir_info

    # POST config/create
    async def create_config(
        self, config_name: str, template: Optional[ConfigDirInfo] = None
    ):
        try:
            new_dir = self.config_manager.create_config(
                config_name=config_name, template=template
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        await self.load_config(new_dir)

    # POST config/duplicate
    async def duplicate_config(self, request: DuplicateConfigRequest):
        try:
            new_dir = self.config_manager.duplicate_config(
                source_config_dir=request.source_config_dir,
                new_name=request.new_name,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except FileNotFoundError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e
        except FileExistsError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e

        await self.load_config(new_dir)
        return new_dir

    # POST config/rename
    async def rename_config(self, config_dir: ConfigDirInfo, new_name: str):
        new_config_dir = self.config_manager.rename_config(
            config_dir=config_dir, new_name=new_name
        )
        if new_config_dir:
            await self.config_events.publish(
                "config_renamed", (config_dir.name, new_config_dir.name)
            )
        if new_config_dir and config_dir.name == self.current_config_dir.name:
            await self.load_config(new_config_dir)

    # POST config/default
    def set_default_config(self, config_dir: ConfigDirInfo):
        self.config_manager.set_default_config(config_dir=config_dir)

    # DELETE config
    async def delete_config(self, config_dir: ConfigDirInfo):
        self.config_manager.delete_config(config_dir=config_dir)
        await self.config_events.publish("config_deleted", config_dir.name)
        if config_dir.name == self.current_config_dir.name:
            await self.load_config()

    # GET config/wingmen
    async def get_wingmen_config_files(self, config_name: str):
        config_dir = self.config_manager.get_config_dir(config_name)
        # A config the client still shows after it was renamed or deleted.
        if not config_dir:
            return []
        return self.config_manager.get_wingmen_configs(config_dir)

    async def take_bindings_from_wingmen(
        self,
        taken: list[InputBinding],
        config_dirs: list[ConfigDirInfo],
        keep: Optional[str] = None,
    ) -> list[tuple[dict, InputBinding]]:
        """Removes the bindings from the push-to-talk of every Wingman in these
        configs but `keep` (a Wingman's name). Returns who lost which one."""
        lost = []
        current = self.current_config_dir.name if self.current_config_dir else None
        for config_dir in config_dirs:
            for wingman_file in self.config_manager.get_wingmen_configs(config_dir):
                if wingman_file.name == keep:
                    continue
                try:
                    wingman_config = self.config_manager.load_wingman_config(
                        config_dir=config_dir, wingman_file=wingman_file
                    )
                except Exception:
                    continue
                if not wingman_config:
                    continue
                kept, removed = without_bindings(wingman_config.record_bindings, taken)
                if not removed:
                    continue
                wingman_config.record_bindings = kept
                await self.save_wingman_config(
                    config_dir=config_dir,
                    wingman_file=wingman_file,
                    wingman_config=wingman_config,
                    silent=True,
                )
                owner = wingman_owner(
                    wingman_file.name,
                    None if config_dir.name == current else config_dir.name,
                )
                lost += [(owner, binding) for binding in removed]
        return lost

    # DELETE config/wingman
    async def delete_wingman_config(
        self, config_dir: ConfigDirInfo, wingman_file: WingmanConfigFileInfo
    ):
        self.config_manager.delete_wingman_config(config_dir, wingman_file)
        await self.load_config(config_dir)  # refresh

    # GET config/new-wingman/
    async def get_new_wingmen_template(self):
        return self.config_manager.get_new_wingman_template()

    # POST config/new-wingman
    async def add_new_wingman(
        self, config_dir: ConfigDirInfo, wingman_config: WingmanConfig, avatar: str
    ):
        wingman_file = WingmanConfigFileInfo(
            name=wingman_config.name,
            file=f"{wingman_config.name}.yaml",
            is_deleted=False,
            avatar=avatar,
        )

        self.config_manager.save_wingman_config(
            config_dir=config_dir,
            wingman_file=wingman_file,
            wingman_config=wingman_config,
        )
        await self.load_config(config_dir)

    # POST /config/wingman/duplicate
    async def duplicate_wingman(self, request: DuplicateWingmanRequest):
        """Duplicate a Wingman into a chosen target config/context.

        Server-side responsibilities:
        - Validate name with the same constraints as the client
        - Ensure the new name does not exist in the target context
        - Copy all settings from the source Wingman
        - Ensure YAML filename stem matches wingman_config.name
        - Reload the selected target config so the copy is available immediately
        """

        try:
            new_wingman_file = self.config_manager.duplicate_wingman_config(
                source_config_dir=request.source_config_dir,
                source_wingman_file=request.source_wingman_file,
                target_config_dir=request.target_config_dir,
                new_name=request.new_name,
            )
        except FileNotFoundError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e
        except FileExistsError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except Exception as e:
            # Keep unexpected errors visible
            raise HTTPException(status_code=500, detail=str(e)) from e

        await self.load_config(request.target_config_dir)
        return DuplicateWingmanResult(
            config_dir=request.target_config_dir,
            wingman_file=new_wingman_file,
        )

    # POST /config/wingman/restore-defaults
    async def restore_wingman_defaults(
        self, config_dir: ConfigDirInfo, wingman_file: WingmanConfigFileInfo
    ) -> ConfigWithDirInfo:
        """Restore a Wingman to its shipped default configuration.

        The shipped default is determined by scanning template files under
        templates/configs/ (installation templates in release, repo templates in dev).
        After restoring, the config is reloaded so the active context reflects the reset.
        """

        try:
            self.config_manager.restore_wingman_from_template(
                config_dir=config_dir, wingman_file=wingman_file
            )
            forget_elevenlabs_voice(
                self.config_manager, f"{config_dir.directory}/{wingman_file.name}.yaml"
            )
            # Right away: whoever picks ElevenLabs again before a restart would
            # otherwise count as already using it.
            apply_default_voices(
                self.config_manager,
                self.config_manager.app_root_path,
                self.config_manager.settings_config.spoken_language.value,
                elevenlabs_only=True,
            )
        except FileNotFoundError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

        return await self.load_config(config_dir)

    # POST /config/wingman/restore-voice-defaults
    async def restore_wingman_voice_defaults(
        self, config_dir: ConfigDirInfo, wingman_file: WingmanConfigFileInfo
    ) -> ConfigWithDirInfo:
        """Only the voices and sound effects of a Wingman go back to ours: the
        shipped ones with the default voice of the spoken language, or the
        defaults' for a Wingman of the user's own. Everything else stays."""
        template_path, _ = self.config_manager._resolve_wingman_template_yaml(
            config_dir=config_dir, wingman_name=wingman_file.name
        )
        config_path = path.join(
            self.config_manager.config_dir, config_dir.directory, wingman_file.file
        )
        if not path.isfile(config_path):
            raise HTTPException(status_code=404, detail=f"No config for '{wingman_file.name}'.")
        if not restore_voice_defaults(
            self.config_manager,
            self.config_manager.app_root_path,
            config_path,
            template_path,
            self.config_manager.settings_config.spoken_language.value,
        ):
            raise HTTPException(status_code=500, detail=f"Could not save '{wingman_file.name}'.")
        return await self.load_config(config_dir)

    # POST /config/wingman/can-restore-defaults
    async def can_restore_wingman_defaults(
        self, config_dir: ConfigDirInfo, wingman_file: WingmanConfigFileInfo
    ) -> bool:
        """Return whether a Wingman has shipped template defaults in this context."""

        can_restore = self.config_manager.can_restore_wingman_from_template(
            config_dir=config_dir,
            wingman_file=wingman_file,
        )
        return can_restore

    # POST config/save-wingman
    async def save_wingman_config(
        self,
        config_dir: ConfigDirInfo,
        wingman_file: WingmanConfigFileInfo,
        wingman_config: WingmanConfig,
        silent: bool = False,
        skip_config_validation: bool = True,
        set_voice_activation_default: bool = False,
    ):
        """Save wingman configuration and optionally update the active wingman.

        This is the single authoritative save path for Wingman configuration.

        IMPORTANT:
        - Skill + MCP activation state is controlled via dedicated toggle endpoints
          and stored in `discoverable_skills` / `discoverable_mcps`.
        - Some client flows (e.g. saving Skill custom properties) may send a partial
          WingmanConfig payload. Since `discoverable_*` default to an empty list,
          persisting the raw payload can unintentionally deactivate skills/MCPs.
                - To protect against partial payloads, activation state is preserved from the
                    on-disk config ONLY when the incoming payload omits `discoverable_skills`
                    and/or `discoverable_mcps`.

        Args:
            config_dir: The config directory info
            wingman_file: The wingman file info
            wingman_config: The wingman configuration to save
            silent: If True, don't show toast notification
            skip_config_validation: If False, validate the config before applying
            set_voice_activation_default: If True, take `is_voice_activation_default`
                from the payload. Only the star (set_default_wingman) does that.
        """

        # The chat input of clients up to 3.2.8 sends the bare name as file.
        # Without the extension the disk read below fails and the save goes
        # to an extension-less file that is never loaded again.
        if not wingman_file.file.endswith(".yaml"):
            wingman_file.file = f"{wingman_file.file}.yaml"

        # Load current on-disk config for merge/preservation
        existing_config: WingmanConfig | None = None
        try:
            existing_config = self.config_manager.load_wingman_config(
                config_dir=config_dir,
                wingman_file=wingman_file,
            )
        except Exception:
            # Fallback to trusting the incoming config if disk read fails
            existing_config = None

        merged_config = wingman_config
        old_bindings = existing_config.record_bindings if existing_config else []
        if existing_config:
            # Merge partial payloads: prefer incoming values, but keep existing values
            # for fields that are omitted from the request.
            merged_data = existing_config.model_dump()
            merged_data.update(wingman_config.model_dump(exclude_unset=True))
            merged_config = WingmanConfig(**merged_data)

            # Special-case merge for Skill overrides: clients may send only a subset
            # (e.g. when editing custom properties of a single skill). Replacing the
            # entire list would drop unrelated overrides.
            if "skills" in wingman_config.model_fields_set:
                merged_config.skills = self._merge_skill_configs(
                    existing=existing_config.skills,
                    incoming=wingman_config.skills,
                )

            # Protect against partial client payloads inadvertently deactivating
            # skills/MCPs. Preserve from disk only when the incoming payload omitted
            # these fields entirely.
            if "discoverable_skills" not in wingman_config.model_fields_set:
                merged_config.discoverable_skills = existing_config.discoverable_skills
            if "discoverable_mcps" not in wingman_config.model_fields_set:
                merged_config.discoverable_mcps = existing_config.discoverable_mcps

            # The client keeps copies of the config that the star does not
            # update. A later save from one of them (volume, model, edit page)
            # would put the old default back, so only the star changes it.
            if not set_voice_activation_default:
                merged_config.is_voice_activation_default = (
                    existing_config.is_voice_activation_default
                )

        # A push-to-talk binding just recorded here is this Wingman's now:
        # nothing else may fire on it.
        recorded = added_bindings(merged_config.record_bindings, old_bindings)
        if recorded:
            settings = self.config_manager.settings_config
            lost = take_from_settings(settings, recorded)
            if lost:
                self.config_manager.save_settings_config()
            lost += await self.take_bindings_from_wingmen(
                recorded, [config_dir], keep=wingman_file.name
            )
            if lost:
                is_current_dir = bool(self.current_config_dir) and (
                    config_dir.name == self.current_config_dir.name
                )
                announce(
                    wingman_owner(
                        merged_config.name, None if is_current_dir else config_dir.name
                    ),
                    lost,
                )

        # Before sign-in there is no Tower, only the parsed config it will be
        # built from (the Star Citizen step of the first-start setup switches
        # skills then), and a Wingman of another config is not loaded at all.
        # The file is all there is to change; the current config is parsed
        # again so the Tower starts with the change.
        is_current = bool(self.current_config_dir) and (
            config_dir.name == self.current_config_dir.name
        )
        if not self.tower or not is_current:
            self.config_manager.save_wingman_config(
                config_dir=config_dir,
                wingman_file=wingman_file,
                wingman_config=merged_config,
            )
            if is_current:
                await self.load_config(self.current_config_dir)
            await self.config_events.publish("wingman_config_saved", merged_config)
            return True

        # update the wingman
        wingman = self.tower.get_wingman_by_name(wingman_file.name)
        if wingman and not merged_config.disabled and merged_config.name != wingman_file.name:
            # A running Wingman keeps the name it was built with: the chat, the
            # HUD and its memory would show the old one until a restart. Built
            # again, everything has the new name at once.
            self.config_manager.save_wingman_config(
                config_dir=config_dir,
                wingman_file=wingman_file,
                wingman_config=merged_config,
            )
            await self.load_config(self.current_config_dir)
            await self.config_events.publish("wingman_config_saved", merged_config)
            return True
        if merged_config.disabled:
            # A disabled wingman leaves the Tower, so no sentence reaches it.
            # Its config is still saved, the user may edit it while it is off,
            # and the Tower keeps that copy for when it is switched on again.
            if wingman:
                await self.tower.disable_wingman(wingman_file.name)
            self.tower.keep_disabled_config(wingman_file.name, merged_config)
        elif not wingman:
            # try to enable a previously disabled wingman, built from this
            # save's config (a rename included)
            previous = self.tower.get_disabled_wingman_by_name(wingman_file.name)
            if previous:
                self.tower.keep_disabled_config(wingman_file.name, merged_config)
                enabled = await self.tower.enable_wingman(
                    wingman_name=merged_config.name,
                    settings=self.config_manager.settings_config,
                )
                if not enabled:
                    # The reasons were shown by the Tower. Nothing is saved,
                    # it stays off as the file says, and Enable can try again.
                    self.tower.keep_disabled_config(merged_config.name, previous)
                    self.printr.toast_error(
                        f"Wingman '{merged_config.name}' could not be switched on."
                    )
                    return False
                wingman = self.tower.get_wingman_by_name(merged_config.name)
            # else fail
            if not wingman:
                self.printr.toast_error(f"Wingman '{wingman_file.name}' not found.")
                return False

        if not merged_config.disabled:
            updated = await wingman.update_config(
                config=merged_config,
                skip_config_validation=skip_config_validation,
            )

            if not updated:
                self.printr.toast_error(
                    f"New config for Wingman '{merged_config.name}' is invalid."
                )
                return False

        # save the config file
        self.config_manager.save_wingman_config(
            config_dir=config_dir,
            wingman_file=wingman_file,
            wingman_config=merged_config,
        )

        message = f"Wingman {merged_config.name}'s config changed."
        if not silent:
            self.printr.toast(message)
        else:
            self.printr.print(text=message, server_only=True)

        # Notify listeners that a wingman config was saved (for input hook refresh)
        await self.config_events.publish("wingman_config_saved", merged_config)
        return True

    @staticmethod
    def _merge_skill_configs(
        existing: list[SkillConfig] | None,
        incoming: list[SkillConfig] | None,
    ) -> list[SkillConfig] | None:
        if incoming is None:
            return existing
        if existing is None:
            return incoming

        def _key(skill_cfg: SkillConfig) -> str:
            return f"{skill_cfg.module}:{skill_cfg.name}"

        merged_by_key: dict[str, SkillConfig] = {_key(s): s for s in existing}
        for skill_cfg in incoming:
            merged_by_key[_key(skill_cfg)] = skill_cfg

        # Preserve existing order, then append new incoming entries
        ordered: list[SkillConfig] = []
        seen: set[str] = set()
        for skill_cfg in existing:
            k = _key(skill_cfg)
            ordered.append(merged_by_key[k])
            seen.add(k)
        for skill_cfg in incoming:
            k = _key(skill_cfg)
            if k not in seen:
                ordered.append(skill_cfg)
                seen.add(k)

        return ordered

    # POST config/save-commands
    async def save_commands(
        self,
        wingman_name: str,
        silent: bool = True,
    ):
        """Save only the commands section of a wingman config.

        This is a targeted save operation for skills that modify commands
        (e.g., QuickCommands adding instant_activation phrases).

        Args:
            wingman_name: Name of the wingman whose commands to save
            silent: If True, don't show toast notification (default: True)
        """
        if not self.tower:
            self.printr.toast_error("Cannot save commands: Tower not initialized.")
            return

        wingman = self.tower.get_wingman_by_name(wingman_name)
        if not wingman:
            self.printr.toast_error(f"Wingman '{wingman_name}' not found.")
            return

        # Get the wingman file info
        wingman_file = None
        for wf in self.config_manager.get_wingmen_configs(
            self.config_manager.config_dir
        ):
            if wf.name == wingman_name:
                wingman_file = wf
                break

        if not wingman_file:
            self.printr.toast_error(f"Config file for '{wingman_name}' not found.")
            return

        # Use targeted save that only updates the commands field in YAML
        # This avoids full config serialization and preserves other fields
        self.config_manager.save_wingman_commands(
            config_dir=self.config_manager.config_dir,
            wingman_file=wingman_file,
            commands=wingman.config.commands,
        )

        message = f"Commands saved for {wingman_name}."
        if not silent:
            self.printr.toast(message)
        else:
            self.printr.print(text=message, server_only=True)

    # POST /config/wingman/command-category
    async def add_command_category(
        self,
        config_dir: ConfigDirInfo,
        wingman_file: WingmanConfigFileInfo,
        category: CommandCategoryConfig,
    ):
        """Add a new command category to a wingman."""
        try:
            # Load config
            wingman_config = self.config_manager.load_wingman_config(
                config_dir=config_dir, wingman_file=wingman_file
            )

            # Initialize categories if needed
            if wingman_config.command_categories is None:
                wingman_config.command_categories = []

            # Check if ID exists
            if any(c.id == category.id for c in wingman_config.command_categories):
                raise HTTPException(
                    status_code=400,
                    detail=f"Category with ID {category.id} already exists.",
                )

            wingman_config.command_categories.append(category)

            # Save
            await self.save_wingman_config(
                config_dir=config_dir,
                wingman_file=wingman_file,
                wingman_config=wingman_config,
                silent=True,
            )
            self.printr.print(
                f"Added category '{category.name}' to {wingman_file.name}",
                server_only=True,
            )

        except Exception as e:
            self.printr.toast_error(str(e))
            raise HTTPException(status_code=500, detail=str(e))

    # PATCH /config/wingman/command-category
    async def update_command_category(
        self,
        config_dir: ConfigDirInfo,
        wingman_file: WingmanConfigFileInfo,
        category: CommandCategoryConfig,
    ):
        """Update an existing command category (rename)."""
        try:
            # Load config
            wingman_config = self.config_manager.load_wingman_config(
                config_dir=config_dir, wingman_file=wingman_file
            )

            if not wingman_config.command_categories:
                raise HTTPException(status_code=404, detail="Category not found.")

            found = False
            for c in wingman_config.command_categories:
                if c.id == category.id:
                    c.name = category.name
                    found = True
                    break

            if not found:
                raise HTTPException(status_code=404, detail="Category not found.")

            # Save
            await self.save_wingman_config(
                config_dir=config_dir,
                wingman_file=wingman_file,
                wingman_config=wingman_config,
                silent=True,
            )
            self.printr.print(
                f"Updated category '{category.name}' in {wingman_file.name}",
                server_only=True,
            )

        except Exception as e:
            self.printr.toast_error(str(e))
            raise HTTPException(status_code=500, detail=str(e))

    # DELETE /config/wingman/command-category
    async def delete_command_category(
        self,
        config_dir: ConfigDirInfo,
        wingman_file: WingmanConfigFileInfo,
        category_id: str,
    ):
        """Delete a command category and un-assign commands."""
        try:
            # Load config
            wingman_config = self.config_manager.load_wingman_config(
                config_dir=config_dir, wingman_file=wingman_file
            )

            if not wingman_config.command_categories:
                raise HTTPException(status_code=404, detail="Category not found.")

            # Remove category
            original_len = len(wingman_config.command_categories)
            wingman_config.command_categories = [
                c for c in wingman_config.command_categories if c.id != category_id
            ]

            if len(wingman_config.command_categories) == original_len:
                raise HTTPException(status_code=404, detail="Category not found.")

            # Un-assign commands
            if wingman_config.commands:
                for cmd in wingman_config.commands:
                    if cmd.category_id == category_id:
                        cmd.category_id = None

            # Save
            await self.save_wingman_config(
                config_dir=config_dir,
                wingman_file=wingman_file,
                wingman_config=wingman_config,
                silent=True,
            )
            self.printr.print(
                f"Deleted category {category_id} from {wingman_file.name}",
                server_only=True,
            )

        except Exception as e:
            self.printr.toast_error(str(e))
            raise HTTPException(status_code=500, detail=str(e))

    # POST config/wingman/default
    async def set_default_wingman(
        self,
        config_dir: ConfigDirInfo,
        wingman_name: str,
    ):
        _dir, config = self.config_manager.parse_config(config_dir)
        wingman_config_files = await self.get_wingmen_config_files(config_dir.name)

        made_changes = False

        for wingman_config_file in wingman_config_files:
            wingman_config = config.wingmen[wingman_config_file.name]

            if wingman_config_file.name == wingman_name:
                if (
                    hasattr(wingman_config, "is_voice_activation_default")
                    and wingman_config.is_voice_activation_default
                ):
                    # Undefault the current default wingman
                    wingman_config.is_voice_activation_default = False
                    made_changes = True
                else:
                    # Set the new default if it's not already
                    wingman_config.is_voice_activation_default = True
                    made_changes = True
            else:
                if wingman_config.is_voice_activation_default:
                    # Ensure other wingmen are not default
                    wingman_config.is_voice_activation_default = False
                    made_changes = True

            # Only save if there's a change
            if made_changes:
                await self.save_wingman_config(
                    config_dir=config_dir,
                    wingman_file=wingman_config_file,
                    wingman_config=wingman_config,
                    silent=True,
                    set_voice_activation_default=True,
                )
                made_changes = False

    # GET config/defaults
    async def get_defaults_config(self):
        return self.config_manager.load_defaults_config()

    # POST config/defaults
    async def save_defaults_config(
        self,
        config: NestedConfig,
        silent: bool = False,
        skip_config_validation: bool = True,
    ):
        # save the defaults config file
        self.config_manager.default_config = config
        saved = self.config_manager.save_defaults_config()

        if not saved:
            self.printr.toast_error("Failed to save default configuration.")
            return

        # A new ElevenLabs voice for all takes over from the Computer's German one.
        apply_default_voices(
            self.config_manager,
            self.config_manager.app_root_path,
            self.config_manager.settings_config.spoken_language.value,
            elevenlabs_only=True,
        )

        message = "Default configuration changed."
        if not silent:
            self.printr.toast(message)
        else:
            self.printr.print(text=message, server_only=True)

        # rewrite the Wingman config in each config dir, building a new diff to the the new defaults
        for config_dir in self.config_manager.get_config_dirs():
            for wingman_file in await self.get_wingmen_config_files(config_dir.name):
                wingman = self.tower.get_wingman_by_name(wingman_file.name)

                if wingman:
                    # load the wingman config from file so that the new defaults take effect
                    # if we'd use wingman.config, it would still have the old defaults and detect its diffs as changes
                    wingman_config = self.config_manager.load_wingman_config(
                        config_dir=config_dir, wingman_file=wingman_file
                    )
                    # active wingman that needs to be updated and saved
                    await self.save_wingman_config(
                        config_dir=config_dir,
                        wingman_file=wingman_file,
                        wingman_config=wingman_config,
                        silent=silent,
                        skip_config_validation=skip_config_validation,
                    )

                else:
                    # wingman in inactive config - just save the file
                    wingman_config = self.config_manager.load_wingman_config(
                        config_dir=config_dir, wingman_file=wingman_file
                    )
                    if self.config_manager.save_wingman_config(
                        config_dir=config_dir,
                        wingman_file=wingman_file,
                        wingman_config=wingman_config,
                    ):
                        self.printr.print(
                            text=f"Inactive Wingman '{wingman_config.name}'s config saved.",
                            server_only=True,
                        )

    async def migrate_configs(self, system_manager: SystemManager):
        migration_service = ConfigMigrationService(
            config_manager=self.config_manager,
            system_manager=system_manager,
        )
        migration_service.migrate_to_latest()
        # Reload defaults config after migration in case schema changed
        self.config_manager.default_config = self.config_manager.load_defaults_config()
