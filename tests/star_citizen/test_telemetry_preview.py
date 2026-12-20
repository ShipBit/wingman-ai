"""Sample telemetry per mode and situation, for building cockpits without the game."""

import pytest

from services.sc_telemetry import live, preview
from services.sc_telemetry.situation import detect_mode, panels


@pytest.mark.parametrize(("mode", "situation"), preview.states())
def test_each_state_has_a_preview_the_detection_agrees_with(mode, situation):
    frame = preview.frame(mode, situation)
    assert detect_mode(frame) == mode
    groups = {group["id"] for group in live.view(frame)}
    panel = next(p for p in panels() if p["mode"] == mode and p["situation"] == situation)
    assert panel["groups"][0]["group"] in groups  # the panel's main instrument has values


def test_previews_cover_every_state_and_reject_others():
    assert set(preview.states()) == set(preview.MOMENTS)
    with pytest.raises(ValueError):
        preview.frame("ship", "mining")
