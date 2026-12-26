// Copies the HUD into Direct3D swapchain images, on the game's own device.
#pragma once

#include <cstring>
#include <memory>

#include "backend.h"

template <typename T>
void release(T*& object) {
    if (object) object->Release();
    object = nullptr;
}

inline const std::vector<Format>& dxgi_formats() {
    static const std::vector<Format> list = {
        {DXGI_FORMAT_R8G8B8A8_UNORM_SRGB, false},
        {DXGI_FORMAT_B8G8R8A8_UNORM_SRGB, true},
        {DXGI_FORMAT_R8G8B8A8_UNORM, false},
        {DXGI_FORMAT_B8G8R8A8_UNORM, true},
    };
    return list;
}

class D3D11Backend final : public Backend {
public:
    static std::unique_ptr<D3D11Backend> create(const XrGraphicsBindingD3D11KHR& binding) {
        if (!binding.device) return nullptr;
        std::unique_ptr<D3D11Backend> backend(new D3D11Backend());
        binding.device->GetImmediateContext(&backend->context_);
        return backend;
    }

    ~D3D11Backend() override { release(context_); }

    const std::vector<Format>& formats() const override { return dxgi_formats(); }

    bool set_images(uint32_t count, const EnumerateImages& enumerate) override {
        images_.assign(count, {XR_TYPE_SWAPCHAIN_IMAGE_D3D11_KHR});
        return enumerate(count, reinterpret_cast<XrSwapchainImageBaseHeader*>(images_.data()));
    }

    bool ready() override { return true; }  // UpdateSubresource takes its own copy of the pixels.

    bool copy(uint32_t image, uint32_t width, uint32_t height, const uint8_t* pixels) override {
        if (image >= images_.size()) return false;
        const D3D11_BOX box{0, 0, 0, width, height, 1};
        context_->UpdateSubresource(images_[image].texture, 0, &box, pixels, width * 4, 0);
        return true;
    }

private:
    D3D11Backend() = default;

    ID3D11DeviceContext* context_ = nullptr;
    std::vector<XrSwapchainImageD3D11KHR> images_;
};

// An image comes from xrWaitSwapchainImage in the state RENDER_TARGET and has to go back in it.
class D3D12Backend final : public Backend {
public:
    static std::unique_ptr<D3D12Backend> create(const XrGraphicsBindingD3D12KHR& binding) {
        std::unique_ptr<D3D12Backend> backend(new D3D12Backend());
        return backend->init(binding) ? std::move(backend) : nullptr;
    }

    ~D3D12Backend() override {
        if (!ready()) {
            HANDLE done = CreateEventA(nullptr, FALSE, FALSE, nullptr);
            if (done && SUCCEEDED(fence_->SetEventOnCompletion(copies_, done))) WaitForSingleObject(done, 1000);
            if (done) CloseHandle(done);
            if (!ready()) return;  // The GPU hangs. Leaking a little is better than freeing what it uses.
        }
        release(upload_);
        release(fence_);
        release(commands_);
        release(allocator_);
        release(queue_);
        release(device_);
    }

    const std::vector<Format>& formats() const override { return dxgi_formats(); }

    bool set_images(uint32_t count, const EnumerateImages& enumerate) override {
        images_.assign(count, {XR_TYPE_SWAPCHAIN_IMAGE_D3D12_KHR});
        return enumerate(count, reinterpret_cast<XrSwapchainImageBaseHeader*>(images_.data()));
    }

    bool ready() override { return !fence_ || fence_->GetCompletedValue() >= copies_; }

    bool copy(uint32_t image, uint32_t width, uint32_t height, const uint8_t* pixels) override {
        const UINT align = D3D12_TEXTURE_DATA_PITCH_ALIGNMENT;
        const UINT pitch = (width * 4 + align - 1) / align * align;
        if (image >= images_.size() || !reserve(UINT64(pitch) * height)) return false;

        void* mapped = nullptr;
        const D3D12_RANGE nothing_read{0, 0};
        if (FAILED(upload_->Map(0, &nothing_read, &mapped))) return false;
        for (uint32_t y = 0; y < height; ++y) {
            std::memcpy(static_cast<uint8_t*>(mapped) + size_t(y) * pitch, pixels + size_t(y) * width * 4,
                        size_t(width) * 4);
        }
        upload_->Unmap(0, nullptr);
        if (FAILED(allocator_->Reset()) || FAILED(commands_->Reset(allocator_, nullptr))) return false;

        ID3D12Resource* texture = images_[image].texture;
        transition(texture, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_DEST);
        D3D12_TEXTURE_COPY_LOCATION from{};
        from.pResource = upload_;
        from.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        // The runtime may have made the texture typeless; the copy then goes by the family of its format.
        from.PlacedFootprint.Footprint = {family_format(texture->GetDesc().Format), width, height, 1, pitch};
        D3D12_TEXTURE_COPY_LOCATION to{};
        to.pResource = texture;
        to.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        commands_->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
        transition(texture, D3D12_RESOURCE_STATE_COPY_DEST, D3D12_RESOURCE_STATE_RENDER_TARGET);
        if (FAILED(commands_->Close())) return false;

        ID3D12CommandList* lists[] = {commands_};
        queue_->ExecuteCommandLists(1, lists);
        return SUCCEEDED(queue_->Signal(fence_, ++copies_));
    }

private:
    D3D12Backend() = default;

    bool init(const XrGraphicsBindingD3D12KHR& binding) {
        if (!binding.device || !binding.queue) return false;
        device_ = binding.device;
        device_->AddRef();
        queue_ = binding.queue;
        queue_->AddRef();
        const D3D12_COMMAND_LIST_TYPE type = queue_->GetDesc().Type;
        return SUCCEEDED(device_->CreateCommandAllocator(type, IID_PPV_ARGS(&allocator_))) &&
               SUCCEEDED(device_->CreateCommandList(0, type, allocator_, nullptr, IID_PPV_ARGS(&commands_))) &&
               SUCCEEDED(commands_->Close()) &&
               SUCCEEDED(device_->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&fence_)));
    }

    static DXGI_FORMAT family_format(DXGI_FORMAT format) {
        switch (format) {
            case DXGI_FORMAT_B8G8R8A8_TYPELESS:
            case DXGI_FORMAT_B8G8R8A8_UNORM:
            case DXGI_FORMAT_B8G8R8A8_UNORM_SRGB:
                return DXGI_FORMAT_B8G8R8A8_UNORM;
            default:
                return DXGI_FORMAT_R8G8B8A8_UNORM;
        }
    }

    void transition(ID3D12Resource* texture, D3D12_RESOURCE_STATES before, D3D12_RESOURCE_STATES after) {
        D3D12_RESOURCE_BARRIER barrier{};
        barrier.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        barrier.Transition.pResource = texture;
        barrier.Transition.StateBefore = before;
        barrier.Transition.StateAfter = after;
        barrier.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
        commands_->ResourceBarrier(1, &barrier);
    }

    // Upload memory for that many bytes. Only called while no copy is running.
    bool reserve(UINT64 bytes) {
        if (upload_ && capacity_ >= bytes) return true;
        release(upload_);
        D3D12_HEAP_PROPERTIES heap{};
        heap.Type = D3D12_HEAP_TYPE_UPLOAD;
        D3D12_RESOURCE_DESC buffer{};
        buffer.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
        buffer.Width = bytes;
        buffer.Height = 1;
        buffer.DepthOrArraySize = 1;
        buffer.MipLevels = 1;
        buffer.SampleDesc.Count = 1;
        buffer.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        if (FAILED(device_->CreateCommittedResource(&heap, D3D12_HEAP_FLAG_NONE, &buffer,
                                                    D3D12_RESOURCE_STATE_GENERIC_READ, nullptr,
                                                    IID_PPV_ARGS(&upload_)))) {
            upload_ = nullptr;
            return false;
        }
        capacity_ = bytes;
        return true;
    }

    ID3D12Device* device_ = nullptr;
    ID3D12CommandQueue* queue_ = nullptr;
    ID3D12CommandAllocator* allocator_ = nullptr;
    ID3D12GraphicsCommandList* commands_ = nullptr;
    ID3D12Fence* fence_ = nullptr;
    UINT64 copies_ = 0;
    ID3D12Resource* upload_ = nullptr;
    UINT64 capacity_ = 0;
    std::vector<XrSwapchainImageD3D12KHR> images_;
};
