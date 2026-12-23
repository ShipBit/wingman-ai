"""What reaches the session log. Users post it when they ask for help, so no key and no user name may be in it,
whichever way a line came: Printr, or stdout and stderr."""

import io
import logging
import os
from logging.handlers import RotatingFileHandler

import pytest

from api.enums import LogType
from services import error_reporting
from services.printr import Printr, StreamToLogger
from services.secret_keeper import SecretKeeper

STORED = "my-own-secret-value"


def through_printr(text):
    Printr().print(text, color=LogType.INFO, server_only=True)


def through_stream(text):
    StreamToLogger(Printr().logger, logging.ERROR, io.StringIO()).write(text + "\n")


both_ways = pytest.mark.parametrize("write", [through_printr, through_stream])


@pytest.fixture
def log():
    """Reads what the real handler of the log file writes, without the file."""
    # pytest adds handlers of its own.
    [handler] = [h for h in Printr().logger.handlers if isinstance(h, RotatingFileHandler)]
    written = io.StringIO()
    before = handler.setStream(written)
    yield written.getvalue
    handler.setStream(before)


@pytest.fixture
def secrets(monkeypatch):
    keeper = object.__new__(SecretKeeper)
    keeper.secrets = {"custom": STORED}
    monkeypatch.setattr(SecretKeeper, "_instance", keeper)
    return keeper.secrets


@both_ways
@pytest.mark.parametrize(
    "text, gone",
    [
        (f"401: wrong key {STORED}", STORED),
        ("Incorrect API key provided: sk-proj-abcdefghijklmnopqrstuv", "abcdefghijklmnopqrstuv"),
        ("Authorization: Bearer abcdefghijklmnop", "abcdefghijklmnop"),
        ("GET https://x.io/v1?api_key=abcdefgh&n=1", "abcd"),
        (r"saved C:\Users\larse\AppData\x.yaml", "larse"),
        ("saved /home/larse/.config/x.yaml", "larse"),
        (f"saved {os.path.expanduser('~')}/x.yaml", os.path.expanduser("~")),
    ],
)
def test_keys_and_user_names_do_not_reach_the_log(log, secrets, write, text, gone):
    write(text)
    assert gone not in log()
    # The line itself is there, with what support needs to know.
    assert text.split()[0] in log()


@both_ways
def test_a_secret_counts_from_the_moment_it_is_stored_or_changed(log, secrets, write):
    secrets["custom"] = "changed-secret-value"
    secrets["new"] = "changed-secret-value-and-more"
    write("a changed-secret-value b changed-secret-value-and-more c")
    assert log().endswith("a [secret] b [secret] c\n")


@both_ways
def test_a_line_that_cannot_be_cleaned_is_left_out(log, monkeypatch, write):
    def broken(*_):
        raise RuntimeError("broken")

    monkeypatch.setattr(error_reporting, "_scrub_text", broken)
    write(f"key {STORED}")
    assert STORED not in log() and "line left out" in log()


@both_ways
def test_an_ordinary_line_stays_as_it_is(log, secrets, write):
    write("[SC Telemetry] 100% of 3 files: https://api.example.com/Users/123?page=2")
    assert log().endswith(" - [SC Telemetry] 100% of 3 files: https://api.example.com/Users/123?page=2\n")
