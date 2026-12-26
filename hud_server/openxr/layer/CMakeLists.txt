cmake_minimum_required(VERSION 3.21)
project(wingman-openxr-layer VERSION 1.0.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# Static CRT so XrApiLayer_wingman.dll has zero VC++ redistributable dependencies.
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")

# OpenXR headers only — an API layer must NOT link the OpenXR loader.
if(DEFINED OPENXR_SDK_PATH AND EXISTS "${OPENXR_SDK_PATH}/include/openxr/openxr_loader_negotiation.h")
    set(WINGMAN_OPENXR_INCLUDE "${OPENXR_SDK_PATH}/include")
else()
    include(FetchContent)
    FetchContent_Declare(
        openxr_sdk
        GIT_REPOSITORY https://github.com/KhronosGroup/OpenXR-SDK.git
        GIT_TAG release-1.1.49
        GIT_SHALLOW TRUE
    )
    FetchContent_GetProperties(openxr_sdk)
    if(NOT openxr_sdk_POPULATED)
        FetchContent_Populate(openxr_sdk)
    endif()
    set(WINGMAN_OPENXR_INCLUDE "${openxr_sdk_SOURCE_DIR}/include")
endif()

add_library(XrApiLayer_wingman SHARED
    layer.cpp
)

target_include_directories(XrApiLayer_wingman PRIVATE "${WINGMAN_OPENXR_INCLUDE}")
target_compile_definitions(XrApiLayer_wingman PRIVATE
    NOMINMAX
    WIN32_LEAN_AND_MEAN
    XR_USE_PLATFORM_WIN32
    XR_USE_GRAPHICS_API_D3D11
    XR_USE_GRAPHICS_API_D3D12
    XR_USE_GRAPHICS_API_OPENGL
)
target_link_libraries(XrApiLayer_wingman PRIVATE d3d11 d3d12 dxgi opengl32)

# Copy manifest next to the built DLL.
add_custom_command(TARGET XrApiLayer_wingman POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E copy_if_different
        "${CMAKE_CURRENT_SOURCE_DIR}/XrApiLayer_wingman.json"
        "$<TARGET_FILE_DIR:XrApiLayer_wingman>/XrApiLayer_wingman.json"
)
