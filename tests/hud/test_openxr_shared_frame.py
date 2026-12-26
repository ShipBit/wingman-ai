"""Tests for the OpenXR shared frame buffer: torn-frame protection (no headset needed)."""

import threading

from PIL import Image

from hud_server.openxr.shared_frame import SharedFrameReader, SharedFrameWriter


def test_frame_in_progress_is_not_read():
    """An odd sequence means the writer is mid-frame, so the reader must skip it."""
    writer = SharedFrameWriter()
    writer.start()
    reader = SharedFrameReader()
    try:
        assert reader.open(timeout=2.0) is True
        writer.write(Image.new("RGBA", (4, 4), (10, 20, 30, 255)))
        assert reader.read() is not None

        # Simulate the writer starting a new frame: header marked odd, pixels not committed.
        writer._write_header(4, 4, 16, writer._sequence + 1, active=1)
        assert reader.read() is None
    finally:
        reader.close()
        writer.stop()


def test_concurrent_writes_never_return_torn_frames():
    """Every frame the reader returns must be a single uniform colour, never a mix of two frames."""
    frames = [Image.new("RGBA", (32, 32), (v, v, v, 255)) for v in range(1, 200)]
    writer = SharedFrameWriter()
    writer.start()
    reader = SharedFrameReader()
    try:
        assert reader.open(timeout=2.0) is True

        def produce():
            for image in frames:
                writer.write(image)

        thread = threading.Thread(target=produce)
        thread.start()
        seen = 0
        while thread.is_alive() or seen == 0:
            frame = reader.read()
            if frame is None or frame[3] is None:
                continue
            w, h, _stride, pixels = frame
            assert pixels == bytes(pixels[:4]) * (w * h)
            seen += 1
        thread.join()
        assert seen > 0
    finally:
        reader.close()
        writer.stop()
