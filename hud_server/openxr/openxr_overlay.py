"""OpenXR overlay process — the entry point run as a subprocess.

This module is designed to be executed directly:
    python -m hud_server.openxr.openxr_overlay [JSON config]
Or via frozen binary:
    WingmanAiCore.exe --openxr-overlay [JSON config]

It presents the WingmanAI HUD as an XrCompositionLayerQuad inside any active
OpenXR session (SteamVR, Meta/Oculus, WMR, Virtual Desktop, etc.).
Pixel data is read from the shared memory buffer written by HeadsUpOverlay.

When no HUD windows are currently visible on desktop, no overlay quad layer is
submitted, leaving the VR game view completely unobstructed.
When the VR session is not running or stops, the process waits in the background
and automatically reconnects as soon as a VR runtime becomes active.

The OpenXR Python bindings come from pyopenxr, which installs the module as `xr`.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import platform
import signal
import sys
import time
from typing import Callable, List, Optional, Set

from hud_server.openxr.blend_mode import choose_blend_mode

# ─────────────────────────────── optional deps ─────────────────────────────── #

try:
    import xr
    _XR_AVAILABLE = True
except ImportError:
    _XR_AVAILABLE = False

log = logging.getLogger("xr_overlay")

D3D11_EXT = "XR_KHR_D3D11_enable"
GL_WIN_EXT = "XR_KHR_opengl_enable"
_BLEND_MODE_NAMES = ("OPAQUE", "ALPHA_BLEND")


# ─────────────────────────────── helpers ─────────────────────────────── #

def _identity_pose() -> "xr.Posef":
    return xr.Posef(
        orientation=xr.Quaternionf(x=0.0, y=0.0, z=0.0, w=1.0),
        position=xr.Vector3f(x=0.0, y=0.0, z=0.0),
    )


def _log_once(already_logged: bool, message: str) -> bool:
    """Log *message* at INFO unless it was already logged; returns True afterwards."""
    if not already_logged:
        log.info(message)
    return True


def _destroy_quietly(destroy_fn: Callable, handle) -> None:
    """Call an OpenXR destroy function, logging (not hiding) any failure."""
    try:
        destroy_fn(handle)
    except Exception as e:
        log.warning("%s failed: %s", getattr(destroy_fn, "__name__", "destroy"), e)


def _release_com(ptr: Optional[ctypes.c_void_p]) -> None:
    """Call IUnknown::Release (vtable index 2) on a COM interface pointer, then clear it."""
    if ptr is None or not ptr.value:
        return
    addr = ptr.value
    try:
        vtable = ctypes.cast(addr, ctypes.POINTER(ctypes.c_void_p))[0]
        release_addr = ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p))[2]
        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(release_addr)
        release(addr)
    except Exception as e:
        log.warning("COM Release failed: %s", e)
    finally:
        ptr.value = None


# ─────────────────────────────── D3D11 binding (Windows) ─────────────────────────────── #

def _create_d3d11_binding():
    """Create a minimal D3D11 device and return (device, context, binding).

    The caller owns the device and context and must release them with _release_com.
    Returns None if D3D11 is not available.
    """
    device = ctypes.c_void_p()
    context = ctypes.c_void_p()
    try:
        d3d11 = ctypes.WinDLL("d3d11")

        D3D_FEATURE_LEVEL_11_0 = 0xB000
        feature_levels = (ctypes.c_uint * 1)(D3D_FEATURE_LEVEL_11_0)
        feature_level_out = ctypes.c_uint()

        hr = d3d11.D3D11CreateDevice(
            None,                  # adapter (default)
            1,                     # D3D_DRIVER_TYPE_HARDWARE
            None,                  # software rasterizer
            0,                     # flags
            feature_levels,        # feature levels
            1,                     # num feature levels
            7,                     # D3D11_SDK_VERSION
            ctypes.byref(device),
            ctypes.byref(feature_level_out),
            ctypes.byref(context),
        )
        if hr != 0 or not device.value:
            log.warning("D3D11CreateDevice failed: 0x%08x", hr & 0xFFFFFFFF)
            return None

        device_ptr = ctypes.cast(device, ctypes.POINTER(ctypes.c_long))
        binding = xr.GraphicsBindingD3D11KHR(device=device_ptr)
        return device, context, binding

    except Exception as e:
        log.warning("D3D11 binding failed: %s", e)
        _release_com(context)
        _release_com(device)
        return None


# ─────────────────────────────── OpenGL binding ─────────────────────────────── #

def _destroy_glfw(window) -> None:
    """Destroy a GLFW window (if given) and terminate GLFW."""
    try:
        import glfw
        if window:
            glfw.destroy_window(window)
        glfw.terminate()
    except Exception as e:
        log.warning("GLFW cleanup failed: %s", e)


def _create_opengl_binding():
    """Create a hidden GLFW window for the OpenGL context.

    Returns (window, binding) or None. On failure everything created here is released.
    The caller owns the result and must release it with _destroy_glfw.
    """
    window = None
    glfw_ready = False
    succeeded = False
    try:
        import glfw
        from OpenGL import GL as gl  # noqa: F401

        if not glfw.init():
            log.warning("GLFW init failed")
            return None
        glfw_ready = True

        glfw.window_hint(glfw.VISIBLE, glfw.FALSE)
        glfw.window_hint(glfw.CONTEXT_VERSION_MAJOR, 3)
        glfw.window_hint(glfw.CONTEXT_VERSION_MINOR, 3)
        window = glfw.create_window(1, 1, "WingmanAI XR", None, None)
        if not window:
            log.warning("GLFW window creation failed")
            return None

        glfw.make_context_current(window)
        log.info("OpenGL context version: %s", gl.glGetString(gl.GL_VERSION))

        if platform.system() == "Windows":
            ctypes.windll.opengl32.wglGetCurrentDC.restype = ctypes.c_void_p
            ctypes.windll.opengl32.wglGetCurrentContext.restype = ctypes.c_void_p
            hdc = ctypes.windll.opengl32.wglGetCurrentDC()
            hglrc = ctypes.windll.opengl32.wglGetCurrentContext()
            binding = xr.GraphicsBindingOpenGLWin32KHR(h_dc=hdc, h_glrc=hglrc)
        else:
            binding = xr.GraphicsBindingOpenGLXlibKHR(
                x_display=glfw.get_x11_display(),
                glx_drawable=glfw.get_x11_window(window),
                glx_context=glfw.get_glx_context(window),
            )

        succeeded = True
        return window, binding

    except Exception as e:
        log.warning("OpenGL binding failed: %s", e)
        return None
    finally:
        if not succeeded and glfw_ready:
            _destroy_glfw(window)


# ─────────────────────────────── graphics ownership ─────────────────────────────── #

class _GraphicsResources:
    """One graphics binding (D3D11 device or GLFW window) plus the handles it owns.

    close() releases everything it holds. Call it on every exit path.
    """

    def __init__(self, kind: str, binding, extension: str, **handles) -> None:
        self.kind = kind                    # "d3d11" or "opengl"
        self.binding = binding
        self.extensions: List[str] = [extension]
        self.device = handles.get("device")
        self.context = handles.get("context")
        self.window = handles.get("window")
        self._closed = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.kind == "d3d11":
            _release_com(self.context)
            _release_com(self.device)
        elif self.kind == "opengl":
            _destroy_glfw(self.window)
            self.window = None


def _acquire_graphics(available_exts: Set[str], is_windows: bool) -> Optional[_GraphicsResources]:
    """Create a graphics binding for the first supported extension, or return None."""
    if is_windows and D3D11_EXT in available_exts:
        d3d = _create_d3d11_binding()
        if d3d is not None:
            device, context, binding = d3d
            return _GraphicsResources(
                "d3d11", binding, D3D11_EXT, device=device, context=context,
            )

    if GL_WIN_EXT in available_exts:
        gl = _create_opengl_binding()
        if gl is not None:
            window, binding = gl
            return _GraphicsResources("opengl", binding, GL_WIN_EXT, window=window)

    return None


def _available_instance_extensions() -> Set[str]:
    try:
        return {
            ext.extension_name.decode()
            for ext in xr.enumerate_instance_extension_properties()
        }
    except Exception as e:
        log.warning("Could not enumerate OpenXR instance extensions: %s", e)
        return set()


def _select_blend_mode(instance, system_id):
    """Enumerate the runtime's blend modes and return the one to submit with."""
    available = xr.enumerate_environment_blend_modes(
        instance, system_id, xr.ViewConfigurationType.PRIMARY_STEREO,
    )
    value_to_name = {int(getattr(xr.EnvironmentBlendMode, n)): n for n in _BLEND_MODE_NAMES}
    names = [value_to_name[int(m)] for m in available if int(m) in value_to_name]
    chosen = choose_blend_mode(names)
    if chosen is None:
        log.warning("Runtime offers no supported blend mode; submitting OPAQUE.")
        return xr.EnvironmentBlendMode.OPAQUE
    log.info("Using environment blend mode %s", chosen)
    return getattr(xr.EnvironmentBlendMode, chosen)


# ─────────────────────────────── texture upload ─────────────────────────────── #

class _Uploader:
    """Uploads BGRA pixel data into the current swapchain image."""

    def __init__(self, gfx_type: str, d3d11_context=None):
        self._type = gfx_type          # "d3d11" or "opengl"
        self._d3d11_ctx = d3d11_context
        self._gl_src_tex: Optional[int] = None
        self._gl_read_fbo: Optional[int] = None
        self._gl_draw_fbo: Optional[int] = None

    def upload_d3d11(self, image_ptr, w: int, h: int, bgra: bytes) -> None:
        """UpdateSubresource into the D3D11 texture obtained from the swapchain.

        ID3D11DeviceContext::UpdateSubresource is looked up by vtable index.
        TODO: the index (47) is unverified against the D3D11 header; confirm it on a Windows machine.
        """
        ctx = self._d3d11_ctx
        if not ctx or not ctx.value:
            return
        buf = (ctypes.c_byte * len(bgra)).from_buffer_copy(bgra)
        ctx_addr = ctx.value
        vtable_addr = ctypes.cast(ctx_addr, ctypes.POINTER(ctypes.c_void_p))[0]
        update_fn_addr = ctypes.cast(vtable_addr, ctypes.POINTER(ctypes.c_void_p))[47]
        UpdateSubresource = ctypes.WINFUNCTYPE(
            None,              # void return
            ctypes.c_void_p,   # this (pDeviceContext)
            ctypes.c_void_p,   # pDstResource
            ctypes.c_uint,     # DstSubresource
            ctypes.c_void_p,   # pDstBox (NULL = whole resource)
            ctypes.c_void_p,   # pSrcData
            ctypes.c_uint,     # SrcRowPitch
            ctypes.c_uint,     # SrcDepthPitch
        )(update_fn_addr)
        dst_resource = ctypes.cast(image_ptr, ctypes.c_void_p)
        UpdateSubresource(
            ctx_addr,
            dst_resource,
            ctypes.c_uint(0),
            None,
            ctypes.cast(buf, ctypes.c_void_p),
            ctypes.c_uint(w * 4),
            ctypes.c_uint(0),
        )

    def _ensure_gl_objects(self):
        """Create the source texture and the two framebuffers once, reused every frame."""
        from OpenGL import GL as gl
        if self._gl_src_tex is None:
            self._gl_src_tex = int(gl.glGenTextures(1))
            self._gl_read_fbo = int(gl.glGenFramebuffers(1))
            self._gl_draw_fbo = int(gl.glGenFramebuffers(1))
        return self._gl_src_tex

    def upload_opengl(self, image_obj, w: int, h: int, bgra: bytes) -> None:
        """Copy BGRA pixels into the swapchain image with a framebuffer blit.

        glCopyImageSubData needs GL 4.3, but the overlay context is GL 3.3. A blit between
        two framebuffers works on GL 3.0 and later.
        """
        from OpenGL import GL as gl
        src_tex = self._ensure_gl_objects()
        gl.glBindTexture(gl.GL_TEXTURE_2D, src_tex)
        gl.glTexImage2D(
            gl.GL_TEXTURE_2D, 0, gl.GL_RGBA8, w, h, 0,
            gl.GL_BGRA, gl.GL_UNSIGNED_BYTE, bgra,
        )
        dest_tex = int(image_obj.image)

        gl.glBindFramebuffer(gl.GL_READ_FRAMEBUFFER, self._gl_read_fbo)
        gl.glFramebufferTexture2D(
            gl.GL_READ_FRAMEBUFFER, gl.GL_COLOR_ATTACHMENT0, gl.GL_TEXTURE_2D, src_tex, 0,
        )
        gl.glBindFramebuffer(gl.GL_DRAW_FRAMEBUFFER, self._gl_draw_fbo)
        gl.glFramebufferTexture2D(
            gl.GL_DRAW_FRAMEBUFFER, gl.GL_COLOR_ATTACHMENT0, gl.GL_TEXTURE_2D, dest_tex, 0,
        )
        gl.glBlitFramebuffer(
            0, 0, w, h, 0, 0, w, h, gl.GL_COLOR_BUFFER_BIT, gl.GL_NEAREST,
        )
        gl.glBindFramebuffer(gl.GL_FRAMEBUFFER, 0)


# ─────────────────────────────── main loop ─────────────────────────────── #

def _get_hmd_system(instance) -> Optional[int]:
    try:
        return xr.get_system(
            instance,
            xr.SystemGetInfo(form_factor=xr.FormFactor.HEAD_MOUNTED_DISPLAY),
        )
    except xr.ResultException:
        return None  # headset or runtime not active yet


def run_overlay(config: dict) -> None:
    """Main process loop: connect to shared memory and manage the OpenXR lifecycle."""
    from hud_server.openxr.shared_frame import SharedFrameReader

    if not _XR_AVAILABLE:
        log.warning("pyopenxr is not installed; OpenXR overlay cannot run.")
        sys.exit(0)

    panel_width_m: float = float(config.get("panel_width_m", 0.4))
    panel_distance_m: float = float(config.get("panel_distance_m", 0.5))
    panel_vertical_m: float = float(config.get("panel_vertical_offset_m", -0.15))
    anchor: str = str(config.get("anchor", "head"))
    refresh_hz: int = int(config.get("refresh_hz", 10))

    reader = SharedFrameReader()
    if not reader.open(timeout=15.0):
        log.warning("HUD shared memory not available; exiting.")
        sys.exit(0)

    should_quit = False

    def on_signal(signum, frame):
        nonlocal should_quit
        should_quit = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    is_windows = platform.system() == "Windows"
    logged_waiting = False

    try:
        while not should_quit and reader.active:
            graphics = _acquire_graphics(_available_instance_extensions(), is_windows)
            if graphics is None:
                logged_waiting = _log_once(
                    logged_waiting, "Waiting for OpenXR runtime / VR session to become available..."
                )
                time.sleep(3.0)
                continue

            try:
                try:
                    instance = xr.create_instance(
                        application_info=xr.ApplicationInfo(
                            application_name="WingmanAI HUD",
                            application_version=xr.make_version(1, 0, 0),
                            engine_name="WingmanAI",
                            engine_version=xr.make_version(1, 0, 0),
                        ),
                        enabled_extension_names=graphics.extensions,
                    )
                except xr.ResultException as e:
                    logged_waiting = _log_once(
                        logged_waiting, f"OpenXR instance creation waiting: {e}"
                    )
                    time.sleep(3.0)
                    continue

                try:
                    system_id = _get_hmd_system(instance)
                    if system_id is None:
                        logged_waiting = _log_once(
                            logged_waiting, "OpenXR HMD not detected yet. Waiting for VR session..."
                        )
                        time.sleep(3.0)
                        continue

                    logged_waiting = False
                    log.info("OpenXR HMD detected. Starting VR HUD overlay session.")
                    try:
                        _run_session_loop(
                            instance=instance,
                            system_id=system_id,
                            reader=reader,
                            graphics=graphics,
                            panel_width_m=panel_width_m,
                            panel_distance_m=panel_distance_m,
                            panel_vertical_m=panel_vertical_m,
                            anchor=anchor,
                            refresh_hz=refresh_hz,
                            should_stop=lambda: should_quit,
                        )
                    except xr.ResultException as e:
                        log.warning("OpenXR session failed: %s", e)
                        time.sleep(3.0)
                finally:
                    _destroy_quietly(xr.destroy_instance, instance)
            finally:
                graphics.close()

    except KeyboardInterrupt:
        pass
    finally:
        reader.close()


# ─────────────────────────────── session loop ─────────────────────────────── #

def _run_session_loop(
    instance,
    system_id,
    reader: "SharedFrameReader",
    graphics: "_GraphicsResources",
    panel_width_m: float,
    panel_distance_m: float,
    panel_vertical_m: float,
    anchor: str,
    refresh_hz: int,
    should_stop: Callable[[], bool],
) -> None:
    """Inner session loop; runs while the VR session is active.

    Every handle created here is destroyed in the finally block, including on errors.
    """
    if graphics.kind == "d3d11":
        uploader = _Uploader("d3d11", d3d11_context=graphics.context)
    else:
        uploader = _Uploader("opengl")

    blend_mode = _select_blend_mode(instance, system_id)

    session = xr.create_session(
        instance,
        xr.SessionCreateInfo(system_id=system_id, next=graphics.binding),
    )
    log.info("XR session created.")

    ref_space = None
    view_space = None
    swapchain = None
    swapchain_images = None
    swapchain_w = swapchain_h = 0
    current_quad = None
    session_running = False
    end_frame_error_logged = False

    try:
        ref_space = xr.create_reference_space(
            session,
            xr.ReferenceSpaceCreateInfo(
                reference_space_type=xr.ReferenceSpaceType.LOCAL,
                pose_in_reference_space=_identity_pose(),
            ),
        )
        view_space = xr.create_reference_space(
            session,
            xr.ReferenceSpaceCreateInfo(
                reference_space_type=xr.ReferenceSpaceType.VIEW,
                pose_in_reference_space=_identity_pose(),
            ),
        )

        def ensure_swapchain(w: int, h: int):
            nonlocal swapchain, swapchain_images, swapchain_w, swapchain_h, current_quad
            if swapchain is not None and swapchain_w == w and swapchain_h == h:
                return
            if swapchain is not None:
                xr.destroy_swapchain(swapchain)
                swapchain = None
                # The quad still points at the destroyed swapchain; drop it.
                current_quad = None

            formats = xr.enumerate_swapchain_formats(session)
            preferred = [91, 29, 87, 28]  # DXGI B8G8R8A8_UNORM_SRGB, R8G8B8A8, etc.
            if graphics.kind == "opengl" and not any(f in formats for f in preferred):
                preferred = [35907, 32856]  # GL_SRGB8_ALPHA8, GL_RGBA8

            chosen = next((f for f in preferred if f in formats), formats[0] if formats else 87)

            create_info = xr.SwapchainCreateInfo(
                usage_flags=(
                    xr.SwapchainUsageFlags.SAMPLED_BIT
                    | xr.SwapchainUsageFlags.COLOR_ATTACHMENT_BIT
                    | xr.SwapchainUsageFlags.TRANSFER_DST_BIT
                ),
                format=chosen,
                sample_count=1,
                width=w,
                height=h,
                face_count=1,
                array_size=1,
                mip_count=1,
            )
            swapchain = xr.create_swapchain(session, create_info)
            if graphics.kind == "d3d11":
                swapchain_images = xr.enumerate_swapchain_images(
                    swapchain=swapchain,
                    element_type=xr.SwapchainImageD3D11KHR,
                )
            else:
                swapchain_images = xr.enumerate_swapchain_images(
                    swapchain=swapchain,
                    element_type=xr.SwapchainImageOpenGLKHR,
                )
            swapchain_w, swapchain_h = w, h

        refresh_interval = 1.0 / max(1, refresh_hz)
        last_upload_time = 0.0

        while reader.active and not should_stop():
            # Poll OpenXR events
            should_exit_session = False
            while True:
                try:
                    event_buf = xr.EventDataBuffer()
                    result = xr.poll_event(instance, event_buf)
                    if result == xr.Result.EVENT_UNAVAILABLE:
                        break
                    if event_buf.type == xr.StructureType.EVENT_DATA_SESSION_STATE_CHANGED:
                        event = xr.cast(event_buf, xr.EventDataSessionStateChanged)
                        state = event.state
                        log.debug("Session state -> %s", state)
                        if state == xr.SessionState.READY:
                            xr.begin_session(
                                session,
                                xr.SessionBeginInfo(
                                    primary_view_configuration_type=xr.ViewConfigurationType.PRIMARY_STEREO
                                ),
                            )
                            session_running = True
                            log.info("OpenXR session begun.")
                        elif state == xr.SessionState.STOPPING:
                            xr.end_session(session)
                            session_running = False
                            log.info("OpenXR session ended.")
                        elif state in (xr.SessionState.EXITING, xr.SessionState.LOSS_PENDING):
                            should_exit_session = True
                            break
                except xr.ResultException:
                    break

            if should_exit_session:
                break

            if not session_running:
                time.sleep(0.05)
                continue

            try:
                frame_state = xr.wait_frame(session)
            except xr.ResultException as e:
                log.debug("wait_frame failed: %s", e)
                time.sleep(0.01)
                continue

            try:
                xr.begin_frame(session)
            except xr.ResultException as e:
                log.debug("begin_frame failed: %s", e)
                continue

            now = time.monotonic()
            if frame_state.should_render and (now - last_upload_time >= refresh_interval):
                frame_data = reader.read()
                if frame_data is not None:
                    fw, fh, _stride, bgra = frame_data
                    if fw > 0 and fh > 0 and bgra is not None:
                        try:
                            ensure_swapchain(fw, fh)
                            image_index = xr.acquire_swapchain_image(
                                swapchain, xr.SwapchainImageAcquireInfo()
                            )
                            xr.wait_swapchain_image(
                                swapchain,
                                xr.SwapchainImageWaitInfo(timeout=100_000_000),
                            )
                            img = swapchain_images[image_index]
                            if graphics.kind == "d3d11":
                                uploader.upload_d3d11(img.texture, fw, fh, bgra)
                            else:
                                uploader.upload_opengl(img, fw, fh, bgra)
                            xr.release_swapchain_image(
                                swapchain, xr.SwapchainImageReleaseInfo()
                            )
                            last_upload_time = now

                            aspect = fh / fw
                            quad_h = panel_width_m * aspect
                            space = view_space if anchor == "head" else ref_space
                            pose = xr.Posef(
                                orientation=xr.Quaternionf(x=0.0, y=0.0, z=0.0, w=1.0),
                                position=xr.Vector3f(x=0.0, y=panel_vertical_m, z=-panel_distance_m),
                            )

                            current_quad = xr.CompositionLayerQuad(
                                layer_flags=(
                                    xr.CompositionLayerFlags.BLEND_TEXTURE_SOURCE_ALPHA_BIT
                                    | xr.CompositionLayerFlags.UNPREMULTIPLIED_ALPHA_BIT
                                ),
                                space=space,
                                eye_visibility=xr.EyeVisibility.BOTH,
                                sub_image=xr.SwapchainSubImage(
                                    swapchain=swapchain,
                                    image_rect=xr.Rect2Di(
                                        offset=xr.Offset2Di(x=0, y=0),
                                        extent=xr.Extent2Di(width=fw, height=fh),
                                    ),
                                ),
                                pose=pose,
                                size=xr.Extent2Df(width=panel_width_m, height=quad_h),
                            )
                        except Exception as e:
                            # Logged, not swallowed: the session keeps running on the next frame.
                            log.warning("Frame upload error: %s", e)
                    else:
                        # HUD is cleared / idle: hide the quad in VR
                        current_quad = None

            layers = [current_quad] if (current_quad is not None and frame_state.should_render) else []

            try:
                xr.end_frame(
                    session,
                    xr.FrameEndInfo(
                        display_time=frame_state.predicted_display_time,
                        environment_blend_mode=blend_mode,
                        layers=layers,
                    ),
                )
            except xr.ResultException as e:
                if not end_frame_error_logged:
                    log.warning("end_frame failed: %s (further failures are not logged)", e)
                    end_frame_error_logged = True

    finally:
        if swapchain is not None:
            _destroy_quietly(xr.destroy_swapchain, swapchain)
        if session_running:
            _destroy_quietly(xr.end_session, session)
        for space in (view_space, ref_space):
            if space is not None:
                _destroy_quietly(xr.destroy_space, space)
        _destroy_quietly(xr.destroy_session, session)


# ─────────────────────────────── entry point ─────────────────────────────── #

def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="[XR Overlay] %(levelname)s %(message)s",
        stream=sys.stderr,
    )
    parser = argparse.ArgumentParser(description="WingmanAI OpenXR HUD overlay")
    parser.add_argument(
        "config_json",
        nargs="?",
        default="{}",
        help="JSON string with overlay configuration",
    )
    args = parser.parse_args()

    try:
        config = json.loads(args.config_json)
    except json.JSONDecodeError:
        config = {}

    run_overlay(config)


if __name__ == "__main__":
    main()
