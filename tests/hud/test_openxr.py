"""The HUD in VR: what is shared with the game, and when the layer is there. What the layer does with it is tested in
hud_server/openxr/layer/test."""

import json
import os
import re
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PIL import Image

from api.interface import HudServerSettings
from hud_server import openxr
from hud_server.openxr import layer_registration
from hud_server.openxr.panel import ABOVE_HAND_M, HudPanel
from hud_server.openxr.shared_frame import ANCHOR_HEAD, ANCHOR_LEFT_WRIST, ANCHOR_WORLD, MAX_PIXELS
from hud_server.server import HudServer
from services.migrations.migration_334_to_335 import Migration334To335
from tests.support import REPO_ROOT, FakeHudBackend, make_overlay, run_frames, template

SCREEN = (2000, 1000)
CONFIG = {
    "enabled": True,
    "anchor": "head",
    "panel_width_m": 2.0,  # a pixel is a millimeter
    "panel_distance_m": 1.5,
    "panel_vertical_offset_m": 0.1,
    "opacity": 1.0,
}
RED = Image.new("RGBA", (100, 50), (255, 0, 0, 255))
GREEN = Image.new("RGBA", (100, 50), (0, 255, 0, 255))


class FakeWriter:
    def __init__(self):
        self.shared = []
        self.beats = 0
        self.closed = False

    def write(self, width, height, rgba, placement):
        self.shared.append((Image.frombytes("RGBA", (width, height), rgba), placement))

    def clear(self, anchor=ANCHOR_HEAD):
        self.shared.append(None)
        self.anchor = anchor

    def beat(self):
        self.beats += 1

    def close(self):
        self.closed = True


@pytest.fixture
def writer():
    return FakeWriter()


def make_panel(writer, clock=lambda: 0.0):
    return HudPanel(CONFIG, writer, clock)


def place_of(shared, window_left):
    """Where a pixel column of the HUD's screen ends up in VR, in meters."""
    picture, placement = shared
    return placement.x - placement.width / 2 + (window_left + HudPanel.EDGE) * placement.width / picture.width


def test_a_window_keeps_its_place_and_size_when_another_one_comes(writer):
    panel = make_panel(writer)

    panel.show([(RED, 200, 300, 255)], SCREEN)
    panel.show([(RED, 200, 300, 255), (GREEN, 1700, 800, 255)], SCREEN)

    alone, both = writer.shared
    assert alone[0].getpixel((HudPanel.EDGE, HudPanel.EDGE)) == (255, 0, 0, 255)
    assert alone[0].getpixel((0, 0))[3] == 0
    for shared in (alone, both):
        assert place_of(shared, 0) == pytest.approx(-0.8)
        assert shared[1].width / shared[0].width == pytest.approx(0.001)
    top = both[1].y + both[1].height / 2 - HudPanel.EDGE * 0.001
    assert top == pytest.approx(0.2 + CONFIG["panel_vertical_offset_m"])


def test_only_a_change_is_shared(writer):
    panel = make_panel(writer)
    for _ in range(3):
        panel.show([(RED, 0, 0, 255)], SCREEN)
    assert (len(writer.shared), writer.beats) == (1, 2)

    panel.show([(RED, 0, 0, 100)], SCREEN)
    panel.show([(RED.copy(), 0, 0, 100)], SCREEN)
    panel.configure({**CONFIG, "anchor": "world"})
    panel.show([(RED, 0, 0, 100)], SCREEN)
    panel.show([], SCREEN)

    assert len(writer.shared) == 5
    assert writer.shared[1][0].getpixel((10, 10))[3] == 100
    assert [shared[1].anchor for shared in writer.shared[1:4]] == [ANCHOR_HEAD, ANCHOR_HEAD, ANCHOR_WORLD]
    assert writer.shared[4] is None


def test_on_a_wrist_it_hangs_above_the_hand_wherever_its_windows_are_on_the_screen(writer):
    panel = HudPanel({**CONFIG, "anchor": "left_wrist"}, writer, lambda: 0.0)

    panel.show([], SCREEN)
    assert writer.anchor == ANCHOR_LEFT_WRIST, "a game that starts while nothing is shown has to know"
    panel.show([(RED, 200, 300, 255)], SCREEN)
    panel.show([(RED, 1700, 800, 255)], SCREEN)

    for _, placement in writer.shared[1:]:
        assert placement.anchor == ANCHOR_LEFT_WRIST
        assert placement.above_hand == pytest.approx(ABOVE_HAND_M + CONFIG["panel_vertical_offset_m"])


def test_an_expensive_picture_leaves_time_for_the_hud_and_the_last_change_still_arrives(writer):
    now = iter([10.0, 10.03, 10.04, 10.119, 10.13, 10.13])
    panel = make_panel(writer, lambda: next(now))

    panel.show([(RED, 0, 0, 100)], SCREEN)
    panel.show([(RED, 0, 0, 200)], SCREEN)
    panel.show([(RED, 0, 0, 255)], SCREEN)
    assert (len(writer.shared), writer.beats) == (1, 2)

    panel.show([(RED, 0, 0, 255)], SCREEN)
    assert writer.shared[1][0].getpixel((10, 10))[3] == 255


def test_a_huge_hud_shrinks_its_pixels_and_not_its_size(writer):
    big = Image.new("RGBA", (5000, 1400), (0, 0, 255, 255))

    make_panel(writer).show([(big, 0, 0, 255)], (5120, 1440))

    picture, placement = writer.shared[0]
    assert picture.width * picture.height <= MAX_PIXELS and picture.width <= 4096
    assert placement.width == pytest.approx(5004 / 5120 * 2.0)


def test_the_overlay_hands_over_what_is_on_screen(writer):
    overlay = make_overlay(FakeHudBackend())
    overlay.set_vr_panel(make_panel(writer))
    overlay._handle_message({
        "type": "show_message", "group": "atc", "element": "message", "title": "Tower", "content": "Cleared",
        "props": {"width": 360, "typewriter_effect": False, "duration": 600},
    })
    run_frames(overlay)
    overlay._show_in_vr()

    picture, _ = writer.shared[-1]
    canvas = overlay._windows["message_atc"]["canvas"]
    assert picture.size == (canvas.width + 2 * HudPanel.EDGE, canvas.height + 2 * HudPanel.EDGE)

    overlay._windows["message_atc"]["hidden"] = True
    overlay._show_in_vr()
    assert writer.shared[-1] is None


def test_switching_it_on_and_off_while_the_hud_runs(monkeypatch, writer):
    monkeypatch.setattr("hud_server.openxr.panel.SharedFrameWriter", lambda: writer)
    server = HudServer()
    server._overlay = overlay = make_overlay(FakeHudBackend())

    server.update_openxr({**CONFIG, "enabled": False})
    assert overlay._vr_panel is None
    server.update_openxr(CONFIG)
    assert overlay._vr_panel is not None
    server.update_openxr({**CONFIG, "enabled": False})
    assert overlay._vr_panel is None and writer.closed


# ── the layer on Windows ───────────────────────────────────────────────


@pytest.fixture
def windows(tmp_path, monkeypatch):
    """A Windows with an empty registry, and a build that has the layer."""
    registry = {}

    class Key:
        def __enter__(self):
            return registry

        def __exit__(self, *_):
            pass

    def delete(key, name):
        if name not in key:
            raise FileNotFoundError(name)
        del key[name]

    monkeypatch.setitem(sys.modules, "winreg", types.SimpleNamespace(
        HKEY_CURRENT_USER=1, KEY_WRITE=2, REG_DWORD=4,
        CreateKeyEx=lambda *_: Key(), OpenKeyEx=lambda *_: Key(),
        SetValueEx=lambda key, name, _, kind, value: key.__setitem__(name, (kind, value)), DeleteValue=delete,
    ))
    monkeypatch.setattr(layer_registration.platform, "system", lambda: "Windows")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    source = tmp_path / "XrApiLayer_wingman.dll"
    source.write_bytes(b"first")
    monkeypatch.setattr(openxr, "BUILT", tmp_path)
    return types.SimpleNamespace(registry=registry, source=source, folder=tmp_path / "local" / "WingmanAI" / "openxr")


def test_the_layer_is_registered_updated_and_removed(windows):
    assert openxr.sync_layer(True)
    windows.source.write_bytes(b"second")
    assert openxr.sync_layer(True)

    [(manifest, value)] = windows.registry.items()
    assert value == (4, 0)
    library = json.loads((windows.folder / manifest).read_text())["api_layer"]["library_path"]
    assert (windows.folder / library.removeprefix(".\\")).read_bytes() == b"second"
    assert len(list(windows.folder.glob("*.dll"))) == 1

    assert not openxr.sync_layer(False)
    assert windows.registry == {} and not windows.folder.exists()
    assert not openxr.sync_layer(False), "already gone"


def test_a_build_without_the_layer_leaves_nothing_registered(windows):
    openxr.sync_layer(True)
    windows.source.unlink()

    assert not openxr.sync_layer(True)
    assert windows.registry == {}


def test_a_channel_without_the_feature_takes_the_layer_away(windows, monkeypatch):
    openxr.sync_layer(True)
    assert openxr.vr_supported()
    monkeypatch.setattr("services.build_channel.CHANNEL", "production")

    assert not openxr.vr_supported() and not openxr.sync_layer(True)
    assert windows.registry == {} and not windows.folder.exists()


# ── for everybody without a headset ────────────────────────────────────


def test_nothing_of_it_is_loaded_until_it_is_switched_on():
    """In a Python of its own: here the other tests have loaded it already."""
    code = """
import sys
from unittest.mock import MagicMock
from hud_server import openxr
from hud_server.server import HudServer

def loaded():
    return sorted(name for name in sys.modules if name.startswith("hud_server.openxr."))

server = HudServer()
server._overlay = MagicMock()
openxr.vr_supported()
assert not openxr.sync_layer(False)
server.update_openxr({"enabled": False})
server._stop_overlay()
assert loaded() == [], loaded()
assert server._vr_panel is None and not server._overlay.set_vr_panel.called
server.update_openxr({"enabled": True})
assert "hud_server.openxr.panel" in loaded(), "or this test looks for the wrong names"
"""
    home = {"LOCALAPPDATA": "", "XDG_DATA_HOME": ""}
    done = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, env={**os.environ, **home}, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_core_loads_none_of_it_at_its_start():
    source = Path(REPO_ROOT, "wingman_core.py").read_text(encoding="utf-8")
    assert re.findall(r"hud_server\.openxr\S*", source) == ["hud_server.openxr"]


# ── the layer on Linux ─────────────────────────────────────────────────


@pytest.fixture(params=["XDG_DATA_HOME", "HOME"])
def linux(tmp_path, monkeypatch, request):
    """A Linux with and without a data folder of the user's choice, and a build that has the layer."""
    monkeypatch.setattr(layer_registration.platform, "system", lambda: "Linux")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data") if request.param == "XDG_DATA_HOME" else "")
    data = tmp_path / "data" if request.param == "XDG_DATA_HOME" else tmp_path / "home" / ".local" / "share"
    source = tmp_path / "XrApiLayer_wingman.so"
    source.write_bytes(b"first")
    monkeypatch.setattr(openxr, "BUILT", tmp_path)
    return types.SimpleNamespace(
        source=source, folder=data / "WingmanAI" / "openxr", manifests=data / "openxr" / "1" / "api_layers" / "implicit.d"
    )


def test_on_linux_the_loader_finds_the_layer_in_the_users_folder(linux):
    assert openxr.sync_layer(True)
    linux.source.write_bytes(b"second")
    assert openxr.sync_layer(True)

    [manifest] = linux.manifests.iterdir()
    assert manifest.suffix == ".json", "the loader reads no other files"
    library = json.loads(manifest.read_text())["api_layer"]["library_path"]
    [copy] = linux.folder.iterdir()
    assert library == str(copy) and copy.read_bytes() == b"second"

    assert not openxr.sync_layer(False)
    assert not list(linux.manifests.iterdir()) and not linux.folder.exists()
    assert not openxr.sync_layer(False), "already gone"


def test_on_linux_a_build_without_the_layer_leaves_nothing_registered(linux):
    openxr.sync_layer(True)
    linux.source.unlink()

    assert not openxr.sync_layer(True)
    assert not list(linux.manifests.iterdir())


# ── settings ───────────────────────────────────────────────────────────


def test_new_and_existing_users_get_the_same_settings_and_it_is_off():
    shipped = template("settings.yaml")["hud_server"]
    old = {key: value for key, value in shipped.items() if key != "openxr"}

    migrated = Migration334To335(MagicMock()).migrate_settings({"hud_server": old})["hud_server"]

    assert migrated == shipped
    assert HudServerSettings(**migrated).openxr.enabled is False
