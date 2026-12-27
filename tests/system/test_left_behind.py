"""The next client ends a Core that a crashed one left behind, and no other."""

import subprocess
import sys

import pytest

from services import left_behind, printr
from tests.support import REPO_ROOT

CORE = """
import sys, time
sys.path.insert(0, {root!r})
sys.frozen = {built}
from services.left_behind import is_left_behind, watch_client
watch_client({sidecar})
print(is_left_behind(), flush=True)
sys.stdin.readline()
deadline = time.monotonic() + 5
while not is_left_behind() and time.monotonic() < deadline and {expected}:
    time.sleep(0.05)
print(is_left_behind(), flush=True)
"""

CLIENT = """
import subprocess, sys, time
subprocess.Popen([sys.executable, "-c", sys.argv[1]])
time.sleep(60)
"""


@pytest.mark.parametrize(
    "sidecar, built, expected",
    [(True, True, True), (False, True, False), (True, False, False)],
    ids=["started by a client", "started by hand", "from source"],
)
def test_a_core_knows_that_its_client_is_gone(sidecar, built, expected):
    core = CORE.format(root=REPO_ROOT, built=built, sidecar=sidecar, expected=expected)
    client = subprocess.Popen(
        [sys.executable, "-c", CLIENT, core], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    try:
        assert client.stdout.readline().strip() == "False"
        client.kill()
        client.wait()
        client.stdin.write("\n")
        client.stdin.flush()
        assert client.stdout.readline().strip() == str(expected)
    finally:
        client.kill()
        client.stdin.close()
        client.stdout.close()


def test_core_starts_when_the_client_cannot_be_watched(monkeypatch, capsys):
    def refuse():
        raise OSError("access denied")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(left_behind, "_watch_parent", refuse)
    monkeypatch.setattr(left_behind, "_client_is_gone", None)
    left_behind.watch_client(sidecar=True)
    assert not left_behind.is_left_behind()
    assert "access denied" in capsys.readouterr().err


def test_a_line_nobody_reads_any_more_raises_nothing(monkeypatch):
    """The pipes of a Core left behind are closed at the other end."""

    class Broken:
        def write(self, _):
            raise BrokenPipeError()

    lines = []
    logger = type("Logger", (), {"log": lambda self, level, line: lines.append(line)})()
    for stderr in (Broken(), None):
        monkeypatch.setattr(sys, "__stderr__", stderr)
        printr.StreamToLogger(logger, 20, Broken()).write("hello\n")
    assert lines == ["hello", "hello"]
