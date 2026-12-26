# Completed Steps of CLIPPY_FIX_PLAN_11_8_26.md

This file records which steps of the fix plan in `CLIPPY_FIX_PLAN_11_8_26.md` have been finished.
Add a line each time a step is completed, with the date and a short note.
Do not mark a step done until its tests pass (`python -m pytest` from the repo root) and any manual check is recorded.

## Completed steps

| Date | Plan step | Notes |
|---|---|---|
| 11/8/26 | Review of openxr files (not a numbered plan step) | Review completed. No code changed. |
| 11/8/26 | 1. Shared-frame tests | Round trip and clear in `tests/hud/test_openxr.py`; in-progress and concurrent-write tests in `tests/hud/test_openxr_shared_frame.py`. Named `tests/hud/` to match the existing layout. |
| 11/8/26 | 2. Launcher restart test | `tests/hud/test_openxr_launcher.py`: update_config respawn and MAX_RESTARTS. Fails before step 4, passes after. |
| 11/8/26 | 3. Blend-mode tests | `tests/hud/test_openxr_blend_mode.py` against `hud_server/openxr/blend_mode.py` (no headset needed). |
| 11/8/26 | 4. Launcher fix (Bug 1) | `update_config` sets `_restart_requested` before terminating; monitor respawns without counting a crash. |
| 11/8/26 | 5. Tests pass after Phase B | 12 OpenXR tests pass (`tests/hud/test_openxr*.py`). |
| 11/8/26 | 6. Overlay cleanup restructure (Bug 2) | Graphics binding created per attempt and closed in `finally` on every path (`_GraphicsResources.close`). |
| 11/8/26 | 7. COM Release helper | `_release_com` (IUnknown::Release, index 2) releases D3D11 device and context on all paths. |
| 11/8/26 | 9. Blend mode from runtime | `_select_blend_mode` enumerates runtime blend modes; OPAQUE preferred. |
| 11/8/26 | 10. Error handling (Bug 3) | ADDITIVE retry removed; end_frame errors logged once per session, not hidden. |
| 11/8/26 | 11. Blend-mode tests pass | See step 3. |
| 11/8/26 | 12. FBO blit (Bug 4) | `glCopyImageSubData` replaced with `glBlitFramebuffer`. Not tested on a GL context yet (see step 14). |
| 11/8/26 | 13. GL version log | Overlay logs `GL_VERSION` when the context is created. |
| 11/8/26 | 15. Quad reset on swapchain recreate (Bug 5) | `ensure_swapchain` sets `current_quad = None` when it destroys the old swapchain. |
| 11/8/26 | 16. Seqlock writer (Bug 6) | Writer marks frames odd (in progress) before pixels, even (committed) after. |
| 11/8/26 | 17. Seqlock reader (Bug 6) | Reader skips odd sequences and re-checks sequence after copying. |
| 11/8/26 | 18. Torn-frame test | `test_concurrent_writes_never_return_torn_frames` in `tests/hud/test_openxr_shared_frame.py`. |
| 11/8/26 | 23. Import unified | `openxr_overlay.py` imports only `xr` (pyopenxr's module name). Verified the module imports with pyopenxr installed. |
| 11/8/26 | 24. Logging moved | `logging.basicConfig` moved from module level into `main()`. |

## Done in code, still needs a manual check

| Plan step | What is missing |
|---|---|
| 8. Leak check (Bug 2) | Run the overlay with no VR runtime for several minutes; confirm the window and device counts stay flat. |
| 14. GL blit check (Bug 4) | Run the overlay on a real GL context; confirm the HUD appears and the blit does not shift colours. Note: blitting RGBA8 into an sRGB swapchain image may change colours. |

## Not yet started or not decided

| Plan step | Status |
|---|---|
| 19–21. Anchor and opacity | Needs a decision: what "world" anchor means (fixed config position or head pose at first show), and whether `opacity` is applied in pixels or on the quad. |
| 22. Frozen build check | `main.py` handles `--openxr-overlay` before normal startup (verified by reading). A frozen build has not been run. |
| 25. Review overlay.py and server.py | Not reviewed. |
| 26. Docs | Deferred to the feature PR (AGENTS.md: docs for features, not bug fixes). |
| 27. Config keys | `validation.py` and migration exist; not checked against `api/interface.py` and `templates/configs`. |
| 28. PRs | Not started. |

## Open questions found during the work

- UpdateSubresource vtable index (47) in `_Uploader.upload_d3d11` is unverified. Check against the D3D11 header on Windows.
- `end_frame` failure handling is logged once per session and then silent. Consider a counter if overlays fail intermittently.
- SIGTERM previously did not stop the session loop, so the launcher's terminate waited the full 3s and then killed the process. The loop now checks a stop flag (`should_stop`).
