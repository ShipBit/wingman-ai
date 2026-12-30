"""The cheap look at the system's audio devices, with a stand-in for winmm."""

from services.audio import system_devices as module


class WinMM:
    def __init__(self, outputs, inputs, preferred=0):
        self.names = {"waveOut": outputs, "waveIn": inputs}
        self.preferred = preferred

    def __getattr__(self, name):
        kind = "waveOut" if name.startswith("waveOut") else "waveIn"
        call = name[len(kind):]

        def count():
            return len(self.names[kind])

        def caps(number, target, size):
            assert size.value == {"waveOut": 84, "waveIn": 80}[kind]
            text = self.names[kind][number.value].encode("utf-16-le")
            units = [int.from_bytes(text[i:i + 2], "little") for i in range(0, len(text), 2)]
            target._obj.szPname[: len(units)] = units

        def message(_mapper, _message, target, _status):
            target._obj.value = self.preferred

        return {"GetNumDevs": count, "GetDevCapsW": caps, "Message": message}[call]


def test_names_order_and_the_default_are_all_told_apart():
    before = module._windows(WinMM(["Lautsprecher", "Kopfhörer"], ["Mikrofon"]))
    assert before == ((("Lautsprecher", "Kopfhörer"), 0), (("Mikrofon",), 0))
    assert module._windows(WinMM(["Lautsprecher", "Kopfhörer"], ["Mikrofon"])) == before
    assert module._windows(WinMM(["Kopfhörer", "Lautsprecher"], ["Mikrofon"])) != before
    assert module._windows(WinMM(["Lautsprecher", "Kopfhörer"], ["Mikrofon"], 1)) != before


def test_a_system_that_fails_to_answer_is_no_error(monkeypatch):
    monkeypatch.setattr(module.platform, "system", lambda: "Windows")
    monkeypatch.setattr(module.ctypes, "WinDLL", None, raising=False)
    assert module.system_devices() is None
