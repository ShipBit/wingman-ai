"""The user's own key bindings for the PoE2 Wingmen's comfort commands
(docs/poe2.md, Key bindings import).

Opt-in, on the user's explicit call only: read the game's preferences file
`poe2_production_Config.ini` once (never written, nothing else of the game
folder is opened) and rewrite the hotkeys of the commands that open a panel
in the Wingmen Wingman ships for the game (Trader and Guide in the "Path of
Exile 2" config). Wingmen the user made are never touched. Until then Core
only checks whether the file exists.

The file stores Windows virtual-key codes with a modifier flag on every
platform: `85 2` is Ctrl+U (1 Shift, 2 Ctrl, 4 Alt), `0` is unbound.
"""

from __future__ import annotations

import configparser
import os
import platform
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from api.enums import Poe2InputMode
from api.interface import (
    CommandActionConfig,
    CommandConfig,
    CommandKeyboardConfig,
    Poe2KeyBinding,
    Poe2KeyBindings,
)
from services.poe2.client_log import _steam_roots

if TYPE_CHECKING:
    from services.config_service import ConfigService

CONFIG_NAME = "Path of Exile 2"
FILE_NAME = "poe2_production_Config.ini"
STEAM_APP_ID = "2694490"
MAX_BYTES = 1024 * 1024

COMMANDS: list[tuple[str, str]] = [
    ("OpenMap", "open_map"),
    ("OpenCharacter", "open_character_panel"),
    ("OpenInventory", "open_inventory_panel"),
    ("OpenPassiveTree", "open_passive_skills_panel"),
    ("OpenSkills", "open_skill_panel"),
    ("OpenAtlasPassives", "open_atlas_passives_screen"),
    ("OpenWorld", "open_world_panel"),
    ("OpenChallenges", "open_challenges_panel"),
    ("OpenSocial", "open_social_panel"),
    ("OpenLadder", "open_ladder_panel"),
    ("TakeScreenshot", "take_screenshot"),
    ("OpenShop", "open_microtransaction_panel"),
    ("OpenCosmetics", "open_cosmetics_inventory"),
    ("OpenPortal", "use_portal_scroll"),
    ("GoToHideout", "chat"),
]
"""Command -> the game's action. GoToHideout opens the chat with that key
(its first key press); the rest of it stays."""
ADDED_WHEN_BOUND = "OpenPortal"

_KEYS = {
    8: "backspace", 9: "tab", 13: "enter", 19: "pause", 20: "caps lock", 27: "esc", 32: "space",
    33: "page up", 34: "page down", 35: "end", 36: "home", 37: "left", 38: "up", 39: "right",
    40: "down", 44: "print screen", 45: "insert", 46: "delete", 106: "num *", 107: "num +",
    109: "num -", 110: "decimal", 111: "num /", 144: "num lock", 145: "scroll lock",
    # Layout-dependent keys, named as on a US layout.
    186: ";", 187: "=", 188: ",", 189: "-", 190: ".", 191: "/", 192: "`", 219: "[", 220: "\\",
    221: "]", 222: "'",
}  # fmt: skip
_MOUSE = {1: "left", 2: "right", 4: "middle", 5: "x1", 6: "x2"}


def key_name(vk: int) -> Optional[str]:
    """A Windows virtual-key code as Wingman's hotkey name."""
    if 48 <= vk <= 57 or 65 <= vk <= 90:
        return chr(vk).lower()
    if 96 <= vk <= 105:
        return f"num {vk - 96}"
    if 112 <= vk <= 135:
        return f"f{vk - 111}"
    return _KEYS.get(vk)


def hotkey(value: str) -> tuple[Optional[str], Optional[str]]:
    """"85 2" -> ("ctrl+u", None); "4" -> (None, "middle"); "0" -> (None, None)."""
    parts = value.split()
    try:
        vk = int(parts[0]) if parts else 0
        flags = int(parts[1]) if len(parts) > 1 else 0
    except ValueError:
        return None, None
    if vk == 0:
        return None, None
    if vk in _MOUSE:
        return None, _MOUSE[vk]
    name = key_name(vk)
    if name is None:
        return None, None
    modifiers = [m for bit, m in ((2, "ctrl"), (1, "shift"), (4, "alt")) if flags & bit]
    return "+".join(modifiers + [name]), None


def parse(text: str) -> tuple[Poe2InputMode, list[Poe2KeyBinding]]:
    """The bindings of the comfort commands from the file's text. Actions the
    file doesn't list are left out (their commands stay as they are)."""
    ini = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    ini.optionxform = str.lower
    try:
        ini.read_string(text)
    except configparser.MissingSectionHeaderError:
        ini.read_string("[GENERAL]\n" + text)
    mode_value = ini.get("GENERAL", "user_input_mode", fallback="").strip().lower()
    mode = Poe2InputMode.WASD if mode_value == "wasd" else Poe2InputMode.CLICK
    section = "WASD_ACTION_KEYS" if mode == Poe2InputMode.WASD else "ACTION_KEYS"
    if not ini.has_section(section) and ini.has_section("ACTION_KEYS"):
        section = "ACTION_KEYS"
    bindings = []
    for command, action in COMMANDS:
        if not ini.has_option(section, action):
            continue
        key, mouse = hotkey(ini.get(section, action))
        bindings.append(Poe2KeyBinding(command=command, action=action, hotkey=key, mouse_button=mouse))
    return mode, bindings


def decode(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig", errors="replace")


def candidate_paths() -> list[Path]:
    """Where the game keeps its preferences (docs/poe2.md)."""
    home = Path.home()
    system = platform.system()
    paths: list[Path] = []
    if system == "Darwin":
        for library in _steam_roots():
            paths.append(library / "steamapps/common/Path of Exile 2/Preferences" / FILE_NAME)
        paths.append(home / "Library/Application Support/Path of Exile 2/Preferences" / FILE_NAME)
    elif system == "Windows":
        documents = [home / "Documents", home / "OneDrive/Documents"]
        if os.environ.get("USERPROFILE"):
            documents.append(Path(os.environ["USERPROFILE"]) / "Documents")
        paths += [d / "My Games/Path of Exile 2" / FILE_NAME for d in documents]
    else:
        for library in _steam_roots():
            paths.append(
                library
                / "steamapps/compatdata"
                / STEAM_APP_ID
                / "pfx/drive_c/users/steamuser/Documents/My Games/Path of Exile 2"
                / FILE_NAME
            )
    return paths


def find(path: Optional[str] = None) -> Optional[Path]:
    """The user's pick if it exists, else the first file found. Only checks
    that it exists; nothing is read."""
    if path:
        p = Path(path).expanduser()
        return p if p.is_file() else None
    return next((p for p in candidate_paths() if p.is_file()), None)


def read(path: Path) -> Poe2KeyBindings:
    """Reads the file once: only this one file, only on the import call."""
    if path.name != FILE_NAME:
        raise ValueError(f"Only the game's {FILE_NAME} can be read.")
    if path.stat().st_size > MAX_BYTES:
        raise ValueError(f"{path} is too large for the game's preferences.")
    mode, bindings = parse(decode(path.read_bytes()))
    return Poe2KeyBindings(found=True, path=str(path), mode=mode, bindings=bindings)


# --- the Wingmen's commands ----------------------------------------------------------


def portal_command(key: str) -> CommandConfig:
    return CommandConfig(
        name=ADDED_WHEN_BOUND,
        description="Use a portal scroll to open a portal to town.",
        instant_activation=["open portal", "open a portal", "portal please"],
        actions=[CommandActionConfig(keyboard=CommandKeyboardConfig(hotkey=key))],
    )


def _set_key(command: CommandConfig, key: str) -> bool:
    """Puts `key` into the command's first key press. True if it changed."""
    for action in command.actions or []:
        if action.keyboard is not None:
            if action.keyboard.hotkey == key and not action.keyboard.keys and not action.keyboard.hotkey_codes:
                return False
            # A recorded key carries codes that would win over the name.
            action.keyboard = action.keyboard.model_copy(
                update={"hotkey": key, "hotkey_codes": None, "hotkey_extended": None, "keys": None}
            )
            return True
    return False


def apply(
    commands: list[CommandConfig],
    bindings: list[Poe2KeyBinding],
    shipped: Optional[list[CommandConfig]] = None,
) -> tuple[list[CommandConfig], bool]:
    """The commands with the game's keys: bound ones get the key, unbound
    ones are removed, mouse-bound ones stay. A bound command the Wingman's
    template has (`shipped`) comes back if an earlier import removed it;
    OpenPortal is added when bound."""
    by_command = {b.command: b for b in bindings}
    out: list[CommandConfig] = []
    changed = False
    comfort = False
    for command in commands:
        binding = by_command.get(command.name)
        if binding is None:
            out.append(command)
            continue
        comfort = True
        if binding.mouse_button:
            out.append(command)
        elif binding.hotkey is None:
            changed = True  # unbound in the game: the command goes
        else:
            changed |= _set_key(command, binding.hotkey)
            out.append(command)
    have = {c.name for c in out}
    for command in shipped or []:
        binding = by_command.get(command.name)
        if binding and binding.hotkey and command.name not in have and command.name != ADDED_WHEN_BOUND:
            command = command.model_copy(deep=True)
            _set_key(command, binding.hotkey)
            out.append(command)
            comfort = changed = True
    portal = by_command.get(ADDED_WHEN_BOUND)
    if comfort and portal and portal.hotkey and not any(c.name == ADDED_WHEN_BOUND for c in commands):
        out.append(portal_command(portal.hotkey))
        changed = True
    return out, changed


def shipped_wingmen(manager) -> list[tuple]:
    """(config dir, Wingman file) of every Wingman in the "Path of Exile 2"
    config that Wingman ships a template for, as the first-start setup finds
    them. Wingmen the user made are left out."""
    config_dir = manager.get_config_dir(CONFIG_NAME)
    if config_dir is None:
        return []
    return [
        (config_dir, wingman_file)
        for wingman_file in manager.get_wingmen_configs(config_dir)
        if manager.can_restore_wingman_from_template(config_dir=config_dir, wingman_file=wingman_file)
    ]


def current(config_service: Optional["ConfigService"]) -> list[Poe2KeyBinding]:
    """The comfort commands' keys as the shipped PoE2 Wingmen have them now
    (first Wingman that has the command)."""
    if config_service is None:
        return []
    manager = config_service.config_manager
    found: dict[str, Optional[str]] = {}
    for config_dir, wingman_file in shipped_wingmen(manager):
        try:
            config = manager.load_wingman_config(config_dir=config_dir, wingman_file=wingman_file)
        except Exception:
            continue
        for command in config.commands or []:
            if command.name in found:
                continue
            key = next((a.keyboard.hotkey for a in command.actions or [] if a.keyboard), None)
            found[command.name] = key
    return [
        Poe2KeyBinding(command=command, action=action, hotkey=found[command])
        for command, action in COMMANDS
        if command in found
    ]


def _shipped(manager, wingman_name: str) -> list[CommandConfig]:
    """The comfort commands of the Wingman's template, if it has one."""
    path = os.path.join(manager.templates_dir, "configs", CONFIG_NAME, f"{wingman_name}.template.yaml")
    if not os.path.isfile(path):
        return []
    try:
        raw = manager.read_config(path) or {}
        names = {c for c, _ in COMMANDS}
        return [CommandConfig(**c) for c in raw.get("commands") or [] if c.get("name") in names]
    except Exception:
        return []


@dataclass
class Written:
    wingmen: list[str] = field(default_factory=list)
    """The Wingmen that changed."""
    commands: set[str] = field(default_factory=set)
    """The comfort commands whose key changed or that were removed or added,
    in any of them."""


def _keys(commands: list[CommandConfig]) -> dict[str, Optional[str]]:
    names = {c for c, _ in COMMANDS}
    return {
        c.name: next((a.keyboard.hotkey for a in c.actions or [] if a.keyboard), None)
        for c in commands
        if c.name in names
    }


async def write_to_wingmen(config_service: "ConfigService", bindings: list[Poe2KeyBinding]) -> Written:
    """Rewrites the commands of the shipped Wingmen in the "Path of Exile 2"
    config through Core's config manager (the user's own Wingmen keep their
    commands); reloads the config when it is the current one."""
    manager = config_service.config_manager
    written = Written()
    for config_dir, wingman_file in shipped_wingmen(manager):
        config = manager.load_wingman_config(config_dir=config_dir, wingman_file=wingman_file)
        before = _keys(list(config.commands or []))
        commands, changed = apply(list(config.commands or []), bindings, _shipped(manager, wingman_file.name))
        if not changed:
            continue
        after = _keys(commands)
        written.commands |= {n for n in before.keys() | after.keys() if before.get(n, "-") != after.get(n, "-")}
        manager.save_wingman_commands(config_dir=config_dir, wingman_file=wingman_file, commands=commands)
        written.wingmen.append(wingman_file.name)
    current_dir = config_service.current_config_dir
    if written.wingmen and current_dir is not None and current_dir.name == CONFIG_NAME:
        await config_service.load_config(current_dir)
    return written
