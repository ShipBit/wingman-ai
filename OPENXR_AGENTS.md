# OpenXR HUD Implementation & Verification Guide

This document explains how OpenXR VR HUD support works in `wingman-ai` on branch `allow_openxr_display_of_hud`, what was built, and what to double-check and test.

---

## 1. Goal & Core Design

When the user has the flat-screen HUD enabled (`hud_server.enabled: true`) and OpenXR enabled (`hud_server.openxr.enabled: true`, **enabled by default**), Wingman AI should automatically display its HUD inside VR applications without requiring any third-party overlay tools.

### Why an Implicit OpenXR API Layer is Used on Windows
Standard Windows OpenXR runtimes (SteamVR, Meta/Oculus Link, Virtual Desktop, WMR) only allow **one** foreground `XrSession` to present layers to the HMD and do **not** implement `XR_EXTX_overlay`. A standalone second OpenXR client (`openxr_overlay.py`) cannot reliably composite over an active VR game on Windows.

Therefore, Wingman AI uses two complementary paths backed by the same shared-memory framebuffer:

1. **Windows (Primary): Implicit OpenXR API Layer (`XrApiLayer_wingman.dll`)**
   - Registered per-user in `HKCU\Software\Khronos\OpenXR\1\ApiLayers\Implicit` (no admin rights needed).
   - Loaded automatically by the Khronos OpenXR Loader into any OpenXR game/app.
   - Intercepts `xrEndFrame`, reads `WingmanAI_HudFrame` shared memory, uploads changed BGRA frames to a swapchain on the game's own graphics device (**D3D11**, **D3D12**, or **OpenGL**), and appends an `XrCompositionLayerQuad`.
   - When Wingman AI is not running (`active == 0`) or no HUD windows are visible (`width == 0` / `height == 0`), the layer passes `xrEndFrame` straight through with zero quad submitted.

2. **Non-Windows / Fallback: Standalone Subprocess (`hud_server/openxr/openxr_overlay.py`)**
   - Used on Linux (e.g. Monado) or on Windows if `XrApiLayer_wingman.dll` is missing/fails registration.
   - Spawned via `OpenXrProcessLauncher` (`python -m hud_server.openxr.openxr_overlay` or `WingmanAiCore.exe --openxr-overlay`).

---

## 2. End-to-End Data Flow

```text
HeadsUpOverlay (hud_server/overlay/overlay.py)
  │  renders visible HUD windows into PIL RGBA image (or clear() when none visible)
  ▼
SharedFrameWriter (hud_server/openxr/shared_frame.py)
  │  converts RGBA → BGRA, writes seqlock header + pixels to "WingmanAI_HudFrame"
  ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ Shared Memory: "WingmanAI_HudFrame" (40-byte header + max 2048×2048×4)  │
│  [0..3]   uint32  width                                                 │
│  [4..7]   uint32  height                                                │
│  [8..11]  uint32  stride (width * 4)                                    │
│  [12..15] uint32  sequence (seqlock: odd = writing, even = committed)   │
│  [16..19] uint32  active (1 = writer active, 0 = shutting down)         │
│  [20..23] float32 panel_width_m                                         │
│  [24..27] float32 panel_distance_m                                      │
│  [28..31] float32 panel_vertical_offset_m                               │
│  [32..35] float32 opacity                                               │
│  [36..39] uint32  anchor_mode (0 = head / VIEW, 1 = local / LOCAL)      │
│  [40..]   uint8[] BGRA pixels                                           │
└─────────────────────────────────────────────────────────────────────────┘
  │
  ├─► Windows: XrApiLayer_wingman.dll (loaded inside VR game via HKCU registry)
  │     Reads header + pixels in xrEndFrame → uploads to D3D11/D3D12/GL swapchain
  │     → appends XrCompositionLayerQuad to frame_end_info->layers
  │
  └─► Linux / Fallback: openxr_overlay.py subprocess via SharedFrameReader
        Reads frames → creates own OpenXR session → submits XrCompositionLayerQuad
```

---

## 3. Key Files

### Python / HUD Server Integration
- `hud_server/openxr/shared_frame.py` — `SharedFrameWriter` and `SharedFrameReader` for `"WingmanAI_HudFrame"` (40-byte header + seqlock + `clear()` + `set_config()`).
- `hud_server/openxr/layer_registration.py` — Windows registry/file installer:
  - Copies `XrApiLayer_wingman.dll` to `%LOCALAPPDATA%\WingmanAI\openxr\XrApiLayer_wingman.<sha256[:12]>.dll` (content-hashed filename prevents `PermissionError` if a running VR game holds an older DLL open).
  - Prunes unused older DLLs.
  - Writes BOM-free UTF-8 `XrApiLayer_wingman.json` (`library_path: ".\XrApiLayer_wingman.<hash>.dll"`).
  - Sets `HKCU\Software\Khronos\OpenXR\1\ApiLayers\Implicit` value `<manifest_path>` to `REG_DWORD 0`.
  - `unregister_layer()` deletes that registry value when OpenXR is disabled.
- `hud_server/openxr/openxr_overlay.py` — Standalone `pyopenxr` overlay process (D3D11/OpenGL).
- `hud_server/openxr/process_launcher.py` — Subprocess manager (`--openxr-overlay` in frozen mode, `-m hud_server.openxr.openxr_overlay` in dev mode).
- `hud_server/server.py` — `HudServer._start_xr_overlay()`, `_stop_xr_overlay()`, `update_openxr_settings()`.
- `hud_server/overlay/overlay.py` — `set_xr_writer()`, `_flush_to_xr()` compositing visible HUD windows into shared memory and calling `clear()` when all windows are hidden.
- `hud_server/validation.py` — Validates `hud_server.openxr` settings dict/model.
- `wingman_core.py` — Passes `openxr` config into `hud_server.start()` and handles dynamic settings updates.
- `main.py` — Handles `--openxr-overlay` CLI entrypoint for frozen builds.

### Native OpenXR API Layer (C++)
- `hud_server/openxr/layer/layer.cpp` — Implicit OpenXR API layer (`xrNegotiateLoaderApiLayerInterface`, `xrCreateApiLayerInstance`, `xrCreateSession`, `xrDestroySession`, `xrEndFrame`). Supports D3D11 (`UpdateSubresource`), D3D12 (upload heap + `CopyTextureRegion` + fence), and OpenGL (`glTexSubImage2D`).
- `hud_server/openxr/layer/CMakeLists.txt` — CMake build (fetches Khronos OpenXR-SDK headers or uses `-DOPENXR_SDK_PATH=...`, links `d3d11`, `d3d12`, `dxgi`, `opengl32`, static CRT `/MT`).
- `hud_server/openxr/layer/XrApiLayer_wingman.json` — Layer manifest (`XR_APILAYER_WINGMAN_hud`, disable env var `WINGMAN_XR_DISABLE`).
- `hud_server/openxr/bin/win64/` — Prebuilt `XrApiLayer_wingman.dll` and `XrApiLayer_wingman.json` for local dev runs.

### Config, API, Build & CI
- `api/interface.py` — `HudOpenXrSettings` model on `HudServerSettings.openxr`.
- `templates/configs/settings.yaml` — Default `hud_server.openxr` block (`enabled: true`, `panel_width_m: 0.4`, `panel_distance_m: 0.5`, `panel_vertical_offset_m: -0.15`, `anchor: "head"`, `refresh_hz: 10`, `opacity: 1.0`).
- `services/migrations/migration_3214_to_3215.py` — Adds default `openxr` settings to existing configs.
- `requirements.txt` — `pyopenxr==1.1.6501`, `glfw>=2.7.0`, `PyOpenGL>=3.1.0` guarded with `; sys_platform != 'darwin'`.
- `WingmanAiCore.spec` — Bundles `hud_server/openxr/bin/win64` on `win32` and `hiddenimports`/`collect_all` for `xr`, `pyopenxr`, `glfw`, `OpenGL`.
- `.github/workflows/release-windows.yml` — Runs CMake to build `XrApiLayer_wingman.dll` before PyInstaller.

---

## 4. Checklist for Reviewing Agent

Please double-check the following areas against Wingman AI's conventions and runtime lifecycle:

1. **Migration & Versioning (`AGENTS.md` rule)**
   - Verify whether `3.2.15` (`LOCAL_VERSION` in `services/system_manager.py`) has already shipped to testers. If `3.2.15` is already out, bump the version with `python scripts/bump_version.py <version>` and move the `openxr` config migration into the new migration step.
2. **Client Type Regeneration (`AGENTS.md` rule)**
   - `api/interface.py` was modified (`HudOpenXrSettings` / `HudServerSettings`). Remind the user to restart Core so the closed-source Client regenerates its API types, and check if the Client UI needs settings controls for `hud_server.openxr`.
3. **`wingman_core.py` Settings Lifecycle**
   - Verify that:
     - Starting Core with `hud_server.enabled: true` and `hud_server.openxr.enabled: true` starts `SharedFrameWriter` and registers the layer on Windows.
     - Toggling `hud_server.enabled` off/on properly stops/restarts `_xr_writer` and `_stop_xr_overlay()`.
     - Toggling `hud_server.openxr.enabled` or changing `panel_width_m` / `panel_distance_m` / `panel_vertical_offset_m` / `anchor` / `opacity` at runtime calls `hud_server.update_openxr_settings(...)` and updates shared memory (or unregisters the layer when disabled).
4. **HUD Overlay Composition (`hud_server/overlay/overlay.py`)**
   - Confirm `_flush_to_xr()` handles:
     - Multiple HUD windows/groups at different screen coordinates (bounding box / crop / transparent background).
     - Transition from visible → all hidden (`SharedFrameWriter.clear()` sets `width=0, height=0, active=1` so the VR quad disappears immediately).
     - High-DPI scaling on Windows.
5. **C++ Layer Edge Cases (`hud_server/openxr/layer/layer.cpp`)**
   - Verify in a live OpenXR runtime (SteamVR / Meta Link / OpenXR Explorer / hello_xr):
     - D3D11, D3D12, and OpenGL apps render the quad with correct alpha blending (`XR_COMPOSITION_LAYER_UNPREMULTIPLIED_ALPHA_BIT`) and orientation.
     - Multi-session / session restart (e.g., returning to SteamVR Home or switching VR apps) cleans up swapchain/D3D resources cleanly without leaks.
     - Vulkan OpenXR apps currently fall back to `GfxApi::None` (pass-through) — add Vulkan upload support if needed.
6. **PyInstaller Frozen Build**
   - Verify `pyinstaller WingmanAiCore.spec --noconfirm` includes `hud_server/openxr/bin/win64/XrApiLayer_wingman.dll` and `ensure_layer_registered()` locates it under `sys._MEIPASS`.

---

## 5. Tests

Existing OpenXR tests live in:
- `tests/hud/test_openxr.py`
- `tests/hud/test_openxr_blend_mode.py`
- `tests/hud/test_openxr_launcher.py`
- `tests/hud/test_openxr_shared_frame.py`

Run HUD + migration tests:
```powershell
python -m pytest tests/hud/ tests/migrations/test_chain.py
```
(If running in an environment without `pocket_tts`, pass `--ignore=tests/hud/test_profile_switching.py`.)

Rebuild the C++ OpenXR layer locally (Windows, requires CMake + VS2022 Build Tools):
```powershell
cmake -S hud_server/openxr/layer -B hud_server/openxr/layer/build -A x64
cmake --build hud_server/openxr/layer/build --config Release
Copy-Item hud_server/openxr/layer/build/Release/XrApiLayer_wingman.dll hud_server/openxr/bin/win64/XrApiLayer_wingman.dll -Force
Copy-Item hud_server/openxr/layer/build/Release/XrApiLayer_wingman.json hud_server/openxr/bin/win64/XrApiLayer_wingman.json -Force
```
