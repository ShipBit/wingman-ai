// The OpenXR headers with the graphics APIs the layer knows, in the order they need.
#pragma once

#ifdef _WIN32
#include <windows.h>

#include <d3d11.h>
#include <d3d12.h>
#endif

#include <vulkan/vulkan.h>

#include <openxr/openxr.h>
#include <openxr/openxr_loader_negotiation.h>
#include <openxr/openxr_platform.h>
