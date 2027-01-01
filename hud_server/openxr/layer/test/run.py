"""Tests the built layer against Wingman's own writer: a picture goes in on the Python side and has to come out of the
stand-in headset (layer_test.cpp), pixel by pixel.

    python hud_server/openxr/layer/test/run.py <build folder> vulkan <Vulkan library> [validate]
    python hud_server/openxr/layer/test/run.py <build folder> d3d11
    python hud_server/openxr/layer/test/run.py <build folder> d3d12
"""

import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# The writer alone: the package around it would need everything Core needs.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from shared_frame import ANCHOR_LEFT_WRIST, ANCHOR_RIGHT_WRIST, ANCHOR_WORLD, Placement, SharedFrameWriter  # noqa: E402

HEAD, WORLD = 1, 2
"""OpenXR's numbers for the spaces VIEW and LOCAL."""


def picture(width: int, height: int, blue: int) -> bytes:
    """No two neighbors alike, so a swapped channel, a wrong row length or a flipped picture shows."""
    return bytes(
        value for y in range(height) for x in range(width) for value in (x % 256, y % 256, blue, (x + y) % 256)
    )


class Game:
    def __init__(self, folder: Path, arguments: list[str], installed: Path = None):
        """`installed`: where the game lies for this run, with the name its program has there."""
        built = [path for path in folder.rglob("*") if path.is_file()]
        layer = next(path for path in built if path.stem == "XrApiLayer_wingman" and path.suffix in (".dll", ".so", ".dylib"))
        program = next(path for path in built if path.name in ("layer_test", "layer_test.exe"))
        if installed:
            installed.parent.mkdir(parents=True, exist_ok=True)
            program = shutil.copy(program, installed)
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

    def say(self, word: str):
        self.process.stdin.write(word + "\n")
        self.process.stdin.flush()

    def frame(self, kind: str = "frame") -> str:
        self.say(kind)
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


EYES, LEFT, RIGHT = (0.1, 0.2, 0.0), (-0.3, -0.4, -0.5), (0.3, -0.4, -0.5)
"""Where the stand-in headset sees the player (LocateSpace in layer_test.cpp)."""


def turned(vector: tuple, quaternion: list[float]) -> list[float]:
    x, y, z, w = quaternion
    a, b, c = vector
    t = [2 * (y * c - z * b), 2 * (z * a - x * c), 2 * (x * b - y * a)]
    return [a + w * t[0] + y * t[2] - z * t[1], b + w * t[1] + z * t[0] - x * t[2], c + w * t[2] + x * t[1] - y * t[0]]


def check_above(hand: tuple, numbers: list[float]):
    place, turn = numbers[2:5], numbers[7:11]
    assert all(abs(a - b) < 0.001 for a, b in zip(place, (hand[0], hand[1] + 0.08 + 0.1, hand[2]))), place
    to_eyes = [eye - own for eye, own in zip(EYES, place)]
    length = sum(value * value for value in to_eyes) ** 0.5
    assert all(abs(a - b / length) < 0.001 for a, b in zip(turned((0, 0, 1), turn), to_eyes)), "it faces the eyes"
    assert abs(turned((1, 0, 0), turn)[1]) < 0.001 and turned((0, 1, 0), turn)[1] > 0, "and stands upright"
    assert numbers[11] == WORLD


def test_wrist(arguments: list[str]):
    """The hands are asked for only when the player wants them as the game starts."""
    small = picture(33, 21, 200)
    left, right = (Placement(0, 0, 1, 0.3, 0.2, anchor, 0.08) for anchor in (ANCHOR_LEFT_WRIST, ANCHOR_RIGHT_WRIST))
    writer = SharedFrameWriter()

    game = Game(Path(arguments[0]), arguments[1:])
    assert game.frame("controls") == "controls 1 1", "the game's controls are left alone"
    game.say("hands")
    writer.write(33, 21, small, left)
    time.sleep(0.6)
    assert game.hud()[0][11] == HEAD
    game.close()
    print("ok: no hands for a game that started without the wrist")

    writer.clear(ANCHOR_LEFT_WRIST)
    game = Game(Path(arguments[0]), arguments[1:])
    assert game.frame("controls") == "controls 3 2", "both hands next to the game's own"
    writer.write(33, 21, small, left)
    time.sleep(0.6)
    numbers, pixels = game.hud()
    assert pixels == small and numbers[2:5] == [0, 0, -1] and numbers[11] == HEAD, "no hand seen yet: in the view"
    game.say("hands")
    check_above(LEFT, game.hud()[0])
    writer.write(33, 21, small, right)
    check_above(RIGHT, game.hud()[0])
    game.say("lost")
    check_above(RIGHT, game.hud()[0])
    game.say("plain")
    assert game.hud()[1] == small, "a sync that is refused with the hands still works without"
    game.close()
    print("ok: above the left hand, the right one, and where it was last seen")

    writer.clear(ANCHOR_LEFT_WRIST)
    game = Game(Path(arguments[0]), arguments[1:])
    game.say("plain")
    assert game.frame("controls") == "controls 1 1", "the game gets its controls in any case"
    game.say("hands")
    writer.write(33, 21, small, left)
    time.sleep(0.6)
    assert game.hud()[0][11] == HEAD
    game.close()
    writer.close()
    print("ok: a runtime that refuses the hands")


def test_anti_cheat(arguments: list[str]):
    """Next to an anti-cheat the game's controls are never touched, also with a wrist picked before the start."""
    writer = SharedFrameWriter()
    small = picture(33, 21, 200)
    left = Placement(0, 0, 1, 0.3, 0.2, ANCHOR_LEFT_WRIST, 0.08)
    suffix = ".exe" if platform.system() == "Windows" else ""
    alone, hands = "controls 1 1", "controls 3 2"

    def controls(program: str, folder: str = None, file: str = None, windows_program: str = None) -> Game:
        """A new game, started with these things on the disk, after it has set up its controls."""
        root = Path(tempfile.mkdtemp()) / "Some Game"
        if folder:
            (root / folder).mkdir(parents=True)
        if file:
            (root / file).parent.mkdir(parents=True, exist_ok=True)
            (root / file).write_bytes(b"MZ")
        writer.clear(ANCHOR_LEFT_WRIST)
        game = Game(Path(arguments[0]), arguments[1:], root / program)
        if windows_program:
            game.say(f"wine {root / windows_program}")
        game.controls = game.frame("controls")
        return game

    def check_controls(wanted: str, *things, **named):
        game = controls(*things, **named)
        assert game.controls == wanted, f"{things} {named}: {game.controls}"
        game.close()

    deep = f"Project/Binaries/Win64/game{suffix}"
    check_controls(hands, deep)
    check_controls(hands, deep, file="EasyAntiCheat")  # a file, not the folder
    check_controls(hands, deep, folder="Project/Content/BattlEye")
    for folder in ("EasyAntiCheat", "Project/BattlEye", "Project/Binaries/easyanticheat", "Project/Binaries/Win64/BattlEye"):
        check_controls(alone, deep, folder=folder)
    check_controls(hands, f"bin/{deep}", folder="EasyAntiCheat")  # too far up to belong to the game
    check_controls(alone, "StarCitizen.exe")

    game = controls(deep, folder="EasyAntiCheat")
    game.say("hands")
    writer.write(33, 21, small, left)
    time.sleep(0.6)
    numbers, pixels = game.hud()
    assert pixels == small and numbers[2:5] == [0, 0, -1] and numbers[11] == HEAD, "the HUD is there, in the view"
    game.close()

    if platform.system() == "Linux":  # Proton: the program is Wine's, the game is a file it has mapped.
        wine, windows = "proton/wine64-preloader", "drive/Bin64/Game.exe"
        check_controls(hands, wine, file=windows, windows_program=windows)
        check_controls(alone, wine, file=windows, windows_program=windows, folder="drive/EasyAntiCheat")
        check_controls(alone, wine, file="drive/StarCitizen.exe", windows_program="drive/StarCitizen.exe")
        check_controls(alone, wine)
    writer.close()
    print("ok: no hands in a game with an anti-cheat")


def file_version(library: Path) -> str:
    """The version Windows shows for a file."""
    import ctypes

    version = ctypes.WinDLL("version")
    size = version.GetFileVersionInfoSizeW(str(library), None)
    data = ctypes.create_string_buffer(size)
    text, length = ctypes.c_wchar_p(), ctypes.c_uint()
    assert size and version.GetFileVersionInfoW(str(library), 0, size, data), "the library says nothing about itself"
    assert version.VerQueryValueW(
        data, "\\StringFileInfo\\040904b0\\FileVersion", ctypes.byref(text), ctypes.byref(length)
    ), "the library has no version"
    return text.value


def test_version(folder: Path):
    """The library says which Wingman it came with."""
    library = next(path for path in folder.rglob("XrApiLayer_wingman.dll"))
    core = (Path(__file__).resolve().parents[4] / "services" / "system_manager.py").read_text(encoding="utf-8")
    assert f'LOCAL_VERSION = "{file_version(library)}"' in core
    print("ok: the library has Core's version")


def main():
    if platform.system() == "Windows":
        test_version(Path(sys.argv[1]))
    test_wrist(sys.argv[1:])
    test_anti_cheat(sys.argv[1:])
    game = Game(Path(sys.argv[1]), sys.argv[2:])
    assert game.frame() == "game", "without Wingman the game stays as it is"

    writer = SharedFrameWriter()
    first = picture(301, 77, 10)
    writer.write(301, 77, first, Placement(0.1, -0.2, 1.5, 0.6, 0.15))
    time.sleep(0.6)  # The layer looks for Wingman twice a second.
    numbers, pixels = game.hud()
    assert pixels == first
    assert [round(value, 3) for value in numbers] == [301, 77, 0.1, -0.2, -1.5, 0.6, 0.15, 0, 0, 0, 1, HEAD, 1]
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

    for _ in range(2):
        writer.beat()
        assert game.frame("broken") == "refused 2", "the game gets the first error"
        assert game.hud()[1] == small, "and keeps the HUD"
    print("ok: a broken frame of the game's own")

    writer.beat()
    assert game.frame("reject") == "game", "the game's frame gets through without the HUD"
    assert game.frame() == "game", "and the HUD stays away then"
    game.close()

    writer.beat()
    game = Game(Path(sys.argv[1]), sys.argv[2:])
    time.sleep(0.6)
    assert game.hud()[1] == small
    assert [game.frame("broken") for _ in range(3)] == ["refused 2", "refused 2", "refused 1"]
    assert game.frame() == "game", "two refused frames in a row, and the HUD stays away"
    game.close()
    writer.close()
    print("ok: a runtime that refuses the HUD, and a clean end")


if __name__ == "__main__":
    main()
