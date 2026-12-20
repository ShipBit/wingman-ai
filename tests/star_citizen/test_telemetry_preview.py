"""Sample telemetry per view and focus, for building cockpits without the game."""

import pytest

from services.sc_telemetry import live, preview, situation


@pytest.mark.parametrize(("view", "focus"), preview.states())
def test_each_state_has_a_preview_the_detection_agrees_with(view, focus):
    frame = preview.frame(view, focus)
    assert situation.detect_view(frame) == view
    groups = {group["id"] for group in live.view(frame)}
    panel = next(p for p in situation.panels() if p["view"] == view and p["focus"] == focus)
    assert panel["groups"][0]["group"] in groups  # the panel's main instrument has values


def test_previews_cover_every_state_and_reject_others():
    assert set(preview.states()) == set(preview.MOMENTS)
    with pytest.raises(ValueError):
        preview.frame("ship", "mining")
