"""OpenXR overlay support for the WingmanAI HUD.

This package provides an optional OpenXR display path that renders the HUD
as a quad layer inside any running OpenXR session (SteamVR, Oculus, etc.).

The implementation is pure Python using pyopenxr, which wraps the system's
OpenXR loader DLL/SO with ctypes bindings. No compiled code is needed.

Architecture:
  HudServer (main process)
    └── HeadsUpOverlay (overlay thread)
          └── SharedFrameWriter  ──shared memory──►  OpenXrOverlayProcess
                                                         └── OpenXR session
                                                               └── XrCompositionLayerQuad

The OpenXR process is spawned as a subprocess so that its blocking
xrWaitFrame render loop does not affect the rest of WingmanAI.
"""
