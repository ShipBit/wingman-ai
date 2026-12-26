"""Spawns and monitors the OpenXR overlay subprocess.

The subprocess runs hud_server/openxr/openxr_overlay.py with the current
OpenXR settings encoded as a JSON argument. If it exits unexpectedly it is
restarted up to MAX_RESTARTS times, with an exponential back-off.

Usage:
    launcher = OpenXrProcessLauncher(config)
    launcher.start()          # non-blocking; returns immediately
    # … WingmanAI runs …
    launcher.stop()           # terminates subprocess and joins the monitor thread
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
import time
from typing import Optional

from api.enums import LogType
from services.printr import Printr

printr = Printr()
log = logging.getLogger(__name__)

MAX_RESTARTS = 5
BACKOFF_BASE = 2.0          # seconds; doubled each restart
BACKOFF_MAX = 30.0
STABLE_UPTIME = 10.0        # reset restart count if the process lives this long


class OpenXrProcessLauncher:
    """Manages the lifecycle of the OpenXR overlay subprocess."""

    def __init__(self, config: dict) -> None:
        self._config = config
        self._proc: Optional[subprocess.Popen] = None
        self._monitor_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._restart_requested = threading.Event()
        self._running = False

    # ─────────────────────────────── public API ─────────────────────────────── #

    def start(self) -> None:
        """Spawn the overlay process and start the monitor thread."""
        if self._running:
            return
        self._stop_event.clear()
        self._running = True
        self._monitor_thread = threading.Thread(
            target=self._monitor_loop,
            daemon=True,
            name="HUDOpenXRMonitor",
        )
        self._monitor_thread.start()
        printr.print(
            "[HUD OpenXR] Overlay process started.",
            color=LogType.INFO,
            server_only=True,
        )

    def stop(self) -> None:
        """Signal the monitor to stop and terminate the subprocess."""
        if not self._running:
            return
        self._running = False
        self._stop_event.set()
        self._terminate_proc()
        if self._monitor_thread:
            self._monitor_thread.join(timeout=5.0)
            self._monitor_thread = None
        printr.print(
            "[HUD OpenXR] Overlay process stopped.",
            color=LogType.INFO,
            server_only=True,
        )

    def update_config(self, config: dict) -> None:
        """Apply new configuration (restart the subprocess)."""
        self._config = config
        if self._running:
            # Flag first so the monitor treats the exit as a planned restart
            # (not a crash) and respawns with the new config.
            self._restart_requested.set()
            self._terminate_proc()

    @property
    def is_running(self) -> bool:
        return self._running and (
            self._proc is not None and self._proc.poll() is None
        )

    # ─────────────────────────────── internals ─────────────────────────────── #

    def _spawn(self) -> None:
        """Launch the overlay subprocess."""
        config_json = json.dumps(self._config)
        if getattr(sys, "frozen", False):
            cmd = [
                sys.executable,
                "--openxr-overlay",
                config_json,
            ]
        else:
            cmd = [
                sys.executable,
                "-m", "hud_server.openxr.openxr_overlay",
                config_json,
            ]
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        # Drain subprocess output in background threads so the pipe doesn't fill
        threading.Thread(
            target=_drain, args=(self._proc.stdout,), daemon=True
        ).start()
        threading.Thread(
            target=_drain, args=(self._proc.stderr, True), daemon=True
        ).start()

    def _terminate_proc(self) -> None:
        proc = self._proc
        if proc is None:
            return
        self._proc = None
        try:
            proc.terminate()
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _monitor_loop(self) -> None:
        """Keep the subprocess alive; restart on unexpected exit."""
        restarts = 0
        backoff = BACKOFF_BASE

        while not self._stop_event.is_set():
            start = time.monotonic()
            try:
                self._spawn()
            except Exception as e:
                printr.print(
                    f"[HUD OpenXR] Failed to spawn overlay process: {e}",
                    color=LogType.ERROR,
                    server_only=True,
                )
                if self._stop_event.wait(timeout=backoff):
                    break
                continue

            # Wait for process to exit, a restart request, or a stop signal.
            # _proc is None after update_config() terminates it, so that also ends the wait.
            while not self._stop_event.is_set() and not self._restart_requested.is_set():
                proc = self._proc
                if proc is None or proc.poll() is not None:
                    break
                time.sleep(0.5)

            if self._stop_event.is_set():
                self._terminate_proc()
                break

            if self._restart_requested.is_set():
                # Planned restart from update_config(): respawn without counting a crash.
                self._restart_requested.clear()
                self._terminate_proc()
                continue

            # Process exited unexpectedly
            rc = self._proc.returncode if self._proc else -1
            uptime = time.monotonic() - start
            if uptime >= STABLE_UPTIME:
                restarts = 0
                backoff = BACKOFF_BASE

            restarts += 1
            if restarts > MAX_RESTARTS:
                printr.print(
                    f"[HUD OpenXR] Overlay process exited too many times (rc={rc}); giving up.",
                    color=LogType.ERROR,
                    server_only=True,
                )
                self._running = False
                break

            printr.print(
                f"[HUD OpenXR] Overlay process exited (rc={rc}); restarting in {backoff:.0f}s…",
                color=LogType.WARNING,
                server_only=True,
            )
            if self._stop_event.wait(timeout=backoff):
                break
            backoff = min(backoff * 2, BACKOFF_MAX)


def _drain(pipe, is_stderr: bool = False) -> None:
    """Read and forward subprocess stdout/stderr to the logger."""
    try:
        for raw_line in pipe:
            line = raw_line.rstrip(b"\r\n").decode(errors="replace")
            if line:
                if is_stderr:
                    log.debug("[XR Overlay stderr] %s", line)
                else:
                    log.debug("[XR Overlay stdout] %s", line)
    except Exception:
        pass
