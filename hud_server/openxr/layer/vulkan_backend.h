// Copies the HUD into Vulkan swapchain images, on the game's own device and queue.
//
// OpenXR allows that inside xrEndFrame: the game must not use the queue it gave to the session meanwhile. An image
// comes from xrWaitSwapchainImage as COLOR_ATTACHMENT_OPTIMAL and has to go back like that.
#pragma once

#include <cstring>
#include <memory>

#ifndef _WIN32
#include <dlfcn.h>
#endif

#include "backend.h"

#define WINGMAN_VULKAN_FUNCTIONS(X)                                                                             \
    X(GetDeviceQueue) X(CreateCommandPool) X(DestroyCommandPool) X(ResetCommandPool) X(AllocateCommandBuffers)  \
    X(BeginCommandBuffer) X(EndCommandBuffer) X(CmdPipelineBarrier) X(CmdCopyBufferToImage) X(QueueSubmit)      \
    X(CreateFence) X(DestroyFence) X(ResetFences) X(GetFenceStatus) X(WaitForFences) X(CreateBuffer)            \
    X(DestroyBuffer) X(GetBufferMemoryRequirements) X(AllocateMemory) X(FreeMemory) X(BindBufferMemory) X(MapMemory)

class VulkanBackend final : public Backend {
public:
    // Null when the game's Vulkan cannot be used, the game then runs without the HUD.
    static std::unique_ptr<VulkanBackend> create(const XrGraphicsBindingVulkanKHR& binding) {
        std::unique_ptr<VulkanBackend> backend(new VulkanBackend());
        return backend->init(binding) ? std::move(backend) : nullptr;
    }

    ~VulkanBackend() override {
        if (!device_) return;
        if (pending_ && vk.WaitForFences(device_, 1, &fence_, VK_TRUE, 1000000000ull) != VK_SUCCESS) {
            return;  // The GPU hangs or is lost. Leaking a little is better than freeing what it uses.
        }
        free_buffer();
        if (fence_) vk.DestroyFence(device_, fence_, nullptr);
        if (pool_) vk.DestroyCommandPool(device_, pool_, nullptr);
    }

    const std::vector<Format>& formats() const override {
        static const std::vector<Format> list = {
            {VK_FORMAT_R8G8B8A8_SRGB, false},
            {VK_FORMAT_B8G8R8A8_SRGB, true},
            {VK_FORMAT_R8G8B8A8_UNORM, false},
            {VK_FORMAT_B8G8R8A8_UNORM, true},
        };
        return list;
    }

    bool set_images(uint32_t count, const EnumerateImages& enumerate) override {
        images_.assign(count, {XR_TYPE_SWAPCHAIN_IMAGE_VULKAN_KHR});
        return enumerate(count, reinterpret_cast<XrSwapchainImageBaseHeader*>(images_.data()));
    }

    bool ready() override {
        if (pending_ && vk.GetFenceStatus(device_, fence_) == VK_SUCCESS) pending_ = false;
        return !pending_;
    }

    bool copy(uint32_t image, uint32_t width, uint32_t height, const uint8_t* pixels) override {
        const VkDeviceSize bytes = VkDeviceSize(width) * height * 4;
        if (image >= images_.size() || !reserve(bytes)) return false;
        std::memcpy(mapped_, pixels, size_t(bytes));

        VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
        begin.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
        if (vk.ResetCommandPool(device_, pool_, 0) != VK_SUCCESS ||
            vk.BeginCommandBuffer(commands_, &begin) != VK_SUCCESS) {
            return false;
        }

        VkImageMemoryBarrier barrier{VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER};
        barrier.image = images_[image].image;
        barrier.subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1};
        barrier.srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
        barrier.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
        barrier.oldLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL;
        barrier.newLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL;
        barrier.dstAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
        vk.CmdPipelineBarrier(commands_, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 0,
                              nullptr, 0, nullptr, 1, &barrier);

        VkBufferImageCopy region{};
        region.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1};
        region.imageExtent = {width, height, 1};
        vk.CmdCopyBufferToImage(commands_, buffer_, barrier.image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &region);

        barrier.oldLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL;
        barrier.newLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL;
        barrier.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
        barrier.dstAccessMask = VK_ACCESS_MEMORY_READ_BIT | VK_ACCESS_MEMORY_WRITE_BIT;
        vk.CmdPipelineBarrier(commands_, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0, 0,
                              nullptr, 0, nullptr, 1, &barrier);

        VkSubmitInfo submit{VK_STRUCTURE_TYPE_SUBMIT_INFO};
        submit.commandBufferCount = 1;
        submit.pCommandBuffers = &commands_;
        if (vk.EndCommandBuffer(commands_) != VK_SUCCESS || vk.ResetFences(device_, 1, &fence_) != VK_SUCCESS ||
            vk.QueueSubmit(queue_, 1, &submit, fence_) != VK_SUCCESS) {
            return false;
        }
        pending_ = true;
        return true;
    }

private:
    VulkanBackend() = default;

    bool init(const XrGraphicsBindingVulkanKHR& binding) {
#ifdef _WIN32
        HMODULE library = GetModuleHandleA("vulkan-1.dll");  // The game has loaded it.
        auto instance_proc = library ? reinterpret_cast<PFN_vkGetInstanceProcAddr>(
                                           reinterpret_cast<void*>(GetProcAddress(library, "vkGetInstanceProcAddr")))
                                     : nullptr;
#else
        // The game has loaded it. Wine and many engines keep it to themselves, so RTLD_DEFAULT alone does not see it.
        void* library = dlopen("libvulkan.so.1", RTLD_NOW | RTLD_NOLOAD);
        auto instance_proc = reinterpret_cast<PFN_vkGetInstanceProcAddr>(
            dlsym(library ? library : RTLD_DEFAULT, "vkGetInstanceProcAddr"));
        if (library) dlclose(library);  // Only our reference; the game's keeps it loaded.
#endif
        if (!instance_proc || !binding.instance || !binding.physicalDevice || !binding.device) return false;
        auto memory_properties = reinterpret_cast<PFN_vkGetPhysicalDeviceMemoryProperties>(
            instance_proc(binding.instance, "vkGetPhysicalDeviceMemoryProperties"));
        auto device_proc =
            reinterpret_cast<PFN_vkGetDeviceProcAddr>(instance_proc(binding.instance, "vkGetDeviceProcAddr"));
        if (!memory_properties || !device_proc) return false;

        bool complete = true;
#define WINGMAN_LOAD(name)                                                                       \
    vk.name = reinterpret_cast<PFN_vk##name>(device_proc(binding.device, "vk" #name));           \
    complete = complete && vk.name;
        WINGMAN_VULKAN_FUNCTIONS(WINGMAN_LOAD)
#undef WINGMAN_LOAD
        if (!complete) return false;

        memory_properties(binding.physicalDevice, &memory_);
        device_ = binding.device;
        vk.GetDeviceQueue(device_, binding.queueFamilyIndex, binding.queueIndex, &queue_);

        VkCommandPoolCreateInfo pool{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
        pool.queueFamilyIndex = binding.queueFamilyIndex;
        if (!queue_ || vk.CreateCommandPool(device_, &pool, nullptr, &pool_) != VK_SUCCESS) return false;
        VkCommandBufferAllocateInfo allocate{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
        allocate.commandPool = pool_;
        allocate.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY;
        allocate.commandBufferCount = 1;
        VkFenceCreateInfo fence{VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
        if (vk.AllocateCommandBuffers(device_, &allocate, &commands_) != VK_SUCCESS) return false;
        return vk.CreateFence(device_, &fence, nullptr, &fence_) == VK_SUCCESS;
    }

    // Upload memory for that many bytes. Only called while no copy is running.
    bool reserve(VkDeviceSize bytes) {
        if (buffer_ && capacity_ >= bytes) return true;
        free_buffer();
        VkBufferCreateInfo info{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
        info.size = bytes;
        info.usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT;
        if (vk.CreateBuffer(device_, &info, nullptr, &buffer_) != VK_SUCCESS) return false;

        VkMemoryRequirements needs{};
        vk.GetBufferMemoryRequirements(device_, buffer_, &needs);
        const VkMemoryPropertyFlags wanted =
            VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
        for (uint32_t i = 0; i < memory_.memoryTypeCount; ++i) {
            if (!(needs.memoryTypeBits & (1u << i)) || (memory_.memoryTypes[i].propertyFlags & wanted) != wanted) {
                continue;
            }
            VkMemoryAllocateInfo allocate{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
            allocate.allocationSize = needs.size;
            allocate.memoryTypeIndex = i;
            if (vk.AllocateMemory(device_, &allocate, nullptr, &buffer_memory_) == VK_SUCCESS) break;
            buffer_memory_ = VK_NULL_HANDLE;
        }
        if (!buffer_memory_ || vk.BindBufferMemory(device_, buffer_, buffer_memory_, 0) != VK_SUCCESS ||
            vk.MapMemory(device_, buffer_memory_, 0, VK_WHOLE_SIZE, 0, &mapped_) != VK_SUCCESS) {
            free_buffer();
            return false;
        }
        capacity_ = bytes;
        return true;
    }

    void free_buffer() {
        if (buffer_) vk.DestroyBuffer(device_, buffer_, nullptr);
        if (buffer_memory_) vk.FreeMemory(device_, buffer_memory_, nullptr);  // Unmaps it too.
        buffer_ = VK_NULL_HANDLE;
        buffer_memory_ = VK_NULL_HANDLE;
        mapped_ = nullptr;
        capacity_ = 0;
    }

#define WINGMAN_DECLARE(name) PFN_vk##name name{};
    struct {
        WINGMAN_VULKAN_FUNCTIONS(WINGMAN_DECLARE)
    } vk;
#undef WINGMAN_DECLARE

    VkDevice device_{};
    VkQueue queue_{};
    VkPhysicalDeviceMemoryProperties memory_{};
    VkCommandPool pool_{};
    VkCommandBuffer commands_{};
    VkFence fence_{};
    bool pending_ = false;
    VkBuffer buffer_{};
    VkDeviceMemory buffer_memory_{};
    void* mapped_ = nullptr;
    VkDeviceSize capacity_ = 0;
    std::vector<XrSwapchainImageVulkanKHR> images_;
};
