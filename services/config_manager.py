import base64
import os
from enum import Enum
import json
from os import path, remove, replace, walk
import copy
import shutil
import re
import threading
from typing import Any, Optional, Tuple
from pydantic import BaseModel, ValidationError
from dataclasses import asdict, is_dataclass
from pathlib import Path

import yaml
from api.enums import LogSource, LogType
from api.interface import (
    CommandConfig,
    Config,
    ConfigDirInfo,
    CustomProperty,
    McpConfig,
    NestedConfig,
    NewWingmanTemplate,
    SettingsConfig,
    SkillConfig,
    WingmanConfig,
    WingmanConfigFileInfo,
)
from services.config_sanitizer import sanitize
from services.file import (
    ensure_dir,
    get_custom_skills_dir,
    get_writable_dir,
    move_into_place,
)
from services.features import drop_unreleased_features
from services.platform_utils import drop_other_platform_properties
from services.printr import Printr
from services.system_manager import LOCAL_VERSION

TEMPLATES_DIR = "templates"
CONFIGS_DIR = "configs"
SKILLS_DIR = "skills"

SETTINGS_CONFIG_FILE = "settings.yaml"
DEFAULT_CONFIG_FILE = "defaults.yaml"
MCP_CONFIG_FILE = "mcp.yaml"
SECRETS_FILE = "secrets.yaml"
DEFAULT_WINGMAN_AVATAR = "default-wingman-avatar.png"
DEFAULT_SKILLS_CONFIG = "default_config.yaml"

CONTEXT_FILE = "context.yaml"
LOCKED_FIELDS = ("is_system_command", "force_instant_activation")
"""What a Wingman never changes in a system command of the defaults."""
SHIPPED_DEFAULT_CONFIG = "Star Citizen"


_WINGMAN_NAME_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9 -]*$")


# Requests are answered on several threads: one file is written at a time.
_WRITE_LOCK = threading.Lock()


def deep_merge_configs(base: dict, override: dict) -> dict:
    """Recursively merge ``override`` into ``base``; override values win.

    Used to fill a config that predates the current models with the shipped
    template's keys without losing a single user value.
    """
    merged = dict(base)
    for key, value in override.items():
        if (
            key in merged
            and isinstance(merged[key], dict)
            and isinstance(value, dict)
        ):
            merged[key] = deep_merge_configs(merged[key], value)
        else:
            merged[key] = value
    return merged


def missing_paths(template: dict, config: dict, prefix: str = "") -> list[str]:
    """Dotted paths of the template's keys ``config`` does not have, the
    outermost missing one only ("wingman_pro.azure", not its fields)."""
    missing = []
    for key, value in template.items():
        dotted = f"{prefix}{key}"
        if key not in config:
            missing.append(dotted)
        elif isinstance(value, dict) and isinstance(config[key], dict):
            missing.extend(missing_paths(value, config[key], dotted + "."))
    return missing


class ConfigContextState(BaseModel):
    """State of the user's config directories, stored in configs/context.yaml.

    Historically this state was encoded in directory/file name prefixes
    ("_" = default, "." = logically deleted), which caused sync bugs whenever
    names and state drifted apart. Directory names are now immutable identity;
    all state lives here.

    - default_config: name of the config that is loaded on start.
    - deleted_template_configs: template config names the user deleted.
      They are not recreated from templates on start.
    - deleted_template_wingmen: per template config name, wingman names the
      user deleted. They are not recreated from templates on start.
    """

    default_config: str = SHIPPED_DEFAULT_CONFIG
    deleted_template_configs: list[str] = []
    deleted_template_wingmen: dict[str, list[str]] = {}


class ConfigValidationError(ValueError):
    """Raised when a YAML config file fails Pydantic validation.

    The message is already formatted for end-user display (human-readable paths,
    no raw Pydantic noise). Callers should show ``str(e)`` directly and avoid
    printing the traceback to the terminal.
    """


class ConfigManager:
    def __init__(self, app_root_path: str):
        self.log_source_name = "ConfigManager"
        self.printr = Printr()

        self.app_root_path = app_root_path
        self.templates_dir = path.join(app_root_path, TEMPLATES_DIR)
        self.config_dir = get_writable_dir(CONFIGS_DIR)
        self.skills_dir = get_writable_dir(SKILLS_DIR)

        self.context_state_path = path.join(self.config_dir, CONTEXT_FILE)
        self.context_state = self.load_context_state()

        self.copy_templates()

        self.settings_config_path = path.join(self.config_dir, SETTINGS_CONFIG_FILE)
        self.default_config_path = path.join(self.config_dir, DEFAULT_CONFIG_FILE)
        self.mcp_config_path = path.join(self.config_dir, MCP_CONFIG_FILE)
        self.create_settings_config()
        self.settings_config = self.load_settings_config()
        # Load defaults silently - migration may need to run first to fix validation errors
        self.default_config = self.load_defaults_config(silent_on_error=True)
        # Load MCP config silently - migration may need to run first
        self.mcp_config = self.load_mcp_config(silent_on_error=True)

    @staticmethod
    def _format_validation_error(
        error: ValidationError, data: Any, wingman_name: str = ""
    ) -> str:
        """Converts a Pydantic ValidationError into a human-readable message.

        Replaces numeric list indices in the error path with the actual name/id
        of the offending item so users immediately see *which* skill or property
        is broken instead of a raw index like ``skills.7.custom_properties.2``.
        """
        lines: list[str] = []
        for err in error.errors():
            loc: tuple = err["loc"]
            raw_msg: str = err["msg"]
            err_type: str = err.get("type", "")

            readable_parts: list[str] = []
            current: Any = data

            for part in loc:
                if isinstance(part, int):
                    # Numeric index – try to resolve it to a friendly label from
                    # the current list element.
                    item: Any = (
                        current[part]
                        if isinstance(current, list) and part < len(current)
                        else None
                    )
                    label: Optional[str] = None
                    if isinstance(item, dict):
                        label = (
                            item.get("display_name")
                            or item.get("name")
                            or item.get("id")
                        )

                    if label is not None:
                        # Escape single quotes so path segments like ['{label}'] remain unambiguous
                        label = label.replace("'", "\\'")

                    if readable_parts and label:
                        readable_parts[-1] = f"{readable_parts[-1]}['{label}']"
                    elif readable_parts:
                        readable_parts[-1] = f"{readable_parts[-1]}[{part}]"
                    else:
                        readable_parts.append(f"['{label}']" if label else f"[{part}]")

                    current = item
                else:
                    readable_parts.append(str(part))
                    if isinstance(current, dict) and part in current:
                        current = current[part]
                    else:
                        current = None

            path_str = ".".join(readable_parts)
            if wingman_name:
                safe_wingman_name = wingman_name.replace("'", "\\'")
                path_str = f"wingman['{safe_wingman_name}'].{path_str}"

            if err_type == "missing":
                field = loc[-1] if loc else "?"
                lines.append(f"  • {path_str}: required field '{field}' is missing")
            else:
                lines.append(f"  • {path_str}: {raw_msg}")

        n = len(error.errors())
        return (
            f"Config validation failed"
            + (f" for wingman '{wingman_name}'" if wingman_name else "")
            + f" — {n} issue{'s' if n != 1 else ''}:\n"
            + "\n".join(lines)
        )

    # Context state (configs/context.yaml):

    def load_context_state(self) -> ConfigContextState:
        """Load the config context state, creating it with defaults if missing.

        A broken state file is preserved as '<file>.broken' for inspection and
        replaced with defaults, so the file on disk always matches the state
        the app actually runs with.
        """
        if not path.exists(self.context_state_path):
            state = ConfigContextState()
            self.write_config(self.context_state_path, state)
            return state

        parsed = self.read_config(self.context_state_path)
        if parsed is not None:
            try:
                # model_validate (unlike **-unpacking) also rejects non-mapping
                # YAML like a list or a plain string with a ValidationError.
                return ConfigContextState.model_validate(parsed)
            except ValidationError as e:
                self.printr.print(
                    f"Invalid context state '{self.context_state_path}', falling back to defaults:\n{str(e)}",
                    color=LogType.ERROR,
                    server_only=True,
                    source=LogSource.SYSTEM,
                    source_name=self.log_source_name,
                )

        state = ConfigContextState()
        try:
            broken_path = f"{self.context_state_path}.broken"
            replace(self.context_state_path, broken_path)
            self.write_config(self.context_state_path, state)
            self.printr.print(
                f"Preserved the broken context state as '{broken_path}' and started over with defaults.",
                color=LogType.WARNING,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )
        except OSError as e:
            self.printr.print(
                f"Could not quarantine the broken context state '{self.context_state_path}':\n{str(e)}",
                color=LogType.ERROR,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )
        return state

    def save_context_state(self) -> bool:
        return self.write_config(self.context_state_path, self.context_state)

    def is_template_config_deleted(self, config_name: str) -> bool:
        return config_name in self.context_state.deleted_template_configs

    def mark_template_config_deleted(self, config_name: str, save: bool = True):
        if config_name not in self.context_state.deleted_template_configs:
            self.context_state.deleted_template_configs.append(config_name)
            if save:
                self.save_context_state()

    def unmark_template_config_deleted(self, config_name: str):
        """Clear the deletion tombstone (and stale wingman tombstones) of a template config."""
        changed = False
        if config_name in self.context_state.deleted_template_configs:
            self.context_state.deleted_template_configs.remove(config_name)
            changed = True
        if config_name in self.context_state.deleted_template_wingmen:
            del self.context_state.deleted_template_wingmen[config_name]
            changed = True
        if changed:
            self.save_context_state()

    def is_template_wingman_deleted(self, config_name: str, wingman_name: str) -> bool:
        return wingman_name in self.context_state.deleted_template_wingmen.get(
            config_name, []
        )

    def mark_template_wingman_deleted(self, config_name: str, wingman_name: str):
        deleted = self.context_state.deleted_template_wingmen.setdefault(
            config_name, []
        )
        if wingman_name not in deleted:
            deleted.append(wingman_name)
            self.save_context_state()

    def unmark_template_wingman_deleted(self, config_name: str, wingman_name: str):
        deleted = self.context_state.deleted_template_wingmen.get(config_name)
        if deleted and wingman_name in deleted:
            deleted.remove(wingman_name)
            if not deleted:
                del self.context_state.deleted_template_wingmen[config_name]
            self.save_context_state()

    def find_default_config(self) -> ConfigDirInfo:
        """Find the default config (as stored in the context state) or a fallback."""
        config_dirs = self.get_config_dirs()

        if not config_dirs:
            # The user deleted everything - restore the shipped templates.
            self.printr.print(
                "No configs found. Restoring shipped configs from templates.",
                color=LogType.WARNING,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
                server_only=True,
            )
            self.context_state.deleted_template_configs = []
            self.context_state.deleted_template_wingmen = {}
            self.save_context_state()
            self.copy_templates()
            config_dirs = self.get_config_dirs()

        if not config_dirs:
            # copy_templates() produced nothing - the installation is broken.
            raise FileNotFoundError(
                f"No Wingman configs found in '{self.config_dir}' and the shipped "
                f"templates could not be restored from '{self.templates_dir}'. "
                "Please reinstall Wingman AI."
            )

        for config_dir in config_dirs:
            if config_dir.is_default:
                return config_dir

        # The stored default doesn't exist (anymore) - fall back and self-heal.
        fallback = config_dirs[0]
        self.printr.print(
            f"Default config '{self.context_state.default_config}' not found. Picking '{fallback.name}' as new default.",
            color=LogType.WARNING,
            source=LogSource.SYSTEM,
            source_name=self.log_source_name,
            server_only=True,
        )
        self.context_state.default_config = fallback.name
        self.save_context_state()
        fallback.is_default = True
        return fallback

    def validate_config_dir_name(self, config_name: str) -> Optional[str]:
        """Returns an error message if the given config directory name is invalid.

        Directory names are identity (state lives in the context state), so
        hidden/prefixed names and path separators must never reach the disk:
        '.'-prefixed directories are invisible to get_config_dirs().
        """
        if not config_name or not config_name.strip():
            return "The config name must not be empty."
        if config_name.startswith(".") or config_name.startswith("_"):
            return "The config name must not start with '.' or '_'."
        if "/" in config_name or "\\" in config_name:
            return "The config name must not contain path separators."
        return None

    def create_config(self, config_name: str, template: Optional[ConfigDirInfo] = None):
        name_error = self.validate_config_dir_name(config_name)
        if name_error:
            self.printr.toast_error(
                f"Unable to create config '{config_name}'. {name_error}"
            )
            raise ValueError(name_error)

        new_dir = get_writable_dir(path.join(self.config_dir, config_name))

        if template:
            for root, _, files in walk(
                path.join(self.templates_dir, CONFIGS_DIR, template.directory)
            ):
                for filename in files:
                    if filename.endswith("template.yaml"):
                        target = path.join(new_dir, filename.replace(".template", ""))
                        shutil.copyfile(path.join(root, filename), target)
                        self._stamp_created_with_version(target)

        # Only an explicit re-creation from its own template clears the deletion
        # tombstone. A config that merely shares a template's name (created empty
        # or from another template) keeps it, so copy_templates() won't inject
        # the template's wingmen into it on the next launch.
        if template and template.name == config_name:
            self.unmark_template_config_deleted(config_name)

        return ConfigDirInfo(
            name=config_name,
            directory=config_name,
            is_default=False,
            is_deleted=False,
        )

    def duplicate_config(self, source_config_dir: ConfigDirInfo, new_name: str) -> ConfigDirInfo:
        name_error = self.validate_config_dir_name(new_name)
        if name_error:
            self.printr.toast_error(
                f"Unable to duplicate '{source_config_dir.name}' as '{new_name}'. {name_error}"
            )
            raise ValueError(name_error)

        source_path = path.join(self.config_dir, source_config_dir.directory)
        if not path.isdir(source_path):
            raise FileNotFoundError(
                f"Source config directory not found: {source_config_dir.directory}"
            )

        dest_path = path.join(self.config_dir, new_name)
        if path.exists(dest_path):
            raise FileExistsError(f"Config '{new_name}' already exists.")

        shutil.copytree(source_path, dest_path)

        # NOTE: a deletion tombstone on new_name is deliberately kept - the
        # duplicate is not the template config, so the template's wingmen must
        # not be topped up into it by copy_templates() on the next launch.

        return ConfigDirInfo(
            name=new_name,
            directory=new_name,
            is_default=False,
            is_deleted=False,
        )

    def get_config_dir_path(self, config_name: Optional[str] = "") -> str:
        return (
            path.join(self.config_dir, config_name) if config_name else self.config_dir
        )

    def copy_templates(self, force: bool = False):
        """Copy templates to the user's config directory.

        Config directories and wingman files that the user deleted (tracked in
        configs/context.yaml) are not recreated unless force is True.

        Note: Skills are NOT copied from templates. Built-in skills are loaded
        directly from the bundled location (_internal/skills/ in release).
        Custom skills go in APPDATA/WingmanAI/custom_skills/ (not versioned).
        """
        for root, dirs, files in walk(self.templates_dir):
            relative_path = path.relpath(root, self.templates_dir)
            path_parts = relative_path.split(path.sep)

            # Skip ALL skills directories - both top-level and within migration folders
            # e.g., "skills/...", "migration/1_8_0/skills/...", etc.
            if "skills" in path_parts:
                continue
            # Read straight from the bundle, never from a copy here: voice
            # recordings (PocketTTS copies them into the custom voices folder,
            # providers/pocket_tts_voices.py) and the pronunciation lists
            # (services/speech_text.py). A copy per Wingman version would only
            # take up space.
            if path_parts[0] in ("pocket_tts", "pronunciation"):
                continue

            # A wingman config template directory, e.g. "configs/Star Citizen"
            config_name: Optional[str] = None
            if len(path_parts) == 2 and path_parts[0] == CONFIGS_DIR:
                config_name = path_parts[1]
                if not force and self.is_template_config_deleted(config_name):
                    self.printr.print(
                        f"Skipping creation of config '{config_name}' because the user deleted it.",
                        color=LogType.INFO,
                        server_only=True,
                        source=LogSource.SYSTEM,
                        source_name=self.log_source_name,
                    )
                    continue

            # Create the same relative path in the target directory
            target_path = get_writable_dir(
                relative_path if relative_path != "." else ""
            )

            for filename in files:
                if filename == ".DS_Store":
                    continue

                if filename.endswith(".yaml"):
                    new_filename = filename.replace(".template", "")
                    new_filepath = path.join(target_path, new_filename)

                    wingman_name = new_filename.removesuffix(".yaml")
                    if (
                        not force
                        and config_name
                        and self.is_template_wingman_deleted(
                            config_name, wingman_name
                        )
                    ):
                        self.printr.print(
                            f"Skipping creation of {new_filepath} because the user deleted it.",
                            color=LogType.INFO,
                            server_only=True,
                            source=LogSource.SYSTEM,
                            source_name=self.log_source_name,
                        )
                        continue

                    # An empty file holds nothing of the user's: a start of an
                    # older Core ended in the middle of the copy.
                    if (
                        force
                        or not path.exists(new_filepath)
                        or path.getsize(new_filepath) == 0
                    ) and self._copy_template(
                        path.join(root, filename),
                        new_filepath,
                        stamp=filename.endswith("template.yaml"),
                    ):
                        self.printr.print(
                            f"Created config {new_filepath} from template.",
                            color=LogType.INFO,
                            server_only=True,
                            source=LogSource.SYSTEM,
                            source_name=self.log_source_name,
                        )
                else:
                    new_filepath = path.join(target_path, filename)
                    if (
                        force or not path.exists(new_filepath)
                    ) and self._copy_template(path.join(root, filename), new_filepath):
                        self.printr.print(
                            f"Created file {new_filepath} from template.",
                            color=LogType.INFO,
                            server_only=True,
                            source=LogSource.SYSTEM,
                            source_name=self.log_source_name,
                        )

    def _copy_template(self, source: str, target: str, stamp: bool = False) -> bool:
        """Copy one template file, whole or not at all.

        The copy gets its real name last. A start that ended in the middle
        used to leave half a file, which every later start took for the
        user's. Now it leaves a .part, which the next start uses up. Returns
        False when somebody else wrote `target` in the meantime: that stays.
        """
        before = self._size_or_none(target)
        unfinished = f"{target}.part"
        shutil.copyfile(source, unfinished)
        if stamp:
            self._stamp_created_with_version(unfinished)
        if self._size_or_none(target) != before:
            remove(unfinished)
            return False
        move_into_place(unfinished, target)
        return True

    @staticmethod
    def _size_or_none(file_path: str) -> Optional[int]:
        try:
            return path.getsize(file_path)
        except OSError:
            return None

    def get_config_dirs(self) -> list[ConfigDirInfo]:
        """Gets all config dirs."""
        return self.__get_dirs_info(
            self.config_dir, default_name=self.context_state.default_config
        )

    def get_config_template_dirs(self) -> list[ConfigDirInfo]:
        """Gets all config template dirs."""
        return self.__get_dirs_info(path.join(self.templates_dir, CONFIGS_DIR))

    def __get_dirs_info(
        self, configs_path: str, default_name: Optional[str] = None
    ) -> list[ConfigDirInfo]:
        return [
            ConfigDirInfo(
                directory=name,
                name=name,
                is_default=name == default_name,
                is_deleted=False,
            )
            for name in self.__get_dir_names(configs_path)
        ]

    def has_template_config(self, config_name: str) -> bool:
        """Whether a shipped template exists for the given config name."""
        return path.isdir(path.join(self.templates_dir, CONFIGS_DIR, config_name))

    def has_template_wingman(self, config_name: str, wingman_name: str) -> bool:
        """Whether a shipped template exists for the given wingman in the given config."""
        return path.exists(
            path.join(
                self.templates_dir,
                CONFIGS_DIR,
                config_name,
                f"{wingman_name}.template.yaml",
            )
        )

    def __load_image_as_base64(self, file_path: str):
        with open(file_path, "rb") as image_file:
            image_bytes = image_file.read()

        base64_encoded_data = base64.b64encode(image_bytes)
        base64_string = base64_encoded_data.decode("utf-8")
        base64_data_uri = f"data:image/png;base64,{base64_string}"

        return base64_data_uri

    def get_new_wingman_template(self):
        from services.module_manager import ModuleManager

        parsed_config = self.read_default_config()

        # Get discoverable_mcps from servers that are discoverable by default in mcp.yaml
        discoverable_mcps = []
        mcp_config = self.mcp_config
        if mcp_config and mcp_config.servers:
            discoverable_mcps = [
                server.name
                for server in mcp_config.servers
                if server.discoverable_by_default
            ]

        # Get discoverable_skills from skills where discoverable_by_default is True
        discoverable_skills = []
        try:
            all_skills = ModuleManager.read_available_skills()
            for skill in all_skills:
                # Check if skill has discoverable_by_default set to True (default)
                if skill.config.discoverable_by_default is not False and not skill.duplicate_of:
                    discoverable_skills.append(skill.name)
        except Exception as e:
            self.printr.print(
                f"Could not read skills for discoverable_skills: {e}",
                color=LogType.WARNING,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )

        wingman_config = {
            "name": "",
            "description": "",
            "record_bindings": [],
            "disabled": False,
            "commands": [],
            "skills": [],
            "prompts": {"backstory": ""},
            "discoverable_mcps": discoverable_mcps,
            "discoverable_skills": discoverable_skills,
        }
        validated_config = self.merge_configs(parsed_config, wingman_config)
        return NewWingmanTemplate(
            wingman_config=validated_config,
            avatar=self.__load_image_as_base64(
                path.join(self.templates_dir, CONFIGS_DIR, DEFAULT_WINGMAN_AVATAR)
            ),
        )

    @staticmethod
    def _wingman_file_names(config_path: str) -> list[str]:
        """The wingman YAML files of a config folder. Only its top level: a
        backup or copied folder inside it must not add each wingman twice."""
        files = next(walk(config_path), (None, None, []))[2]
        return sorted(
            f for f in files if f.endswith(".yaml") and not f.startswith(".")
        )

    def parse_config(
        self, config_dir: Optional[ConfigDirInfo] = None
    ) -> Tuple[ConfigDirInfo, Config]:
        """Loads and validates a config. If no config_dir is given, the default config is loaded."""
        if not config_dir:
            config_dir = self.find_default_config()

        config_path = path.join(self.config_dir, config_dir.directory)
        default_config = self.read_default_config()

        for filename in self._wingman_file_names(config_path):
            wingman_config = self.read_config(path.join(config_path, filename))
            try:
                merged_config = self.merge_configs(default_config, wingman_config)
            except ConfigValidationError as e:
                # Re-raise with the source YAML file name prepended so the
                # user immediately knows which file to open and fix.
                raise ConfigValidationError(
                    f"Invalid config in '{filename}':\n{e}"
                ) from None
            default_config["wingmen"][filename.replace(".yaml", "")] = merged_config

        try:
            validated_config = Config(**default_config)
        except ValidationError as e:
            raise ConfigValidationError(
                self._format_validation_error(e, default_config)
            ) from None

        return config_dir, validated_config

    def rename_config(self, config_dir: ConfigDirInfo, new_name: str):
        if new_name == config_dir.name:
            self.printr.print(
                f"Skip rename config {config_dir.name} because the name did not change.",
                color=LogType.WARNING,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )
            return None
        name_error = self.validate_config_dir_name(new_name)
        if name_error:
            self.printr.toast_error(
                f"Unable to rename '{config_dir.name}' to '{new_name}'. {name_error}"
            )
            return None

        old_path = path.join(self.config_dir, config_dir.directory)
        new_path = path.join(self.config_dir, new_name)

        if path.exists(new_path):
            self.printr.toast_error(
                f"Unable to rename '{config_dir.name}' to '{new_name}'. The target already exists."
            )
            return None

        shutil.move(old_path, new_path)

        # Prevent the template with the old name from being recreated on next
        # launch. A tombstone on the new name is deliberately kept - the renamed
        # config is not the template config, so the template's wingmen must not
        # be topped up into it by copy_templates().
        state_changed = False
        if self.has_template_config(config_dir.name):
            self.mark_template_config_deleted(config_dir.name, save=False)
            state_changed = True

        if self.context_state.default_config == config_dir.name:
            self.context_state.default_config = new_name
            state_changed = True

        if state_changed:
            self.save_context_state()

        self.printr.print(
            f"Renamed config '{config_dir.name}' to '{new_name}'.",
            color=LogType.INFO,
            server_only=True,
            source=LogSource.SYSTEM,
            source_name=self.log_source_name,
        )
        return ConfigDirInfo(
            name=new_name,
            directory=new_name,
            is_default=self.context_state.default_config == new_name,
            is_deleted=False,
        )

    def delete_config(self, config_dir: ConfigDirInfo):
        config_path = path.join(self.config_dir, config_dir.directory)

        if not path.exists(config_path):
            self.printr.toast_error(
                f"Unable to delete '{config_path}'. The path does not exist."
            )
            return False

        shutil.rmtree(config_path)
        self.printr.print(
            f"Deleted config {config_path}.",
            color=LogType.INFO,
            server_only=True,
            source=LogSource.SYSTEM,
            source_name=self.log_source_name,
        )

        # Prevent the template from being recreated on next launch.
        if self.has_template_config(config_dir.name):
            self.mark_template_config_deleted(config_dir.name)

        if self.context_state.default_config == config_dir.name:
            remaining = self.get_config_dirs()
            if remaining:
                self.set_default_config(remaining[0])
                self.printr.print(
                    f"Deleted config {config_dir.name} was the default. Picked a new default config: {remaining[0].name}.",
                    color=LogType.INFO,
                    server_only=True,
                    source=LogSource.SYSTEM,
                    source_name=self.log_source_name,
                )
            # if nothing remains, find_default_config() will self-heal on next access
        return True

    def set_default_config(self, config_dir: ConfigDirInfo):
        """Sets a config as the new default config (and unsets the old one)."""
        if not path.exists(path.join(self.config_dir, config_dir.directory)):
            self.printr.print(
                f"Unable to set missing config {config_dir.name} as default config.",
                color=LogType.ERROR,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )
            return False

        if self.context_state.default_config == config_dir.name:
            self.printr.print(
                f"Config {config_dir.name} is already the default config.",
                color=LogType.WARNING,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )
            return False

        self.context_state.default_config = config_dir.name
        self.save_context_state()
        config_dir.is_default = True

        self.printr.print(
            f"Set config {config_dir.name} as default config.",
            color=LogType.INFO,
            server_only=True,
            source=LogSource.SYSTEM,
            source_name=self.log_source_name,
        )
        return True

    def get_wingmen_configs(self, config_dir: ConfigDirInfo):
        """Gets all wingmen configs for a given config."""
        config_path = path.join(self.config_dir, config_dir.directory)
        wingmen: list[WingmanConfigFileInfo] = []
        for filename in self._wingman_file_names(config_path):
            base_file_name = filename.removesuffix(".yaml")
            wingman_file = WingmanConfigFileInfo(
                file=filename,
                name=base_file_name,
                is_deleted=False,
                avatar=self.__load_image_as_base64(
                    self.get_wingman_avatar_path(config_dir, base_file_name)
                ),
            )
            wingmen.append(wingman_file)
        return wingmen

    def _validate_wingman_name(self, name: str) -> str:
        """Validate Wingman name using the same constraints as the client.

        Client pattern: ^[a-zA-Z0-9][a-zA-Z0-9 -]*$
        """

        if name is None:
            raise ValueError("Wingman name is required.")

        cleaned = name.strip()
        if not cleaned:
            raise ValueError("Wingman name is required.")

        if not _WINGMAN_NAME_PATTERN.fullmatch(cleaned):
            raise ValueError(
                "Invalid Wingman name. Use letters, numbers, spaces, and '-' only; must start with a letter or number."
            )

        return cleaned

    def _wingman_name_exists_in_config_dir(
        self, config_dir: ConfigDirInfo, name: str
    ) -> bool:
        """Check whether a wingman name already exists in the target context.

        Treats case-insensitive collisions as existing (important on macOS/Windows).
        """

        target_path = path.join(self.config_dir, config_dir.directory)
        wanted = name.casefold()

        return any(
            filename.removesuffix(".yaml").casefold() == wanted
            for filename in self._wingman_file_names(target_path)
        )

    def duplicate_wingman_config(
        self,
        source_config_dir: ConfigDirInfo,
        source_wingman_file: WingmanConfigFileInfo,
        target_config_dir: ConfigDirInfo,
        new_name: str,
    ) -> WingmanConfigFileInfo:
        """Duplicate an existing Wingman configuration into another context.

        Copies all settings from the source Wingman (via merged/validated WingmanConfig),
        but writes them under a new filename and sets the internal 'name' field to match.
        Also copies the avatar PNG if present.
        """

        cleaned_name = self._validate_wingman_name(new_name)

        if self._wingman_name_exists_in_config_dir(target_config_dir, cleaned_name):
            raise FileExistsError(
                f"Wingman '{cleaned_name}' already exists in '{target_config_dir.name}'."
            )

        source_config_path = path.join(
            self.config_dir, source_config_dir.directory, source_wingman_file.file
        )
        if not path.exists(source_config_path):
            raise FileNotFoundError(
                f"Source Wingman config not found: '{source_wingman_file.file}' in '{source_config_dir.name}'."
            )

        source_config_raw = self.read_config(source_config_path)
        if source_config_raw is None:
            raise ValueError("Failed to read source Wingman configuration.")
        if not isinstance(source_config_raw, dict):
            raise ValueError("Invalid Wingman config format; expected a YAML mapping.")

        # Ensure the internal name matches the filename stem.
        source_config_raw["name"] = cleaned_name

        # Clear push-to-talk binding in the duplicate so the user can rebind.
        source_config_raw["record_bindings"] = []
        source_config_raw["is_voice_activation_default"] = False

        target_config_path = path.join(
            self.config_dir, target_config_dir.directory, f"{cleaned_name}.yaml"
        )
        written = self.write_config(target_config_path, source_config_raw)
        if not written:
            raise OSError(
                f"Failed to write duplicated Wingman config to '{target_config_path}'."
            )

        # The user explicitly created a wingman under this name, so clear any tombstone.
        self.unmark_template_wingman_deleted(target_config_dir.name, cleaned_name)

        new_wingman_file = WingmanConfigFileInfo(
            name=cleaned_name,
            file=f"{cleaned_name}.yaml",
            is_deleted=False,
            avatar=source_wingman_file.avatar,
        )

        # Always create the duplicated avatar file from the source avatar (base64 data URI).
        # This avoids relying on a physical source .png being present on disk.
        try:
            target_avatar_path = path.join(
                self.config_dir, target_config_dir.directory, f"{cleaned_name}.png"
            )

            avatar_str = source_wingman_file.avatar
            if not avatar_str:
                # Extremely defensive fallback: write the default avatar.
                default_avatar_path = self.get_wingman_avatar_path(
                    target_config_dir, cleaned_name
                )
                shutil.copyfile(default_avatar_path, target_avatar_path)
            else:
                avatar_b64 = (
                    avatar_str.split("base64,", 1)[1]
                    if "base64," in avatar_str
                    else avatar_str
                )
                image_data = base64.b64decode(avatar_b64)
                with open(target_avatar_path, "wb") as file:
                    file.write(image_data)
        except Exception as e:
            self.printr.print(
                f"Failed to copy duplicated avatar for '{cleaned_name}': {e}",
                color=LogType.WARNING,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )

        # Return the canonical file info as it will appear to the client.
        wingmen = self.get_wingmen_configs(target_config_dir)
        created = next(
            (w for w in wingmen if w.name == cleaned_name), None
        )
        return created if created else new_wingman_file

    def save_last_wingman_message(
        self,
        config_dir: ConfigDirInfo,
        wingman_file: WingmanConfigFileInfo,
        last_message: str,
    ):
        message_file = wingman_file.file.replace(".yaml", ".last-message.txt")
        message_path = path.join(self.config_dir, config_dir.directory, message_file)
        try:
            with open(message_path, "w", encoding="utf-8") as file:
                file.write(last_message)
                return True
        except:
            self.printr.toast_error(
                f"Unable to save last message for Wingman '{wingman_file.name}'."
            )
        return False

    def save_wingman_config(
        self,
        config_dir: ConfigDirInfo,
        wingman_file: WingmanConfigFileInfo,
        wingman_config: WingmanConfig,
    ):
        # write avatar base64 str to file
        if wingman_file.avatar:
            avatar_path = self.get_wingman_avatar_path(
                config_dir=config_dir,
                wingman_file_base_name=wingman_file.name,
                create=True,
            )
            if "base64," in wingman_file.avatar:
                avatar = wingman_file.avatar.split("base64,", 1)[1]
                image_data = base64.b64decode(avatar)
                with open(avatar_path, "wb") as file:
                    file.write(image_data)

        # wingman was renamed
        if wingman_config.name != wingman_file.name:
            old_config_path = path.join(
                self.config_dir, config_dir.directory, wingman_file.file
            )

            # if there is a template for the old name, prevent it from being
            # recreated on next launch
            if self.has_template_wingman(config_dir.name, wingman_file.name):
                self.mark_template_wingman_deleted(config_dir.name, wingman_file.name)
            self.unmark_template_wingman_deleted(config_dir.name, wingman_config.name)

            # move the config
            shutil.move(
                old_config_path,
                path.join(
                    self.config_dir,
                    config_dir.directory,
                    wingman_config.name + ".yaml",
                ),
            )

            # move the avatar
            old_avatar_path = path.join(
                self.config_dir,
                config_dir.directory,
                wingman_file.name + ".png",
            )
            if path.exists(old_avatar_path):
                shutil.move(
                    old_avatar_path,
                    path.join(
                        self.config_dir,
                        config_dir.directory,
                        wingman_config.name + ".png",
                    ),
                )

            wingman_file.name = wingman_config.name
            wingman_file.file = wingman_config.name + ".yaml"

        config_path = path.join(
            self.config_dir,
            config_dir.directory,
            wingman_file.file,
        )
        default_config = self.read_default_config()
        wingman_config_dict = self.convert_to_dict(wingman_config)

        # Strip skills to only keep module, prompt, custom_properties, and discovery_keywords with overridden values
        # Other skill fields come from skill default_config.yaml and shouldn't be saved per wingman
        if "skills" in wingman_config_dict and wingman_config_dict["skills"]:
            stripped_skills = []
            for skill in wingman_config_dict["skills"]:
                has_custom_props = skill.get("custom_properties")
                has_prompt = skill.get("prompt")
                has_discovery_keywords = skill.get("discovery_keywords")

                if has_custom_props or has_prompt or has_discovery_keywords:
                    stripped_skill = {"module": skill.get("module")}

                    # Keep prompt override if present
                    if has_prompt:
                        stripped_skill["prompt"] = has_prompt

                    # Keep discovery_keywords override if present
                    if has_discovery_keywords:
                        stripped_skill["discovery_keywords"] = has_discovery_keywords

                    # Only keep id and value for each custom property
                    # Other fields (name, hint, property_type, etc.) come from skill defaults
                    if has_custom_props:
                        stripped_skill["custom_properties"] = [
                            {"id": prop.get("id"), "value": prop.get("value")}
                            for prop in skill.get("custom_properties", [])
                        ]

                    stripped_skills.append(stripped_skill)
            wingman_config_dict["skills"] = stripped_skills if stripped_skills else None

        # Preserve on-disk entries of skills that are not installed on this
        # system: merge_configs skips them at load time, so a config that was
        # loaded and saved back would silently drop them from the YAML. Skills
        # the user deliberately removed are never affected - only installed
        # skills show up in the UI and can be removed there.
        existing_skills = []
        if path.exists(config_path):
            try:
                existing_skills = (self.read_config(config_path) or {}).get(
                    "skills"
                ) or []
            except Exception:
                existing_skills = []
        if existing_skills:
            saved_modules = {
                skill.get("module")
                for skill in (wingman_config_dict.get("skills") or [])
                if isinstance(skill, dict)
            }
            preserved_skills = [
                entry
                for entry in existing_skills
                if isinstance(entry, dict)
                and entry.get("module")
                and entry["module"] not in saved_modules
                and not self.find_skill_default_config_path(entry["module"])
            ]
            if preserved_skills:
                wingman_config_dict["skills"] = (
                    wingman_config_dict.get("skills") or []
                ) + preserved_skills

        wingman_config_diff = self.deep_diff(default_config, wingman_config_dict)

        written = self.write_config(config_path, wingman_config_diff)
        if written:
            # A config file exists under this name now, so it's not deleted.
            self.unmark_template_wingman_deleted(config_dir.name, wingman_file.name)
        return written

    def save_wingman_commands(
        self,
        config_dir: ConfigDirInfo,
        wingman_file: WingmanConfigFileInfo,
        commands: list,
        command_categories: Optional[list] = None,
    ):
        """Save only the commands section of a wingman config.

        This performs a partial YAML update - it reads the existing YAML file,
        updates only the commands field, and writes it back. This avoids
        serializing the entire wingman config and reduces the risk of data loss.

        Args:
            config_dir: The config directory info
            wingman_file: The wingman file info
            commands: The commands list from wingman.config.commands
            command_categories: wingman.config.command_categories. None leaves
                the categories in the file untouched.
        """
        config_path = path.join(
            self.config_dir,
            config_dir.directory,
            wingman_file.file,
        )

        # Read existing YAML
        existing_yaml = {}
        if path.exists(config_path):
            with open(config_path, "r", encoding="utf-8") as file:
                existing_yaml = yaml.safe_load(file) or {}

        # Convert commands to dict format
        commands_dict = []
        if commands:
            for command in commands:
                command_dict = self.convert_to_dict(command)
                commands_dict.append(command_dict)

        # Get default config to diff against
        default_config = self.read_default_config()
        own_commands = self.__diff_commands(
            default_config.get("commands") or [], commands_dict
        )

        # Only save commands if they differ from defaults
        if own_commands:
            existing_yaml["commands"] = own_commands
        elif "commands" in existing_yaml:
            # Remove commands key if it matches defaults (keep config minimal)
            del existing_yaml["commands"]

        # Commands point at their category by id, so a category a skill made
        # has to be written with them or the command loses it on restart.
        if command_categories is not None:
            if command_categories:
                existing_yaml["command_categories"] = [
                    self.convert_to_dict(category) for category in command_categories
                ]
            elif "command_categories" in existing_yaml:
                del existing_yaml["command_categories"]

        # Write back the YAML with only commands changed
        return self.write_config(config_path, existing_yaml)

    def get_wingman_avatar_path(
        self, config_dir: ConfigDirInfo, wingman_file_base_name: str, create=False
    ):
        avatar_path = path.join(
            self.config_dir, config_dir.directory, f"{wingman_file_base_name}.png"
        )
        default_avatar_path = path.join(
            self.templates_dir, CONFIGS_DIR, DEFAULT_WINGMAN_AVATAR
        )
        return (
            avatar_path if create or path.exists(avatar_path) else default_avatar_path
        )

    def _stamp_created_with_version(self, yaml_path: str) -> None:
        """Stamp a wingman config file with the current Core version."""
        with open(yaml_path, "r", encoding="UTF-8") as f:
            data = yaml.safe_load(f) or {}
        data["created_with_version"] = LOCAL_VERSION
        with open(yaml_path, "w", encoding="UTF-8") as f:
            yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True)

    def restore_wingman_from_template(
        self, config_dir: ConfigDirInfo, wingman_file: WingmanConfigFileInfo
    ) -> None:
        """Overwrite a Wingman config with its shipped template defaults.

        Eligibility is intentionally simple (and matches UI behavior): only specific
        shipped Wingmen within specific shipped contexts are restorable.

        This performs a full replace of the Wingman YAML file.
        """

        template_yaml_path, template_dir_name = self._resolve_wingman_template_yaml(
            config_dir=config_dir, wingman_name=wingman_file.name
        )
        if not template_yaml_path or not template_dir_name:
            raise FileNotFoundError(
                f"No template found for Wingman '{wingman_file.name}' in '{config_dir.name}'."
            )

        target_yaml_path = path.join(
            self.config_dir,
            config_dir.directory,
            f"{wingman_file.name}.yaml",
        )

        # Full replace.
        shutil.copyfile(template_yaml_path, target_yaml_path)

        # Stamp with the current Core version so migrations treat it as fresh.
        self._stamp_created_with_version(target_yaml_path)

        self.printr.print(
            f"Restored Wingman '{wingman_file.name}' in '{config_dir.name}' from template.",
            color=LogType.INFO,
            server_only=True,
            source=LogSource.SYSTEM,
            source_name=self.log_source_name,
        )

        # Restore avatar if a template avatar exists, else delete the custom avatar
        # so the UI falls back to the default wingman avatar.
        template_avatar_path = path.join(
            self.templates_dir,
            CONFIGS_DIR,
            template_dir_name,
            f"{wingman_file.name}.png",
        )
        target_avatar_path = path.join(
            self.config_dir,
            config_dir.directory,
            f"{wingman_file.name}.png",
        )
        try:
            if path.exists(template_avatar_path):
                shutil.copyfile(template_avatar_path, target_avatar_path)
            elif path.exists(target_avatar_path):
                remove(target_avatar_path)
        except (OSError, PermissionError) as e:
            self.printr.print(
                f"Failed to restore avatar for '{wingman_file.name}': {e}",
                color=LogType.WARNING,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )

    def can_restore_wingman_from_template(
        self, config_dir: ConfigDirInfo, wingman_file: WingmanConfigFileInfo
    ) -> bool:
        """Return True if a shipped template exists for this Wingman in this context."""

        template_yaml_path, _ = self._resolve_wingman_template_yaml(
            config_dir=config_dir, wingman_name=wingman_file.name
        )
        return bool(template_yaml_path)

    def _resolve_wingman_template_yaml(
        self, config_dir: ConfigDirInfo, wingman_name: str
    ) -> Tuple[Optional[str], Optional[str]]:
        """Resolve the shipped template YAML path for a Wingman."""

        template_yaml_path = path.join(
            self.templates_dir,
            CONFIGS_DIR,
            config_dir.name,
            f"{wingman_name}.template.yaml",
        )
        if path.exists(template_yaml_path):
            return (template_yaml_path, config_dir.name)
        return (None, None)

    def delete_wingman_config(
        self, config_dir: ConfigDirInfo, wingman_file: WingmanConfigFileInfo
    ):
        config_path = path.join(
            self.config_dir, config_dir.directory, wingman_file.file
        )
        avatar_path = path.join(
            self.config_dir, config_dir.directory, f"{wingman_file.name}.png"
        )

        try:
            if path.exists(avatar_path):
                remove(avatar_path)

            # Already gone (deleted twice, or by hand) counts as deleted.
            if path.exists(config_path):
                remove(config_path)

            # Prevent the template with this name from being recreated on next launch.
            if self.has_template_wingman(config_dir.name, wingman_file.name):
                self.mark_template_wingman_deleted(config_dir.name, wingman_file.name)

            self.printr.print(
                f"Deleted config {config_path}.",
                color=LogType.INFO,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )
            wingman_file.is_deleted = True
            return True
        except FileNotFoundError:
            self.printr.toast_error(
                f"Unable to delete {config_path}. The file does not exist."
            )
        except PermissionError:
            self.printr.toast_error(
                f"You do not have permissions to delete file {config_path}."
            )
        except OSError as e:
            self.printr.toast_error(
                f"Error when trying to delete file {config_path}: {e.strerror}"
            )
        return False

    def read_default_config(self):
        """The defaults every wingman inherits from, already repaired.

        Sanitising here rather than at each caller is what makes it reliable:
        `parse_config` hands this very dict to `Config(**default_config)`, so a
        copy fixed somewhere downstream does not help. That is exactly what
        happened on 2026-09-11 — the per-wingman merge logged a repair, and
        startup still failed on the untouched original.
        """
        config = self.read_config(self.default_config_path)
        if not isinstance(config, dict):
            # Cut off or broken. Core used to end here, on every start, before
            # the migration that writes the file again. The file stays as it is.
            self.printr.print(
                f"'{self.default_config_path}' cannot be read. Using the shipped defaults.",
                color=LogType.ERROR,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )
            config = self.read_template_config(DEFAULT_CONFIG_FILE)
        self._backfill_defaults(config)
        config["wingmen"] = {}
        for change in sanitize(NestedConfig, config):
            self.printr.print(
                f"defaults: {change}",
                color=LogType.WARNING,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )
        return config

    def _backfill_defaults(self, config: dict) -> None:
        """Fill what defaults.yaml lacks from the shipped template, in place.

        The migration chain does the same at its end (backfill_from_template),
        but it only runs when the version changes. A defaults.yaml that is
        already on the current version and predates a new required field
        (wingman_pro.azure in 3.2.6) would otherwise fail validation, and with
        it every Wingman, which inherits from it. User values always win; the
        filled file is written back so this happens once. Wingman files need
        no step of their own: what they leave out comes from these defaults.
        """
        if not isinstance(config, dict):
            return
        template = self.read_template_config(DEFAULT_CONFIG_FILE)
        missing = missing_paths(template, config)
        if not missing:
            return
        merged = deep_merge_configs(template, config)
        config.clear()
        config.update(merged)
        for dotted in missing:
            self.printr.print(
                f"defaults: added missing '{dotted}' from the template",
                color=LogType.WARNING,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )
        try:
            self.write_config(self.default_config_path, config)
        except Exception as e:
            self.printr.print(
                f"Could not write the repaired defaults: {e}",
                color=LogType.WARNING,
                server_only=True,
            )

    def read_config(self, file_path: str):
        """Loads a config file (without validating it)"""
        with open(file_path, "r", encoding="UTF-8") as stream:
            try:
                parsed = yaml.safe_load(stream)
                return parsed
            except yaml.YAMLError as e:
                # Migration legacy: older versions accidentally wrote Python object tags
                # (e.g. !!python/object:api.interface.ElevenlabsVoiceConfig). These are
                # not supported by safe_load and should never be present in user configs.
                # We defensively strip them and retry as plain YAML.
                error_str = str(e)
                if "tag:yaml.org,2002:python/object:" in error_str:
                    try:
                        stream.seek(0)
                        raw = stream.read()
                        sanitized = re.sub(
                            r"(^|\s)(!!python/object:[^\s]+)",
                            r"\1",
                            raw,
                            flags=re.MULTILINE,
                        )
                        sanitized = re.sub(
                            r"(^|\s)(!python/object:[^\s]+)",
                            r"\1",
                            sanitized,
                            flags=re.MULTILINE,
                        )
                        parsed = yaml.safe_load(sanitized)
                        self.printr.print(
                            f"Sanitized legacy python/object YAML tags in '{file_path}'.",
                            color=LogType.WARNING,
                            server_only=True,
                            source=LogSource.SYSTEM,
                            source_name=self.log_source_name,
                        )
                        return parsed
                    except Exception:
                        # Fall through to the normal error toast below
                        pass

                self.printr.toast_error(
                    f"Could not read config '{file_path}':\n{error_str}"
                )
        return None

    def __make_yaml_safe(self, value):
        """Convert nested config structures into YAML-safe primitives.

        PyYAML's default dumper may emit !!python/object tags when encountering
        arbitrary Python objects (e.g. Pydantic models nested inside dicts).
        This ensures we only write plain YAML that safe_load can read.
        """

        if value is None:
            return None

        if isinstance(value, Enum):
            return value.value

        if isinstance(value, (str, int, float, bool)):
            return value

        if isinstance(value, Path):
            return str(value)

        if is_dataclass(value):
            return self.__make_yaml_safe(asdict(value))

        # Pydantic v2 models (and other objects exposing model_dump)
        model_dump = getattr(value, "model_dump", None)
        if callable(model_dump):
            return self.__make_yaml_safe(model_dump(exclude_none=True))

        if isinstance(value, dict):
            return {
                self.__make_yaml_safe(k): self.__make_yaml_safe(v)
                for k, v in value.items()
            }

        if isinstance(value, (list, tuple, set)):
            return [self.__make_yaml_safe(v) for v in value]

        # Last resort: stringify unknown objects (should be rare in configs)
        return str(value)

    def write_config(self, file_path: str, content) -> bool:
        """Write a config file, whole or not at all: whoever reads it, a second
        Core or the next start, never finds half of it."""
        ensure_dir(path.dirname(file_path))
        raw = (
            content
            if isinstance(content, dict)
            else content.model_dump(exclude_none=True)
        )
        try:
            text = yaml.safe_dump(
                self.__make_yaml_safe(raw), sort_keys=False, allow_unicode=True
            )
        except yaml.YAMLError as e:
            self.printr.toast_error(f"Could not write config '{file_path}')!\n{str(e)}")
            return False

        # A user's link to a file elsewhere stays a link.
        target = path.realpath(file_path)
        unfinished = f"{target}.part"
        with _WRITE_LOCK:
            with open(unfinished, "w", encoding="UTF-8") as stream:
                stream.write(text)
            move_into_place(unfinished, target)
        return True

    def __get_dir_names(self, configs_path: str) -> list[str]:
        """List config directory names, sorted for deterministic order.

        Dot-directories are skipped (hidden/legacy leftovers). A missing
        configs_path yields an empty list instead of an error.
        """
        return sorted(
            (
                name
                for name in next(walk(configs_path), (None, [], None))[1]
                if not name.startswith(".")
            ),
            key=str.casefold,
        )

    def get_config_dir(self, config_name: str) -> Optional[ConfigDirInfo]:
        """Gets a config dir by name."""
        for config in self.get_config_dirs():
            if config.name == config_name:
                return config
        return None

    # Settings config:

    def create_settings_config(self):
        """Make sure settings.yaml exists, with the shipped defaults in it.

        copy_templates() normally does this; this is the net for the case where
        it could not. It writes the template rather than an empty file: an
        empty settings.yaml has no value for any required field and used to
        end the process on the next line.
        """
        if not path.exists(self.settings_config_path):
            try:
                template_file = path.join(
                    self.templates_dir, CONFIGS_DIR, SETTINGS_CONFIG_FILE
                )
                if path.exists(template_file):
                    shutil.copyfile(template_file, self.settings_config_path)
                else:
                    with open(self.settings_config_path, "w", encoding="UTF-8"):
                        pass
                return True
            except OSError as e:
                self.printr.toast_error(
                    f"Could not create ({SETTINGS_CONFIG_FILE})\n{str(e)}"
                )
        return False

    def read_template_config(self, filename: str) -> dict:
        """The shipped template for one of the top-level config files."""
        template_file = path.join(self.templates_dir, CONFIGS_DIR, filename)
        if not path.exists(template_file):
            return {}
        parsed = self.read_config(template_file)
        return parsed if isinstance(parsed, dict) else {}

    def load_settings_config(self):
        """Load and validate Settings config, repairing what is missing.

        The file on disk can be older than the models. ConfigManager runs
        before the migration that would update it, and a migration that broke
        off halfway leaves the previous version's file in the new version's
        folder - that is how a 3.2.1 settings.yaml ended up in a 3_2_2 install,
        without the `stt` block 3.2.2 requires. Keys the file does not have are
        filled from the shipped template, the user's values always win, and the
        repaired file is written back.

        Nothing here may raise. It runs in ConfigManager's constructor, so an
        exception ends Core on line one of main.py - before the migration that
        would have fixed the file, which is why every following start hit the
        same wall.
        """
        parsed = self.read_config(self.settings_config_path)
        if not isinstance(parsed, dict):
            parsed = {}

        # Same net as the wingman configs: `stt.provider` can still hold a
        # value carried over from an old settings.yaml.
        for change in sanitize(SettingsConfig, parsed):
            self.printr.print(
                f"settings: {change}",
                color=LogType.WARNING,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )

        try:
            validated = SettingsConfig(**parsed)
        except ValidationError as error:
            file_error = error
        else:
            return self._apply_backend_override(validated)

        template = self.read_template_config(SETTINGS_CONFIG_FILE)
        try:
            validated = SettingsConfig(**deep_merge_configs(template, parsed))
        except ValidationError:
            # Values, not missing keys: nobody can guess what the user meant.
            # Their file stays on disk untouched and Core comes up on the
            # shipped defaults, so Settings is there to correct it in.
            self.printr.toast_error(
                f"Invalid config '{self.settings_config_path}':\n{str(file_error)}"
            )
            return self._apply_backend_override(SettingsConfig(**template))

        self.write_config(self.settings_config_path, validated)
        self.printr.print(
            f"'{self.settings_config_path}' was missing settings that "
            f"{LOCAL_VERSION} needs; they were added from the defaults and "
            "your own values were kept.",
            color=LogType.WARNING,
            server_only=True,
            source=LogSource.SYSTEM,
            source_name=self.log_source_name,
        )
        return self._apply_backend_override(validated)

    def _apply_backend_override(self, settings: SettingsConfig) -> SettingsConfig:
        """Lets `WINGMAN_BACKEND_URL` point Core at a different backend.

        Editing `settings.yaml` by hand to test against a local backend is easy
        to do and easy to forget, and a forgotten one means the next real run
        talks to localhost and fails with nothing obvious to look at. An
        environment variable is scoped to the shell that set it, and Core says
        out loud which backend it uses.

        The value is not written back to the file: the override lasts exactly as
        long as the variable does.
        """
        override = os.environ.get("WINGMAN_BACKEND_URL", "").strip()
        if not override:
            return settings

        settings.wingman_pro.base_url = override.rstrip("/")
        self.printr.print(
            f"WINGMAN_BACKEND_URL is set: talking to {settings.wingman_pro.base_url} "
            f"instead of the live backend",
            color=LogType.WARNING,
            server_only=True,
            source=LogSource.SYSTEM,
            source_name=self.log_source_name,
        )
        return settings

    def load_defaults_config(self, silent_on_error: bool = False):
        """Load and validate Defaults config"""
        # `read_default_config` has already repaired unknown enum values.
        parsed = self.read_default_config()
        if parsed:
            try:
                validated = NestedConfig(**parsed)
                return validated
            except ValidationError as e:
                if not silent_on_error:
                    self.printr.toast_error(
                        f"Invalid default config '{self.default_config_path}':\n{str(e)}"
                    )
        return None

    def load_wingman_config(
        self, config_dir: ConfigDirInfo, wingman_file: WingmanConfigFileInfo
    ):
        """Load and validate Wingman config"""
        full_path = path.join(self.config_dir, config_dir.directory, wingman_file.file)
        default_config = self.read_default_config()
        wingman_config_parsed = self.read_config(full_path)
        merged_config = self.merge_configs(default_config, wingman_config_parsed)
        return merged_config

    def save_settings_config(self):
        """Write Settings config to file"""
        return self.write_config(self.settings_config_path, self.settings_config)

    def save_defaults_config(self):
        """Write Defaults config to file"""
        return self.write_config(self.default_config_path, self.default_config)

    def perform_hardware_scan(self, system_manager):
        """Scans for hardware changes and updates settings accordingly."""
        if self.settings_config.hardware_scan_performed:
            return

        self.printr.print(
            "Performing initial hardware scan...",
            color=LogType.STARTUP,
            server_only=True,
            source=LogSource.SYSTEM,
            source_name=self.log_source_name,
        )

        changes = False
        if system_manager.is_cuda_available():
            self.settings_config.stt.parakeet.execution_provider = "cuda"
            self.printr.print(
                f"- GPU detected: {system_manager.get_gpu_name()}",
                color=LogType.STARTUP,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )
            self.printr.print(
                "- Auto-configured Parakeet to use CUDA",
                color=LogType.STARTUP,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )
            changes = True
        else:
            self.settings_config.stt.parakeet.execution_provider = "cpu"
            self.printr.print(
                "- No NVIDIA GPU detected, STT providers will use CPU",
                color=LogType.STARTUP,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )

        self.settings_config.hardware_scan_performed = True
        self.save_settings_config()

        if changes:
            self.printr.print(
                "Hardware scan complete. Settings updated.",
                color=LogType.STARTUP,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )

    def load_mcp_config(self, silent_on_error: bool = False) -> Optional[McpConfig]:
        """Load and validate MCP config from mcp.yaml"""
        if not path.exists(self.mcp_config_path):
            if not silent_on_error:
                self.printr.print(
                    f"MCP config not found at {self.mcp_config_path}",
                    color=LogType.WARNING,
                    server_only=True,
                )
            return McpConfig(servers=[])

        parsed = self.read_config(self.mcp_config_path)
        if parsed:
            try:
                validated = McpConfig(**parsed)
                return validated
            except ValidationError as e:
                if not silent_on_error:
                    self.printr.toast_error(
                        f"Invalid MCP config '{self.mcp_config_path}':\n{str(e)}"
                    )
        return McpConfig(servers=[])

    def save_mcp_config(self):
        """Write MCP config to file"""
        return self.write_config(self.mcp_config_path, self.mcp_config)

    def read_mcp_config(self) -> dict:
        """Read raw MCP config as dict (for migration)"""
        if path.exists(self.mcp_config_path):
            return self.read_config(self.mcp_config_path) or {}
        return {}

    # Config merging:

    def convert_to_dict(self, obj):
        if isinstance(obj, BaseModel):
            # Use exclude_unset=False to preserve runtime-set fields like discoverable_skills.
            # Without this, fields not in the original YAML get dropped during save,
            # causing them to revert to defaults on reload.
            json_obj = obj.model_dump_json(exclude_none=True, exclude_unset=False)
            return json.loads(json_obj)
        elif isinstance(obj, dict):
            return {k: self.convert_to_dict(v) for k, v in obj.items()}
        elif isinstance(obj, list):
            return [self.convert_to_dict(i) for i in obj]
        return obj

    def deep_diff(self, default_config, wingman_config):
        """
        Recursively compare two dictionaries and return an object that only contains the changes defined in the wingman_config.
        """
        diff = {}

        for key in wingman_config:
            if key == "id":
                diff[key] = wingman_config[key]
                continue

            wingman_value = wingman_config[key]
            default_value = default_config.get(key, None)

            if key == "commands" and isinstance(wingman_value, list):
                own_commands = self.__diff_commands(default_value or [], wingman_value)
                if own_commands:
                    diff[key] = own_commands
            elif default_value is None:
                # If the key is not in the default config, it's a new addition.
                diff[key] = wingman_value
            elif isinstance(wingman_value, dict) and isinstance(default_value, dict):
                # If the key exists in both configurations and both values are dictionaries, recurse.
                nested_diff = self.deep_diff(default_value, wingman_value)
                if nested_diff:
                    diff[key] = nested_diff
            elif isinstance(wingman_value, list) and isinstance(default_value, list):
                # If the values are lists, compare each element.
                list_diff = self.__diff_lists(default_value, wingman_value)
                if list_diff:
                    diff[key] = list_diff
            elif wingman_value != default_value:
                # If the values are different, record the difference.
                diff[key] = wingman_value

        return diff

    @staticmethod
    def __diff_commands(default_commands: list, wingman_commands: list) -> list:
        """The Wingman's own commands, and of those it shares with the defaults
        the fields it changed, each with its whole value. The counterpart of
        __merge_command_lists."""
        defaults = {cmd["name"]: cmd for cmd in default_commands if "name" in cmd}
        own = []
        for cmd in wingman_commands:
            if "name" not in cmd:
                continue
            default = defaults.get(cmd["name"])
            if default is None:
                own.append(cmd)
                continue
            locked = LOCKED_FIELDS if default.get("is_system_command") else ()
            changed = {}
            for key, value in cmd.items():
                # A field the defaults leave out has the value of the model.
                field = CommandConfig.model_fields.get(key)
                if key not in locked and value != default.get(key, field.default if field else None):
                    changed[key] = value
            if changed:
                own.append({"name": cmd["name"], **changed})
        return own

    def __diff_lists(self, default_list, wingman_list):
        """
        Compare two lists and return the differences.
        """
        if all(isinstance(item, dict) for item in default_list + wingman_list):
            # If both lists contain dictionaries, use identifiers to compare
            identifier = None
            for id_key in ["id", "module", "name"]:
                if any(id_key in item for item in default_list + wingman_list):
                    identifier = id_key
                    break
            if identifier:
                default_dict = {
                    item[identifier]: item
                    for item in default_list
                    if identifier in item
                }
                wingman_dict = {
                    item[identifier]: item
                    for item in wingman_list
                    if identifier in item
                }
                diff = []
                for item_key in wingman_dict:
                    if item_key in default_dict:
                        nested_diff = self.deep_diff(
                            default_dict[item_key], wingman_dict[item_key]
                        )
                        if nested_diff:
                            # Always preserve the identifier key so the item
                            # can be matched back during merge on load.
                            nested_diff[identifier] = item_key
                            diff.append(nested_diff)
                    else:
                        diff.append(wingman_dict[item_key])
                return diff
            else:
                # If the dictionaries don't have an identifier key, take the wingman list as diff
                return wingman_list
        else:
            # If the lists are basic types or not dictionaries, sort and compare
            default_list_sorted = sorted(default_list)
            wingman_list_sorted = sorted(wingman_list)
            diff = []
            len_default = len(default_list_sorted)

            for i, wingman_value in enumerate(wingman_list_sorted):
                if i < len_default:
                    default_value = default_list_sorted[i]
                    if isinstance(wingman_value, dict) and isinstance(
                        default_value, dict
                    ):
                        nested_diff = self.deep_diff(default_value, wingman_value)
                        if nested_diff:
                            diff.append(nested_diff)
                    elif wingman_value != default_value:
                        diff.append(wingman_value)
                else:
                    diff.append(wingman_value)

            return diff

    def __deep_merge(self, source: dict, updates: dict) -> dict:
        """
        Deep merge two dictionaries.
        """
        if updates is None:
            return source

        for key, val in updates.items():
            if (
                isinstance(val, dict)
                and key in source
                and isinstance(source[key], dict)
            ):
                source[key] = self.__deep_merge(source[key], val)
            elif (
                isinstance(val, list)
                and key in source
                and isinstance(source[key], list)
            ):
                source[key] = self.__merge_list(source[key], val)
            else:
                source[key] = val
        return source

    def __merge_list(self, source: list, updates: list) -> list:
        """
        Merges two lists of dictionaries based on a unique identifier key if available.
        For generic lists without identifiable keys, the override list replaces the base list.
        """
        # Check if items in both lists are dictionaries with an "id" key
        if all(isinstance(item, dict) and "id" in item for item in source + updates):
            base_dict = {item["id"]: item for item in source}
            for item in updates:
                item_id = item["id"]
                if item_id in base_dict:
                    base_dict[item_id] = self.__deep_merge(base_dict[item_id], item)
                else:
                    base_dict[item_id] = item
            return list(base_dict.values())
        else:
            # Generic list replacement: assume override list replaces base list
            return updates

    def __merge_command_lists(self, default_commands, wingman_commands):
        """The default commands with what the Wingman changed in them, then its own.

        A file holds only the changed fields of a default command, so the rest
        comes from the defaults. Up to 3.3.5 such an entry replaced the whole
        command: after any save "Forget everything!" had no phrases left. Files
        from then are right again here, also those saved several times since.
        """
        if wingman_commands is None:
            return default_commands

        defaults = {cmd["name"]: cmd for cmd in default_commands}
        merged_commands = dict(defaults)
        for cmd in wingman_commands:
            if "name" not in cmd:
                # Skip malformed command entries (e.g. from older diff format)
                continue
            default = defaults.get(cmd["name"], {})
            merged = {**default, **cmd}
            if default.get("is_system_command"):
                # Nobody can edit these in the client. Phrases somebody added
                # while the shipped ones were gone stay next to them.
                merged.update({key: default[key] for key in LOCKED_FIELDS if key in default})
                phrases = (default.get("instant_activation") or []) + (cmd.get("instant_activation") or [])
                merged["instant_activation"] = list(dict.fromkeys(phrases))
            merged_commands[cmd["name"]] = merged
        # Convert merged commands back to a list since that's the expected format
        return list(merged_commands.values())

    @staticmethod
    def _skill_dir_from_module(skill_module: str) -> str:
        """Extract the skill directory name from a module path.

        e.g. 'skills.vision_ai.main' -> 'vision_ai'
        """
        return skill_module.replace(".main", "").replace(".", "/").split("/")[-1]

    def find_skill_default_config_path(self, skill_module: str) -> Optional[str]:
        """Locate a skill's default_config.yaml, or None if the skill is not installed.

        Searched in order:
        1. Bundled skills directory (set by main.py)
        2. Custom skills directory (non-versioned)
        3. Legacy: versioned APPDATA skills directory
        """
        from services.module_manager import get_bundled_skills_dir

        skill_dir = self._skill_dir_from_module(skill_module)

        search_dirs = []
        bundled_dir = get_bundled_skills_dir()
        if bundled_dir:
            search_dirs.append(bundled_dir)
        search_dirs.append(get_custom_skills_dir())
        search_dirs.append(self.skills_dir)

        for base_dir in search_dirs:
            candidate = path.join(base_dir, skill_dir, DEFAULT_SKILLS_CONFIG)
            if path.exists(candidate):
                return candidate
        return None

    def _drop_orphaned_skill_properties(
        self, skill_dir: str, skill_manifest: dict, wingman_skill: dict
    ) -> dict:
        """Drop stored skill properties the installed skill no longer defines.

        A saved Wingman stores only `{id, value}` per custom property; `name`,
        `property_type` and the rest come from the skill's default_config.yaml.
        When a skill update removes a property, the stored entry has nothing
        left to complete it, so the merged Wingman fails validation - and
        because parse_config re-raises, ONE stale key stops Core from starting
        at all. The manifest owns the shape: a value with no property behind it
        is dropped here (the YAML on disk keeps it untouched).

        An entry that carries the full property itself is kept, so a skill that
        ships its metadata in the Wingman config still works.
        """
        stored = wingman_skill.get("custom_properties")
        if not stored:
            return wingman_skill

        known_ids = {
            prop["id"]
            for prop in (skill_manifest or {}).get("custom_properties") or []
            if isinstance(prop, dict) and "id" in prop
        }

        kept = []
        dropped = []
        for prop in stored:
            if not isinstance(prop, dict) or prop.get("id") in known_ids:
                kept.append(prop)
                continue
            try:
                CustomProperty(**prop)
            except ValidationError:
                dropped.append(prop.get("id"))
                continue
            kept.append(prop)

        if not dropped:
            return wingman_skill

        self.printr.print(
            f"Skill '{skill_dir}': dropped setting(s) {dropped} - the installed "
            "version of the skill does not have them (any more). The values stay "
            "in the Wingman file and are used again if the skill brings the "
            "setting back.",
            color=LogType.WARNING,
            server_only=True,
            source=LogSource.SYSTEM,
            source_name=self.log_source_name,
        )
        wingman_skill = dict(wingman_skill)
        wingman_skill["custom_properties"] = kept
        return wingman_skill

    def merge_configs(self, default: Config, wingman):
        """Merge general settings with a specific wingman's overrides, including commands."""
        # Start with a copy of the wingman's specific config to keep it intact.
        merged = wingman.copy()

        for key in [
            "prompts",
            "features",
            "sound",
            "openai",
            "mistral",
            "groq",
            "cerebras",
            "google",
            "openrouter",
            "local_llm",
            "edge_tts",
            "elevenlabs",
            "hume",
            "inworld",
            "xvasynth",
            "pocket_tts",
            "wingman_pro",
            "perplexity",
            "xai",
            "openai_compatible_tts",
            "hud",
        ]:
            if key in default:
                # Use copy.deepcopy to ensure a full deep copy is made and original is untouched.
                merged[key] = self.__deep_merge(
                    copy.deepcopy(default[key]), wingman.get(key, {})
                )

        # Commands
        if "commands" in default and "commands" in wingman:
            merged["commands"] = self.__merge_command_lists(
                default["commands"], wingman["commands"]
            )
        elif "commands" in default:
            # If the wingman config does not have commands, use the general ones
            merged["commands"] = default["commands"]

        # Skills
        if "skills" in wingman:
            merged_skills = []
            for skill_config_wingman in wingman["skills"]:
                skill_dir = self._skill_dir_from_module(
                    skill_config_wingman["module"]
                )
                skill_default_config_path = self.find_skill_default_config_path(
                    skill_config_wingman["module"]
                )

                if skill_default_config_path:
                    skill_config = drop_unreleased_features(
                        drop_other_platform_properties(self.read_config(skill_default_config_path))
                    )
                    skill_config_wingman = self._drop_orphaned_skill_properties(
                        skill_dir, skill_config, skill_config_wingman
                    )
                    skill_config = self.__deep_merge(skill_config, skill_config_wingman)
                else:
                    # Custom skill without default_config.yaml - the wingman
                    # config alone is only usable if it carries the full skill
                    # metadata itself (legacy configs did). Otherwise the skill
                    # is not installed on this system: skip it so the wingman
                    # still loads. The entry stays untouched in the YAML on
                    # disk and comes back once the skill is (re)installed.
                    try:
                        SkillConfig(**skill_config_wingman)
                    except ValidationError:
                        self.printr.print(
                            f"Custom skill '{skill_dir}' is not installed - skipping it. "
                            f"Reinstall the skill to '{get_custom_skills_dir()}' to get it back.",
                            color=LogType.WARNING,
                            server_only=True,
                            source=LogSource.SYSTEM,
                            source_name=self.log_source_name,
                        )
                        continue
                    skill_config = skill_config_wingman
                    self.printr.print(
                        f"Custom skill '{skill_dir}' has no default_config.yaml, using wingman configuration only.",
                        color=LogType.WARNING,
                        server_only=True,
                        source=LogSource.SYSTEM,
                        source_name=self.log_source_name,
                    )

                merged_skills.append(skill_config)

            merged["skills"] = merged_skills
        elif "skills" in default:
            merged["skills"] = default["skills"]

        # discoverable_mcps - inherit from default if not overridden in wingman config
        if "discoverable_mcps" not in wingman and "discoverable_mcps" in default:
            merged["discoverable_mcps"] = default["discoverable_mcps"]

        # A provider or model the config names may not exist any more — Azure is
        # the current example, but the same happens whenever a vendor retires a
        # model. Pydantic would refuse the whole wingman over one stale word, so
        # unknown enum values are swapped for known ones first, preferring what
        # the default config has at the same place.
        for change in sanitize(WingmanConfig, merged, default):
            self.printr.print(
                f"{merged.get('name', 'wingman')}: {change}",
                color=LogType.WARNING,
                server_only=True,
                source=LogSource.SYSTEM,
                source_name=self.log_source_name,
            )

        try:
            return WingmanConfig(**merged)
        except ValidationError as e:
            wingman_name = merged.get("name", "")
            raise ConfigValidationError(
                self._format_validation_error(e, merged, wingman_name=wingman_name)
            ) from None
