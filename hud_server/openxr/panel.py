"""Puts the HUD's windows together into the one picture that hangs in VR."""

from math import sqrt
from time import perf_counter
from typing import Callable, Iterable, Tuple

from PIL import Image

from hud_server.openxr.shared_frame import (
    ANCHOR_HEAD,
    ANCHOR_LEFT_WRIST,
    ANCHOR_RIGHT_WRIST,
    ANCHOR_WORLD,
    MAX_PIXELS,
    MAX_SIDE,
    Placement,
    SharedFrameWriter,
)

Window = Tuple[Image.Image, int, int, int]
"""Picture, position on the HUD's screen, opacity (0 to 255)."""

ANCHORS = {
    "head": ANCHOR_HEAD, "world": ANCHOR_WORLD, "left_wrist": ANCHOR_LEFT_WRIST, "right_wrist": ANCHOR_RIGHT_WRIST,
}

ABOVE_HAND_M = 0.08
"""Between a hand and the HUD above it: clear of the fingers and the controller."""


class HudPanel:
    """The HUD's screen as a flat panel in VR. Only the part with windows in it is shared, at its place on the
    screen: a window keeps its size and position when another one comes or goes."""

    EDGE = 2
    """Clear pixels around the picture: the headset blends its edge with what lies next to it."""

    REST = 3
    """After a picture, the panel rests this many times as long as the picture took. Two windows in opposite corners
    of a 4K screen take 30 ms, and the HUD on the monitor waits for that."""

    def __init__(self, config: dict, writer: SharedFrameWriter = None, clock: Callable[[], float] = perf_counter):
        self._writer = writer or SharedFrameWriter()
        self._clock = clock
        self._rest_until = 0.0
        self._shown = None
        self.configure(config)

    def configure(self, config: dict) -> None:
        self._config = dict(config)

    def close(self) -> None:
        self._writer.close()

    def show(self, windows: Iterable[Window], screen: Tuple[int, int]) -> None:
        """Called with every frame of the HUD; shares a new picture only when something changed."""
        windows = [window for window in windows if window[3] > 0]
        config = self._config
        # Every drawing is a new image, so identity tells a new picture. Holding on to them keeps the ids unique.
        state = (windows, screen, config)
        started = self._clock()
        if started < self._rest_until or (self._shown and self._same(self._shown, state)):
            self._writer.beat()
            return
        self._shown = state
        self._share(*state)
        now = self._clock()
        self._rest_until = now + self.REST * (now - started)

    def _share(self, windows: list, screen: Tuple[int, int], config: dict) -> None:
        opacity = config["opacity"]
        if not windows or opacity <= 0:
            self._writer.clear(ANCHORS[config["anchor"]])
            return

        left = min(x for _, x, _, _ in windows) - self.EDGE
        top = min(y for _, _, y, _ in windows) - self.EDGE
        right = max(x + image.width for image, x, _, _ in windows) + self.EDGE
        bottom = max(y + image.height for image, _, y, _ in windows) + self.EDGE
        picture = Image.new("RGBA", (right - left, bottom - top))
        for image, x, y, alpha in windows:
            alpha = round(alpha * opacity)
            if alpha < 255:
                image = image.copy()
                image.putalpha(image.getchannel("A").point([value * alpha // 255 for value in range(256)]))
            picture.alpha_composite(image, (x - left, y - top))

        width, height = picture.size
        shrink = min(1.0, sqrt(MAX_PIXELS / (width * height)), MAX_SIDE / width, MAX_SIDE / height)
        if shrink < 1.0:
            picture = picture.resize(
                (max(1, int(width * shrink)), max(1, int(height * shrink))), Image.Resampling.BILINEAR
            )

        meters = config["panel_width_m"] / screen[0]
        placement = Placement(
            x=((left + right) / 2 - screen[0] / 2) * meters,
            y=(screen[1] / 2 - (top + bottom) / 2) * meters + config["panel_vertical_offset_m"],
            distance=config["panel_distance_m"],
            width=width * meters,
            height=height * meters,
            anchor=ANCHORS[config["anchor"]],
            above_hand=ABOVE_HAND_M + config["panel_vertical_offset_m"],
        )
        self._writer.write(*picture.size, picture.tobytes(), placement)

    @staticmethod
    def _same(before: tuple, now: tuple) -> bool:
        return (
            before[1:] == now[1:]
            and len(before[0]) == len(now[0])
            and all(a[0] is b[0] and a[1:] == b[1:] for a, b in zip(before[0], now[0]))
        )
