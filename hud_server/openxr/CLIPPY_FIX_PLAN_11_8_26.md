# OpenXR HUD Overlay: Fix Plan (11/8/26)

Working notes from Clippy's review of the OpenXR HUD overlay in `hud_server/openxr/`.
Nothing in the code has been changed yet. Delete or move this file before opening a PR, since it is a working document.

---

## 1. How the system works

```
HudServer (main process)
  └── HeadsUpOverlay (overlay thread)  [overlay/overlay.py]
        └── SharedFrameWriter  ──shared memory──►  OpenXrOverlayProcess (subprocess)
                                                       └── OpenXR session
                                                             └── XrCompositionLayerQuad
```

| File | Role |
|---|---|
| `openxr/__init__.py` | Package docstring. Imports nothing heavy. |
| `openxr/shared_frame.py` | `SharedFrameWriter` (main process) and `SharedFrameReader` (overlay process). Shared memory name `WingmanAI_HudFrame`. |
| `openxr/process_launcher.py` | `OpenXrProcessLauncher`. Spawns the overlay subprocess, monitors it, restarts with backoff (MAX_RESTARTS=5, BACKOFF_BASE=2s, BACKOFF_MAX=30s, STABLE_UPTIME=10s). |
| `openxr/openxr_overlay.py` | Subprocess entry point. `run_overlay()` is the outer loop, `_run_session_loop()` is the per-session frame loop. Also holds the D3D11 and OpenGL bindings and `_Uploader`. |

### Shared memory layout
- Offset 0: uint32 width
- Offset 4: uint32 height
- Offset 8: uint32 stride (width × 4)
- Offset 12: uint32 sequence (increments per frame; the commit signal)
- Offset 16: uint32 active (1 = valid, 0 = shutting down)
- Offset 20: BGRA pixels, max 2048 × 2048 × 4
- Total ≈ 16 MB

Writer order: pixels first, then header (sequence last). `clear()` writes w=0, h=0, active=1 to hide the quad.

### Process lifecycle
1. Launcher spawns `python -m hud_server.openxr.openxr_overlay '<json config>'`, or `WingmanAiCore.exe --openxr-overlay '<json>'` when frozen.
2. Overlay process opens shared memory (waits up to 15s).
3. Outer loop: enumerate instance extensions, create a graphics binding (D3D11 preferred on Windows, OpenGL fallback), create an XR instance, get the HMD system.
4. If any step fails: sleep 3s and retry. **This is where the leaks happen (bug 2).**
5. Session loop: poll events, begin session on READY, wait_frame, begin_frame, upload when a new HUD frame arrives (throttled by `refresh_hz`), build the quad, end_frame.
6. On EXITING or LOSS_PENDING, tear down and go back to step 3.

### Config keys read by the overlay (all via `.get()` with defaults)
`panel_width_m` (0.4), `panel_distance_m` (0.5), `panel_vertical_offset_m` (-0.15), `anchor` ("head"), `refresh_hz` (10), `opacity` (1.0). Note: `opacity` is read but never used.

---

## 2. Bugs, in fix order

### Bug 1: Config change never restarts the overlay (process_launcher.py)
**Cause:** `update_config()` calls `_terminate_proc()`, which sets `self._proc = None`. The monitor's inner loop is:
```python
while not self._stop_event.is_set():
    if self._proc is not None and self._proc.poll() is not None:
        break
    time.sleep(0.5)
```
With `_proc` None the condition is never true, so the loop spins until stop. The outer loop never respawns.
**Impact:** new settings do not apply until WingmanAI restarts.

### Bug 2: Resource leaks on every retry (openxr_overlay.py, run_overlay)
- `_create_d3d11_binding()` creates a D3D11 device and context each time through the outer loop. If instance creation or HMD detection fails, the device is never released.
- `_create_opengl_binding()` calls `glfw.init()` and creates a window each time. On failure paths (instance creation fails, `get_system` fails) the window is never destroyed. The `glfw.destroy_window` cleanup only runs after a full session.
- **Impact:** every 3s retry while no headset is present leaks a device or a window. Over hours this adds up.

### Bug 3: Wrong blend mode and swallowed errors (openxr_overlay.py, _run_session_loop)
- `end_frame` uses `EnvironmentBlendMode.ALPHA_BLEND`. That is for passthrough/AR. For an opaque VR headset the correct mode is `OPAQUE`. The quad's own alpha still composites over the scene.
- On failure it retries with `ADDITIVE`, which is also wrong for VR.
- The retry is a bare `except xr.ResultException: pass`, which hides real errors.
- Fix: call `xr.enumerate_environment_blend_modes(instance, system_id, view_type)` and pick `OPAQUE` when available, then `ALPHA_BLEND` only as a fallback. Log the chosen mode. Log errors instead of passing.

### Bug 4: GL 3.3 context cannot use glCopyImageSubData (openxr_overlay.py, _Uploader.upload_opengl)
- `_create_opengl_binding` requests `CONTEXT_VERSION_MAJOR=3, MINOR=3`.
- `glCopyImageSubData` needs GL 4.3 or the `ARB_copy_image` extension. On a 3.3 context it fails.
- Fix options:
  - A. Request GL 4.3 core and keep `glCopyImageSubData`. Simplest, but may fail on older drivers.
  - B. Keep 3.3 and copy with an FBO: bind the upload texture to a read FBO, bind the swapchain image to a draw FBO, `glBlitFramebuffer`. Works on 3.3.
  - Recommend B for compatibility, with a check that falls back cleanly.

### Bug 5: Stale quad after swapchain resize (openxr_overlay.py, _run_session_loop)
- `ensure_swapchain()` destroys the old swapchain when the frame size changes.
- `current_quad` may still reference the destroyed swapchain. If the next upload fails, that stale quad is submitted in `end_frame`.
- Fix: set `current_quad = None` inside `ensure_swapchain()` when it recreates the swapchain.

### Bug 6: Torn frames (shared_frame.py, SharedFrameReader.read)
- `read()` checks the sequence, then copies the pixels with no re-check. The writer can overwrite mid-copy.
- Fix: seqlock. Read the header sequence, copy pixels, read the sequence again. If it changed, discard and retry on the next call. This only works if the writer also marks the frame "in progress" (for example by setting sequence odd before writing pixels and even after). Today the writer increments sequence before writing pixels, so an odd/even scheme needs a small change in `write()` and `clear()`.

---

## 3. Other issues found in review

- **World anchor (`anchor: "world"`)**: the pose is `(0, vertical, -distance)` in `ref_space` (LOCAL), so the panel sits at the origin rather than in front of the user. The pose is also only rebuilt when a new HUD frame arrives. Needs a real world position, and per-frame updates if the panel should track.
- **`opacity` config is read but never applied.** Either apply it (alpha multiply on upload, or quad alpha) or remove it.
- **Overlay process entry point**: `_spawn()` passes `--openxr-overlay` when frozen. Check that `WingmanAiCore` main handles that flag before the normal startup path.
- **POSIX shared memory**: Python's resource tracker can unlink `WingmanAI_HudFrame` when a reader process exits. Windows is unaffected. Only matters if Linux or macOS are targeted.
- **Writer unlinks existing segment**: `SharedFrameWriter.start()` unlinks any existing `WingmanAI_HudFrame` on `FileExistsError`. Confirm this cannot hit a live reader from another WingmanAI instance.
- **`openxr/__init__.py` import**: `openxr_overlay.py` tries `import xr` first, then `import pyopenxr as xr`. Pick one and document it.
- **D3D11 context never released** on the success path. `_create_d3d11_binding` returns `(device, context, binding)`, but nothing calls `Release` on them.
- **`UpdateSubresource` vtable index 47** is hard-coded. Verify against the D3D11 header for the target SDK once, and leave a comment with the source.
- **Module-level `logging.basicConfig`** in `openxr_overlay.py` runs on import. Move it under `main()` so tests can import the module cleanly.
- **Frame-loop `continue` on `begin_frame` failure** skips `end_frame` after `wait_frame` succeeded. Check the OpenXR rules for that path.

---

## 4. Step-by-step plan

Each step should end with the tests passing (`python -m pytest` from the repo root) and a short note in this file.

### Phase A: Test scaffolding (no headset needed)
1. Add `tests/test_openxr_shared_frame.py`:
   - Writer → reader round trip for a small RGBA image (check BGRA byte order and w/h/stride).
   - `clear()` makes `read()` return `(0, 0, 0, None)`.
   - Read returns None when the sequence has not changed.
   - Use `tmp_path`-safe names. The shared memory name must be unique per test (or patch `SHARED_MEM_NAME`) so tests don't collide with a running WingmanAI.
   - Keep tests free of skips. If shared memory is unavailable on a platform, the test should still run on Linux CI.
2. Add `tests/test_openxr_launcher.py`:
   - Patch `subprocess.Popen` with a fake process object.
   - Test that `update_config()` causes a respawn (this will fail until Bug 1 is fixed; that is the point).
   - Test that restarts stop after MAX_RESTARTS.
3. Add `tests/test_openxr_blend_mode.py`:
   - Put the blend-mode choice in a pure function, for example `choose_blend_mode(available: list) -> mode`.
   - Test OPAQUE is preferred, ALPHA_BLEND is the fallback, and an empty list is handled.
   - Do not import pyopenxr in the test. Pass plain values.

### Phase B: Launcher fix (Bug 1)
4. In `process_launcher.py`, separate "stop the process" from "monitor state":
   - Keep a `self._restart_requested` threading.Event.
   - `update_config()` sets the new config, sets `_restart_requested`, and terminates the process without setting `_proc` to None until the monitor has read its return code.
   - The inner loop breaks when `_restart_requested` is set or the process has exited.
   - The outer loop clears `_restart_requested` and respawns without counting it as a crash (do not increment `restarts`).
5. Run the launcher tests from step 2.

### Phase C: Overlay process cleanup (Bug 2)
6. Restructure `run_overlay`:
   - Create the graphics binding once per session attempt, and release it in a `finally` on every exit path.
   - Destroy the GLFW window and call `glfw.terminate()` in the same `finally`.
   - If instance creation or `get_system` fails, release the binding before sleeping.
7. Add a small helper for the D3D11 release (`Release` through the vtable, index 2) and call it on every path.
8. Manual check (when you have a headset or can simulate): run with no runtime active for several minutes and confirm the window and device counts stay flat.

### Phase D: Blend mode and error handling (Bug 3)
9. Implement `choose_blend_mode()` from step 3 and call `enumerate_environment_blend_modes` in `_run_session_loop` (or once after `get_system`).
10. Replace the ADDITIVE retry with: log the `ResultException` with its result code, then skip the frame. Do not silently pass.
11. Run the blend-mode tests.

### Phase E: GL compatibility (Bug 4)
12. Pick option B (FBO blit) from Bug 4. Replace `glCopyImageSubData` in `_Uploader.upload_opengl` with `glBlitFramebuffer`.
13. Keep the GL 3.3 hint. Add a log line stating the GL version reported by `glGetString(GL_VERSION)`.
14. No automated test is practical here (needs a GL context). Note that in the PR.

### Phase F: Swapchain and quad state (Bug 5)
15. In `ensure_swapchain`, set `current_quad = None` when recreating. Because `current_quad` is a closure variable in `_run_session_loop`, either make it `nonlocal` in the helper or move the helper inside the loop scope.

### Phase G: Seqlock in shared memory (Bug 6)
16. Change `SharedFrameWriter.write()` to:
   - Set the sequence to an odd value before writing pixels.
   - Write pixels.
   - Set the header with an even sequence.
17. Change `SharedFrameReader.read()`:
   - Read the header. If the sequence is odd, return None.
   - Copy pixels.
   - Read the sequence again. If it differs, return None (try again next call).
18. Add a test: a writer thread that rewrites frames while the reader reads. Assert that every frame returned is internally consistent (for example, all pixels equal to the sequence's fill value). Keep it short and deterministic enough for CI.

### Phase H: Anchoring and opacity
19. Decide the intended behavior of `anchor: "world"`. Options: a fixed world position in the config, or the position of the head at the moment the HUD appears.
20. Rebuild the pose each frame from the chosen anchor, not only on new frames.
21. Apply `opacity` (multiply alpha before upload, or use the quad alpha) or remove the key.

### Phase I: Housekeeping and docs
22. Verify the frozen-build `--openxr-overlay` path with a real `WingmanAiCore.exe` build.
23. Unify the `xr` / `pyopenxr` import in `openxr/__init__.py` and `openxr_overlay.py`.
24. Move `logging.basicConfig` under `main()`.
25. Review `overlay/overlay.py` and `server.py` integration (not reviewed yet).
26. Document pyopenxr installation and OpenXR runtime requirements in `README.md` / `docs/`. Per AGENTS.md, docs go with new features and setup changes, not bug fixes, so this may belong in the feature PR.
27. Check whether the new config keys need `api/interface.py` entries, `templates/configs/` defaults, and a migration. Per AGENTS.md they do if they are Core config.
28. Open PRs for Core (and Client if the API changes), after approval. Link a GitHub issue if one exists.

---

## 5. Progress log

| Date | Step | Status | Notes |
|---|---|---|---|
| 11/8/26 | Review | Done | Review completed; no code changed. |
| 11/8/26 | Steps 1–7, 9–13, 15–18, 23–24 | Done | Code and tests done; 12 OpenXR tests pass. Bugs 1–6 fixed in code. See CLIPPY_STEPS_OF_PLAN_COMPLETED.md. |
| 11/8/26 | Steps 8, 14 | Pending | Manual checks: leak check with no runtime; GL blit check on a real GL context. |
| 11/8/26 | Steps 19–22, 25–28 | Not started | Needs decisions (anchor, opacity), a frozen build, a review of overlay.py and server.py, docs, config check, PRs. |
