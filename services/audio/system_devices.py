"""What the operating system says about its audio devices right now, without
PortAudio: PortAudio reads its list once and keeps it.

Only good for noticing that something changed. It costs a few calls into the
system, no stream and no driver is opened, so it may run before every line a
wingman speaks. None where the system offers no cheap answer (Linux): the list
is then read again only after a device failed.
"""

import ctypes
import platform
from typing import Optional

_WAVE_MAPPER = -1
_DRVM_MAPPER_PREFERRED_GET = 0x2015


class _WaveCaps(ctypes.Structure):
    """The start of WAVEOUTCAPSW and WAVEINCAPSW, with room for the longer."""

    _fields_ = [
        ("wMid", ctypes.c_uint16),
        ("wPid", ctypes.c_uint16),
        ("vDriverVersion", ctypes.c_uint32),
        ("szPname", ctypes.c_uint16 * 32),  # UTF-16, two bytes on every system
        ("rest", ctypes.c_uint32 * 3),
    ]

    @property
    def name(self) -> str:
        return bytes(self.szPname).decode("utf-16-le", "replace").split("\0")[0]


_OUT_CAPS_SIZE = 84  # WAVEOUTCAPSW
_IN_CAPS_SIZE = 80  # WAVEINCAPSW


def _windows(winmm) -> tuple:
    """The names in their order, and which one is the default. The order
    matters: MME knows a device only by its number, and a headset that is
    plugged in moves the numbers of the others."""
    result = []
    for kind, size in (("waveOut", _OUT_CAPS_SIZE), ("waveIn", _IN_CAPS_SIZE)):
        names = []
        for number in range(getattr(winmm, f"{kind}GetNumDevs")()):
            caps = _WaveCaps()
            getattr(winmm, f"{kind}GetDevCapsW")(
                ctypes.c_size_t(number), ctypes.byref(caps), ctypes.c_uint(size)
            )
            names.append(caps.name)
        preferred, status = ctypes.c_uint32(0xFFFFFFFF), ctypes.c_uint32(0)
        getattr(winmm, f"{kind}Message")(
            ctypes.c_void_p(_WAVE_MAPPER),
            ctypes.c_uint(_DRVM_MAPPER_PREFERRED_GET),
            ctypes.byref(preferred),
            ctypes.byref(status),
        )
        result.append((tuple(names), preferred.value))
    return tuple(result)


class _PropertyAddress(ctypes.Structure):
    _fields_ = [
        ("selector", ctypes.c_uint32),
        ("scope", ctypes.c_uint32),
        ("element", ctypes.c_uint32),
    ]


def _macos(core_audio) -> tuple:
    """The device IDs, and the default input and output."""
    result = []
    for selector in (b"dev#", b"dIn ", b"dOut"):
        address = _PropertyAddress(
            int.from_bytes(selector, "big"), int.from_bytes(b"glob", "big"), 0
        )
        size = ctypes.c_uint32(0)
        system = ctypes.c_uint32(1)
        args = (system, ctypes.byref(address), ctypes.c_uint32(0), None, ctypes.byref(size))
        if core_audio.AudioObjectGetPropertyDataSize(*args):
            return ()
        ids = (ctypes.c_uint32 * (size.value // 4))()
        if core_audio.AudioObjectGetPropertyData(*args, ids):
            return ()
        result.append(tuple(ids[: size.value // 4]))
    return tuple(result)


def system_devices() -> Optional[tuple]:
    try:
        system = platform.system()
        if system == "Windows":
            return _windows(ctypes.WinDLL("winmm"))
        if system == "Darwin":
            path = "/System/Library/Frameworks/CoreAudio.framework/CoreAudio"
            return _macos(ctypes.CDLL(path)) or None
    except Exception:
        pass
    return None
