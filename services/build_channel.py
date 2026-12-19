"""The update channel this build of Core ships on: "internal", "unstable" or "production".

CI writes it before PyInstaller runs (scripts/set_build_channel.py), from the
channel the build was started for. A source checkout says "internal", so a
developer sees everything that is built. services/features.py decides by it
which features this build offers.

internal is a few chosen testers before unstable: it offers what unstable
offers and the features not released on unstable yet.
"""

CHANNEL = "internal"
