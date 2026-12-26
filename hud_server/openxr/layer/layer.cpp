// Wingman AI's HUD in VR: an implicit OpenXR API layer.
//
// The OpenXR loader puts it between a VR game and the headset's runtime. With every picture the game hands in
// (xrEndFrame) it adds one more flat layer that shows the HUD. The game's own layers are passed on untouched.
//
// It runs inside somebody else's game, so one rule stands above all: whatever goes wrong here costs the HUD, never
// the game. After the first real error the HUD stays away until the game starts its next VR session.

#include <algorithm>
#include <cstring>
#include <memory>
#include <mutex>
#include <unordered_map>
#include <vector>

#include "backend.h"
#include "shared_frame.h"
#include "vulkan_backend.h"
#ifdef _WIN32
#include "d3d_backend.h"
#define WINGMAN_EXPORT extern "C" __declspec(dllexport)
#else
#define WINGMAN_EXPORT extern "C" __attribute__((visibility("default")))
#endif

namespace {

#define WINGMAN_XR_FUNCTIONS(X)                                                                              \
    X(DestroyInstance) X(GetSystemProperties) X(CreateSession) X(DestroySession) X(EndFrame)                 \
    X(CreateReferenceSpace) X(DestroySpace) X(EnumerateSwapchainFormats) X(CreateSwapchain)                  \
    X(DestroySwapchain) X(EnumerateSwapchainImages) X(AcquireSwapchainImage) X(WaitSwapchainImage)           \
    X(ReleaseSwapchainImage)

// The next layer's functions, or the runtime's.
struct Next {
    PFN_xrGetInstanceProcAddr GetInstanceProcAddr{};
#define WINGMAN_DECLARE(name) PFN_xr##name name{};
    WINGMAN_XR_FUNCTIONS(WINGMAN_DECLARE)
#undef WINGMAN_DECLARE
};
Next next;

std::unique_ptr<Backend> create_backend(const void* chain) {
    for (auto* item = static_cast<const XrBaseInStructure*>(chain); item; item = item->next) {
        switch (item->type) {
            case XR_TYPE_GRAPHICS_BINDING_VULKAN_KHR:  // The same for XR_KHR_vulkan_enable and _enable2.
                return VulkanBackend::create(*reinterpret_cast<const XrGraphicsBindingVulkanKHR*>(item));
#ifdef _WIN32
            case XR_TYPE_GRAPHICS_BINDING_D3D11_KHR:
                return D3D11Backend::create(*reinterpret_cast<const XrGraphicsBindingD3D11KHR*>(item));
            case XR_TYPE_GRAPHICS_BINDING_D3D12_KHR:
                return D3D12Backend::create(*reinterpret_cast<const XrGraphicsBindingD3D12KHR*>(item));
#endif
            default:
                break;
        }
    }
    return nullptr;
}

// The HUD in one VR session of the game.
class Hud {
public:
    Hud(XrInstance instance, XrSession session, const XrSessionCreateInfo& info)
        : session_(session), backend_(create_backend(info.next)) {
        if (!backend_) return;
        XrSystemProperties system{XR_TYPE_SYSTEM_PROPERTIES};
        if (XR_SUCCEEDED(next.GetSystemProperties(instance, info.systemId, &system))) {
            max_layers_ = std::max(max_layers_, system.graphicsProperties.maxLayerCount);
        }
        XrReferenceSpaceCreateInfo space{XR_TYPE_REFERENCE_SPACE_CREATE_INFO};
        space.poseInReferenceSpace.orientation.w = 1.0f;
        space.referenceSpaceType = XR_REFERENCE_SPACE_TYPE_VIEW;
        if (XR_FAILED(next.CreateReferenceSpace(session, &space, &head_))) head_ = XR_NULL_HANDLE;
        space.referenceSpaceType = XR_REFERENCE_SPACE_TYPE_LOCAL;
        if (XR_FAILED(next.CreateReferenceSpace(session, &space, &room_))) room_ = XR_NULL_HANDLE;
        if (!head_ || !room_) broken_ = true;
    }

    ~Hud() {
        backend_.reset();  // Waits for the last copy, the images have to live until then.
        if (swapchain_) next.DestroySwapchain(swapchain_);
        if (head_) next.DestroySpace(head_);
        if (room_) next.DestroySpace(room_);
    }

    // The game's frame with the HUD on top, or null when there is nothing to add.
    const XrFrameEndInfo* add_to(const XrFrameEndInfo& frame) {
        if (broken_ || !backend_) return nullptr;
        // No layers: the game shows nothing right now, for example while it loads.
        if (!frame.layerCount || !frame.layers || frame.layerCount + 1 > max_layers_) return nullptr;
        update();
        if (broken_ || !shown_ || !frame_.alive()) return nullptr;

        quad_ = {XR_TYPE_COMPOSITION_LAYER_QUAD};
        quad_.layerFlags =
            XR_COMPOSITION_LAYER_BLEND_TEXTURE_SOURCE_ALPHA_BIT | XR_COMPOSITION_LAYER_UNPREMULTIPLIED_ALPHA_BIT;
        quad_.space = placed_.anchor == 1 ? room_ : head_;
        quad_.eyeVisibility = XR_EYE_VISIBILITY_BOTH;
        quad_.subImage.swapchain = swapchain_;
        quad_.subImage.imageRect.extent = {int32_t(placed_.width), int32_t(placed_.height)};
        quad_.pose.orientation.w = 1.0f;
        quad_.pose.position = {placed_.x, placed_.y, -placed_.distance};
        quad_.size = {placed_.panel_width, placed_.panel_height};

        layers_.assign(frame.layers, frame.layers + frame.layerCount);
        layers_.push_back(reinterpret_cast<const XrCompositionLayerBaseHeader*>(&quad_));
        with_hud_ = frame;
        with_hud_.layerCount = uint32_t(layers_.size());
        with_hud_.layers = layers_.data();
        return &with_hud_;
    }

    void give_up() { broken_ = true; }

private:
    void update() {
        // A new picture replaces one that is still waiting; only the latest counts.
        if (frame_.read(header_, pixels_)) waiting_ = true;
        if (!waiting_) return;
        if (!header_.width || !header_.height) {
            shown_ = false;
            waiting_ = false;
            return;
        }
        if (!backend_->ready()) return;  // The last picture stays for one more frame.
        if (!ensure_swapchain(header_.width, header_.height)) {
            broken_ = true;
            return;
        }

        if (!acquired_) {
            const XrSwapchainImageAcquireInfo acquire{XR_TYPE_SWAPCHAIN_IMAGE_ACQUIRE_INFO};
            if (next.AcquireSwapchainImage(swapchain_, &acquire, &image_) != XR_SUCCESS) {
                broken_ = true;
                return;
            }
            acquired_ = true;
        }
        XrSwapchainImageWaitInfo wait{XR_TYPE_SWAPCHAIN_IMAGE_WAIT_INFO};
        wait.timeout = 2000000;  // 2 ms, the game is waiting for us.
        const XrResult waited = next.WaitSwapchainImage(swapchain_, &wait);
        if (waited == XR_TIMEOUT_EXPIRED) return;  // Still acquired, the next frame waits for it again.
        if (waited != XR_SUCCESS) {
            broken_ = true;
            return;
        }

        if (bgra_) {
            for (size_t i = 0; i + 3 < pixels_.size(); i += 4) std::swap(pixels_[i], pixels_[i + 2]);
        }
        const bool copied = backend_->copy(image_, header_.width, header_.height, pixels_.data());
        const XrSwapchainImageReleaseInfo release{XR_TYPE_SWAPCHAIN_IMAGE_RELEASE_INFO};
        acquired_ = false;
        waiting_ = false;
        if (next.ReleaseSwapchainImage(swapchain_, &release) != XR_SUCCESS || !copied) {
            broken_ = true;
            return;
        }
        placed_ = header_;
        shown_ = true;
    }

    // The swapchain only grows: the HUD changes its size with every message, and a new swapchain is expensive.
    bool ensure_swapchain(uint32_t width, uint32_t height) {
        if (swapchain_ && width <= width_ && height <= height_) return true;
        const auto step = [](uint32_t size) { return (size + 255) / 256 * 256; };
        const uint32_t new_width = std::max(width_, step(width));
        const uint32_t new_height = std::max(height_, step(height));
        if (swapchain_) {
            next.DestroySwapchain(swapchain_);
            swapchain_ = XR_NULL_HANDLE;
            acquired_ = false;
            shown_ = false;
        }

        uint32_t count = 0;
        if (XR_FAILED(next.EnumerateSwapchainFormats(session_, 0, &count, nullptr))) return false;
        std::vector<int64_t> offered(count);
        if (XR_FAILED(next.EnumerateSwapchainFormats(session_, count, &count, offered.data()))) return false;
        const auto& known = backend_->formats();
        const auto format = std::find_if(known.begin(), known.end(), [&](const Format& candidate) {
            return std::find(offered.begin(), offered.end(), candidate.id) != offered.end();
        });
        if (format == known.end()) return false;
        bgra_ = format->bgra;

        XrSwapchainCreateInfo info{XR_TYPE_SWAPCHAIN_CREATE_INFO};
        info.usageFlags = XR_SWAPCHAIN_USAGE_COLOR_ATTACHMENT_BIT | XR_SWAPCHAIN_USAGE_SAMPLED_BIT |
                          XR_SWAPCHAIN_USAGE_TRANSFER_DST_BIT;
        info.format = format->id;
        info.sampleCount = info.faceCount = info.arraySize = info.mipCount = 1;
        info.width = new_width;
        info.height = new_height;
        if (XR_FAILED(next.CreateSwapchain(session_, &info, &swapchain_))) {
            swapchain_ = XR_NULL_HANDLE;
            return false;
        }
        width_ = new_width;
        height_ = new_height;
        if (XR_FAILED(next.EnumerateSwapchainImages(swapchain_, 0, &count, nullptr))) return false;
        return backend_->set_images(count, [&](uint32_t size, XrSwapchainImageBaseHeader* images) {
            return XR_SUCCEEDED(next.EnumerateSwapchainImages(swapchain_, size, &size, images));
        });
    }

    XrSession session_;
    std::unique_ptr<Backend> backend_;
    uint32_t max_layers_ = XR_MIN_COMPOSITION_LAYERS_SUPPORTED;
    XrSpace head_ = XR_NULL_HANDLE;
    XrSpace room_ = XR_NULL_HANDLE;
    bool broken_ = false;

    SharedFrame frame_;
    FrameHeader header_{};  // the latest picture
    std::vector<uint8_t> pixels_;
    bool waiting_ = false;  // it is not in the swapchain yet
    FrameHeader placed_{};  // the picture in the swapchain
    bool shown_ = false;

    XrSwapchain swapchain_ = XR_NULL_HANDLE;
    uint32_t width_ = 0;
    uint32_t height_ = 0;
    bool bgra_ = false;
    uint32_t image_ = 0;
    bool acquired_ = false;

    XrCompositionLayerQuad quad_{};
    std::vector<const XrCompositionLayerBaseHeader*> layers_;
    XrFrameEndInfo with_hud_{};
};

std::mutex huds_mutex;
std::unordered_map<XrSession, std::shared_ptr<Hud>> huds;

std::shared_ptr<Hud> take_hud(XrSession session, bool remove) {
    const std::lock_guard<std::mutex> lock(huds_mutex);
    const auto found = huds.find(session);
    if (found == huds.end()) return nullptr;
    auto hud = found->second;
    if (remove) huds.erase(found);
    return hud;
}

XRAPI_ATTR XrResult XRAPI_CALL CreateSession(XrInstance instance, const XrSessionCreateInfo* info,
                                             XrSession* session) {
    const XrResult result = next.CreateSession(instance, info, session);
    if (XR_SUCCEEDED(result)) {
        try {
            auto hud = std::make_shared<Hud>(instance, *session, *info);
            const std::lock_guard<std::mutex> lock(huds_mutex);
            huds[*session] = std::move(hud);
        } catch (...) {
            // Out of memory: this session has no HUD.
        }
    }
    return result;
}

XRAPI_ATTR XrResult XRAPI_CALL DestroySession(XrSession session) {
    take_hud(session, true).reset();
    return next.DestroySession(session);
}

XRAPI_ATTR XrResult XRAPI_CALL EndFrame(XrSession session, const XrFrameEndInfo* frame) {
    const auto hud = frame ? take_hud(session, false) : nullptr;
    const XrFrameEndInfo* with_hud = nullptr;
    if (hud) {
        try {
            with_hud = hud->add_to(*frame);
        } catch (...) {
            hud->give_up();
        }
    }
    if (!with_hud) return next.EndFrame(session, frame);

    const XrResult result = next.EndFrame(session, with_hud);
    if (XR_SUCCEEDED(result) || result == XR_ERROR_SESSION_LOST || result == XR_ERROR_INSTANCE_LOST) return result;
    // The runtime does not take it. If that is because of the HUD, the game's own frame still gets through.
    hud->give_up();
    return next.EndFrame(session, frame);
}

XRAPI_ATTR XrResult XRAPI_CALL DestroyInstance(XrInstance instance) {
    {
        const std::lock_guard<std::mutex> lock(huds_mutex);
        huds.clear();
    }
    const auto destroy = next.DestroyInstance;
    next = {};
    return destroy(instance);
}

XRAPI_ATTR XrResult XRAPI_CALL GetInstanceProcAddr(XrInstance instance, const char* name,
                                                   PFN_xrVoidFunction* function) {
    const struct {
        const char* name;
        PFN_xrVoidFunction function;
    } ours[] = {
        {"xrGetInstanceProcAddr", reinterpret_cast<PFN_xrVoidFunction>(GetInstanceProcAddr)},
        {"xrDestroyInstance", reinterpret_cast<PFN_xrVoidFunction>(DestroyInstance)},
        {"xrCreateSession", reinterpret_cast<PFN_xrVoidFunction>(CreateSession)},
        {"xrDestroySession", reinterpret_cast<PFN_xrVoidFunction>(DestroySession)},
        {"xrEndFrame", reinterpret_cast<PFN_xrVoidFunction>(EndFrame)},
    };
    for (const auto& entry : ours) {
        if (std::strcmp(name, entry.name) == 0) {
            *function = entry.function;
            return XR_SUCCESS;
        }
    }
    return next.GetInstanceProcAddr ? next.GetInstanceProcAddr(instance, name, function) : XR_ERROR_HANDLE_INVALID;
}

XRAPI_ATTR XrResult XRAPI_CALL CreateApiLayerInstance(const XrInstanceCreateInfo* info,
                                                      const XrApiLayerCreateInfo* layer, XrInstance* instance) {
    if (!layer || layer->structType != XR_LOADER_INTERFACE_STRUCT_API_LAYER_CREATE_INFO || !layer->nextInfo) {
        return XR_ERROR_INITIALIZATION_FAILED;
    }
    XrApiLayerCreateInfo rest = *layer;
    rest.nextInfo = layer->nextInfo->next;
    const XrResult result = layer->nextInfo->nextCreateApiLayerInstance(info, &rest, instance);
    if (XR_FAILED(result)) return result;

    next.GetInstanceProcAddr = layer->nextInfo->nextGetInstanceProcAddr;
#define WINGMAN_LOAD(name) \
    next.GetInstanceProcAddr(*instance, "xr" #name, reinterpret_cast<PFN_xrVoidFunction*>(&next.name));
    WINGMAN_XR_FUNCTIONS(WINGMAN_LOAD)
#undef WINGMAN_LOAD
    return result;
}

}  // namespace

WINGMAN_EXPORT XRAPI_ATTR XrResult XRAPI_CALL xrNegotiateLoaderApiLayerInterface(
    const XrNegotiateLoaderInfo* loader, const char* /*layer_name*/, XrNegotiateApiLayerRequest* request) {
    if (!loader || !request || loader->structType != XR_LOADER_INTERFACE_STRUCT_LOADER_INFO ||
        request->structType != XR_LOADER_INTERFACE_STRUCT_API_LAYER_REQUEST ||
        loader->minInterfaceVersion > XR_CURRENT_LOADER_API_LAYER_VERSION ||
        loader->maxInterfaceVersion < XR_CURRENT_LOADER_API_LAYER_VERSION) {
        return XR_ERROR_INITIALIZATION_FAILED;
    }
    request->layerInterfaceVersion = XR_CURRENT_LOADER_API_LAYER_VERSION;
    request->layerApiVersion = XR_MAKE_VERSION(1, 0, 0);
    request->getInstanceProcAddr = GetInstanceProcAddr;
    request->createApiLayerInstance = CreateApiLayerInstance;
    return XR_SUCCESS;
}
