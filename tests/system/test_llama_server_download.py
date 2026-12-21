"""Windows downloads llama-server signed from our R2: Smart App Control blocks
the unsigned upstream build. An install from before that is replaced once."""

import os
from types import SimpleNamespace

import pytest

import services.local_model_manager as lmm
from services.llama_server_assets import LLAMA_SERVER_VERSION
from services.local_model_manager import LocalModelManager


def _on(monkeypatch, system: str, machine: str):
    monkeypatch.setattr(lmm.platform, "system", lambda: system)
    monkeypatch.setattr(lmm.platform, "machine", lambda: machine)


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(LocalModelManager, "_get_models_dir", staticmethod(lambda: str(tmp_path)))
    manager = LocalModelManager(SimpleNamespace(gpu_backend="cuda"))
    urls = []

    def fake_download_and_extract(url, temp_path, target_dir, label):
        urls.append(url)
        os.makedirs(target_dir, exist_ok=True)
        name = url.rsplit("/", 1)[-1]
        binary = "llama-server.exe" if lmm.platform.system() == "Windows" else "llama-server"
        if name.startswith("llama-"):
            open(os.path.join(target_dir, binary), "w").close()

    monkeypatch.setattr(manager, "_download_and_extract", fake_download_and_extract)
    manager.urls = urls
    return manager


def test_windows_downloads_the_signed_copies(manager, monkeypatch):
    _on(monkeypatch, "Windows", "AMD64")
    assert manager.download_llama_server_sync()
    base = f"https://release.wingman-ai.com/llama-server/{LLAMA_SERVER_VERSION}/"
    assert manager.urls == [
        f"{base}llama-{LLAMA_SERVER_VERSION}-bin-win-cuda-12.4-x64.zip",
        f"{base}cudart-llama-bin-win-cuda-12.4-x64.zip",
    ]
    assert manager.llama_server_available()


def test_an_unsigned_install_is_replaced(manager, monkeypatch, tmp_path):
    _on(monkeypatch, "Windows", "AMD64")
    unsigned = tmp_path / f"llama-server-{LLAMA_SERVER_VERSION}-cuda"
    unsigned.mkdir()
    (unsigned / "llama-server.exe").write_bytes(b"unsigned")

    assert not manager.llama_server_available()
    assert manager.download_llama_server_sync()
    assert manager.llama_server_available()
    assert not unsigned.exists()


def test_macos_downloads_the_upstream_release(manager, monkeypatch, tmp_path):
    _on(monkeypatch, "Darwin", "arm64")
    assert manager.download_llama_server_sync()
    assert manager.urls == [
        f"https://github.com/ggml-org/llama.cpp/releases/download/{LLAMA_SERVER_VERSION}/"
        f"llama-{LLAMA_SERVER_VERSION}-bin-macos-arm64.tar.gz"
    ]
    assert manager.get_llama_server_dir() == str(tmp_path / f"llama-server-{LLAMA_SERVER_VERSION}-default")
