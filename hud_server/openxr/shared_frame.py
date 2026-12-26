"""Shared-memory frame buffer between the HUD overlay and the OpenXR process.

Format:
  Offset 0:   uint32  width
  Offset 4:   uint32  height
  Offset 8:   uint32  stride  (always width * 4)
  Offset 12:  uint32  sequence  (seqlock: odd while writing, even when committed)
  Offset 16:  uint32  active  (1 = writer active, 0 = shutting down)
  Offset 20:  float32 panel_width_m
  Offset 24:  float32 panel_distance_m
  Offset 28:  float32 panel_vertical_offset_m
  Offset 32:  float32 opacity
  Offset 36:  uint32  anchor_mode  (0 = head, 1 = local)
  Offset 40:  BGRA pixel data  (max 2048 × 2048 × 4 bytes)

Total: HEADER_SIZE + MAX_WIDTH * MAX_HEIGHT * 4 = 16 MB + 40 bytes.

Both ends use the same shared-memory name so Python's SharedMemory can
open it from different processes without any extra IPC.
"""

from __future__ import annotations

import struct
import time
from multiprocessing import shared_memory
from typing import Optional

# ─────────────────────────────── constants ─────────────────────────────── #

SHARED_MEM_NAME = "WingmanAI_HudFrame"

MAX_WIDTH = 2048
MAX_HEIGHT = 2048
HEADER_SIZE = 40                                # 5 × uint32 + 4 × float32 + 1 × uint32
PIXEL_AREA = MAX_WIDTH * MAX_HEIGHT * 4         # BGRA, worst case
TOTAL_SIZE = HEADER_SIZE + PIXEL_AREA           # ≈ 16 MB

_HEADER_FMT = "<IIIIIffffI"                     # little-endian, 40 bytes
_HEADER_LEN = struct.calcsize(_HEADER_FMT)      # 40

ANCHOR_HEAD = 0
ANCHOR_LOCAL = 1


# ─────────────────────────────── writer ─────────────────────────────── #

class SharedFrameWriter:
    """Owned by the HeadsUpOverlay thread in the main WingmanAI process.

    Call ``write(image)`` with a PIL RGBA image after each frame is rendered.
    The image is converted to BGRA and written atomically (sequence is updated
    last so readers never see a partial frame).
    """

    def __init__(self, config: Optional[dict] = None) -> None:
        self._shm: Optional[shared_memory.SharedMemory] = None
        self._sequence: int = 0
        self._panel_width_m: float = 0.4
        self._panel_distance_m: float = 0.5
        self._panel_vertical_offset_m: float = -0.15
        self._opacity: float = 1.0
        self._anchor_mode: int = ANCHOR_HEAD
        if config:
            self.set_config(config)

    def set_config(self, config: dict) -> None:
        """Update VR quad placement/opacity parameters in shared memory."""
        self._panel_width_m = float(config.get("panel_width_m", 0.4))
        self._panel_distance_m = float(config.get("panel_distance_m", 0.5))
        self._panel_vertical_offset_m = float(config.get("panel_vertical_offset_m", -0.15))
        self._opacity = max(0.0, min(1.0, float(config.get("opacity", 1.0))))
        anchor = str(config.get("anchor", "head")).lower()
        self._anchor_mode = ANCHOR_LOCAL if anchor == "local" else ANCHOR_HEAD
        if self._shm is not None:
            # Update the config tail (bytes 20..40) in place without disturbing pixels
            packed_cfg = struct.pack(
                "<ffffI",
                self._panel_width_m,
                self._panel_distance_m,
                self._panel_vertical_offset_m,
                self._opacity,
                self._anchor_mode,
            )
            self._shm.buf[20:HEADER_SIZE] = packed_cfg

    def start(self) -> None:
        """Create (or re-open) the shared-memory region."""
        try:
            # Try to create; if it already exists (leftover), unlink first.
            self._shm = shared_memory.SharedMemory(
                name=SHARED_MEM_NAME, create=True, size=TOTAL_SIZE
            )
        except FileExistsError:
            existing = shared_memory.SharedMemory(name=SHARED_MEM_NAME, create=False)
            existing.unlink()
            existing.close()
            self._shm = shared_memory.SharedMemory(
                name=SHARED_MEM_NAME, create=True, size=TOTAL_SIZE
            )
        # Mark as inactive until the first real frame
        self._write_header(0, 0, 0, 0, active=0)

    def write(self, image) -> None:
        """Write a PIL RGBA image to shared memory.

        The image is converted to BGRA (what OpenXR / D3D prefer) and written
        with the sequence number updated last to signal a complete frame.
        """
        if self._shm is None:
            return

        # Clamp to maximum supported size
        w, h = image.size
        if w > MAX_WIDTH:
            from PIL import Image as _PIL
            image = image.resize((MAX_WIDTH, int(MAX_WIDTH * h / w)), _PIL.Resampling.LANCZOS)
            w, h = image.size
        if h > MAX_HEIGHT:
            from PIL import Image as _PIL
            image = image.resize((int(MAX_HEIGHT * w / h), MAX_HEIGHT), _PIL.Resampling.LANCZOS)
            w, h = image.size

        stride = w * 4

        # Convert RGBA → BGRA in one step
        r, g, b, a = image.split()
        from PIL import Image as _PIL
        bgra = _PIL.merge("RGBA", (b, g, r, a))
        pixel_bytes = bgra.tobytes()

        # Seqlock: odd sequence = write in progress, even = committed.
        self._write_header(w, h, stride, self._sequence + 1, active=1)
        buf = self._shm.buf
        buf[HEADER_SIZE: HEADER_SIZE + len(pixel_bytes)] = pixel_bytes
        self._sequence += 2
        self._write_header(w, h, stride, self._sequence, active=1)

    def clear(self) -> None:
        """Signal that no HUD windows are currently visible."""
        if self._shm is None:
            return
        self._sequence += 2
        self._write_header(0, 0, 0, self._sequence, active=1)

    def stop(self) -> None:
        """Signal shutdown and release the shared-memory region."""
        if self._shm is None:
            return
        try:
            self._write_header(0, 0, 0, 0, active=0)
        except Exception:
            pass
        try:
            self._shm.unlink()
        except Exception:
            pass
        try:
            self._shm.close()
        except Exception:
            pass
        self._shm = None

    def _write_header(self, w: int, h: int, stride: int, seq: int, active: int) -> None:
        if self._shm is None:
            return
        packed = struct.pack(
            _HEADER_FMT,
            w,
            h,
            stride,
            seq,
            active,
            self._panel_width_m,
            self._panel_distance_m,
            self._panel_vertical_offset_m,
            self._opacity,
            self._anchor_mode,
        )
        self._shm.buf[:HEADER_SIZE] = packed


# ─────────────────────────────── reader ─────────────────────────────── #

class SharedFrameReader:
    """Used by the OpenXR overlay subprocess to read frames from the HUD.

    Call ``open()`` once (blocks until shared memory appears or times out),
    then poll ``read()`` each render cycle.
    """

    def __init__(self) -> None:
        self._shm: Optional[shared_memory.SharedMemory] = None
        self._last_seq: int = 0

    def open(self, timeout: float = 10.0) -> bool:
        """Attach to the shared-memory region created by SharedFrameWriter.

        Returns True if attached within *timeout* seconds, False otherwise.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                self._shm = shared_memory.SharedMemory(
                    name=SHARED_MEM_NAME, create=False
                )
                return True
            except FileNotFoundError:
                time.sleep(0.1)
        return False

    @property
    def active(self) -> bool:
        """True while the writer has not signalled shutdown."""
        if self._shm is None:
            return False
        active_val = struct.unpack_from("<I", self._shm.buf, 16)[0]
        return active_val != 0

    def read(self) -> Optional[tuple]:
        """Return ``(width, height, stride, pixel_bytes)`` if a new frame is
        available since the last call, otherwise ``None``.

        Returns ``None`` also when inactive or not yet open.
        """
        if self._shm is None:
            return None

        w, h, stride, seq, active, *_ = struct.unpack_from(_HEADER_FMT, self._shm.buf, 0)

        if active == 0:
            return None
        if seq & 1:
            return None  # odd sequence: writer is mid-frame
        if seq == self._last_seq:
            return None  # no new frame

        if w == 0 or h == 0:
            self._last_seq = seq
            return 0, 0, 0, None  # HUD is cleared/hidden

        pixel_size = stride * h
        if HEADER_SIZE + pixel_size > TOTAL_SIZE:
            self._last_seq = seq
            return None  # sanity check

        # Copy out, then confirm the writer did not start another frame during the copy.
        # On a mismatch the frame is torn; _last_seq stays put so the next call retries.
        pixels = bytes(self._shm.buf[HEADER_SIZE: HEADER_SIZE + pixel_size])
        seq_after = struct.unpack_from("<I", self._shm.buf, 12)[0]
        if seq_after != seq:
            return None

        self._last_seq = seq
        return w, h, stride, pixels

    def close(self) -> None:
        if self._shm is None:
            return
        try:
            self._shm.close()
        except Exception:
            pass
        self._shm = None
