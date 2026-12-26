"""Tells Windows' OpenXR loader about the layer that shows the HUD in VR games, or takes it away again.

The loader reads the current user's implicit layers from the registry and loads each into every OpenXR game that
starts, so the layer is only there while the user has the HUD in VR switched on. Games started as administrator
ignore layers of the current user.

The DLL is copied to the user's folder under a name made from its content: a running game keeps the old one open,
and an update must not fail because of that.
"""

import hashlib
import json
import os
import platform
import shutil
from pathlib import Path

from api.enums import LogType
from services.printr import Printr

printr = Printr()

REGISTRY_KEY = r"Software\Khronos\OpenXR\1\ApiLayers\Implicit"
LAYER_NAME = "XR_APILAYER_WINGMAN_hud"
DLL = "XrApiLayer_wingman"
SOURCE = Path(__file__).parent / "bin" / f"{DLL}.dll"
"""Built from layer/, see docs/ci-cd.md. A checkout has none."""


def _folder() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "WingmanAI" / "openxr"


def sync_layer(enabled: bool) -> bool:
    """Registers the layer, or removes it. Returns whether new VR games get the HUD now."""
    if platform.system() != "Windows":
        return False
    try:
        if not enabled:
            _unregister()
            return False
        if not SOURCE.is_file():
            printr.print(
                f"[HUD] The HUD in VR is on, but this build has no OpenXR layer ({SOURCE})",
                color=LogType.WARNING,
                server_only=True,
            )
            _unregister()
            return False
        _register()
        return True
    except Exception as e:
        printr.print(
            f"[HUD] The OpenXR layer could not be {'registered' if enabled else 'removed'}: {type(e).__name__}: {e}",
            color=LogType.ERROR,
            server_only=True,
        )
        return False


def _register() -> None:
    import winreg

    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True)
    dll = folder / f"{DLL}.{hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:12]}.dll"
    if not dll.is_file():
        partial = dll.with_suffix(".tmp")
        shutil.copyfile(SOURCE, partial)
        os.replace(partial, dll)
    manifest = folder / f"{DLL}.json"
    partial = manifest.with_suffix(".tmp")
    partial.write_text(
        json.dumps(
            {
                "file_format_version": "1.0.0",
                "api_layer": {
                    "name": LAYER_NAME,
                    "library_path": f".\\{dll.name}",
                    "api_version": "1.0",
                    "implementation_version": "1",
                    "description": "Wingman AI's HUD in VR",
                    "disable_environment": "WINGMAN_XR_DISABLE",
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    os.replace(partial, manifest)
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, str(manifest), 0, winreg.REG_DWORD, 0)  # 0: not disabled
    _delete_dlls(folder, keep=dll)


def _unregister() -> None:
    import winreg

    folder = _folder()
    try:
        with winreg.OpenKeyEx(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_WRITE) as key:
            winreg.DeleteValue(key, str(folder / f"{DLL}.json"))
    except FileNotFoundError:
        pass
    _delete_dlls(folder)


def _delete_dlls(folder: Path, keep: Path = None) -> None:
    for dll in folder.glob(f"{DLL}.*.dll"):
        if dll != keep:
            try:
                dll.unlink()
            except OSError:
                pass  # A running game has it open; the next time then.
