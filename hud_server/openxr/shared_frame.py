"""The shared memory that carries the HUD's picture into a VR game. The reader is layer/shared_frame.h."""

import struct
import threading
from dataclasses import dataclass
from multiprocessing import shared_memory

SHARED_MEM_NAME = "WingmanAI_HudFrame"
MAGIC = 0x31485857
MAX_PIXELS = 2048 * 2048
MAX_SIDE = 4096

# magic, sequence, heartbeat, anchor, width, height, x, y, distance, panel width, panel height, above hand, reserved
HEADER = struct.Struct("<6I6f16x")
SEQUENCE_OFFSET = 4
HEARTBEAT_OFFSET = 8
TOTAL_SIZE = HEADER.size + MAX_PIXELS * 4

ANCHOR_HEAD = 0
ANCHOR_WORLD = 1
ANCHOR_LEFT_WRIST = 2
ANCHOR_RIGHT_WRIST = 3


@dataclass(frozen=True)
class Placement:
    """Where the picture hangs, in meters from the middle of the view. On a wrist that is the place for a game that
    gives no hands; with hands, `above_hand` is the way from the hand up to the picture's lower edge."""

    x: float
    y: float
    distance: float
    width: float
    height: float
    anchor: int = ANCHOR_HEAD
    above_hand: float = 0.0



class SharedFrameWriter:
    """Shares one picture at a time. The sequence number is odd while a picture is being written, so the game
    never shows half of one. The heartbeat tells it that Wingman still runs."""

    def __init__(self):
        self._lock = threading.Lock()
        try:
            self._shm = shared_memory.SharedMemory(SHARED_MEM_NAME, create=True, size=TOTAL_SIZE)
        except FileExistsError:
            # A game still holds the memory of an earlier run. Go on in it, the game sees the new pictures then.
            self._shm = shared_memory.SharedMemory(SHARED_MEM_NAME)
        _, sequence, heartbeat, *_ = HEADER.unpack_from(self._shm.buf)
        self._sequence = (sequence + 1) & 0xFFFFFFFE
        self._heartbeat = heartbeat
        self.clear()

    def write(self, width: int, height: int, rgba: bytes, placement: Placement) -> None:
        self._write(width, height, rgba, placement)

    def clear(self, anchor: int = ANCHOR_HEAD) -> None:
        """Nothing to see. The anchor is told all the same: a game that starts now asks for the hands or not."""
        self._write(0, 0, b"", Placement(0.0, 0.0, 1.0, 0.0, 0.0, anchor))

    def beat(self) -> None:
        with self._lock:
            if self._shm:
                self._heartbeat = self._heartbeat % 0xFFFFFFFF + 1
                struct.pack_into("<I", self._shm.buf, HEARTBEAT_OFFSET, self._heartbeat)

    def close(self) -> None:
        self.clear()
        with self._lock:
            if self._shm:
                self._shm.close()
                self._shm.unlink()
                self._shm = None

    def _write(self, width: int, height: int, rgba: bytes, placement: Placement) -> None:
        with self._lock:
            if not self._shm:
                return
            buffer = self._shm.buf
            struct.pack_into("<I", buffer, SEQUENCE_OFFSET, self._sequence | 1)
            buffer[HEADER.size : HEADER.size + len(rgba)] = rgba
            self._heartbeat = self._heartbeat % 0xFFFFFFFF + 1
            done = (self._sequence + 2) & 0xFFFFFFFF
            HEADER.pack_into(
                buffer, 0, MAGIC, self._sequence | 1, self._heartbeat, placement.anchor, width, height,
                placement.x, placement.y, placement.distance, placement.width, placement.height,
                placement.above_hand,
            )
            struct.pack_into("<I", buffer, SEQUENCE_OFFSET, done)
            self._sequence = done
