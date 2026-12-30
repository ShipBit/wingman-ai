"""The mouse hook on Windows is called for every movement, thousands of times a second with a gaming mouse. It lets
them through at once and reports only buttons and the wheel. Windows' own functions are stand-ins here."""

import ctypes
import ctypes.wintypes  # noqa: F401 - the module under test reads it from ctypes
import importlib.util
import queue
from types import SimpleNamespace

import pytest

import mouse.mouse as mouse_library

WM_MOUSEMOVE, WM_MOUSEWHEEL, WM_XBUTTONDOWN = 0x200, 0x20A, 0x20B


class User32:
    def __init__(self):
        self.passed_on = []
        self.hook = None

    def __getattr__(self, name):
        def function(*arguments):
            if name == "SetWindowsHookExA":
                self.hook = arguments[1]
            if name == "CallNextHookEx":
                self.passed_on.append(arguments[2])
            return 1  # GetMessageW: the message that ends the loop of listen()

        setattr(self, name, function)
        return function


@pytest.fixture
def windows(monkeypatch):
    user32 = User32()
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_k: user32, raising=False)
    path = mouse_library.__path__[0] + "/_winmouse.py"
    spec = importlib.util.spec_from_file_location("mouse.mouse._winmouse_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.atexit, "register", lambda *_a: None)
    events = queue.Queue()
    module.listen(events)

    def send(message, data=0):
        struct = module.MSLLHOOKSTRUCT(10, 20, data, 0, 0, 0)
        user32.hook(0, message, ctypes.pointer(struct))
        return None if events.empty() else events.get()

    return SimpleNamespace(module=module, user32=user32, send=send)


def test_movements_go_through_without_an_event(windows):
    assert windows.send(WM_MOUSEMOVE) is None
    assert windows.user32.passed_on == [WM_MOUSEMOVE]


def test_buttons_and_wheel_are_still_reported(windows):
    down = windows.send(WM_XBUTTONDOWN, 0x10000)
    assert (down.event_type, down.button) == ("down", "x")
    assert windows.send(WM_MOUSEWHEEL, 120 << 16).delta == 1.0


def test_movements_are_reported_to_who_asks(windows, monkeypatch):
    monkeypatch.setattr(windows.module, "report_moves", True)
    moved = windows.send(WM_MOUSEMOVE)
    assert (moved.x, moved.y) == (10, 20)
