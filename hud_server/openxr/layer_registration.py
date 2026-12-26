"""Automatic registration of Wingman AI's implicit OpenXR API layer.

On Windows, the Khronos OpenXR loader discovers implicit API layers from:
    HKCU\\Software\\Khronos\\OpenXR\\1\\ApiLayers\\Implicit

Each entry maps the full path of a layer JSON manifest to a DWORD (0 = enabled,
non-zero = disabled). Because it lives under HKCU, no administrator privileges
are required.

The layer DLL is copied into ``%LOCALAPPDATA%\\WingmanAI\\openxr`` under a
content-hashed filename (``XrApiLayer_wingman.<hash>.dll``) so updates never
fail if a running VR game currently holds the previous DLL open.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import sys
from pathlib import Path
from typing import Optional

from api.enums import LogType
from services.printr import Printr

printr = Printr()

OPENXR_IMPLICIT_LAYERS_REG_KEY = r"Software\Khronos\OpenXR\1\ApiLayers\Implicit"
LAYER_DLL_NAME = "XrApiLayer_wingman.dll"
LAYER_MANIFEST_NAME = "XrApiLayer_wingman.json"
LAYER_NAME = "XR_APILAYER_WINGMAN_hud"


def _get_source_bin_dir() -> Path:
    """Return the directory containing the bundled OpenXR layer binaries."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidate = Path(meipass) / "hud_server" / "openxr" / "bin" / "win64"
            if candidate.is_dir():
                return candidate
        exe_candidate = Path(sys.executable).resolve().parent / "hud_server" / "openxr" / "bin" / "win64"
        if exe_candidate.is_dir():
            return exe_candidate
    return Path(__file__).resolve().parent / "bin" / "win64"


def _get_install_dir(install_dir: Optional[Path] = None) -> Optional[Path]:
    """Return ``%LOCALAPPDATA%\\WingmanAI\\openxr`` (or *install_dir* if given)."""
    if install_dir is not None:
        return Path(install_dir)
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return None
    return Path(local_app_data) / "WingmanAI" / "openxr"


def _file_tag(path: Path) -> str:
    """Return a short content hash for *path*."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def _write_manifest(manifest_path: Path, versioned_dll_name: str) -> None:
    """Write the OpenXR layer JSON manifest as plain UTF-8 without BOM."""
    payload = {
        "file_format_version": "1.0.0",
        "api_layer": {
            "name": LAYER_NAME,
            "library_path": f".\\{versioned_dll_name}",
            "api_version": "1.0",
            "implementation_version": "1",
            "description": "Wingman AI HUD: displays the Wingman AI HUD overlay inside any OpenXR application",
            "disable_environment": "WINGMAN_XR_DISABLE",
        },
    }
    tmp_path = manifest_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, indent=4) + "\n", encoding="utf-8")
    os.replace(tmp_path, manifest_path)


def _prune_old_dlls(install_dir: Path, keep_name: str) -> None:
    """Best-effort cleanup of older versioned DLLs not held open by a game."""
    for entry in install_dir.glob("XrApiLayer_wingman.*.dll"):
        if entry.name == keep_name:
            continue
        try:
            entry.unlink()
        except OSError:
            pass


def ensure_layer_registered(
    source_dir: Optional[Path] = None,
    install_dir: Optional[Path] = None,
) -> bool:
    """Install and register Wingman AI's implicit OpenXR API layer on Windows.

    Returns True if the layer is registered and ready, False otherwise.
    """
    if platform.system() != "Windows":
        return False

    src_dir = Path(source_dir) if source_dir is not None else _get_source_bin_dir()
    src_dll = src_dir / LAYER_DLL_NAME
    if not src_dll.is_file():
        printr.print(
            f"[HUD OpenXR] Layer DLL not found at {src_dll}; in-game VR layer disabled.",
            color=LogType.WARNING,
            server_only=True,
        )
        return False

    dst_dir = _get_install_dir(install_dir)
    if dst_dir is None:
        printr.print(
            "[HUD OpenXR] LOCALAPPDATA not set; cannot install OpenXR layer.",
            color=LogType.WARNING,
            server_only=True,
        )
        return False

    try:
        dst_dir.mkdir(parents=True, exist_ok=True)
        tag = _file_tag(src_dll)
        versioned_dll_name = f"XrApiLayer_wingman.{tag}.dll"
        dst_dll = dst_dir / versioned_dll_name
        dst_manifest = dst_dir / LAYER_MANIFEST_NAME

        if not dst_dll.is_file():
            shutil.copy2(src_dll, dst_dll)
        _prune_old_dlls(dst_dir, versioned_dll_name)
        _write_manifest(dst_manifest, versioned_dll_name)

        import winreg

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            OPENXR_IMPLICIT_LAYERS_REG_KEY,
            0,
            winreg.KEY_WRITE,
        ) as key:
            winreg.SetValueEx(key, str(dst_manifest), 0, winreg.REG_DWORD, 0)

        printr.print(
            f"[HUD OpenXR] Registered implicit OpenXR API layer: {dst_manifest}",
            color=LogType.INFO,
            server_only=True,
        )
        return True
    except Exception as e:
        printr.print(
            f"[HUD OpenXR] Failed to register OpenXR layer: {type(e).__name__}: {e}",
            color=LogType.WARNING,
            server_only=True,
        )
        return False


def unregister_layer(install_dir: Optional[Path] = None) -> bool:
    """Remove Wingman AI's implicit OpenXR API layer from HKCU registry."""
    if platform.system() != "Windows":
        return False

    dst_dir = _get_install_dir(install_dir)
    if dst_dir is None:
        return False
    dst_manifest = dst_dir / LAYER_MANIFEST_NAME

    try:
        import winreg

        with winreg.OpenKeyEx(
            winreg.HKEY_CURRENT_USER,
            OPENXR_IMPLICIT_LAYERS_REG_KEY,
            0,
            winreg.KEY_WRITE,
        ) as key:
            try:
                winreg.DeleteValue(key, str(dst_manifest))
            except FileNotFoundError:
                pass
        return True
    except FileNotFoundError:
        return True
    except Exception as e:
        printr.print(
            f"[HUD OpenXR] Failed to unregister OpenXR layer: {type(e).__name__}: {e}",
            color=LogType.WARNING,
            server_only=True,
        )
        return False


def is_layer_registered(install_dir: Optional[Path] = None) -> bool:
    """Return True if the Wingman AI OpenXR layer is registered and files exist."""
    if platform.system() != "Windows":
        return False

    dst_dir = _get_install_dir(install_dir)
    if dst_dir is None:
        return False
    dst_manifest = dst_dir / LAYER_MANIFEST_NAME
    if not dst_manifest.is_file():
        return False

    try:
        import winreg

        with winreg.OpenKeyEx(
            winreg.HKEY_CURRENT_USER,
            OPENXR_IMPLICIT_LAYERS_REG_KEY,
            0,
            winreg.KEY_READ,
        ) as key:
            value, reg_type = winreg.QueryValueEx(key, str(dst_manifest))
            return reg_type == winreg.REG_DWORD and value == 0
    except OSError:
        return False
