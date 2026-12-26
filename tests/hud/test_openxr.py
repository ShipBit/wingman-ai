"""Tests for OpenXR HUD overlay settings, shared frame buffer, and launcher."""

import io
import json
import sys
from unittest.mock import MagicMock
from PIL import Image

from hud_server.validation import validate_hud_settings
from hud_server.openxr.shared_frame import SharedFrameWriter, SharedFrameReader
from hud_server.openxr.process_launcher import OpenXrProcessLauncher
from services.migrations.migration_3214_to_3215 import Migration3214To3215


def test_validate_hud_settings_openxr_defaults():
    """HUD settings without openxr get default openxr configuration."""
    validated = validate_hud_settings({})
    assert "openxr" in validated
    oxr = validated["openxr"]
    assert oxr["enabled"] is True
    assert oxr["panel_width_m"] == 0.4
    assert oxr["panel_distance_m"] == 0.5
    assert oxr["panel_vertical_offset_m"] == -0.15
    assert oxr["anchor"] == "head"
    assert oxr["refresh_hz"] == 10
    assert oxr["opacity"] == 1.0


def test_validate_hud_settings_openxr_custom_and_fallback():
    """Custom valid values are kept, invalid ones fall back to defaults."""
    custom = {
        "openxr": {
            "enabled": False,
            "panel_width_m": 0.6,
            "panel_distance_m": "invalid",
            "anchor": "WORLD",
            "refresh_hz": -5,
            "opacity": 0.75,
        }
    }
    validated = validate_hud_settings(custom)
    oxr = validated["openxr"]
    assert oxr["enabled"] is False
    assert oxr["panel_width_m"] == 0.6
    assert oxr["panel_distance_m"] == 0.5  # fell back
    assert oxr["anchor"] == "world"  # lowercased
    assert oxr["refresh_hz"] == 10  # fell back
    assert oxr["opacity"] == 0.75


def test_shared_frame_write_read_and_clear():
    """SharedFrameWriter and SharedFrameReader correctly transport frames and clear state."""
    writer = SharedFrameWriter()
    writer.start()
    reader = SharedFrameReader()
    try:
        assert reader.open(timeout=2.0) is True

        # Initially inactive/no frames
        assert reader.read() is None

        # Write an image (activates shared memory)
        img = Image.new("RGBA", (100, 50), (255, 0, 0, 255))
        writer.write(img)
        assert reader.active is True

        frame = reader.read()
        assert frame is not None
        w, h, stride, pixels = frame
        assert w == 100
        assert h == 50
        assert stride == 400
        assert len(pixels) == 100 * 50 * 4
        # Pillow merge RGBA to BGRA: red (255, 0, 0) becomes blue 0, green 0, red 255, alpha 255
        assert pixels[0:4] == bytes([0, 0, 255, 255])

        # Second read with no new frame returns None
        assert reader.read() is None

        # Clear signals that no HUD is visible
        writer.clear()
        assert reader.active is True
        cleared = reader.read()
        assert cleared == (0, 0, 0, None)

    finally:
        reader.close()
        writer.stop()
        assert reader.active is False


def test_openxr_process_launcher_cmd_line(monkeypatch):
    """Launcher builds correct command line in standard and frozen modes."""
    config = {"enabled": True, "anchor": "head"}
    launcher = OpenXrProcessLauncher(config)

    def make_fake_proc():
        proc = MagicMock()
        proc.poll.return_value = None
        proc.returncode = None
        proc.stdout = io.BytesIO()
        proc.stderr = io.BytesIO()
        return proc

    # Standard python execution
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr("subprocess.Popen", lambda cmd, **kwargs: make_fake_proc())
    launcher._spawn()
    assert launcher._proc is not None

    # Frozen executable
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    recorded_cmd = []

    def fake_popen(cmd, **kwargs):
        recorded_cmd.extend(cmd)
        return make_fake_proc()

    monkeypatch.setattr("subprocess.Popen", fake_popen)
    launcher._spawn()
    assert recorded_cmd[0] == sys.executable
    assert recorded_cmd[1] == "--openxr-overlay"
    assert json.loads(recorded_cmd[2]) == config


def test_migration_3214_to_3215_adds_openxr():
    """Migration adds default openxr settings to an existing hud_server config."""
    mock_service = MagicMock()
    mock_service.config_manager = MagicMock()
    migration = Migration3214To3215(mock_service)
    old_config = {
        "hud_server": {
            "enabled": True,
            "port": 7862,
        }
    }
    migrated = migration.migrate_settings(old_config)
    assert "openxr" in migrated["hud_server"]
    assert migrated["hud_server"]["openxr"]["enabled"] is True


def test_shared_frame_config_header():
    """SharedFrameWriter packs placement/opacity config into the 40-byte header."""
    import struct
    from hud_server.openxr.shared_frame import ANCHOR_LOCAL, _HEADER_FMT

    writer = SharedFrameWriter(
        config={
            "panel_width_m": 0.65,
            "panel_distance_m": 0.8,
            "panel_vertical_offset_m": -0.25,
            "opacity": 0.85,
            "anchor": "local",
        }
    )
    writer.start()
    reader = SharedFrameReader()
    try:
        assert reader.open(timeout=2.0) is True
        writer.write(Image.new("RGBA", (16, 16), (0, 255, 0, 255)))
        _, _, _, _, active, pw, pd, pv, op, anchor_mode = struct.unpack_from(
            _HEADER_FMT, reader._shm.buf, 0
        )
        assert active == 1
        assert abs(pw - 0.65) < 1e-5
        assert abs(pd - 0.8) < 1e-5
        assert abs(pv - (-0.25)) < 1e-5
        assert abs(op - 0.85) < 1e-5
        assert anchor_mode == ANCHOR_LOCAL

        # Updating config in-place updates the header immediately
        writer.set_config({"panel_width_m": 0.5, "anchor": "head"})
        _, _, _, _, active2, pw2, _, _, _, anchor2 = struct.unpack_from(
            _HEADER_FMT, reader._shm.buf, 0
        )
        assert active2 == 1
        assert abs(pw2 - 0.5) < 1e-5
        assert anchor2 == 0
    finally:
        reader.close()
        writer.stop()


def test_layer_registration_install_and_unregister(tmp_path, monkeypatch):
    """ensure_layer_registered installs DLL+manifest and writes HKCU registry."""
    import types
    from hud_server.openxr import layer_registration as reg

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "XrApiLayer_wingman.dll").write_bytes(b"MZ-fake-dll-bytes")
    install_dir = tmp_path / "install"
    (install_dir / "XrApiLayer_wingman.oldhash12345.dll").parent.mkdir(parents=True, exist_ok=True)
    old_dll = install_dir / "XrApiLayer_wingman.oldhash12345.dll"
    old_dll.write_bytes(b"old")

    registry_store = {}

    class FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    fake_winreg = types.SimpleNamespace(
        HKEY_CURRENT_USER="HKCU",
        KEY_WRITE=0x20006,
        KEY_READ=0x20019,
        REG_DWORD=4,
        CreateKeyEx=lambda root, subkey, res, access: FakeKey(),
        OpenKeyEx=lambda root, subkey, res, access: FakeKey(),
        SetValueEx=lambda key, name, res, typ, val: registry_store.__setitem__(name, (val, typ)),
        QueryValueEx=lambda key, name: registry_store[name]
        if name in registry_store
        else (_ for _ in ()).throw(FileNotFoundError(name)),
        DeleteValue=lambda key, name: registry_store.pop(name),
    )

    monkeypatch.setattr(reg.platform, "system", lambda: "Windows")
    monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

    ok = reg.ensure_layer_registered(source_dir=src_dir, install_dir=install_dir)
    assert ok is True
    assert not old_dll.exists()

    manifest_path = install_dir / "XrApiLayer_wingman.json"
    assert manifest_path.is_file()
    raw_manifest = manifest_path.read_bytes()
    assert not raw_manifest.startswith(b"\xef\xbb\xbf")  # OpenXR loader rejects BOM
    manifest = json.loads(raw_manifest.decode("utf-8"))
    dll_rel = manifest["api_layer"]["library_path"]
    assert dll_rel.startswith(".\\XrApiLayer_wingman.")
    assert (install_dir / dll_rel[2:]).is_file()

    assert registry_store[str(manifest_path)] == (0, fake_winreg.REG_DWORD)
    assert reg.is_layer_registered(install_dir=install_dir) is True

    assert reg.unregister_layer(install_dir=install_dir) is True
    assert reg.is_layer_registered(install_dir=install_dir) is False


def test_layer_registration_non_windows_noop(monkeypatch):
    """Layer registration safely no-ops on non-Windows platforms."""
    from hud_server.openxr import layer_registration as reg

    monkeypatch.setattr(reg.platform, "system", lambda: "Linux")
    assert reg.ensure_layer_registered() is False
    assert reg.is_layer_registered() is False
    assert reg.unregister_layer() is False
