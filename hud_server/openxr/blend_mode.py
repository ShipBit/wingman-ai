"""Choose the OpenXR environment blend mode for the HUD quad.

Kept free of pyopenxr imports so it can be unit tested without a headset.
Names match the XrEnvironmentBlendMode enum members.
"""

from __future__ import annotations

from typing import Iterable, Optional

# Preference order for a VR headset. OPAQUE is the right mode for VR: the quad's own
# alpha still composites over the rendered scene. ALPHA_BLEND is only a fallback for
# runtimes that do not offer OPAQUE. ADDITIVE is deliberately not used.
_PREFERENCE = ("OPAQUE", "ALPHA_BLEND")


def choose_blend_mode(available: Iterable[str]) -> Optional[str]:
    """Return the preferred blend mode name from *available*, or None if none is usable."""
    offered = set(available)
    for name in _PREFERENCE:
        if name in offered:
            return name
    return None
