"""Which llama-server build Core runs, and where each platform downloads it.

No Core imports here: scripts/mirror_llama_server.py reads this module in CI
with nothing but the standard library installed.

Windows downloads signed copies from our R2. Smart App Control blocks every
unsigned .exe and .dll that Microsoft's cloud does not know, and llama.cpp does
not sign its Windows builds. The "Mirror llama-server" workflow signs them and
puts them on R2; run it once after changing LLAMA_SERVER_VERSION (docs/ci-cd.md).
macOS and Linux download the upstream release.
"""

# Update this to get newer llama.cpp features, then run the mirror workflow.
# NOTE on disabling Qwen3.5 thinking: older builds (b8400) honored the
# `--reasoning-budget 0` launch flag, but newer builds (verified b9488) ignore
# it for this model and require `chat_template_kwargs={"enable_thinking": false}`
# in the request body instead (see llama_cpp_provider.support / llama_cpp_remote).
# Both mechanisms are now sent, so this is safe to keep current.
LLAMA_SERVER_VERSION = "b9488"

# Platform + backend → release asset name
# On Windows, multiple backends are available; macOS/Linux use one universal build.
LLAMA_SERVER_ASSETS: dict[str, dict[str, str]] = {
    "Darwin_arm64": {
        "default": f"llama-{LLAMA_SERVER_VERSION}-bin-macos-arm64.tar.gz",
    },
    "Darwin_x86_64": {
        "default": f"llama-{LLAMA_SERVER_VERSION}-bin-macos-x64.tar.gz",
    },
    "Windows_AMD64": {
        "vulkan": f"llama-{LLAMA_SERVER_VERSION}-bin-win-vulkan-x64.zip",
        "cuda": f"llama-{LLAMA_SERVER_VERSION}-bin-win-cuda-12.4-x64.zip",
        "cpu": f"llama-{LLAMA_SERVER_VERSION}-bin-win-cpu-x64.zip",
    },
    "Linux_x86_64": {
        "default": f"llama-{LLAMA_SERVER_VERSION}-bin-ubuntu-x64.tar.gz",
    },
}

# CUDA runtime DLLs asset (needed alongside the CUDA llama-server binary on Windows)
LLAMA_SERVER_CUDA_RUNTIME = "cudart-llama-bin-win-cuda-12.4-x64.zip"

UPSTREAM_BASE = "https://github.com/ggml-org/llama.cpp/releases/download"
SIGNED_MIRROR_BASE = "https://release.wingman-ai.com/llama-server"


def windows_assets() -> list[str]:
    """Every Windows asset Core may download: one per backend, and the CUDA runtime."""
    return [*LLAMA_SERVER_ASSETS["Windows_AMD64"].values(), LLAMA_SERVER_CUDA_RUNTIME]


def upstream_url(asset_name: str) -> str:
    return f"{UPSTREAM_BASE}/{LLAMA_SERVER_VERSION}/{asset_name}"


def mirror_url(asset_name: str) -> str:
    return f"{SIGNED_MIRROR_BASE}/{LLAMA_SERVER_VERSION}/{asset_name}"


def download_url(asset_name: str, system: str) -> str:
    """Where Core downloads an asset on `system` (a platform.system() value)."""
    return mirror_url(asset_name) if system == "Windows" else upstream_url(asset_name)
