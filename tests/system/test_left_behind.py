"""The next client ends a Core that a crashed one left behind, and no other."""

import subprocess
import sys

import pytest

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
