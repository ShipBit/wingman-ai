"""Tests for OpenXR overlay process launcher restart behavior (no headset needed)."""

import io
import json
import time

from hud_server.openxr import process_launcher
from hud_server.openxr.process_launcher import OpenXrProcessLauncher


class _FakeProc:
    """Stands in for subprocess.Popen. exit_code=None means the process keeps running."""

    def __init__(self, exit_code=None):
        self.returncode = exit_code
        self.stdout = io.BytesIO()
        self.stderr = io.BytesIO()

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = -15

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


def _install_fake_popen(monkeypatch, exit_code=None):
    spawned = []

    def fake_popen(cmd, **kwargs):
        proc = _FakeProc(exit_code)
        spawned.append((json.loads(cmd[-1]), proc))
        return proc

    monkeypatch.setattr(process_launcher.subprocess, "Popen", fake_popen)
    return spawned


def _wait_for(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


def test_update_config_respawns_overlay_with_new_config(monkeypatch):
    spawned = _install_fake_popen(monkeypatch)
    launcher = OpenXrProcessLauncher({"anchor": "head"})
    launcher.start()
    try:
        assert _wait_for(lambda: len(spawned) == 1)
        launcher.update_config({"anchor": "world"})
        assert _wait_for(lambda: len(spawned) == 2)
        assert spawned[1][0] == {"anchor": "world"}
    finally:
        launcher.stop()


def test_repeated_crashes_stop_after_max_restarts(monkeypatch):
    monkeypatch.setattr(process_launcher, "BACKOFF_BASE", 0.01)
    monkeypatch.setattr(process_launcher, "BACKOFF_MAX", 0.01)
    spawned = _install_fake_popen(monkeypatch, exit_code=1)
    launcher = OpenXrProcessLauncher({})
    launcher.start()
    try:
        assert _wait_for(lambda: not launcher._running)
        assert len(spawned) == process_launcher.MAX_RESTARTS + 1
    finally:
        launcher.stop()
