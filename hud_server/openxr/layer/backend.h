// What the layer needs from a graphics API: a format, and a way to copy pixels into a swapchain image.
#pragma once

#include <cstdint>
#include <functional>
#include <vector>

#include "openxr_headers.h"

struct Format {
    int64_t id;
    bool bgra;
};

using EnumerateImages = std::function<bool(uint32_t count, XrSwapchainImageBaseHeader* images)>;

class Backend {
public:
    virtual ~Backend() = default;

    // Formats the HUD can be copied into, the best first. sRGB before linear: the HUD's colors are sRGB.
    virtual const std::vector<Format>& formats() const = 0;

    // Takes over the images of a new swapchain.
    virtual bool set_images(uint32_t count, const EnumerateImages& enumerate) = 0;

    // False while the GPU still works on the last copy: the upload memory is in use until then.
    virtual bool ready() = 0;

    // Copies tightly packed pixels into the top left corner of an image that was acquired and waited for.
    virtual bool copy(uint32_t image, uint32_t width, uint32_t height, const uint8_t* pixels) = 0;
};
