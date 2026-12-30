"""One Core per data folder.

Every Core of a user works in the same WingmanAI folder, whatever its version
and port: configs, secrets, memories, custom skills. Two at once read files
the other was still writing (WINGMAN-CORE-5B) and died on folders the other
had just created (WINGMAN-CORE-88), and both would hold the hotkeys and the
microphone.

So the first one holds a lock of the operating system on a file in that
folder for as long as it lives. The lock ends with the process, however that
ends, and nothing Core starts inherits it. A second Core waits long enough for
one that is shutting down, then ends with ALREADY_RUNNING before it has
written anything. It never ends the other one: that is up to the user.

A Core with a data folder of its own (on macOS and Linux with another HOME) is
no second one. `--allow-second-core` is for developers who know what they are doing.
"""

import json
import os
import sys
import time
from dataclasses import asdict, dataclass
from enum import Enum
from os import path
from typing import Optional

from services.file import get_users_dir

ALREADY_RUNNING = 17
"""The exit code of a second Core. The client knows it (src/routes/+page.svelte)."""
LOCK_FILE = ".core.lock"
INFO_FILE = ".core.json"
"""Who holds the lock. A file of its own: Windows does not let anybody read
the locked byte of the other one."""
WAIT_SECONDS = 20
"""The client gives a Core 15 seconds to shut down before it kills it."""
POLL_SECONDS = 0.1

if sys.platform == "win32":
    import msvcrt

    def _try_lock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


class LockState(Enum):
    HELD = "held"
    TAKEN = "taken"
    """Another Core holds it."""
    UNAVAILABLE = "unavailable"
    """The folder cannot lock files, so nobody knows."""


@dataclass(frozen=True)
class RunningCore:
    pid: int
    port: int


class CoreLock:
    def __init__(self, folder: str):
        self._lock_path = path.join(folder, LOCK_FILE)
        self._info_path = path.join(folder, INFO_FILE)
        self._fd: Optional[int] = None

    def acquire(self, port: int, timeout: float = 0) -> LockState:
        try:
            # Not inheritable (PEP 446): no program Core starts gets it.
            fd = os.open(self._lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        except OSError:
            return LockState.UNAVAILABLE

        deadline = time.monotonic() + timeout
        while True:
            try:
                _try_lock(fd)
                break
            except (BlockingIOError, PermissionError):
                # Held by another process (POSIX, Windows).
                if time.monotonic() >= deadline:
                    os.close(fd)
                    return LockState.TAKEN
                time.sleep(POLL_SECONDS)
            except OSError:
                os.close(fd)
                return LockState.UNAVAILABLE

        self._fd = fd
        if hasattr(os, "register_at_fork"):
            # A copy of this process that starts no other program keeps every
            # descriptor. Closing its copy does not unlock ours.
            os.register_at_fork(after_in_child=self._forget)
        self._write_info(RunningCore(pid=os.getpid(), port=port))
        return LockState.HELD

    def running(self) -> Optional[RunningCore]:
        """The Core that took the lock last, None if its note is unreadable."""
        try:
            with open(self._info_path, "r", encoding="utf-8") as f:
                info = json.load(f)
            return RunningCore(pid=int(info["pid"]), port=int(info["port"]))
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def release(self) -> None:
        """For tests. Core keeps the lock until it ends."""
        if self._fd is None:
            return
        try:
            _unlock(self._fd)
        except OSError:
            pass
        self._forget()

    def _forget(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def _write_info(self, core: RunningCore) -> None:
        unfinished = f"{self._info_path}.part"
        try:
            with open(unfinished, "w", encoding="utf-8") as f:
                json.dump(asdict(core), f)
            os.replace(unfinished, self._info_path)
        except OSError:
            # Somebody reads it right now (Windows), or the disk is full. Core
            # runs without; a note that names the wrong one is worse than none.
            try:
                os.remove(self._info_path)
            except OSError:
                pass


def message(running: Optional[RunningCore]) -> str:
    # The client reads the PID and the port from this line.
    who = f" (PID {running.pid}, port {running.port})" if running else ""
    return (
        f"Another Wingman AI Core is already running with this data folder{who}. "
        "Only one can run at a time. End it, then start again. "
        "Developers can start a second one with --allow-second-core."
    )


def _say(text: str) -> None:
    # Not Printr: it creates the version's folder and a log file in it, and
    # the folder belongs to the other Core.
    if sys.stderr:
        sys.stderr.write(f"{text}\n")
        sys.stderr.flush()


def claim_data_folder(port: int, allow_second: bool = False) -> CoreLock:
    """Make this the one Core of the data folder, or end the process. Keep what
    it returns: the lock is held for as long as Core lives."""
    lock = CoreLock(get_users_dir())
    state = lock.acquire(port)
    if state == LockState.TAKEN and not allow_second:
        _say("Another Wingman AI Core is running. Waiting for it to end.")
        state = lock.acquire(port, timeout=WAIT_SECONDS)

    if state == LockState.TAKEN:
        if not allow_second:
            _say(message(lock.running()))
            sys.exit(ALREADY_RUNNING)
        _say("Starting a second Wingman AI Core with the same data folder.")
    elif state == LockState.UNAVAILABLE:
        _say("The data folder cannot lock files. Starting without the check for another Core.")
    return lock
