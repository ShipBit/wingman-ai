"""One Core per data folder. The lock belongs to the process: a Core that is
killed never leaves it behind, and no program it started keeps it."""

import os
import re
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from services import core_lock
from services.core_lock import ALREADY_RUNNING, CoreLock, LockState
from tests.support import REPO_ROOT


def start(folder, then: str) -> subprocess.Popen:
    """A process that holds the lock of `folder`, then does `then`."""
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import os, subprocess, sys, time\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from services.core_lock import CoreLock, LockState\n"
            "lock = CoreLock(sys.argv[2])\n"
            "assert lock.acquire(port=49222) == LockState.HELD\n" + textwrap.dedent(then),
            REPO_ROOT,
            str(folder),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    process.said = process.stdout.readline().strip()
    assert process.said
    return process


@pytest.fixture
def other_core(tmp_path):
    process = start(tmp_path, "print('held', flush=True); time.sleep(60)")
    yield process
    process.kill()
    process.wait()


def test_the_second_is_told_who_runs(tmp_path, other_core):
    lock = CoreLock(str(tmp_path))

    assert lock.acquire(port=1) == LockState.TAKEN
    running = lock.running()
    assert (running.pid, running.port) == (other_core.pid, 49222)


def test_it_waits_for_one_that_is_shutting_down(tmp_path):
    ending = start(tmp_path, "print('held', flush=True); time.sleep(1)")
    lock = CoreLock(str(tmp_path))

    assert lock.acquire(port=1, timeout=20) == LockState.HELD
    assert ending.wait() == 0
    assert lock.running().pid == os.getpid()
    lock.release()


def test_a_killed_core_leaves_no_lock(tmp_path, other_core):
    other_core.kill()
    other_core.wait()

    lock = CoreLock(str(tmp_path))
    assert lock.acquire(port=1) == LockState.HELD
    lock.release()


@pytest.mark.parametrize(
    "child",
    [
        # llama-server, the HUD's host, an MCP server. close_fds=False is the
        # worst case: only the descriptor's own flag keeps it from them. It is
        # the flag Windows goes by, too.
        "child = subprocess.Popen(['sleep', '60'], close_fds=False).pid",
        # A library that forks without starting another program.
        "child = os.fork()\nif child == 0:\n    time.sleep(60); os._exit(0)",
    ],
    ids=["started", "forked"],
)
def test_what_a_killed_core_started_does_not_keep_the_lock(tmp_path, child):
    core = start(tmp_path, f"{child}\nprint(child, flush=True); time.sleep(60)")
    child_pid = int(core.said)
    try:
        core.kill()
        core.wait()
        os.kill(child_pid, 0)  # still there

        lock = CoreLock(str(tmp_path))
        # The fork closes its copy as the first thing it does, which can take a
        # moment on a busy machine.
        assert lock.acquire(port=1, timeout=5) == LockState.HELD
        lock.release()
    finally:
        os.kill(child_pid, signal.SIGKILL)


def test_the_descriptor_is_not_inheritable(tmp_path):
    lock = CoreLock(str(tmp_path))
    assert lock.acquire(port=1) == LockState.HELD
    assert os.get_inheritable(lock._fd) is False
    lock.release()


def test_another_data_folder_is_another_core(tmp_path, other_core):
    (tmp_path / "lab").mkdir()
    lock = CoreLock(str(tmp_path / "lab"))
    assert lock.acquire(port=1) == LockState.HELD
    lock.release()


def test_a_folder_that_cannot_lock_is_no_other_core(tmp_path, monkeypatch):
    assert CoreLock(str(tmp_path / "missing")).acquire(port=1) == LockState.UNAVAILABLE

    def no_locks_here(fd):
        raise OSError(45, "Operation not supported")

    monkeypatch.setattr(core_lock, "_try_lock", no_locks_here)
    assert CoreLock(str(tmp_path)).acquire(port=1, timeout=20) == LockState.UNAVAILABLE


@pytest.mark.parametrize("content", ["", "{", "[]", '{"pid": "x"}'])
def test_an_unreadable_note_only_costs_the_details(tmp_path, other_core, content):
    (tmp_path / core_lock.INFO_FILE).write_text(content)
    lock = CoreLock(str(tmp_path))
    assert lock.acquire(port=1) == LockState.TAKEN
    assert lock.running() is None
    assert "already running" in core_lock.message(None)


# ── the real main.py ───────────────────────────────────────────────────


PAST_THE_LOCK = "event_loop"


def run_main(home: Path, *args: str, stop_after_lock: bool = False) -> subprocess.CompletedProcess:
    """main.py with a user folder of its own. `stop_after_lock` ends it on the
    next line it gets to, before it loads anything heavy."""
    script = "\n".join(
        [
            "import runpy, sys",
            f"sys.path.insert(0, {REPO_ROOT!r})",
            "import services.core_lock as core_lock",
            "core_lock.WAIT_SECONDS = 0.3",
            # The first thing main.py imports of Core after the lock.
            "sys.modules['services.event_loop'] = None" if stop_after_lock else "",
            f"sys.argv = ['main.py', *{list(args)!r}]",
            f"runpy.run_path({os.path.join(REPO_ROOT, 'main.py')!r}, run_name='__main__')",
        ]
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith("XDG_")}
    env["HOME"] = str(home)
    return subprocess.run(
        [sys.executable, "-c", script], env=env, cwd=REPO_ROOT, capture_output=True, text=True, timeout=60
    )


@pytest.fixture
def home_with_a_core(tmp_path):
    """A user folder in which a Core runs. The folder is asked of Core, so it
    is right on every system."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("XDG_")}
    env["HOME"] = str(tmp_path)
    folder = subprocess.run(
        [sys.executable, "-c", "import services.file as f; f.started_by_main = True; print(f.get_users_dir())"],
        env=env, cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout.strip()
    process = start(folder, "print('held', flush=True); time.sleep(60)")
    yield tmp_path, Path(folder), process
    process.kill()
    process.wait()


def snapshot(folder: Path) -> dict:
    return {str(f): (f.stat().st_mtime_ns, f.stat().st_size) for f in sorted(folder.rglob("*"))}


def test_a_second_core_ends_before_it_writes_anything(home_with_a_core):
    home, _, running = home_with_a_core
    before = snapshot(home)

    # Another port makes no difference: it is about the folder.
    result = run_main(home, "--port", "49333", "--sidecar")

    assert result.returncode == ALREADY_RUNNING, result.stderr
    assert snapshot(home) == before
    # The client reads both from this line.
    assert re.search(rf"PID {running.pid}, port 49222\b", result.stderr), result.stderr
    assert "Traceback" not in result.stderr


def test_the_switch_for_developers_lets_a_second_one_through(home_with_a_core):
    home, folder, running = home_with_a_core

    result = run_main(home, "--allow-second-core", stop_after_lock=True)

    assert PAST_THE_LOCK in result.stderr
    assert "already running" not in result.stderr
    # The one that holds the lock stays the one that is named.
    assert CoreLock(str(folder)).running().pid == running.pid


def test_a_start_after_a_crash_goes_through(home_with_a_core):
    home, _, running = home_with_a_core
    running.kill()
    running.wait()

    result = run_main(home, stop_after_lock=True)

    assert PAST_THE_LOCK in result.stderr
    assert result.returncode != ALREADY_RUNNING
