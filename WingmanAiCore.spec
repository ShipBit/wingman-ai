# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec file for WingmanAI Core

This spec file bundles:
- The WingmanAI Core Python application
- NVIDIA CUDA libraries for GPU-accelerated speech recognition (Parakeet via onnxruntime-gpu)
- All required data files and dependencies

NVIDIA CUDA 13 Libraries (nvidia/cu13/ and nvidia/cudnn/):
- nvidia-cublas: cuBLAS for matrix operations
- nvidia-cudnn-cu13: cuDNN for deep learning primitives
- nvidia-cuda-runtime: CUDA runtime
- nvidia-cuda-nvrtc: NVRTC for runtime compilation
- nvidia-cufft, nvidia-curand (Linux): linked by onnxruntime-gpu's CUDA provider

These libraries enable GPU acceleration without requiring users to install CUDA separately.
"""

import os
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, collect_all, copy_metadata

# Determine the venv site-packages path based on the platform
if sys.platform == 'win32':
    SITE_PACKAGES = 'venv/Lib/site-packages'
else:
    # For local development on macOS/Linux
    SITE_PACKAGES = 'venv/lib/python3.11/site-packages'

# ============================================================================
# DATA FILES
# ============================================================================
# Format: (source, destination_folder)
datas = [
    # The Azure Speech SDK used to be bundled here. It went out with the provider
    # on 2026-09-11 and `azure-cognitiveservices-speech` is no longer in
    # requirements.txt. Leaving the entry would have failed the first CI build:
    # PyInstaller aborts on an --add-data source that does not exist, and CI
    # installs the venv from requirements.txt, so the path is simply not there.
    # It survived locally only because the old package is still in the dev venv.

    # Application assets and resources
    ('assets', 'assets'),
    ('services', 'services'),
    ('wingmen', 'wingmen'),
    ('templates/configs', 'templates/configs'),
    # Vocabulary presets for the speech correction, one text file per game.
    ('templates/vocabulary', 'templates/vocabulary'),
    ('templates/common_words', 'templates/common_words'),
    ('templates/pronunciation', 'templates/pronunciation'),
    ('templates/pocket_tts', 'templates/pocket_tts'),
    # Azure voice of each shipped Wingman per spoken language.
    ('templates/azure', 'templates/azure'),
    # Inworld voice of each shipped Wingman per spoken language.
    ('templates/inworld', 'templates/inworld'),
    # Edge voice of each shipped Wingman per spoken language.
    ('templates/edge', 'templates/edge'),
    ('audio_samples', 'audio_samples'),
    # Silero VAD, runs on the onnxruntime that Parakeet already needs.
    ('audio_models', 'audio_models'),
    ('prompts', 'prompts'),
    ('LICENSE', '.'),
]

# Bundled skills, file by file: a skill's own tests/ folder (and Python's
# caches) stay out of the build. The test suite in tests/ is never bundled.
def collect_skills():
    found = []
    for dirpath, dirnames, filenames in os.walk('skills'):
        dirnames[:] = [d for d in dirnames if d not in ('tests', '__pycache__')]
        found += [(os.path.join(dirpath, name), dirpath) for name in filenames]
    return found


datas += collect_skills()

# Automatically bundle all contents from explicit_deps/
# Add any dependencies that need manual bundling to explicit_deps/ and they'll be copied to _internal/
if os.path.exists('explicit_deps'):
    for item in os.listdir('explicit_deps'):
        item_path = os.path.join('explicit_deps', item)
        if os.path.isdir(item_path):
            datas.append((item_path, item))
            print(f"Adding explicit dependency: {item}")
        elif os.path.isfile(item_path):
            datas.append((item_path, '.'))
            print(f"Adding explicit file: {item}")

# Add python3.dll if it exists (Windows only)
if os.path.exists('lib/python3.dll'):
    datas.append(('lib/python3.dll', '.'))

# Bundle Wingman AI's implicit OpenXR API layer on Windows
if sys.platform == 'win32' and os.path.exists('hud_server/openxr/bin/win64'):
    datas.append(('hud_server/openxr/bin/win64', 'hud_server/openxr/bin/win64'))

# ============================================================================
# BINARY FILES (DLLs)
# ============================================================================
binaries = []

# Collect NVIDIA CUDA DLLs for GPU support (Windows/Linux only — macOS uses Metal)
#
# The CUDA 13 wheels are namespace packages without __init__.py, which
# collect_dynamic_libs does not handle, so walk the folders. Each library keeps
# its path below site-packages (nvidia/cu13/bin/x86_64/cublas64_13.dll,
# nvidia/cu13/lib/libcublas.so.13, nvidia/cudnn/...): onnxruntime's
# preload_dlls() looks for them there, relative to its own package.
def collect_nvidia_libraries(*folders):
    import nvidia

    found = []
    for base in nvidia.__path__:
        site_packages = os.path.dirname(base)
        for folder in folders:
            for dirpath, _, files in os.walk(os.path.join(base, folder)):
                for name in files:
                    if name.endswith('.dll') or '.so' in name:
                        found.append(
                            (os.path.join(dirpath, name), os.path.relpath(dirpath, site_packages))
                        )
    return found


if sys.platform != 'darwin':
    nvidia_binaries = collect_nvidia_libraries('cu13', 'cudnn')
    cublas = 'cublas64_13.dll' if sys.platform == 'win32' else 'libcublas.so.13'
    if not any(os.path.basename(src) == cublas for src, _ in nvidia_binaries):
        raise SystemExit(
            f"{cublas} not found under site-packages/nvidia/cu13 — refusing to ship a "
            "build whose Parakeet cannot use CUDA."
        )
    binaries += nvidia_binaries
    print(f"Collected {len(nvidia_binaries)} NVIDIA libraries")

# ============================================================================
# HIDDEN IMPORTS
# ============================================================================
# Modules that PyInstaller cannot detect automatically
hiddenimports = [
    # Standard library modules
    'urllib',
    'urllib.robotparser',
    'sqlite3',
    'json',
    'email.mime.text',
    'email.mime.multipart',

    # Scientific computing
    'scipy._lib.array_api_compat.numpy.fft',
    'scipy.special._cdflib',

    # setuptools vendored dependencies (required by pkg_resources)
    'backports',
    'backports.tarfile',
    'jaraco',
    'jaraco.context',
    'jaraco.text',
    'jaraco.functools',

    # MCP (Model Context Protocol)
    'mcp',
    'mcp.client',
    'mcp.client.stdio',
    'mcp.client.sse',
    'mcp.client.streamable_http',
    'mcp.types',
    'anyio',
    'anyio._backends',
    'anyio._backends._asyncio',
    'httpx_sse',
    'sse_starlette',
    'pydantic_settings',
    'typing_inspection',

    # gRPC + protobuf for Star Citizen telemetry (services/sc_telemetry). Core imports them itself, but
    # gRPC's Cython core and the protobuf modules the descriptor set needs are named here so a release
    # build never misses them. The message classes are built at runtime from schema.desc (in services/).
    'grpc',
    'grpc._cython.cygrpc',
    'google.protobuf.descriptor_pb2',
    'google.protobuf.descriptor_pool',
    'google.protobuf.json_format',
    'google.protobuf.message_factory',

    # Google GenAI
    'google.genai',
    'google.genai.types',

    # Hume TTS
    'hume',
    'hume.tts',

    # Pedalboard audio effects
    'pedalboard',

    # Skills dependencies
    # api_request / audio_device_changer
    'aiohttp',
    # vision_ai / auto_screenshot (jeepney: the Wayland screenshot portal)
    'jeepney',
    'jeepney.io.blocking',
    'jeepney.bus_messages',
    'jeepney.wrappers',
    'PIL',
    'PIL.Image',
    'mss',
    'pygetwindow',
    'pyrect',
    # spotify
    'spotipy',
    # file_manager
    'pdfminer',
    'pdfminer.six',
    'pdfminer.high_level',
    'cryptography',
    # control_windows (clipboard: Windows; ApplicationServices, AppKit: macOS)
    'clipboard',
    'ApplicationServices',
    'AppKit',
    # msfs2020_control
    'SimConnect',
    'SimConnect.SimConnect',
    'SimConnect.Enum',
    'SimConnect.RequestList',
    'SimConnect.dll_handle',
    # ats_telemetry
    'truck_telemetry',
    'pyproj',

    # STT dependencies
    'numba',
    'llvmlite',
    'tokenizers',
    'onnxruntime',
    'huggingface_hub',

    # NVIDIA packages (ensure they're included even if DLL collection fails)
    'nvidia',
    # OpenXR VR overlay
    'xr',
    'pyopenxr',
    'glfw',
    'OpenGL',
    'OpenGL.GL',
    'OpenGL.platform',
    'OpenGL.arrays',

	# for pocket-tts
	'engineio.async_drivers.threading',
    'torch',
    'torchaudio',
    'soundfile',
]

# Ensure Pillow (PIL) is fully bundled.
# Custom skills may rely on Core-provided Pillow, and Pillow has many submodules and
# compiled extensions (e.g., freetype) that PyInstaller may not find automatically.
try:
    hiddenimports += collect_submodules('PIL')
except Exception as e:
    print(f"Warning: Could not collect PIL submodules: {e}")

try:
    datas += collect_data_files('PIL')
except Exception as e:
    print(f"Warning: Could not collect PIL data files: {e}")

try:
    binaries += collect_dynamic_libs('PIL')
except Exception as e:
    print(f"Warning: Could not collect PIL dynamic libs: {e}")


# Collect all pocket-tts
ptts_datas, ptts_binaries, ptts_hidden = collect_all('pocket_tts')
# Its dist-info, so importlib.metadata can tell the UI which version runs.
ptts_datas += copy_metadata('pocket-tts')
datas += ptts_datas
binaries += ptts_binaries
hiddenimports += ptts_hidden

# Collect tiktoken encoding data (e.g. cl100k_base BPE ranks)
tiktoken_datas, tiktoken_binaries, tiktoken_hidden = collect_all('tiktoken')
datas += tiktoken_datas
binaries += tiktoken_binaries
hiddenimports += tiktoken_hidden

# Collect tiktoken_ext (namespace package that registers encodings like cl100k_base)
tiktoken_ext_datas, tiktoken_ext_binaries, tiktoken_ext_hidden = collect_all('tiktoken_ext')
datas += tiktoken_ext_datas
binaries += tiktoken_ext_binaries
hiddenimports += tiktoken_ext_hidden
hiddenimports += ['tiktoken_ext.openai_public']

# rapidfuzz picks its compiled module (plain, AVX2) at import time inside a
# try/except. The static analysis usually sees through that, but the wingman
# name match in services/tower.py must not depend on "usually".
rf_datas, rf_binaries, rf_hidden = collect_all('rapidfuzz')
datas += rf_datas
binaries += rf_binaries
hiddenimports += rf_hidden

# Collect all onnx-asr (Parakeet STT)
onnx_asr_datas, onnx_asr_binaries, onnx_asr_hidden = collect_all('onnx_asr')
datas += onnx_asr_datas
binaries += onnx_asr_binaries
hiddenimports += onnx_asr_hidden

# dxcam (Vision AI's "Use DXCam capture", Windows only). Core imports it only
# when the user switches it on, and dxcam loads its Cython kernel and its
# backends through importlib, so name all of it. Missing, the capture falls
# back to mss (services/screen_capture_dxcam.py).
if sys.platform == 'win32':
    dxcam_datas, dxcam_binaries, dxcam_hidden = collect_all('dxcam')
    datas += dxcam_datas
    binaries += dxcam_binaries
    hiddenimports += dxcam_hidden + ['services.screen_capture_dxcam']

# Config migration modules (services/migrations/migration_*.py) are discovered
# from the filesystem and imported via importlib at runtime, so static analysis
# never traces them — or anything only they import. 3.1.5 shipped without the
# stdlib module 'filecmp' (imported only by migration_313_to_314), which broke
# the 3.1.3 -> 3.1.5 upgrade chain in every packaged build while working fine
# from source. Feed every migration module to the analysis so its imports are
# bundled like normal code.
migration_hidden = sorted(
    f"services.migrations.{mig_file[:-3]}"
    for mig_file in os.listdir(os.path.join('services', 'migrations'))
    if mig_file.startswith('migration_') and mig_file.endswith('.py')
)
if len(migration_hidden) < 14:
    raise SystemExit(
        f"Migration module enumeration looks incomplete ({len(migration_hidden)} found, "
        "expected at least 14) — refusing to ship a bundle that cannot migrate user configs."
    )
hiddenimports += migration_hidden

# The HUD imports the backend for its OS by module name (hud_server/platform),
# so the analysis never sees those modules either. Without them a packaged
# build reports the HUD as unsupported and never starts it.
hud_platform_hidden = sorted(
    f"hud_server.platform.{name[:-3]}"
    for name in os.listdir(os.path.join('hud_server', 'platform'))
    if name.endswith('.py') and name != '__init__.py'
)
hiddenimports += hud_platform_hidden

# ============================================================================
# ANALYSIS
# ============================================================================
# Collect OpenXR, GLFW, and PyOpenGL for VR HUD overlay
for pkg in ('xr', 'glfw', 'OpenGL'):
    try:
        p_datas, p_binaries, p_hidden = collect_all(pkg)
        datas += p_datas
        binaries += p_binaries
        hiddenimports += p_hidden
    except Exception as e:
        print(f"Warning: Could not collect {pkg}: {e}")

a = Analysis(
    ['main.py'],
    pathex=[SITE_PACKAGES],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)

# Verify the analyzed module graph contains every migration module and the one
# dependency that has already bitten us. A module missing here means the frozen
# build would fail to load a migration at runtime and break the upgrade chain.
pure_names = {entry[0] for entry in a.pure}
missing_migration_modules = [
    mod for mod in migration_hidden + ['filecmp'] if mod not in pure_names
]
if missing_migration_modules:
    raise SystemExit(
        "Migration modules/dependencies missing from the analyzed bundle: "
        f"{', '.join(missing_migration_modules)} — refusing to ship a build "
        "that cannot migrate user configs."
    )

# Linux: leave the audio stack to the system. Our libasound.so.2 comes from the
# Ubuntu build machine and looks for its plugins in Ubuntu's directory, so on
# Fedora, Arch and others it never finds the PipeWire/Pulse plugin and offers
# only raw hw: devices; USB headsets were missing. PortAudio and JACK link
# against it. sounddevice finds PortAudio through ldconfig, which never saw our
# copy anyway: without a system PortAudio Core did not start at all. The
# vendored copies inside pygame.libs etc. carry a hash in their name and stay.
if sys.platform.startswith('linux'):
    SYSTEM_AUDIO_LIBS = ('libasound.so', 'libportaudio.so', 'libjack.so')
    a.binaries = [
        entry for entry in a.binaries
        if not os.path.basename(entry[0]).startswith(SYSTEM_AUDIO_LIBS)
    ]

# ============================================================================
# PACKAGING
# ============================================================================
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='WingmanAiCore',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,  # Keep console for logging
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/wingman-ai.ico',
)

# Windows: the program that presses keys in a game running as administrator
# (services/elevated_input.py). uac_uiaccess is the right it exists for; Windows
# honours it only for a signed exe under Program Files. It gets an analysis of
# its own so that none of Core's modules end up in it, and no console, so that
# no window opens over the game. Its few binaries are already among Core's.
helper = []
if sys.platform == 'win32':
    # printr is what Core's side of the module logs with; the helper never does.
    helper_a = Analysis(['input_helper.py'], pathex=[SITE_PACKAGES], excludes=['services.printr'])
    helper = [
        EXE(
            PYZ(helper_a.pure),
            helper_a.scripts,
            [],
            exclude_binaries=True,
            name='WingmanAiInput',
            upx=True,
            console=False,
            uac_uiaccess=True,
            icon='assets/wingman-ai.ico',
        ),
        helper_a.binaries,
        helper_a.datas,
    ]

coll = COLLECT(
    exe,
    *helper,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='WingmanAiCore',
)
