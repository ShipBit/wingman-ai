#!/usr/bin/env python3
"""Signed copies of the Windows llama-server builds on our R2.

WHY
    Core runs llama-server for local AI and downloads it on first use. Smart
    App Control blocks unsigned binaries, and llama.cpp does not sign its
    Windows builds, so Windows downloads copies we signed
    (services/llama_server_assets.py).

HOW
    The "Mirror llama-server" workflow runs the steps below on Windows, with the
    signing between `fetch` and `pack`. Run it once after changing
    LLAMA_SERVER_VERSION. Only the standard library (and `pip install awscli`
    for `upload`) is needed.

    plan [--force]      print `assets=...`: the Windows assets missing on R2
                        (every one with --force), for $GITHUB_OUTPUT
    fetch DIR ASSET...  download each upstream asset, extract it into DIR/ASSET/
                        and add llama.cpp's license (MIT asks for it in copies)
    pack DIR OUT        zip each DIR/ASSET/ into OUT/ASSET, files at the root
                        as upstream has them
    upload OUT          upload OUT/* to R2 and check the public copies; needs
                        R2_ACCOUNT_ID and the AWS_* variables
    check               fail when an asset of LLAMA_SERVER_VERSION is missing
                        on R2 (the Windows build runs this)
"""

import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.llama_server_assets import (  # noqa: E402
    LLAMA_SERVER_CUDA_RUNTIME,
    LLAMA_SERVER_VERSION,
    SIGNED_MIRROR_BASE,
    mirror_url,
    upstream_url,
    windows_assets,
)

R2_BUCKET = os.environ.get("R2_BUCKET", "wingman-releases")
_HOST_PREFIX = "https://release.wingman-ai.com/"
LICENSE_URL = (
    f"https://raw.githubusercontent.com/ggml-org/llama.cpp/{LLAMA_SERVER_VERSION}/LICENSE"
)
LICENSE_NAME = "LICENSE-llama.cpp.txt"
USER_AGENT = "wingman-ai-ci"


def _request(url: str, method: str = "GET") -> urllib.request.Request:
    return urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT})


def _public_size(url: str) -> int | None:
    """Content-Length of a public URL, None when it is not there (404)."""
    # A query string keeps Cloudflare's cache out of it: a fresh upload must
    # not hide behind a cached 404, and a deleted file behind a cached 200.
    busted = f"{url}?check={uuid.uuid4().hex}"
    try:
        with urllib.request.urlopen(_request(busted, "HEAD"), timeout=30) as response:
            return int(response.headers["Content-Length"])
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def _missing() -> list[str]:
    return [a for a in windows_assets() if _public_size(mirror_url(a)) is None]


def plan(force: bool) -> None:
    assets = windows_assets() if force else _missing()
    print(f"Mirror of llama-server {LLAMA_SERVER_VERSION}: {assets or 'complete'}", file=sys.stderr)
    print(f"assets={' '.join(assets)}")


def _download(url: str, target: Path) -> None:
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(_request(url), timeout=60) as response:
                expected = int(response.headers.get("Content-Length", 0))
                with open(target, "wb") as f:
                    shutil.copyfileobj(response, f, 8 * 1024 * 1024)
            size = target.stat().st_size
            if size == 0 or (expected and size != expected):
                raise IOError(f"got {size} of {expected} bytes")
            return
        except Exception as e:
            if attempt == 3:
                raise
            print(f"{url}: {e}, retrying", file=sys.stderr)
            time.sleep(5 * attempt)


def _extract(archive: Path, target: Path) -> None:
    root = target.resolve()
    with zipfile.ZipFile(archive) as zf:
        for name in zf.namelist():
            dest = (target / name).resolve()
            if not dest.is_relative_to(root):
                raise ValueError(f"{archive.name}: path outside the archive: {name}")
        zf.extractall(target)


def fetch(work_dir: Path, assets: list[str]) -> None:
    known = set(windows_assets())
    work_dir.mkdir(parents=True, exist_ok=True)
    license_file = work_dir / LICENSE_NAME
    _download(LICENSE_URL, license_file)
    for asset in assets:
        if asset not in known:
            raise SystemExit(f"Not a Windows asset of {LLAMA_SERVER_VERSION}: {asset}")
        archive = work_dir / f"{asset}.download"
        print(f"Downloading {upstream_url(asset)}", file=sys.stderr)
        _download(upstream_url(asset), archive)
        target = work_dir / asset
        if target.exists():
            shutil.rmtree(target)
        _extract(archive, target)
        archive.unlink()
        # The CUDA runtime is NVIDIA's and comes without llama.cpp's license.
        if asset != LLAMA_SERVER_CUDA_RUNTIME:
            if not (target / "llama-server.exe").is_file():
                raise SystemExit(f"{asset} has no llama-server.exe at its root")
            shutil.copyfile(license_file, target / LICENSE_NAME)
        count = sum(1 for p in target.rglob("*") if p.is_file())
        print(f"{asset}: {count} files", file=sys.stderr)
    license_file.unlink()


def pack(work_dir: Path, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for source in sorted(p for p in work_dir.iterdir() if p.is_dir()):
        target = out_dir / source.name
        files = sorted(p for p in source.rglob("*") if p.is_file())
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for file in files:
                zf.write(file, file.relative_to(source).as_posix())
        with zipfile.ZipFile(target) as zf:
            if zf.testzip() is not None:
                raise SystemExit(f"{target.name} is corrupt")
        print(f"{target.name}: {len(files)} files, {target.stat().st_size // 2**20} MB", file=sys.stderr)


def upload(out_dir: Path) -> None:
    endpoint = f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"
    archives = sorted(out_dir.glob("*.zip"))
    if not archives:
        raise SystemExit(f"Nothing to upload in {out_dir}")
    for archive in archives:
        url = mirror_url(archive.name)
        key = url[len(_HOST_PREFIX):]
        subprocess.run(
            [sys.executable, "-m", "awscli", "s3", "cp", str(archive), f"s3://{R2_BUCKET}/{key}",
             "--content-type", "application/zip", "--endpoint-url", endpoint],
            check=True,
        )
        size = _public_size(url)
        if size != archive.stat().st_size:
            raise SystemExit(f"{url}: public size {size}, uploaded {archive.stat().st_size}")
        print(f"{url}: ok", file=sys.stderr)


def check() -> None:
    missing = _missing()
    if missing:
        raise SystemExit(
            f"Signed llama-server {LLAMA_SERVER_VERSION} is missing on {SIGNED_MIRROR_BASE}: "
            f"{', '.join(missing)}. Run the 'Mirror llama-server' workflow (docs/ci-cd.md)."
        )
    print(f"Signed llama-server {LLAMA_SERVER_VERSION} is on R2.")


def main(argv: list[str]) -> None:
    if not argv:
        raise SystemExit(__doc__)
    command, args = argv[0], argv[1:]
    if command == "plan":
        plan(force=args == ["--force"])
    elif command == "fetch" and len(args) >= 2:
        fetch(Path(args[0]), args[1:])
    elif command == "pack" and len(args) == 2:
        pack(Path(args[0]), Path(args[1]))
    elif command == "upload" and len(args) == 1:
        upload(Path(args[0]))
    elif command == "check" and not args:
        check()
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
