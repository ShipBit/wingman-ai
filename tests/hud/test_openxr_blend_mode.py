"""Tests for OpenXR environment blend mode selection (no headset needed)."""

from hud_server.openxr.blend_mode import choose_blend_mode


def test_prefers_opaque_for_vr():
    assert choose_blend_mode(["ALPHA_BLEND", "OPAQUE"]) == "OPAQUE"


def test_falls_back_to_alpha_blend_when_opaque_missing():
    assert choose_blend_mode(["ALPHA_BLEND"]) == "ALPHA_BLEND"


def test_returns_none_when_no_supported_mode():
    assert choose_blend_mode(["ADDITIVE"]) is None
    assert choose_blend_mode([]) is None
