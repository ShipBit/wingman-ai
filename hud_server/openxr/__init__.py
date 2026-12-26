"""The HUD in VR, for games that use OpenXR on Windows and Linux.

Only one program can show something in a headset, so the picture has to come from inside the game. That is what
OpenXR's API layers are for: `layer/` is a small library the game's OpenXR loader puts between the game and the headset.
It takes the HUD's picture from shared memory and lays it over the game's.

    overlay thread -> HudPanel (panel.py) -> SharedFrameWriter (shared_frame.py) -> layer/ inside the game

layer_registration.py tells the system about the layer, and takes it away again when the setting is off.
"""
