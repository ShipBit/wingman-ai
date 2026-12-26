// Wingman AI HUD — implicit OpenXR API layer.
//
// Reads rendered HUD frames from the "WingmanAI_HudFrame" shared-memory buffer
// written by WingmanAI's HudServer and appends an XrCompositionLayerQuad to
// xrEndFrame so the HUD is composited over any OpenXR application.
//
// When WingmanAI is not running or no HUD windows are visible (active == 0 or
// width/height == 0), the layer does nothing and passes xrEndFrame through.

#include <windows.h>
#include <d3d11.h>
#include <d3d12.h>
#include <dxgi.h>
#include <GL/gl.h>

#include <openxr/openxr.h>
#include <openxr/openxr_platform.h>
#include <openxr/openxr_loader_negotiation.h>

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <unordered_map>
#include <vector>

#ifndef GL_BGRA
#define GL_BGRA 0x80E1
#endif
#ifndef GL_RGBA8
#define GL_RGBA8 0x8058
#endif
#ifndef GL_SRGB8_ALPHA8
#define GL_SRGB8_ALPHA8 0x8C43
#endif
#ifndef GL_UNPACK_ROW_LENGTH
#define GL_UNPACK_ROW_LENGTH 0x0CF2
#endif

namespace {

constexpr const char* kSharedMemName = "WingmanAI_HudFrame";
constexpr uint32_t kMaxWidth = 2048;
constexpr uint32_t kMaxHeight = 2048;

constexpr uint32_t kAnchorHead = 0;
constexpr uint32_t kAnchorLocal = 1;

#pragma pack(push, 1)
struct WingmanHudHeader {
    uint32_t width;
    uint32_t height;
    uint32_t stride;
    uint32_t sequence;
    uint32_t active;
    float panel_width_m;
    float panel_distance_m;
    float panel_vertical_offset_m;
    float opacity;
    uint32_t anchor_mode;
};
#pragma pack(pop)
static_assert(sizeof(WingmanHudHeader) == 40, "WingmanHudHeader must be 40 bytes");

double qpc_ms() {
    static const double freq = [] {
        LARGE_INTEGER f{};
        QueryPerformanceFrequency(&f);
        return f.QuadPart > 0 ? (double)f.QuadPart : 1000.0;
    }();
    LARGE_INTEGER c{};
    QueryPerformanceCounter(&c);
    return (double)c.QuadPart * 1000.0 / freq;
}

enum class GfxApi {
    None,
    D3D11,
    D3D12,
    OpenGL,
};

struct NextFns {
    PFN_xrGetInstanceProcAddr getInstanceProcAddr{};
    PFN_xrDestroyInstance destroyInstance{};
    PFN_xrCreateSession createSession{};
    PFN_xrDestroySession destroySession{};
    PFN_xrEndFrame endFrame{};
    PFN_xrGetSystemProperties getSystemProperties{};
    PFN_xrCreateReferenceSpace createReferenceSpace{};
    PFN_xrDestroySpace destroySpace{};
    PFN_xrEnumerateSwapchainFormats enumerateSwapchainFormats{};
    PFN_xrCreateSwapchain createSwapchain{};
    PFN_xrDestroySwapchain destroySwapchain{};
    PFN_xrEnumerateSwapchainImages enumerateSwapchainImages{};
    PFN_xrAcquireSwapchainImage acquireSwapchainImage{};
    PFN_xrWaitSwapchainImage waitSwapchainImage{};
    PFN_xrReleaseSwapchainImage releaseSwapchainImage{};
};

struct SessionState {
    XrInstance instance{XR_NULL_HANDLE};
    XrSession session{XR_NULL_HANDLE};
    GfxApi gfx{GfxApi::None};
    uint32_t max_layers{16};

    XrSpace view_space{XR_NULL_HANDLE};
    XrSpace local_space{XR_NULL_HANDLE};

    XrSwapchain swapchain{XR_NULL_HANDLE};
    uint32_t swapchain_w{0};
    uint32_t swapchain_h{0};
    bool swapchain_is_bgra{true};

    // D3D11
    ID3D11Device* d11_device{nullptr};
    ID3D11DeviceContext* d11_context{nullptr};
    std::vector<XrSwapchainImageD3D11KHR> images_d11;

    // D3D12
    ID3D12Device* d12_device{nullptr};
    ID3D12CommandQueue* d12_queue{nullptr};
    ID3D12CommandAllocator* d12_alloc{nullptr};
    ID3D12GraphicsCommandList* d12_list{nullptr};
    ID3D12Fence* d12_fence{nullptr};
    UINT64 d12_fence_value{0};
    ID3D12Resource* d12_upload{nullptr};
    UINT64 d12_upload_size{0};
    std::vector<XrSwapchainImageD3D12KHR> images_d12;

    // OpenGL
    std::vector<XrSwapchainImageOpenGLKHR> images_gl;

    // Shared memory state
    HANDLE shm_handle{nullptr};
    const void* shm_view{nullptr};
    double last_open_attempt_ms{0.0};
    uint32_t last_sequence{0};
    bool ever_uploaded{false};
    bool has_visible_frame{false};
    uint32_t frame_w{0};
    uint32_t frame_h{0};
    float panel_width_m{0.4f};
    float panel_distance_m{0.5f};
    float panel_vertical_offset_m{-0.15f};
    float opacity{1.0f};
    uint32_t anchor_mode{kAnchorHead};

    std::vector<uint8_t> staging_pixels;
    std::vector<const XrCompositionLayerBaseHeader*> layer_ptrs;
};

struct GlobalState {
    XrInstance instance{XR_NULL_HANDLE};
    PFN_xrGetInstanceProcAddr next_gipa{};
    NextFns fns{};
    std::mutex mtx;
    std::unordered_map<XrSession, SessionState*> sessions;
};

GlobalState g;

template <typename T>
void load_next(const char* name, T& out) {
    if (g.next_gipa && g.instance != XR_NULL_HANDLE) {
        g.next_gipa(g.instance, name, reinterpret_cast<PFN_xrVoidFunction*>(&out));
    }
}

SessionState* find_session(XrSession session) {
    std::lock_guard<std::mutex> lock(g.mtx);
    auto it = g.sessions.find(session);
    return it != g.sessions.end() ? it->second : nullptr;
}

void close_shm(SessionState* s) {
    if (s->shm_view) {
        UnmapViewOfFile(s->shm_view);
        s->shm_view = nullptr;
    }
    if (s->shm_handle) {
        CloseHandle(s->shm_handle);
        s->shm_handle = nullptr;
    }
    s->last_sequence = 0;
    s->has_visible_frame = false;
}

const WingmanHudHeader* poll_shm_header(SessionState* s) {
    if (!s->shm_view) {
        const double now = qpc_ms();
        if (now - s->last_open_attempt_ms < 500.0) {
            return nullptr;
        }
        s->last_open_attempt_ms = now;
        s->shm_handle = OpenFileMappingA(FILE_MAP_READ, FALSE, kSharedMemName);
        if (!s->shm_handle) {
            return nullptr;
        }
        s->shm_view = MapViewOfFile(s->shm_handle, FILE_MAP_READ, 0, 0, 0);
        if (!s->shm_view) {
            CloseHandle(s->shm_handle);
            s->shm_handle = nullptr;
            return nullptr;
        }
    }
    return reinterpret_cast<const WingmanHudHeader*>(s->shm_view);
}

void destroy_swapchain_resources(SessionState* s) {
    if (s->swapchain != XR_NULL_HANDLE && g.fns.destroySwapchain) {
        g.fns.destroySwapchain(s->swapchain);
        s->swapchain = XR_NULL_HANDLE;
    }
    s->swapchain_w = 0;
    s->swapchain_h = 0;
    s->images_d11.clear();
    s->images_d12.clear();
    s->images_gl.clear();
    s->ever_uploaded = false;
}

bool ensure_swapchain(SessionState* s, uint32_t w, uint32_t h) {
    if (s->swapchain != XR_NULL_HANDLE && s->swapchain_w == w && s->swapchain_h == h) {
        return true;
    }
    destroy_swapchain_resources(s);

    uint32_t fmt_count = 0;
    if (XR_FAILED(g.fns.enumerateSwapchainFormats(s->session, 0, &fmt_count, nullptr)) || fmt_count == 0) {
        return false;
    }
    std::vector<int64_t> formats(fmt_count);
    if (XR_FAILED(g.fns.enumerateSwapchainFormats(s->session, fmt_count, &fmt_count, formats.data()))) {
        return false;
    }

    auto has_fmt = [&](int64_t f) {
        return std::find(formats.begin(), formats.end(), f) != formats.end();
    };

    int64_t chosen = formats[0];
    s->swapchain_is_bgra = true;

    if (s->gfx == GfxApi::OpenGL) {
        const int64_t gl_prefs[] = {GL_SRGB8_ALPHA8, GL_RGBA8};
        for (int64_t f : gl_prefs) {
            if (has_fmt(f)) {
                chosen = f;
                break;
            }
        }
    } else {
        // Prefer BGRA formats (native match for shared memory)
        const int64_t bgra_prefs[] = {
            DXGI_FORMAT_B8G8R8A8_UNORM_SRGB,
            DXGI_FORMAT_B8G8R8A8_UNORM,
        };
        const int64_t rgba_prefs[] = {
            DXGI_FORMAT_R8G8B8A8_UNORM_SRGB,
            DXGI_FORMAT_R8G8B8A8_UNORM,
        };
        bool found = false;
        for (int64_t f : bgra_prefs) {
            if (has_fmt(f)) {
                chosen = f;
                s->swapchain_is_bgra = true;
                found = true;
                break;
            }
        }
        if (!found) {
            for (int64_t f : rgba_prefs) {
                if (has_fmt(f)) {
                    chosen = f;
                    s->swapchain_is_bgra = false;
                    break;
                }
            }
        }
    }

    XrSwapchainCreateInfo ci{XR_TYPE_SWAPCHAIN_CREATE_INFO};
    ci.usageFlags = XR_SWAPCHAIN_USAGE_SAMPLED_BIT |
                    XR_SWAPCHAIN_USAGE_COLOR_ATTACHMENT_BIT |
                    XR_SWAPCHAIN_USAGE_TRANSFER_DST_BIT;
    ci.format = chosen;
    ci.sampleCount = 1;
    ci.width = w;
    ci.height = h;
    ci.faceCount = 1;
    ci.arraySize = 1;
    ci.mipCount = 1;

    if (XR_FAILED(g.fns.createSwapchain(s->session, &ci, &s->swapchain))) {
        s->swapchain = XR_NULL_HANDLE;
        return false;
    }

    uint32_t img_count = 0;
    if (XR_FAILED(g.fns.enumerateSwapchainImages(s->swapchain, 0, &img_count, nullptr)) || img_count == 0) {
        destroy_swapchain_resources(s);
        return false;
    }

    if (s->gfx == GfxApi::D3D11) {
        s->images_d11.assign(img_count, {XR_TYPE_SWAPCHAIN_IMAGE_D3D11_KHR});
        if (XR_FAILED(g.fns.enumerateSwapchainImages(
                s->swapchain, img_count, &img_count,
                reinterpret_cast<XrSwapchainImageBaseHeader*>(s->images_d11.data())))) {
            destroy_swapchain_resources(s);
            return false;
        }
    } else if (s->gfx == GfxApi::D3D12) {
        s->images_d12.assign(img_count, {XR_TYPE_SWAPCHAIN_IMAGE_D3D12_KHR});
        if (XR_FAILED(g.fns.enumerateSwapchainImages(
                s->swapchain, img_count, &img_count,
                reinterpret_cast<XrSwapchainImageBaseHeader*>(s->images_d12.data())))) {
            destroy_swapchain_resources(s);
            return false;
        }
    } else if (s->gfx == GfxApi::OpenGL) {
        s->images_gl.assign(img_count, {XR_TYPE_SWAPCHAIN_IMAGE_OPENGL_KHR});
        if (XR_FAILED(g.fns.enumerateSwapchainImages(
                s->swapchain, img_count, &img_count,
                reinterpret_cast<XrSwapchainImageBaseHeader*>(s->images_gl.data())))) {
            destroy_swapchain_resources(s);
            return false;
        }
    }

    s->swapchain_w = w;
    s->swapchain_h = h;
    return true;
}

bool ensure_d12_upload_buffer(SessionState* s, UINT64 needed_bytes) {
    if (s->d12_upload && s->d12_upload_size >= needed_bytes) {
        return true;
    }
    if (s->d12_upload) {
        s->d12_upload->Release();
        s->d12_upload = nullptr;
        s->d12_upload_size = 0;
    }

    D3D12_HEAP_PROPERTIES heap{};
    heap.Type = D3D12_HEAP_TYPE_UPLOAD;
    D3D12_RESOURCE_DESC desc{};
    desc.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
    desc.Width = needed_bytes;
    desc.Height = 1;
    desc.DepthOrArraySize = 1;
    desc.MipLevels = 1;
    desc.SampleDesc.Count = 1;
    desc.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;

    if (FAILED(s->d12_device->CreateCommittedResource(
            &heap, D3D12_HEAP_FLAG_NONE, &desc, D3D12_RESOURCE_STATE_GENERIC_READ,
            nullptr, IID_PPV_ARGS(&s->d12_upload)))) {
        s->d12_upload = nullptr;
        return false;
    }
    s->d12_upload_size = needed_bytes;
    return true;
}

void upload_d3d12(SessionState* s, uint32_t index, uint32_t w, uint32_t h, const uint8_t* pixels) {
    const UINT row_pitch = ((w * 4) + D3D12_TEXTURE_DATA_PITCH_ALIGNMENT - 1) &
                           ~(D3D12_TEXTURE_DATA_PITCH_ALIGNMENT - 1);
    const UINT64 total_bytes = (UINT64)row_pitch * h;
    if (!ensure_d12_upload_buffer(s, total_bytes)) {
        return;
    }

    void* mapped = nullptr;
    D3D12_RANGE read_range{0, 0};
    if (FAILED(s->d12_upload->Map(0, &read_range, &mapped)) || !mapped) {
        return;
    }
    for (uint32_t y = 0; y < h; ++y) {
        std::memcpy(static_cast<uint8_t*>(mapped) + (size_t)y * row_pitch,
                    pixels + (size_t)y * w * 4,
                    (size_t)w * 4);
    }
    s->d12_upload->Unmap(0, nullptr);

    if (FAILED(s->d12_alloc->Reset())) {
        return;
    }
    if (FAILED(s->d12_list->Reset(s->d12_alloc, nullptr))) {
        return;
    }

    ID3D12Resource* dst = s->images_d12[index].texture;
    D3D12_RESOURCE_BARRIER barrier_to_copy{};
    barrier_to_copy.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    barrier_to_copy.Transition.pResource = dst;
    barrier_to_copy.Transition.StateBefore = D3D12_RESOURCE_STATE_COMMON;
    barrier_to_copy.Transition.StateAfter = D3D12_RESOURCE_STATE_COPY_DEST;
    barrier_to_copy.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
    s->d12_list->ResourceBarrier(1, &barrier_to_copy);

    D3D12_TEXTURE_COPY_LOCATION src_loc{};
    src_loc.pResource = s->d12_upload;
    src_loc.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
    src_loc.PlacedFootprint.Offset = 0;
    src_loc.PlacedFootprint.Footprint.Format =
        s->swapchain_is_bgra ? DXGI_FORMAT_B8G8R8A8_UNORM : DXGI_FORMAT_R8G8B8A8_UNORM;
    src_loc.PlacedFootprint.Footprint.Width = w;
    src_loc.PlacedFootprint.Footprint.Height = h;
    src_loc.PlacedFootprint.Footprint.Depth = 1;
    src_loc.PlacedFootprint.Footprint.RowPitch = row_pitch;

    D3D12_TEXTURE_COPY_LOCATION dst_loc{};
    dst_loc.pResource = dst;
    dst_loc.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
    dst_loc.SubresourceIndex = 0;

    s->d12_list->CopyTextureRegion(&dst_loc, 0, 0, 0, &src_loc, nullptr);

    D3D12_RESOURCE_BARRIER barrier_to_common{};
    barrier_to_common.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
    barrier_to_common.Transition.pResource = dst;
    barrier_to_common.Transition.StateBefore = D3D12_RESOURCE_STATE_COPY_DEST;
    barrier_to_common.Transition.StateAfter = D3D12_RESOURCE_STATE_COMMON;
    barrier_to_common.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
    s->d12_list->ResourceBarrier(1, &barrier_to_common);

    if (SUCCEEDED(s->d12_list->Close())) {
        ID3D12CommandList* lists[] = {s->d12_list};
        s->d12_queue->ExecuteCommandLists(1, lists);
        s->d12_fence_value++;
        s->d12_queue->Signal(s->d12_fence, s->d12_fence_value);
    }
}

void upload_opengl(SessionState* s, uint32_t index, uint32_t w, uint32_t h, const uint8_t* pixels) {
    GLint prev_tex = 0;
    GLint prev_row_len = 0;
    GLint prev_align = 4;
    glGetIntegerv(GL_TEXTURE_BINDING_2D, &prev_tex);
    glGetIntegerv(GL_UNPACK_ROW_LENGTH, &prev_row_len);
    glGetIntegerv(GL_UNPACK_ALIGNMENT, &prev_align);

    glBindTexture(GL_TEXTURE_2D, s->images_gl[index].image);
    glPixelStorei(GL_UNPACK_ROW_LENGTH, 0);
    glPixelStorei(GL_UNPACK_ALIGNMENT, 4);
    glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, (GLsizei)w, (GLsizei)h, GL_BGRA, GL_UNSIGNED_BYTE, pixels);

    glPixelStorei(GL_UNPACK_ROW_LENGTH, prev_row_len);
    glPixelStorei(GL_UNPACK_ALIGNMENT, prev_align);
    glBindTexture(GL_TEXTURE_2D, (GLuint)prev_tex);
}

bool update_hud_from_shm(SessionState* s) {
    const WingmanHudHeader* hdr = poll_shm_header(s);
    if (!hdr) {
        return false;
    }

    const uint32_t active = hdr->active;
    if (active == 0) {
        // Writer shut down or disabled: unmap so we can re-attach if restarted.
        close_shm(s);
        return false;
    }

    const uint32_t seq1 = hdr->sequence;
    if (seq1 & 1) {
        // Writer is mid-frame; keep showing previous frame if we have one.
        return s->has_visible_frame && s->ever_uploaded;
    }

    const uint32_t w = hdr->width;
    const uint32_t h = hdr->height;
    const uint32_t stride = hdr->stride;

    // Update placement/opacity settings on every valid read
    s->panel_width_m = std::clamp(hdr->panel_width_m, 0.05f, 4.0f);
    s->panel_distance_m = std::clamp(hdr->panel_distance_m, 0.1f, 10.0f);
    s->panel_vertical_offset_m = std::clamp(hdr->panel_vertical_offset_m, -2.0f, 2.0f);
    s->opacity = std::clamp(hdr->opacity, 0.0f, 1.0f);
    s->anchor_mode = hdr->anchor_mode;

    if (w == 0 || h == 0) {
        s->last_sequence = seq1;
        s->has_visible_frame = false;
        return false;
    }

    if (w > kMaxWidth || h > kMaxHeight || stride != w * 4) {
        return s->has_visible_frame && s->ever_uploaded;
    }

    if (s->ever_uploaded && seq1 == s->last_sequence && s->swapchain_w == w && s->swapchain_h == h) {
        s->has_visible_frame = true;
        return true;
    }

    if (s->gfx == GfxApi::D3D12 && s->d12_fence &&
        s->d12_fence->GetCompletedValue() < s->d12_fence_value) {
        return s->has_visible_frame && s->ever_uploaded;
    }

    const size_t pixel_bytes = (size_t)stride * h;
    s->staging_pixels.resize(pixel_bytes);
    const uint8_t* src = reinterpret_cast<const uint8_t*>(hdr) + sizeof(WingmanHudHeader);
    std::memcpy(s->staging_pixels.data(), src, pixel_bytes);

    std::atomic_thread_fence(std::memory_order_acquire);
    if (hdr->sequence != seq1) {
        // Torn read; retry next frame.
        return s->has_visible_frame && s->ever_uploaded;
    }

    // Apply scalar opacity and optional BGRA -> RGBA swizzle if runtime didn't give BGRA.
    const bool scale_alpha = s->opacity < 0.999f;
    const bool swizzle_rb = (s->gfx == GfxApi::D3D11 || s->gfx == GfxApi::D3D12) && !s->swapchain_is_bgra;
    if (scale_alpha || swizzle_rb) {
        uint8_t* p = s->staging_pixels.data();
        const size_t count = (size_t)w * h;
        for (size_t i = 0; i < count; ++i) {
            if (swizzle_rb) {
                std::swap(p[0], p[2]);
            }
            if (scale_alpha) {
                p[3] = static_cast<uint8_t>(p[3] * s->opacity);
            }
            p += 4;
        }
    }

    if (!ensure_swapchain(s, w, h)) {
        return false;
    }

    uint32_t index = 0;
    XrSwapchainImageAcquireInfo acquire{XR_TYPE_SWAPCHAIN_IMAGE_ACQUIRE_INFO};
    if (XR_FAILED(g.fns.acquireSwapchainImage(s->swapchain, &acquire, &index))) {
        return s->has_visible_frame && s->ever_uploaded;
    }
    XrSwapchainImageWaitInfo wait{XR_TYPE_SWAPCHAIN_IMAGE_WAIT_INFO};
    wait.timeout = 100000000; // 100 ms
    if (XR_FAILED(g.fns.waitSwapchainImage(s->swapchain, &wait))) {
        XrSwapchainImageReleaseInfo rel{XR_TYPE_SWAPCHAIN_IMAGE_RELEASE_INFO};
        g.fns.releaseSwapchainImage(s->swapchain, &rel);
        return s->has_visible_frame && s->ever_uploaded;
    }

    if (s->gfx == GfxApi::D3D11) {
        s->d11_context->UpdateSubresource(
            s->images_d11[index].texture, 0, nullptr,
            s->staging_pixels.data(), w * 4, 0);
    } else if (s->gfx == GfxApi::D3D12) {
        upload_d3d12(s, index, w, h, s->staging_pixels.data());
    } else if (s->gfx == GfxApi::OpenGL) {
        upload_opengl(s, index, w, h, s->staging_pixels.data());
    }

    XrSwapchainImageReleaseInfo rel{XR_TYPE_SWAPCHAIN_IMAGE_RELEASE_INFO};
    g.fns.releaseSwapchainImage(s->swapchain, &rel);

    s->last_sequence = seq1;
    s->frame_w = w;
    s->frame_h = h;
    s->ever_uploaded = true;
    s->has_visible_frame = true;
    return true;
}

SessionState* create_session_state(XrInstance instance, XrSession session, const XrSessionCreateInfo* ci) {
    auto* s = new SessionState();
    s->instance = instance;
    s->session = session;

    if (g.fns.getSystemProperties) {
        XrSystemProperties sp{XR_TYPE_SYSTEM_PROPERTIES};
        if (XR_SUCCEEDED(g.fns.getSystemProperties(instance, ci->systemId, &sp))) {
            if (sp.graphicsProperties.maxLayerCount > 0) {
                s->max_layers = sp.graphicsProperties.maxLayerCount;
            }
        }
    }

    // Walk next chain to detect graphics binding
    const XrBaseInStructure* next = reinterpret_cast<const XrBaseInStructure*>(ci->next);
    while (next) {
        if (next->type == XR_TYPE_GRAPHICS_BINDING_D3D11_KHR) {
            const auto* b = reinterpret_cast<const XrGraphicsBindingD3D11KHR*>(next);
            if (b->device) {
                s->gfx = GfxApi::D3D11;
                s->d11_device = b->device;
                s->d11_device->AddRef();
                s->d11_device->GetImmediateContext(&s->d11_context);
            }
            break;
        } else if (next->type == XR_TYPE_GRAPHICS_BINDING_D3D12_KHR) {
            const auto* b = reinterpret_cast<const XrGraphicsBindingD3D12KHR*>(next);
            if (b->device && b->queue) {
                s->gfx = GfxApi::D3D12;
                s->d12_device = b->device;
                s->d12_device->AddRef();
                s->d12_queue = b->queue;
                s->d12_queue->AddRef();
                if (FAILED(s->d12_device->CreateCommandAllocator(
                        D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&s->d12_alloc))) ||
                    FAILED(s->d12_device->CreateCommandList(
                        0, D3D12_COMMAND_LIST_TYPE_DIRECT, s->d12_alloc, nullptr,
                        IID_PPV_ARGS(&s->d12_list))) ||
                    FAILED(s->d12_device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&s->d12_fence)))) {
                    s->gfx = GfxApi::None;
                } else {
                    s->d12_list->Close();
                }
            }
            break;
        } else if (next->type == XR_TYPE_GRAPHICS_BINDING_OPENGL_WIN32_KHR) {
            s->gfx = GfxApi::OpenGL;
            break;
        }
        next = next->next;
    }

    if (s->gfx != GfxApi::None && g.fns.createReferenceSpace) {
        XrReferenceSpaceCreateInfo rci{XR_TYPE_REFERENCE_SPACE_CREATE_INFO};
        rci.poseInReferenceSpace = {{0, 0, 0, 1}, {0, 0, 0}};
        rci.referenceSpaceType = XR_REFERENCE_SPACE_TYPE_VIEW;
        g.fns.createReferenceSpace(session, &rci, &s->view_space);

        rci.referenceSpaceType = XR_REFERENCE_SPACE_TYPE_LOCAL;
        g.fns.createReferenceSpace(session, &rci, &s->local_space);
    }

    return s;
}

void destroy_session_state(SessionState* s) {
    if (!s) return;
    close_shm(s);
    destroy_swapchain_resources(s);

    if (s->view_space != XR_NULL_HANDLE && g.fns.destroySpace) {
        g.fns.destroySpace(s->view_space);
    }
    if (s->local_space != XR_NULL_HANDLE && g.fns.destroySpace) {
        g.fns.destroySpace(s->local_space);
    }
    if (s->d11_context) s->d11_context->Release();
    if (s->d11_device) s->d11_device->Release();

    if (s->d12_upload) s->d12_upload->Release();
    if (s->d12_fence) s->d12_fence->Release();
    if (s->d12_list) s->d12_list->Release();
    if (s->d12_alloc) s->d12_alloc->Release();
    if (s->d12_queue) s->d12_queue->Release();
    if (s->d12_device) s->d12_device->Release();

    delete s;
}

// ---------------------------------------------------------------------------
// Hooked OpenXR functions
// ---------------------------------------------------------------------------

XRAPI_ATTR XrResult XRAPI_CALL hook_xrCreateSession(
    XrInstance instance, const XrSessionCreateInfo* create_info, XrSession* session) {
    const XrResult r = g.fns.createSession(instance, create_info, session);
    if (XR_SUCCEEDED(r) && session && *session != XR_NULL_HANDLE) {
        SessionState* s = create_session_state(instance, *session, create_info);
        std::lock_guard<std::mutex> lock(g.mtx);
        g.sessions[*session] = s;
    }
    return r;
}

XRAPI_ATTR XrResult XRAPI_CALL hook_xrDestroySession(XrSession session) {
    SessionState* s = nullptr;
    {
        std::lock_guard<std::mutex> lock(g.mtx);
        auto it = g.sessions.find(session);
        if (it != g.sessions.end()) {
            s = it->second;
            g.sessions.erase(it);
        }
    }
    destroy_session_state(s);
    return g.fns.destroySession(session);
}

XRAPI_ATTR XrResult XRAPI_CALL hook_xrEndFrame(
    XrSession session, const XrFrameEndInfo* frame_end_info) {
    SessionState* s = find_session(session);
    if (!s || s->gfx == GfxApi::None || !frame_end_info) {
        return g.fns.endFrame(session, frame_end_info);
    }

    if (frame_end_info->layerCount + 1 <= s->max_layers && update_hud_from_shm(s)) {
        XrSpace space = (s->anchor_mode == kAnchorLocal && s->local_space != XR_NULL_HANDLE)
                            ? s->local_space
                            : s->view_space;
        if (space != XR_NULL_HANDLE && s->frame_w > 0 && s->frame_h > 0) {
            const float aspect = (float)s->frame_h / (float)s->frame_w;
            XrCompositionLayerQuad quad{XR_TYPE_COMPOSITION_LAYER_QUAD};
            quad.layerFlags = XR_COMPOSITION_LAYER_BLEND_TEXTURE_SOURCE_ALPHA_BIT |
                              XR_COMPOSITION_LAYER_UNPREMULTIPLIED_ALPHA_BIT;
            quad.space = space;
            quad.eyeVisibility = XR_EYE_VISIBILITY_BOTH;
            quad.subImage.swapchain = s->swapchain;
            quad.subImage.imageRect = {{0, 0}, {(int32_t)s->frame_w, (int32_t)s->frame_h}};
            quad.subImage.imageArrayIndex = 0;
            quad.pose = {{0.0f, 0.0f, 0.0f, 1.0f},
                         {0.0f, s->panel_vertical_offset_m, -s->panel_distance_m}};
            quad.size = {s->panel_width_m, s->panel_width_m * aspect};

            s->layer_ptrs.resize(frame_end_info->layerCount + 1);
            if (frame_end_info->layerCount > 0 && frame_end_info->layers) {
                std::memcpy(s->layer_ptrs.data(), frame_end_info->layers,
                            frame_end_info->layerCount * sizeof(XrCompositionLayerBaseHeader*));
            }
            s->layer_ptrs[frame_end_info->layerCount] =
                reinterpret_cast<const XrCompositionLayerBaseHeader*>(&quad);

            XrFrameEndInfo modified = *frame_end_info;
            modified.layerCount = (uint32_t)s->layer_ptrs.size();
            modified.layers = s->layer_ptrs.data();
            return g.fns.endFrame(session, &modified);
        }
    }

    return g.fns.endFrame(session, frame_end_info);
}

XRAPI_ATTR XrResult XRAPI_CALL hook_xrDestroyInstance(XrInstance instance) {
    {
        std::lock_guard<std::mutex> lock(g.mtx);
        for (auto& kv : g.sessions) {
            destroy_session_state(kv.second);
        }
        g.sessions.clear();
    }
    PFN_xrDestroyInstance destroy_fn = g.fns.destroyInstance;
    g.instance = XR_NULL_HANDLE;
    g.next_gipa = nullptr;
    g.fns = {};
    return destroy_fn ? destroy_fn(instance) : XR_SUCCESS;
}

XRAPI_ATTR XrResult XRAPI_CALL wingman_xrGetInstanceProcAddr(
    XrInstance instance, const char* name, PFN_xrVoidFunction* function) {
    if (!name || !function) {
        return XR_ERROR_HANDLE_INVALID;
    }

    if (std::strcmp(name, "xrGetInstanceProcAddr") == 0) {
        *function = reinterpret_cast<PFN_xrVoidFunction>(wingman_xrGetInstanceProcAddr);
        return XR_SUCCESS;
    }
    if (std::strcmp(name, "xrCreateSession") == 0) {
        *function = reinterpret_cast<PFN_xrVoidFunction>(hook_xrCreateSession);
        return XR_SUCCESS;
    }
    if (std::strcmp(name, "xrDestroySession") == 0) {
        *function = reinterpret_cast<PFN_xrVoidFunction>(hook_xrDestroySession);
        return XR_SUCCESS;
    }
    if (std::strcmp(name, "xrEndFrame") == 0) {
        *function = reinterpret_cast<PFN_xrVoidFunction>(hook_xrEndFrame);
        return XR_SUCCESS;
    }
    if (std::strcmp(name, "xrDestroyInstance") == 0) {
        *function = reinterpret_cast<PFN_xrVoidFunction>(hook_xrDestroyInstance);
        return XR_SUCCESS;
    }

    if (!g.next_gipa) {
        return XR_ERROR_FUNCTION_UNSUPPORTED;
    }
    return g.next_gipa(instance, name, function);
}

XRAPI_ATTR XrResult XRAPI_CALL wingman_xrCreateApiLayerInstance(
    const XrInstanceCreateInfo* create_info,
    const XrApiLayerCreateInfo* layer_info,
    XrInstance* instance) {
    if (!layer_info || !layer_info->nextInfo ||
        layer_info->structType != XR_LOADER_INTERFACE_STRUCT_API_LAYER_CREATE_INFO ||
        layer_info->structVersion != XR_API_LAYER_CREATE_INFO_STRUCT_VERSION ||
        layer_info->structSize != sizeof(XrApiLayerCreateInfo)) {
        return XR_ERROR_INITIALIZATION_FAILED;
    }

    XrApiLayerNextInfo* next = layer_info->nextInfo;
    XrApiLayerCreateInfo chained = *layer_info;
    chained.nextInfo = next->next;

    const XrResult r = next->nextCreateApiLayerInstance(create_info, &chained, instance);
    if (XR_FAILED(r)) {
        return r;
    }

    g.instance = *instance;
    g.next_gipa = next->nextGetInstanceProcAddr;
    g.fns.getInstanceProcAddr = g.next_gipa;

    load_next("xrDestroyInstance", g.fns.destroyInstance);
    load_next("xrCreateSession", g.fns.createSession);
    load_next("xrDestroySession", g.fns.destroySession);
    load_next("xrEndFrame", g.fns.endFrame);
    load_next("xrGetSystemProperties", g.fns.getSystemProperties);
    load_next("xrCreateReferenceSpace", g.fns.createReferenceSpace);
    load_next("xrDestroySpace", g.fns.destroySpace);
    load_next("xrEnumerateSwapchainFormats", g.fns.enumerateSwapchainFormats);
    load_next("xrCreateSwapchain", g.fns.createSwapchain);
    load_next("xrDestroySwapchain", g.fns.destroySwapchain);
    load_next("xrEnumerateSwapchainImages", g.fns.enumerateSwapchainImages);
    load_next("xrAcquireSwapchainImage", g.fns.acquireSwapchainImage);
    load_next("xrWaitSwapchainImage", g.fns.waitSwapchainImage);
    load_next("xrReleaseSwapchainImage", g.fns.releaseSwapchainImage);

    return XR_SUCCESS;
}

} // namespace

extern "C" __declspec(dllexport) XRAPI_ATTR XrResult XRAPI_CALL xrNegotiateLoaderApiLayerInterface(
    const XrNegotiateLoaderInfo* loader_info,
    const char* layer_name,
    XrNegotiateApiLayerRequest* api_layer_request) {
    (void)layer_name;
    if (!loader_info || !api_layer_request ||
        loader_info->structType != XR_LOADER_INTERFACE_STRUCT_LOADER_INFO ||
        loader_info->structVersion != XR_LOADER_INFO_STRUCT_VERSION ||
        loader_info->structSize != sizeof(XrNegotiateLoaderInfo) ||
        api_layer_request->structType != XR_LOADER_INTERFACE_STRUCT_API_LAYER_REQUEST ||
        api_layer_request->structVersion != XR_API_LAYER_INFO_STRUCT_VERSION ||
        api_layer_request->structSize != sizeof(XrNegotiateApiLayerRequest)) {
        return XR_ERROR_INITIALIZATION_FAILED;
    }

    api_layer_request->layerInterfaceVersion = XR_CURRENT_LOADER_API_LAYER_VERSION;
    api_layer_request->layerApiVersion = XR_CURRENT_API_VERSION;
    api_layer_request->getInstanceProcAddr = wingman_xrGetInstanceProcAddr;
    api_layer_request->createApiLayerInstance = wingman_xrCreateApiLayerInstance;
    return XR_SUCCESS;
}
