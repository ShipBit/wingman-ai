"""The HUD in VR, for games that use OpenXR on Windows and Linux.

Only one program can show something in a headset, so the picture has to come from inside the game. That is what
OpenXR's API layers are for: `layer/` is a small library the game's OpenXR loader puts between the game and the headset.
It takes the HUD's picture from shared memory and lays it over the game's.

    overlay thread -> HudPanel (panel.py) -> SharedFrameWriter (shared_frame.py) -> layer/ inside the game

layer_registration.py tells the system about the layer, and takes it away again when the setting is off.

Most players have no headset. Until somebody switches it on, this file is all of it that is loaded: Core asks here, and
here the rest is imported only when there is something to do. Keep it that way (tests/hud/test_openxr.py).
"""

import os
import platform
from pathlib import Path

from services.features import HUD_VR, released

LIBRARY = "XrApiLayer_wingman"
SUFFIXES = {"Windows": ".dll", "Linux": ".so"}
BUILT = Path(__file__).parent / "bin"
"""Built from layer/, see docs/ci-cd.md. A checkout has none, and neither has a release for Linux."""


def built_layer() -> Path | None:
    """The library that came with this build."""
    suffix = SUFFIXES.get(platform.system())
    library = BUILT / f"{LIBRARY}{suffix}"
    return library if suffix and library.is_file() else None


def vr_supported() -> bool:
    """Whether this build can show the HUD in VR on this system. The client offers the switch only then."""
    return released(HUD_VR) and built_layer() is not None


def data_home() -> Path:
    """Where the loader looks on Linux; like it, an unset and an empty variable are the same."""
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def layer_folder() -> Path:
    """The user's copy of the library. There only while the layer is registered."""
    base = Path(os.environ["LOCALAPPDATA"]) if platform.system() == "Windows" else data_home()
    return base / "WingmanAI" / "openxr"


def sync_layer(enabled: bool) -> bool:
    """Registers the layer, or removes it. Returns whether new VR games get the HUD now."""
    if platform.system() not in SUFFIXES:
        return False
    if not enabled and not layer_folder().is_dir():
        return False
    from hud_server.openxr import layer_registration

    return layer_registration.sync_layer(enabled)
