cmake_minimum_required(VERSION 3.21)
project(wingman-openxr-layer VERSION 1.0.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_VISIBILITY_PRESET hidden)

# Static runtime: the layer runs inside games and must not depend on what is installed.
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")

# Headers only. A layer must not link the OpenXR loader, and Vulkan comes from the game.
include(FetchContent)
FetchContent_Declare(openxr
    URL https://github.com/KhronosGroup/OpenXR-SDK/archive/refs/tags/release-1.1.49.tar.gz
    URL_HASH SHA256=74e9260a1876b0540171571a09bad853302ec68a911200321be8b0591ca94111
    SOURCE_SUBDIR headers-only)
FetchContent_Declare(vulkan_headers
    URL https://github.com/KhronosGroup/Vulkan-Headers/archive/refs/tags/v1.3.290.tar.gz
    URL_HASH SHA256=f38a653bf93cab7a2a229a53d2d53b1cba9a2819e4c0a7de13c54085bde9bcf5
    SOURCE_SUBDIR headers-only)
FetchContent_MakeAvailable(openxr vulkan_headers)

add_library(headers INTERFACE)
target_include_directories(headers INTERFACE
    ${CMAKE_CURRENT_SOURCE_DIR} ${openxr_SOURCE_DIR}/include ${vulkan_headers_SOURCE_DIR}/include)
target_compile_definitions(headers INTERFACE VK_NO_PROTOTYPES XR_USE_GRAPHICS_API_VULKAN)
if(WIN32)
    target_compile_definitions(headers INTERFACE
        NOMINMAX WIN32_LEAN_AND_MEAN XR_USE_PLATFORM_WIN32 XR_USE_GRAPHICS_API_D3D11 XR_USE_GRAPHICS_API_D3D12)
endif()

add_library(XrApiLayer_wingman SHARED layer.cpp)
target_link_libraries(XrApiLayer_wingman PRIVATE headers ${CMAKE_DL_LIBS})
set_target_properties(XrApiLayer_wingman PROPERTIES PREFIX "")
if(WIN32)
    # Core's version, so there is no second one to raise.
    file(STRINGS ${CMAKE_CURRENT_SOURCE_DIR}/../../../services/system_manager.py version_line REGEX "^LOCAL_VERSION = ")
    string(REGEX MATCH "[0-9]+[.][0-9]+[.][0-9]+" WINGMAN_VERSION "${version_line}")
    if(NOT WINGMAN_VERSION)
        message(FATAL_ERROR "No LOCAL_VERSION in services/system_manager.py")
    endif()
    string(REPLACE "." "," WINGMAN_NUMBERS "${WINGMAN_VERSION}")
    configure_file(version.rc.in version.rc @ONLY)
    target_sources(XrApiLayer_wingman PRIVATE ${CMAKE_CURRENT_BINARY_DIR}/version.rc)
endif()
if(UNIX AND NOT APPLE)
    # The same on Linux: nothing but the C library, and no symbol a game or its container could mix up with its own.
    target_link_libraries(XrApiLayer_wingman PRIVATE rt)
    target_link_options(XrApiLayer_wingman PRIVATE
        -static-libstdc++ -static-libgcc -Wl,-z,defs -Wl,--version-script=${CMAKE_CURRENT_SOURCE_DIR}/exports.map)
endif()

# A stand-in for game and headset, see test/run.py.
add_executable(layer_test test/layer_test.cpp)
target_link_libraries(layer_test PRIVATE headers ${CMAKE_DL_LIBS})
if(WIN32)
    target_link_libraries(layer_test PRIVATE d3d11 d3d12 dxgi)
endif()
