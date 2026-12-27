"""One Core sets up at a time. The lock belongs to the process, so a Core that
is ended never leaves it behind."""

import subprocess
import sys
import textwrap

import pytest

from services.startup_lock import StartupLock
from tests.support import REPO_ROOT


@pytest.fixture
def other_core(tmp_path):
    """A process that holds the lock until it is killed."""
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            textwrap.dedent(
                """
                import sys, time
                sys.path.insert(0, sys.argv[1])
                from services.startup_lock import StartupLock
                assert StartupLock(sys.argv[2]).acquire()
                print("held", flush=True)
                time.sleep(60)
                """
            ),
            REPO_ROOT,
            str(tmp_path),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert process.stdout.readline().strip() == "held"
    yield process
    process.kill()
    process.wait()


def test_a_core_that_was_killed_leaves_no_lock(tmp_path, other_core):
    lock = StartupLock(str(tmp_path), timeout=0.2)
    assert lock.acquire() is False

    other_core.kill()
    other_core.wait()

    assert lock.acquire() is True
    lock.release()


def test_waiting_is_said_once_and_ends(tmp_path, other_core):
    said = []
    lock = StartupLock(str(tmp_path), timeout=0.5)

    # A Core that hangs must not keep the next one from starting for ever.
    assert lock.acquire(on_wait=lambda: said.append(1)) is False
    assert said == [1]
    lock.release()


def test_a_folder_that_cannot_be_locked_does_not_stop_the_start(tmp_path):
    lock = StartupLock(str(tmp_path / "missing"), timeout=5)
    assert lock.acquire() is False
    lock.release()


def test_released_it_is_free_again(tmp_path):
    first, second = StartupLock(str(tmp_path)), StartupLock(str(tmp_path), timeout=0.1)
    assert first.acquire()
    assert second.acquire() is False
    first.release()
    assert second.acquire()
    second.release()
