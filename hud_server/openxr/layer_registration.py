"""Tells the OpenXR loader about the layer that shows the HUD in VR games, or takes it away again.

The loader reads the current user's implicit layers, on Windows from the registry and on Linux from a folder, and loads
each into every OpenXR game that starts. So the layer is only there while the user has the HUD in VR switched on. Games
started as administrator (or root) ignore layers of the current user.

On Linux the same layer serves Windows games too: Proton's OpenXR (wineopenxr) uses Linux's loader.

The library is copied to the user's folder under a name made from its content: a running game keeps the old one open,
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
LIBRARY = "XrApiLayer_wingman"
SUFFIXES = {"Windows": ".dll", "Linux": ".so"}
BUILT = Path(__file__).parent / "bin"
"""Built from layer/, see docs/ci-cd.md. A checkout has none."""


def _data_home() -> Path:
    """Where the loader looks on Linux; like it, an unset and an empty variable are the same."""
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def _folder() -> Path:
    base = Path(os.environ["LOCALAPPDATA"]) if platform.system() == "Windows" else _data_home()
    return base / "WingmanAI" / "openxr"


def _manifest() -> Path:
    if platform.system() == "Windows":
        return _folder() / f"{LIBRARY}.json"
    return _data_home() / "openxr" / "1" / "api_layers" / "implicit.d" / f"{LIBRARY}.json"


def sync_layer(enabled: bool) -> bool:
    """Registers the layer, or removes it. Returns whether new VR games get the HUD now."""
    suffix = SUFFIXES.get(platform.system())
    if not suffix:
        return False
    source = BUILT / f"{LIBRARY}{suffix}"
    try:
        if not enabled:
            _unregister(suffix)
            return False
        if not source.is_file():
            printr.print(
                f"[HUD] The HUD in VR is on, but this build has no OpenXR layer ({source})",
                color=LogType.WARNING,
                server_only=True,
            )
            _unregister(suffix)
            return False
        _register(source)
        return True
    except Exception as e:
        printr.print(
            f"[HUD] The OpenXR layer could not be {'registered' if enabled else 'removed'}: {type(e).__name__}: {e}",
            color=LogType.ERROR,
            server_only=True,
        )
        return False


def _register(source: Path) -> None:
    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True)
    library = folder / f"{LIBRARY}.{hashlib.sha256(source.read_bytes()).hexdigest()[:12]}{source.suffix}"
    if not library.is_file():
        partial = library.with_suffix(".tmp")
        shutil.copyfile(source, partial)
        os.replace(partial, library)
    manifest = _manifest()
    manifest.parent.mkdir(parents=True, exist_ok=True)
    partial = manifest.with_suffix(".tmp")
    partial.write_text(
        json.dumps(
            {
                "file_format_version": "1.0.0",
                "api_layer": {
                    "name": LAYER_NAME,
                    "library_path": f".\\{library.name}" if manifest.parent == folder else str(library),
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
    if platform.system() == "Windows":
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_WRITE) as key:
            winreg.SetValueEx(key, str(manifest), 0, winreg.REG_DWORD, 0)  # 0: not disabled
    _delete_libraries(folder, source.suffix, keep=library)


def _unregister(suffix: str) -> None:
    if platform.system() == "Windows":
        import winreg

        try:
            with winreg.OpenKeyEx(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_WRITE) as key:
                winreg.DeleteValue(key, str(_manifest()))
        except FileNotFoundError:
            pass
    else:
        _manifest().unlink(missing_ok=True)
    _delete_libraries(_folder(), suffix)


def _delete_libraries(folder: Path, suffix: str, keep: Path = None) -> None:
    for library in folder.glob(f"{LIBRARY}.*{suffix}"):
        if library != keep:
            try:
                library.unlink()
            except OSError:
                pass  # On Windows a running game has it open; the next time then.
