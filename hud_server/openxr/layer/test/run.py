"""Tests the built layer against Wingman's own writer: a picture goes in on the Python side and has to come out of the
stand-in headset (layer_test.cpp), pixel by pixel.

    python hud_server/openxr/layer/test/run.py <build folder> vulkan <Vulkan library> [validate]
    python hud_server/openxr/layer/test/run.py <build folder> d3d11
    python hud_server/openxr/layer/test/run.py <build folder> d3d12
"""

import subprocess
import sys
import tempfile
import time
from pathlib import Path

# The writer alone: the package around it would need everything Core needs.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from shared_frame import ANCHOR_WORLD, Placement, SharedFrameWriter  # noqa: E402

HEAD, WORLD = 1, 2
"""OpenXR's numbers for the spaces VIEW and LOCAL."""


def picture(width: int, height: int, blue: int) -> bytes:
    """No two neighbors alike, so a swapped channel, a wrong row length or a flipped picture shows."""
    return bytes(
        value for y in range(height) for x in range(width) for value in (x % 256, y % 256, blue, (x + y) % 256)
    )


class Game:
    def __init__(self, folder: Path, arguments: list[str]):
        built = [path for path in folder.rglob("*") if path.is_file()]
        layer = next(path for path in built if path.stem == "XrApiLayer_wingman" and path.suffix in (".dll", ".so", ".dylib"))
        program = next(path for path in built if path.name in ("layer_test", "layer_test.exe"))
        self.output = Path(tempfile.mkdtemp()) / "picture"
        self.process = subprocess.Popen(
            [program, layer, self.output, *arguments], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        self.expect("ready")

    def line(self) -> str:
        line = self.process.stdout.readline().strip()
        assert line and not line.startswith("FAILED"), line or "the stand-in game crashed"
        return line

    def expect(self, wanted: str):
        line = self.line()
        assert line == wanted, f"expected {wanted!r}, got {line!r}"

    def frame(self, kind: str = "frame") -> str:
        self.process.stdin.write(kind + "\n")
        self.process.stdin.flush()
        return self.line()

    def hud(self) -> tuple[list[float], bytes]:
        """The HUD as it reached the headset. The GPU may need a frame or two."""
        for _ in range(50):
            self.frame()
            time.sleep(0.01)
        line = self.frame()
        assert line.startswith("hud "), line
        return [float(value) for value in line.split()[1:]], self.output.read_bytes()

    def close(self):
        self.process.stdin.close()
        self.expect("done")
        assert self.process.wait(20) == 0


def main():
    game = Game(Path(sys.argv[1]), sys.argv[2:])
    assert game.frame() == "game", "without Wingman the game stays as it is"

    writer = SharedFrameWriter()
    first = picture(301, 77, 10)
    writer.write(301, 77, first, Placement(0.1, -0.2, 1.5, 0.6, 0.15))
    time.sleep(0.6)  # The layer looks for Wingman twice a second.
    numbers, pixels = game.hud()
    assert pixels == first
    assert [round(value, 3) for value in numbers] == [301, 77, 0.1, -0.2, -1.5, 0.6, 0.15, HEAD, 1]
    print("ok: a picture arrives, in its place")

    small = picture(33, 21, 200)
    writer.write(33, 21, small, Placement(0, 0, 1, 0.1, 0.1, ANCHOR_WORLD))
    numbers, pixels = game.hud()
    assert pixels == small and numbers[-2:] == [WORLD, 1]
    print("ok: a smaller one uses the same swapchain, and hangs in the room")

    writer.write(33, 21, picture(33, 21, 1), Placement(0, 0, 1, 0.1, 0.1))
    game.frame("busy")
    assert game.output.read_bytes() == small, "a busy headset keeps the last picture"
    big = picture(700, 300, 90)
    writer.write(700, 300, big, Placement(0, 0, 1, 0.1, 0.1))
    numbers, pixels = game.hud()
    assert pixels == big and numbers[-1] == 2
    print("ok: a busy headset, and a bigger picture")

    writer.clear()
    for _ in range(3):
        last = game.frame()
    assert last == "game", "an empty HUD adds nothing"
    writer.write(33, 21, small, Placement(0, 0, 1, 0.1, 0.1))
    assert game.hud()[1] == small
    time.sleep(3.2)
    assert game.frame() == "game", "a Wingman that stands still disappears"
    writer.beat()
    time.sleep(0.6)
    assert game.hud()[1] == small
    print("ok: nothing to see, a hanging Wingman, and back again")

    writer.close()
    writer = SharedFrameWriter()
    writer.write(33, 21, small, Placement(0, 0, 1, 0.1, 0.1))
    deadline = time.time() + 8
    while game.frame() == "game":
        assert time.time() < deadline, "a restarted Wingman is found again"
        writer.beat()
        time.sleep(0.05)
    print("ok: Wingman restarted")

    writer.beat()
    assert game.frame("reject") == "game", "the game's frame gets through without the HUD"
    assert game.frame() == "game", "and the HUD stays away then"
    game.close()
    writer.close()
    print("ok: a runtime that refuses the HUD, and a clean end")


if __name__ == "__main__":
    main()
