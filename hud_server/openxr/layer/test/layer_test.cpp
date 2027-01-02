// Plays both sides of the layer: the game above it, on a real graphics device, and the headset's runtime below.
// Driven by run.py over stdin, one word per frame:
//   frame    hands in a frame and prints what reached the runtime, with the HUD's pixels in the output file
//   busy     the same, with the swapchain image not ready in time
//   reject   the same, with a runtime that refuses the additional layer
//   broken   a frame the runtime refuses in any case; prints how often it was handed in
// and without a frame:
//   controls the game sets up its controllers; prints how many bindings and action sets reached the runtime
//   plain    from now on the runtime refuses every binding, action set and sync that is not the game's own
//   hands    from now on the headset sees the hands (lost: not any more)
//   wine <file>  maps a Windows program the way Wine does (Linux)
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <iterator>
#include <memory>
#include <string>
#include <vector>

#include "openxr_headers.h"
#ifdef _WIN32
#include <dxgi1_4.h>
#else
#include <dlfcn.h>
#include <fcntl.h>
#include <sys/mman.h>
#include <unistd.h>
#endif

[[noreturn]] void fail(const std::string& what) {
    std::cout << "FAILED " << what << std::endl;
    std::exit(1);
}
void check(bool ok, const std::string& what) {
    if (!ok) fail(what);
}

void* load_library(const char* path) {
#ifdef _WIN32
    return reinterpret_cast<void*>(LoadLibraryA(path));
#else
#ifdef __linux__
    return dlopen(path, RTLD_NOW | RTLD_LOCAL);  // Like Wine: the layer has to find Vulkan by itself.
#else
    return dlopen(path, RTLD_NOW | RTLD_GLOBAL);
#endif
#endif
}
void* find_function(void* library, const char* name) {
#ifdef _WIN32
    return reinterpret_cast<void*>(GetProcAddress(static_cast<HMODULE>(library), name));
#else
    return dlsym(library, name);
#endif
}

constexpr uint32_t kImages = 3;

struct Device {
    virtual ~Device() = default;
    virtual const void* binding() const = 0;
    virtual std::vector<int64_t> formats() const = 0;
    virtual void create_images(int64_t format, uint32_t width, uint32_t height) = 0;
    virtual void destroy_images() = 0;
    virtual void fill(XrSwapchainImageBaseHeader* images) const = 0;
    virtual std::vector<uint8_t> read(uint32_t image, uint32_t width, uint32_t height) = 0;
};

// ── Vulkan ───────────────────────────────────────────────────────────────

PFN_vkGetInstanceProcAddr vk_instance_proc;
int vulkan_errors = 0;

VKAPI_ATTR VkBool32 VKAPI_CALL on_vulkan_message(VkDebugUtilsMessageSeverityFlagBitsEXT,
                                                 VkDebugUtilsMessageTypeFlagsEXT,
                                                 const VkDebugUtilsMessengerCallbackDataEXT* data, void*) {
    std::cerr << data->pMessage << std::endl;
    ++vulkan_errors;
    return VK_FALSE;
}

struct VulkanDevice final : Device {
    VkInstance instance{};
    VkPhysicalDevice physical{};
    VkDevice device{};
    VkQueue queue{};
    VkCommandPool pool{};
    XrGraphicsBindingVulkanKHR xr{XR_TYPE_GRAPHICS_BINDING_VULKAN_KHR};
    VkImage images[kImages]{};
    VkDeviceMemory memory[kImages]{};

    template <typename F>
    F get(const char* name) const {
        auto function = reinterpret_cast<F>(vk_instance_proc(instance, name));
        check(function != nullptr, name);
        return function;
    }
#define VK(name) get<PFN_##name>(#name)

    explicit VulkanDevice(const char* library, bool validate) {
        void* vulkan = load_library(library);
        check(vulkan, "load Vulkan");
        vk_instance_proc = reinterpret_cast<PFN_vkGetInstanceProcAddr>(find_function(vulkan, "vkGetInstanceProcAddr"));
        check(vk_instance_proc, "vkGetInstanceProcAddr");
        VkApplicationInfo app{VK_STRUCTURE_TYPE_APPLICATION_INFO};
        app.apiVersion = VK_API_VERSION_1_1;
        VkInstanceCreateInfo info{VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
        info.pApplicationInfo = &app;
        const char* layer = "VK_LAYER_KHRONOS_validation";
        const char* extension = VK_EXT_DEBUG_UTILS_EXTENSION_NAME;
        const VkBool32 on = VK_TRUE;
        const VkLayerSettingEXT sync{layer, "validate_sync", VK_LAYER_SETTING_TYPE_BOOL32_EXT, 1, &on};
        VkLayerSettingsCreateInfoEXT settings{VK_STRUCTURE_TYPE_LAYER_SETTINGS_CREATE_INFO_EXT};
        settings.settingCount = 1;
        settings.pSettings = &sync;
        if (validate) {
            info.pNext = &settings;
            info.enabledLayerCount = info.enabledExtensionCount = 1;
            info.ppEnabledLayerNames = &layer;
            info.ppEnabledExtensionNames = &extension;
        }
        check(VK(vkCreateInstance)(&info, nullptr, &instance) == VK_SUCCESS, "vkCreateInstance");
        if (validate) {
            VkDebugUtilsMessengerCreateInfoEXT debug{VK_STRUCTURE_TYPE_DEBUG_UTILS_MESSENGER_CREATE_INFO_EXT};
            debug.messageSeverity = VK_DEBUG_UTILS_MESSAGE_SEVERITY_ERROR_BIT_EXT;
            debug.messageType = VK_DEBUG_UTILS_MESSAGE_TYPE_VALIDATION_BIT_EXT;
            debug.pfnUserCallback = on_vulkan_message;
            VkDebugUtilsMessengerEXT messenger;
            check(VK(vkCreateDebugUtilsMessengerEXT)(instance, &debug, nullptr, &messenger) == VK_SUCCESS, "messenger");
        }
        uint32_t one = 1;
        VK(vkEnumeratePhysicalDevices)(instance, &one, &physical);
        check(physical, "a Vulkan device");
        const float priority = 1.0f;
        VkDeviceQueueCreateInfo queues{VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO};
        queues.queueCount = 1;
        queues.pQueuePriorities = &priority;
        VkDeviceCreateInfo create{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO};
        create.queueCreateInfoCount = 1;
        create.pQueueCreateInfos = &queues;
        check(VK(vkCreateDevice)(physical, &create, nullptr, &device) == VK_SUCCESS, "vkCreateDevice");
        VK(vkGetDeviceQueue)(device, 0, 0, &queue);
        VkCommandPoolCreateInfo pools{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
        VK(vkCreateCommandPool)(device, &pools, nullptr, &pool);
        xr.instance = instance;
        xr.physicalDevice = physical;
        xr.device = device;
    }

    ~VulkanDevice() override {
        VK(vkDeviceWaitIdle)(device);
        destroy_images();
        VK(vkDestroyCommandPool)(device, pool, nullptr);
        VK(vkDestroyDevice)(device, nullptr);  // Validation reports here what the layer left behind.
    }

    const void* binding() const override { return &xr; }
    std::vector<int64_t> formats() const override { return {VK_FORMAT_D32_SFLOAT, VK_FORMAT_B8G8R8A8_SRGB}; }

    uint32_t memory_type(uint32_t bits, VkMemoryPropertyFlags wanted) const {
        VkPhysicalDeviceMemoryProperties properties;
        VK(vkGetPhysicalDeviceMemoryProperties)(physical, &properties);
        for (uint32_t i = 0; i < properties.memoryTypeCount; ++i) {
            if ((bits & (1u << i)) && (properties.memoryTypes[i].propertyFlags & wanted) == wanted) return i;
        }
        fail("memory type");
    }

    template <typename Record>
    void run(Record record) {
        VkCommandBufferAllocateInfo allocate{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
        allocate.commandPool = pool;
        allocate.commandBufferCount = 1;
        VkCommandBuffer commands;
        VK(vkAllocateCommandBuffers)(device, &allocate, &commands);
        VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
        begin.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
        VK(vkBeginCommandBuffer)(commands, &begin);
        record(commands);
        VK(vkEndCommandBuffer)(commands);
        VkSubmitInfo submit{VK_STRUCTURE_TYPE_SUBMIT_INFO};
        submit.commandBufferCount = 1;
        submit.pCommandBuffers = &commands;
        check(VK(vkQueueSubmit)(queue, 1, &submit, VK_NULL_HANDLE) == VK_SUCCESS, "vkQueueSubmit");
        VK(vkQueueWaitIdle)(queue);
        VK(vkFreeCommandBuffers)(device, pool, 1, &commands);
    }

    void transition(VkCommandBuffer commands, VkImage image, VkImageLayout from, VkImageLayout to) {
        VkImageMemoryBarrier barrier{VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER};
        barrier.image = image;
        barrier.oldLayout = from;
        barrier.newLayout = to;
        barrier.srcAccessMask = VK_ACCESS_MEMORY_WRITE_BIT;
        barrier.dstAccessMask = VK_ACCESS_MEMORY_READ_BIT | VK_ACCESS_MEMORY_WRITE_BIT;
        barrier.subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1};
        VK(vkCmdPipelineBarrier)(commands, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0,
                                 0, nullptr, 0, nullptr, 1, &barrier);
    }

    void create_images(int64_t format, uint32_t width, uint32_t height) override {
        for (uint32_t i = 0; i < kImages; ++i) {
            VkImageCreateInfo info{VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO};
            info.imageType = VK_IMAGE_TYPE_2D;
            info.format = VkFormat(format);
            info.extent = {width, height, 1};
            info.mipLevels = info.arrayLayers = 1;
            info.samples = VK_SAMPLE_COUNT_1_BIT;
            info.usage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_SAMPLED_BIT |
                         VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT;
            check(VK(vkCreateImage)(device, &info, nullptr, &images[i]) == VK_SUCCESS, "vkCreateImage");
            VkMemoryRequirements needs;
            VK(vkGetImageMemoryRequirements)(device, images[i], &needs);
            VkMemoryAllocateInfo allocate{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
            allocate.allocationSize = needs.size;
            allocate.memoryTypeIndex = memory_type(needs.memoryTypeBits, 0);
            check(VK(vkAllocateMemory)(device, &allocate, nullptr, &memory[i]) == VK_SUCCESS, "vkAllocateMemory");
            VK(vkBindImageMemory)(device, images[i], memory[i], 0);
            run([&](VkCommandBuffer commands) {
                transition(commands, images[i], VK_IMAGE_LAYOUT_UNDEFINED, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL);
            });
        }
    }

    void destroy_images() override {
        for (uint32_t i = 0; i < kImages; ++i) {
            VK(vkDestroyImage)(device, images[i], nullptr);
            VK(vkFreeMemory)(device, memory[i], nullptr);
            images[i] = {};
            memory[i] = {};
        }
    }

    void fill(XrSwapchainImageBaseHeader* out) const override {
        for (uint32_t i = 0; i < kImages; ++i) reinterpret_cast<XrSwapchainImageVulkanKHR*>(out)[i].image = images[i];
    }

    std::vector<uint8_t> read(uint32_t image, uint32_t width, uint32_t height) override {
        VkBufferCreateInfo info{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
        info.size = VkDeviceSize(width) * height * 4;
        info.usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT;
        VkBuffer buffer;
        VK(vkCreateBuffer)(device, &info, nullptr, &buffer);
        VkMemoryRequirements needs;
        VK(vkGetBufferMemoryRequirements)(device, buffer, &needs);
        VkMemoryAllocateInfo allocate{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
        allocate.allocationSize = needs.size;
        allocate.memoryTypeIndex = memory_type(
            needs.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
        VkDeviceMemory space;
        VK(vkAllocateMemory)(device, &allocate, nullptr, &space);
        VK(vkBindBufferMemory)(device, buffer, space, 0);
        run([&](VkCommandBuffer commands) {
            transition(commands, images[image], VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL,
                       VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL);
            VkBufferImageCopy region{};
            region.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1};
            region.imageExtent = {width, height, 1};
            VK(vkCmdCopyImageToBuffer)(commands, images[image], VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, buffer, 1,
                                       &region);
            transition(commands, images[image], VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
                       VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL);
        });
        std::vector<uint8_t> pixels(size_t(info.size));
        void* mapped;
        VK(vkMapMemory)(device, space, 0, VK_WHOLE_SIZE, 0, &mapped);
        std::memcpy(pixels.data(), mapped, pixels.size());
        VK(vkDestroyBuffer)(device, buffer, nullptr);
        VK(vkFreeMemory)(device, space, nullptr);
        for (size_t i = 0; i < pixels.size(); i += 4) std::swap(pixels[i], pixels[i + 2]);  // BGRA, see formats()
        return pixels;
    }
};

// ── Direct3D, on Windows' software renderer ──────────────────────────────

#ifdef _WIN32
struct D3D11Device final : Device {
    ID3D11Device* device{};
    ID3D11DeviceContext* context{};
    XrGraphicsBindingD3D11KHR xr{XR_TYPE_GRAPHICS_BINDING_D3D11_KHR};
    ID3D11Texture2D* images[kImages]{};

    D3D11Device() {
        check(SUCCEEDED(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_WARP, nullptr, 0, nullptr, 0, D3D11_SDK_VERSION,
                                          &device, nullptr, &context)),
              "D3D11CreateDevice");
        xr.device = device;
    }
    const void* binding() const override { return &xr; }
    std::vector<int64_t> formats() const override {
        return {DXGI_FORMAT_D32_FLOAT, DXGI_FORMAT_R8G8B8A8_UNORM, DXGI_FORMAT_R8G8B8A8_UNORM_SRGB};
    }
    void create_images(int64_t format, uint32_t width, uint32_t height) override {
        check(format == DXGI_FORMAT_R8G8B8A8_UNORM_SRGB, "sRGB before linear");
        D3D11_TEXTURE2D_DESC desc{};
        desc.Width = width;
        desc.Height = height;
        desc.MipLevels = desc.ArraySize = desc.SampleDesc.Count = 1;
        desc.Format = DXGI_FORMAT_R8G8B8A8_TYPELESS;  // What runtimes hand out.
        desc.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
        for (auto& image : images) check(SUCCEEDED(device->CreateTexture2D(&desc, nullptr, &image)), "texture");
    }
    void destroy_images() override {
        for (auto& image : images) {
            if (image) image->Release();
            image = nullptr;
        }
    }
    void fill(XrSwapchainImageBaseHeader* out) const override {
        for (uint32_t i = 0; i < kImages; ++i) reinterpret_cast<XrSwapchainImageD3D11KHR*>(out)[i].texture = images[i];
    }
    std::vector<uint8_t> read(uint32_t image, uint32_t width, uint32_t height) override {
        D3D11_TEXTURE2D_DESC desc;
        images[image]->GetDesc(&desc);
        desc.BindFlags = 0;
        desc.Usage = D3D11_USAGE_STAGING;
        desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        ID3D11Texture2D* copy;
        check(SUCCEEDED(device->CreateTexture2D(&desc, nullptr, &copy)), "staging texture");
        context->CopyResource(copy, images[image]);
        D3D11_MAPPED_SUBRESOURCE mapped;
        check(SUCCEEDED(context->Map(copy, 0, D3D11_MAP_READ, 0, &mapped)), "Map");
        std::vector<uint8_t> pixels(size_t(width) * height * 4);
        for (uint32_t y = 0; y < height; ++y) {
            std::memcpy(&pixels[size_t(y) * width * 4], static_cast<uint8_t*>(mapped.pData) + y * mapped.RowPitch,
                        size_t(width) * 4);
        }
        context->Unmap(copy, 0);
        copy->Release();
        return pixels;
    }
};

struct D3D12Device final : Device {
    ID3D12Device* device{};
    ID3D12InfoQueue* messages{};
    ID3D12CommandQueue* queue{};
    ID3D12CommandAllocator* allocator{};
    ID3D12GraphicsCommandList* commands{};
    ID3D12Fence* fence{};
    UINT64 fence_value = 0;
    XrGraphicsBindingD3D12KHR xr{XR_TYPE_GRAPHICS_BINDING_D3D12_KHR};
    ID3D12Resource* images[kImages]{};

    D3D12Device() {
        ID3D12Debug* debug;
        if (SUCCEEDED(D3D12GetDebugInterface(IID_PPV_ARGS(&debug)))) debug->EnableDebugLayer();
        IDXGIFactory4* factory;
        IDXGIAdapter* warp;
        check(SUCCEEDED(CreateDXGIFactory1(IID_PPV_ARGS(&factory))), "factory");
        check(SUCCEEDED(factory->EnumWarpAdapter(IID_PPV_ARGS(&warp))), "WARP");
        check(SUCCEEDED(D3D12CreateDevice(warp, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device))), "D3D12CreateDevice");
        device->QueryInterface(IID_PPV_ARGS(&messages));
        std::cerr << "D3D12 debug layer: " << (messages ? "on" : "not installed") << std::endl;
        D3D12_COMMAND_QUEUE_DESC desc{};
        check(SUCCEEDED(device->CreateCommandQueue(&desc, IID_PPV_ARGS(&queue))), "queue");
        device->CreateCommandAllocator(desc.Type, IID_PPV_ARGS(&allocator));
        device->CreateCommandList(0, desc.Type, allocator, nullptr, IID_PPV_ARGS(&commands));
        commands->Close();
        device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence));
        xr.device = device;
        xr.queue = queue;
    }
    ~D3D12Device() override {
        if (!messages) return;
        for (UINT64 i = 0; i < messages->GetNumStoredMessages(); ++i) {
            SIZE_T size = 0;
            messages->GetMessage(i, nullptr, &size);
            std::vector<char> space(size);
            auto* message = reinterpret_cast<D3D12_MESSAGE*>(space.data());
            messages->GetMessage(i, message, &size);
            if (message->Severity <= D3D12_MESSAGE_SEVERITY_ERROR) fail(message->pDescription);
        }
    }
    const void* binding() const override { return &xr; }
    std::vector<int64_t> formats() const override { return {DXGI_FORMAT_R8G8B8A8_UNORM_SRGB}; }
    void create_images(int64_t, uint32_t width, uint32_t height) override {
        D3D12_HEAP_PROPERTIES heap{};
        heap.Type = D3D12_HEAP_TYPE_DEFAULT;
        D3D12_RESOURCE_DESC desc{};
        desc.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        desc.Width = width;
        desc.Height = height;
        desc.DepthOrArraySize = desc.MipLevels = 1;
        desc.SampleDesc.Count = 1;
        desc.Format = DXGI_FORMAT_R8G8B8A8_TYPELESS;
        desc.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
        for (auto& image : images) {
            check(SUCCEEDED(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &desc,
                                                            D3D12_RESOURCE_STATE_RENDER_TARGET, nullptr,
                                                            IID_PPV_ARGS(&image))),
                  "texture");
        }
    }
    void wait() {
        queue->Signal(fence, ++fence_value);
        while (fence->GetCompletedValue() < fence_value) Sleep(1);
    }
    void destroy_images() override {
        wait();
        for (auto& image : images) {
            if (image) image->Release();
            image = nullptr;
        }
    }
    void fill(XrSwapchainImageBaseHeader* out) const override {
        for (uint32_t i = 0; i < kImages; ++i) reinterpret_cast<XrSwapchainImageD3D12KHR*>(out)[i].texture = images[i];
    }
    void transition(ID3D12Resource* texture, D3D12_RESOURCE_STATES before, D3D12_RESOURCE_STATES after) {
        D3D12_RESOURCE_BARRIER barrier{};
        barrier.Transition = {texture, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES, before, after};
        commands->ResourceBarrier(1, &barrier);
    }
    std::vector<uint8_t> read(uint32_t image, uint32_t width, uint32_t height) override {
        const UINT pitch = (width * 4 + 255) / 256 * 256;
        D3D12_HEAP_PROPERTIES heap{};
        heap.Type = D3D12_HEAP_TYPE_READBACK;
        D3D12_RESOURCE_DESC desc{};
        desc.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
        desc.Width = UINT64(pitch) * height;
        desc.Height = desc.DepthOrArraySize = desc.MipLevels = 1;
        desc.SampleDesc.Count = 1;
        desc.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        ID3D12Resource* buffer;
        check(SUCCEEDED(device->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &desc,
                                                        D3D12_RESOURCE_STATE_COPY_DEST, nullptr,
                                                        IID_PPV_ARGS(&buffer))),
              "readback buffer");
        allocator->Reset();
        commands->Reset(allocator, nullptr);
        transition(images[image], D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE);
        D3D12_TEXTURE_COPY_LOCATION from{};
        from.pResource = images[image];
        from.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        D3D12_TEXTURE_COPY_LOCATION to{};
        to.pResource = buffer;
        to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        to.PlacedFootprint.Footprint = {DXGI_FORMAT_R8G8B8A8_UNORM, width, height, 1, pitch};
        const D3D12_BOX box{0, 0, 0, width, height, 1};
        commands->CopyTextureRegion(&to, 0, 0, 0, &from, &box);
        transition(images[image], D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_RENDER_TARGET);
        commands->Close();
        ID3D12CommandList* lists[] = {commands};
        queue->ExecuteCommandLists(1, lists);
        wait();
        uint8_t* mapped;
        check(SUCCEEDED(buffer->Map(0, nullptr, reinterpret_cast<void**>(&mapped))), "Map");
        std::vector<uint8_t> pixels(size_t(width) * height * 4);
        for (uint32_t y = 0; y < height; ++y) {
            std::memcpy(&pixels[size_t(y) * width * 4], mapped + size_t(y) * pitch, size_t(width) * 4);
        }
        buffer->Unmap(0, nullptr);
        buffer->Release();
        return pixels;
    }
};
#endif

// ── The runtime below the layer ──────────────────────────────────────────

struct Runtime {
    std::unique_ptr<Device> device;
    std::string output;
    bool busy = false;
    bool reject = false;
    bool broken = false;
    int tries = 0;
    int spaces = 0;
    int swapchains = 0;
    int created = 0;
    uint32_t next_image = 0;
    int acquired = -1;
    bool waited = false;
    int released = -1;
    bool plain = false;
    bool hands = false;
    uint32_t bindings = 0;
    uint32_t attached = 0;
    uint32_t synced = 0;
} runtime;

const auto kInstance = XrInstance(1);
const auto kSession = XrSession(2);
const auto kSwapchain = XrSwapchain(3);

XRAPI_ATTR XrResult XRAPI_CALL DestroyInstance(XrInstance) { return XR_SUCCESS; }
XRAPI_ATTR XrResult XRAPI_CALL GetSystemProperties(XrInstance, XrSystemId, XrSystemProperties* out) {
    out->graphicsProperties.maxLayerCount = 16;
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL CreateSession(XrInstance, const XrSessionCreateInfo*, XrSession* out) {
    *out = kSession;
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL DestroySession(XrSession) {
    check(runtime.spaces == 0 && runtime.swapchains == 0, "everything is given back before the session ends");
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL CreateReferenceSpace(XrSession, const XrReferenceSpaceCreateInfo* info, XrSpace* out) {
    *out = XrSpace(uint64_t(info->referenceSpaceType));
    ++runtime.spaces;
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL DestroySpace(XrSpace) {
    --runtime.spaces;
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL EnumerateSwapchainFormats(XrSession, uint32_t capacity, uint32_t* count, int64_t* out) {
    const auto formats = runtime.device->formats();
    *count = uint32_t(formats.size());
    if (capacity) std::copy(formats.begin(), formats.end(), out);
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL CreateSwapchain(XrSession, const XrSwapchainCreateInfo* info, XrSwapchain* out) {
    check(runtime.swapchains == 0, "one swapchain at a time");
    runtime.device->create_images(info->format, info->width, info->height);
    ++runtime.swapchains;
    ++runtime.created;
    *out = kSwapchain;
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL DestroySwapchain(XrSwapchain) {
    runtime.device->destroy_images();
    --runtime.swapchains;
    runtime.acquired = -1;
    runtime.waited = false;
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL EnumerateSwapchainImages(XrSwapchain, uint32_t capacity, uint32_t* count,
                                                        XrSwapchainImageBaseHeader* out) {
    *count = kImages;
    if (capacity) runtime.device->fill(out);
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL AcquireSwapchainImage(XrSwapchain, const XrSwapchainImageAcquireInfo*, uint32_t* out) {
    check(runtime.acquired < 0, "one image at a time");
    *out = runtime.next_image++ % kImages;
    runtime.acquired = int(*out);
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL WaitSwapchainImage(XrSwapchain, const XrSwapchainImageWaitInfo*) {
    check(runtime.acquired >= 0 && !runtime.waited, "wait after acquire");
    if (runtime.busy) return XR_TIMEOUT_EXPIRED;
    runtime.waited = true;
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL ReleaseSwapchainImage(XrSwapchain, const XrSwapchainImageReleaseInfo*) {
    check(runtime.waited, "release after wait");
    runtime.released = runtime.acquired;
    runtime.acquired = -1;
    runtime.waited = false;
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL EndFrame(XrSession, const XrFrameEndInfo* frame) {
    if (runtime.broken) return runtime.tries++ ? XR_ERROR_CALL_ORDER_INVALID : XR_ERROR_LAYER_INVALID;
    if (runtime.reject && frame->layerCount > 1) return XR_ERROR_LAYER_INVALID;
    check(frame->layers[0]->type == XR_TYPE_COMPOSITION_LAYER_PROJECTION, "the game's own layer comes first");
    if (frame->layerCount == 1) {
        std::cout << "game" << std::endl;
        return XR_SUCCESS;
    }
    const auto& quad = *reinterpret_cast<const XrCompositionLayerQuad*>(frame->layers[1]);
    check(frame->layerCount == 2 && quad.type == XR_TYPE_COMPOSITION_LAYER_QUAD, "one flat layer on top");
    check(quad.subImage.swapchain == kSwapchain && runtime.released >= 0, "a picture that was released");
    const auto& size = quad.subImage.imageRect.extent;
    const auto pixels = runtime.device->read(uint32_t(runtime.released), uint32_t(size.width), uint32_t(size.height));
    FILE* file = std::fopen(runtime.output.c_str(), "wb");
    check(file && std::fwrite(pixels.data(), 1, pixels.size(), file) == pixels.size(), "write the picture");
    std::fclose(file);
    std::cout << "hud " << size.width << ' ' << size.height << ' ' << quad.pose.position.x << ' '
              << quad.pose.position.y << ' ' << quad.pose.position.z << ' ' << quad.size.width << ' '
              << quad.size.height << ' ' << quad.pose.orientation.x << ' ' << quad.pose.orientation.y << ' '
              << quad.pose.orientation.z << ' ' << quad.pose.orientation.w << ' ' << uint64_t(quad.space) << ' ' << runtime.created << std::endl;
    return XR_SUCCESS;
}

// The controllers. The game has one action set with one action, number 1 each; the layer's are number 2.
const char* const kPaths[] = {"", "/user/hand/left", "/user/hand/right", "/user/hand/left/input/grip/pose",
                              "/user/hand/right/input/grip/pose", "/user/hand/right/input/select/click",
                              "/interaction_profiles/khr/simple_controller"};
XRAPI_ATTR XrResult XRAPI_CALL StringToPath(XrInstance, const char* text, XrPath* out) {
    for (XrPath path = 1; path < std::size(kPaths); ++path) {
        if (!std::strcmp(text, kPaths[path])) return *out = path, XR_SUCCESS;
    }
    return XR_ERROR_PATH_FORMAT_INVALID;
}
XRAPI_ATTR XrResult XRAPI_CALL CreateActionSet(XrInstance, const XrActionSetCreateInfo* info, XrActionSet* out) {
    check(info->priority == 0, "the game's controls go first");
    *out = XrActionSet(2);
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL DestroyActionSet(XrActionSet) { return XR_SUCCESS; }
XRAPI_ATTR XrResult XRAPI_CALL CreateAction(XrActionSet set, const XrActionCreateInfo* info, XrAction* out) {
    check(set == XrActionSet(2) && info->actionType == XR_ACTION_TYPE_POSE_INPUT, "only a pose is asked for");
    *out = XrAction(2);
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL SuggestInteractionProfileBindings(XrInstance,
                                                                 const XrInteractionProfileSuggestedBinding* info) {
    if (runtime.plain && info->countSuggestedBindings > 1) return XR_ERROR_PATH_UNSUPPORTED;
    check(info->suggestedBindings[0].action == XrAction(1), "the game's own binding is still there");
    runtime.bindings = info->countSuggestedBindings;
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL AttachSessionActionSets(XrSession, const XrSessionActionSetsAttachInfo* info) {
    if (runtime.plain && info->countActionSets > 1) return XR_ERROR_VALIDATION_FAILURE;
    check(info->actionSets[0] == XrActionSet(1), "the game's own action set is still there");
    runtime.attached = info->countActionSets;
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL SyncActions(XrSession, const XrActionsSyncInfo* info) {
    if (runtime.plain && info->countActiveActionSets > 1) return XR_ERROR_VALIDATION_FAILURE;
    check(info->activeActionSets[0].actionSet == XrActionSet(1), "the game's own controls are read");
    runtime.synced = info->countActiveActionSets;
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL CreateActionSpace(XrSession, const XrActionSpaceCreateInfo* info, XrSpace* out) {
    check(info->action == XrAction(2), "a space for the layer's own action");
    *out = XrSpace(100 + info->subactionPath);
    ++runtime.spaces;
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL LocateSpace(XrSpace space, XrSpace base, XrTime time, XrSpaceLocation* out) {
    check(base == XrSpace(uint64_t(XR_REFERENCE_SPACE_TYPE_LOCAL)) && time == 42, "in the room, at the frame's time");
    const bool head = space == XrSpace(uint64_t(XR_REFERENCE_SPACE_TYPE_VIEW));
    out->locationFlags = 0;
    if (!head && (!runtime.hands || runtime.synced < 2)) return XR_SUCCESS;
    out->locationFlags = XR_SPACE_LOCATION_POSITION_VALID_BIT | XR_SPACE_LOCATION_ORIENTATION_VALID_BIT;
    out->pose.orientation.w = 1.0f;
    // run.py knows these places.
    out->pose.position = head ? XrVector3f{0.1f, 0.2f, 0.0f}
                              : XrVector3f{space == XrSpace(101) ? -0.3f : 0.3f, -0.4f, -0.5f};
    return XR_SUCCESS;
}
XRAPI_ATTR XrResult XRAPI_CALL GetInstanceProcAddr(XrInstance, const char* name, PFN_xrVoidFunction* out) {
#define ENTRY(function) \
    if (!std::strcmp(name, "xr" #function)) return *out = reinterpret_cast<PFN_xrVoidFunction>(function), XR_SUCCESS;
    ENTRY(DestroyInstance) ENTRY(GetSystemProperties) ENTRY(CreateSession) ENTRY(DestroySession) ENTRY(EndFrame)
    ENTRY(CreateReferenceSpace) ENTRY(DestroySpace) ENTRY(EnumerateSwapchainFormats) ENTRY(CreateSwapchain)
    ENTRY(DestroySwapchain) ENTRY(EnumerateSwapchainImages) ENTRY(AcquireSwapchainImage) ENTRY(WaitSwapchainImage)
    ENTRY(ReleaseSwapchainImage) ENTRY(StringToPath) ENTRY(CreateActionSet) ENTRY(DestroyActionSet)
    ENTRY(CreateAction) ENTRY(SuggestInteractionProfileBindings) ENTRY(AttachSessionActionSets) ENTRY(SyncActions)
    ENTRY(CreateActionSpace) ENTRY(LocateSpace)
    return XR_ERROR_FUNCTION_UNSUPPORTED;
}
XRAPI_ATTR XrResult XRAPI_CALL CreateInstance(const XrInstanceCreateInfo*, const XrApiLayerCreateInfo*,
                                              XrInstance* out) {
    *out = kInstance;
    return XR_SUCCESS;
}

int main(int count, char** arguments) {
    check(count >= 4, "usage: layer_test <layer> <picture file> vulkan <library> [validate] | d3d11 | d3d12");
    runtime.output = arguments[2];
    const std::string api = arguments[3];
    if (api == "vulkan") runtime.device = std::make_unique<VulkanDevice>(arguments[4], count > 5);
#ifdef _WIN32
    if (api == "d3d11") runtime.device = std::make_unique<D3D11Device>();
    if (api == "d3d12") runtime.device = std::make_unique<D3D12Device>();
#endif
    check(runtime.device != nullptr, "unknown graphics API " + api);

    // What the OpenXR loader does
    void* library = load_library(arguments[1]);
    check(library, "load the layer");
    const auto negotiate = reinterpret_cast<PFN_xrNegotiateLoaderApiLayerInterface>(
        find_function(library, "xrNegotiateLoaderApiLayerInterface"));
    check(negotiate, "the layer's entry point");
    XrNegotiateLoaderInfo loader{};
    loader.structType = XR_LOADER_INTERFACE_STRUCT_LOADER_INFO;
    loader.structVersion = XR_LOADER_INFO_STRUCT_VERSION;
    loader.structSize = sizeof(loader);
    loader.minInterfaceVersion = 1;
    loader.maxInterfaceVersion = XR_CURRENT_LOADER_API_LAYER_VERSION;
    loader.minApiVersion = XR_MAKE_VERSION(1, 0, 0);
    loader.maxApiVersion = XR_MAKE_VERSION(1, 0x3ff, 0xfff);
    XrNegotiateApiLayerRequest layer{};
    layer.structType = XR_LOADER_INTERFACE_STRUCT_API_LAYER_REQUEST;
    layer.structVersion = XR_API_LAYER_INFO_STRUCT_VERSION;
    layer.structSize = sizeof(layer);
    check(negotiate(&loader, "XR_APILAYER_WINGMAN_hud", &layer) == XR_SUCCESS, "negotiate");
    XrApiLayerNextInfo below{};
    below.structType = XR_LOADER_INTERFACE_STRUCT_API_LAYER_NEXT_INFO;
    below.structVersion = XR_API_LAYER_NEXT_INFO_STRUCT_VERSION;
    below.structSize = sizeof(below);
    below.nextGetInstanceProcAddr = GetInstanceProcAddr;
    below.nextCreateApiLayerInstance = CreateInstance;
    XrApiLayerCreateInfo create{};
    create.structType = XR_LOADER_INTERFACE_STRUCT_API_LAYER_CREATE_INFO;
    create.structVersion = XR_API_LAYER_CREATE_INFO_STRUCT_VERSION;
    create.structSize = sizeof(create);
    create.nextInfo = &below;
    const XrInstanceCreateInfo instance_info{XR_TYPE_INSTANCE_CREATE_INFO};
    XrInstance instance;
    check(layer.createApiLayerInstance(&instance_info, &create, &instance) == XR_SUCCESS, "create the instance");
    const auto game = [&](const char* name) {
        PFN_xrVoidFunction function{};
        check(layer.getInstanceProcAddr(instance, name, &function) == XR_SUCCESS, name);
        return function;
    };

    // What a game does
    XrSessionCreateInfo session_info{XR_TYPE_SESSION_CREATE_INFO};
    session_info.next = runtime.device->binding();
    XrSession session;
    check(reinterpret_cast<PFN_xrCreateSession>(game("xrCreateSession"))(instance, &session_info, &session) ==
              XR_SUCCESS,
          "create the session");
    const auto end_frame = reinterpret_cast<PFN_xrEndFrame>(game("xrEndFrame"));
    const XrCompositionLayerProjection projection{XR_TYPE_COMPOSITION_LAYER_PROJECTION};
    const auto* layers = reinterpret_cast<const XrCompositionLayerBaseHeader*>(&projection);
    XrFrameEndInfo frame{XR_TYPE_FRAME_END_INFO};
    frame.displayTime = 42;
    frame.layerCount = 1;
    frame.layers = &layers;
    std::cout << "ready" << std::endl;
    bool controls = false;
    const auto sync = reinterpret_cast<PFN_xrSyncActions>(game("xrSyncActions"));
    for (std::string word; std::cin >> word;) {
        if (word == "plain") {
            runtime.plain = true;
            continue;
        }
        if (word == "hands" || word == "lost") {
            runtime.hands = word == "hands";
            continue;
        }
#ifndef _WIN32
        if (word == "wine") {
            std::string path;
            std::getline(std::cin >> std::ws, path);
            const int file = open(path.c_str(), O_RDONLY);
            check(file >= 0 && mmap(nullptr, 1, PROT_READ, MAP_PRIVATE, file, 0) != MAP_FAILED, "map " + path);
            close(file);
            continue;
        }
#endif
        const XrActionSet set = XrActionSet(1);
        if (word == "controls") {
            const XrActionSuggestedBinding binding{XrAction(1), 5};
            XrInteractionProfileSuggestedBinding suggested{XR_TYPE_INTERACTION_PROFILE_SUGGESTED_BINDING};
            suggested.interactionProfile = 6;
            suggested.countSuggestedBindings = 1;
            suggested.suggestedBindings = &binding;
            check(reinterpret_cast<PFN_xrSuggestInteractionProfileBindings>(
                      game("xrSuggestInteractionProfileBindings"))(instance, &suggested) == XR_SUCCESS,
                  "suggest the bindings");
            XrSessionActionSetsAttachInfo attach{XR_TYPE_SESSION_ACTION_SETS_ATTACH_INFO};
            attach.countActionSets = 1;
            attach.actionSets = &set;
            check(reinterpret_cast<PFN_xrAttachSessionActionSets>(game("xrAttachSessionActionSets"))(
                      session, &attach) == XR_SUCCESS,
                  "attach the action set");
            controls = true;
            std::cout << "controls " << runtime.bindings << ' ' << runtime.attached << std::endl;
            continue;
        }
        if (controls) {
            const XrActiveActionSet active{set, XR_NULL_PATH};
            XrActionsSyncInfo info{XR_TYPE_ACTIONS_SYNC_INFO};
            info.countActiveActionSets = 1;
            info.activeActionSets = &active;
            check(sync(session, &info) == XR_SUCCESS, "read the controls");
        }
        runtime.busy = word == "busy";
        runtime.reject = word == "reject";
        runtime.broken = word == "broken";
        runtime.tries = 0;
        const XrResult result = end_frame(session, &frame);
        check(result == (runtime.broken ? XR_ERROR_LAYER_INVALID : XR_SUCCESS), "xrEndFrame");
        if (runtime.broken) std::cout << "refused " << runtime.tries << std::endl;
    }
    reinterpret_cast<PFN_xrDestroySession>(game("xrDestroySession"))(session);
    reinterpret_cast<PFN_xrDestroyInstance>(game("xrDestroyInstance"))(instance);
    runtime.device.reset();
    check(vulkan_errors == 0, "Vulkan validation");
    std::cout << "done" << std::endl;
}
