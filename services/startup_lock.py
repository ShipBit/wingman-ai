"""One Core sets up at a time.

Before it listens on its port, Core copies the templates, and right after that
it migrates the configs of the older version. Nothing kept a second Core out of
that: the client starts one per press of Start, and error reports show two and
three of them in the same second. They read files the other one was still
writing (WINGMAN-CORE-5B) and died on folders the other one had just created
(WINGMAN-CORE-88).

The second Core waits here until the first one is through. It then finds
everything in place, and ends as before because the port is taken.
"""

import os
import sys
import time
from os import path
from typing import Callable, Optional

from services.file import get_users_dir

LOCK_FILE = ".startup.lock"
TIMEOUT_SECONDS = 90
"""Less than the two minutes the client waits for Core. A Core that hangs while it sets up must not block the next."""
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


class StartupLock:
    """A lock of the operating system on a file in the WingmanAI folder, which
    all versions share. It ends with the process, however that ends. The file
    stays: deleting it would let a third Core lock a new one."""

    def __init__(self, folder: Optional[str] = None, timeout: float = TIMEOUT_SECONDS):
        self._file = path.join(folder or get_users_dir(), LOCK_FILE)
        self._timeout = timeout
        self._fd: Optional[int] = None

    def acquire(self, on_wait: Optional[Callable[[], None]] = None) -> bool:
        """Wait until no other Core is setting up. False when that took too
        long or the folder cannot lock files: Core starts all the same.
        `on_wait` is called once, when there is another Core to wait for."""
        try:
            fd = os.open(self._file, os.O_RDWR | os.O_CREAT, 0o644)
        except OSError:
            return False

        deadline = time.monotonic() + self._timeout
        waiting = False
        while True:
            try:
                _try_lock(fd)
                self._fd = fd
                return True
            except (BlockingIOError, PermissionError):
                # Held by another process (POSIX, Windows).
                if time.monotonic() >= deadline:
                    break
            except OSError:
                # A file system without locks.
                break
            if not waiting:
                waiting = True
                if on_wait:
                    on_wait()
            time.sleep(POLL_SECONDS)

        os.close(fd)
        return False

    def release(self) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        try:
            _unlock(fd)
        except OSError:
            pass
        os.close(fd)
