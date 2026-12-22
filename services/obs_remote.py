"""Puts the cockpit into OBS: browser sources in the scene on screen, placed as in the cockpit.

OBS has a remote control built in (obs-websocket, protocol 5). It is off until the user switches it on in OBS, and has a
password OBS made up. Core reads port and password from OBS's own settings file on this computer, so there is nothing to
type; they are used for this one connection and never leave Core, the client only hears how it went.

A source sent again keeps its place and size: the streamer may have moved it. Only its address is brought up to date.
"""

import asyncio
import base64
import hashlib
import json
import os
import platform
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidMessage

from api.interface import ObsSendResult, ObsSource, ObsState
from services.client_pages import clear_page_url
from services.printr import Printr

DEFAULT_PORT = 4455
TIMEOUT = 5.0
AUTHENTICATION_FAILED = 4009
"""The code OBS closes the connection with when the password is wrong."""
BROWSER = "browser_source"


class ObsError(Exception):
    """OBS refused a request."""


class WrongPassword(Exception):
    pass


@dataclass(frozen=True)
class ObsServer:
    port: int = DEFAULT_PORT
    password: str = ""
    enabled: Optional[bool] = None
    """None: no settings file found, so nobody knows."""


def _settings_files() -> list[Path]:
    """Where OBS keeps obs-websocket's settings, the usual place first."""
    system = platform.system()
    if system == "Windows":
        roots = [Path(os.environ.get("APPDATA", "")) / "obs-studio"]
    else:
        import pwd

        # Not $HOME: Core may run with another one, OBS does not.
        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        if system == "Darwin":
            roots = [home / "Library/Application Support/obs-studio"]
        else:
            roots = [home / ".config/obs-studio", home / ".var/app/com.obsproject.Studio/config/obs-studio"]
    return [root / "plugin_config/obs-websocket/config.json" for root in roots]


def find_server(files: Optional[list[Path]] = None) -> ObsServer:
    for file in _settings_files() if files is None else files:
        try:
            settings = json.loads(file.read_text(encoding="utf-8-sig"))
            return ObsServer(
                port=int(settings.get("server_port") or DEFAULT_PORT),
                password=str(settings.get("server_password") or "") if settings.get("auth_required", True) else "",
                enabled=bool(settings.get("server_enabled")),
            )
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return ObsServer()


def _answer(password: str, salt: str, challenge: str) -> str:
    def digest(text: str) -> str:
        return base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii")

    return digest(digest(password + salt) + challenge)


class _Session:
    """One connection, one request at a time, no events."""

    def __init__(self, socket) -> None:
        self._socket = socket
        self._count = 0

    async def _receive(self, op: int) -> dict:
        while True:
            message = json.loads(await asyncio.wait_for(self._socket.recv(), TIMEOUT))
            if message.get("op") == op:
                return message["d"]

    async def identify(self, password: str) -> None:
        hello = await self._receive(0)
        identify: dict[str, Any] = {"rpcVersion": 1, "eventSubscriptions": 0}
        if secret := hello.get("authentication"):
            identify["authentication"] = _answer(password, secret["salt"], secret["challenge"])
        await self._socket.send(json.dumps({"op": 1, "d": identify}))
        try:
            await self._receive(2)
        except ConnectionClosed as closed:
            if closed.rcvd and closed.rcvd.code == AUTHENTICATION_FAILED:
                raise WrongPassword() from None
            raise

    async def request(self, kind: str, **data) -> dict:
        self._count += 1
        request = {"requestType": kind, "requestId": str(self._count), "requestData": data}
        await self._socket.send(json.dumps({"op": 6, "d": request}))
        answer = await self._receive(7)
        if not answer["requestStatus"]["result"]:
            raise ObsError(f"{kind}: {answer['requestStatus'].get('comment') or answer['requestStatus'].get('code')}")
        return answer.get("responseData") or {}


async def _scene(obs: _Session) -> str:
    """The scene the user works on: in studio mode the preview, not what the viewers see."""
    if (await obs.request("GetStudioModeEnabled"))["studioModeEnabled"]:
        return (await obs.request("GetCurrentPreviewScene"))["sceneName"]
    return (await obs.request("GetCurrentProgramScene"))["sceneName"]


def _named(sources: list[ObsSource]) -> list[tuple[str, ObsSource]]:
    """Names for OBS, which has every name once: a second tile of the same name gets a number."""
    names: dict[str, ObsSource] = {}
    for source in sources:
        name, number = f"Wingman {source.name}", 2
        while name in names:
            name, number = f"Wingman {source.name} {number}", number + 1
        names[name] = source
    return list(names.items())


async def _place(obs: _Session, sources: list[tuple[str, str, ObsSource]]) -> tuple[str, bool]:
    """Returns the scene, and whether OBS had no browser source before."""
    scene = await _scene(obs)
    canvas = await obs.request("GetVideoSettings")
    width, height = canvas["baseWidth"], canvas["baseHeight"]
    inputs = {i["inputName"] for i in (await obs.request("GetInputList", inputKind=BROWSER))["inputs"]}
    in_scene = {i["sourceName"] for i in (await obs.request("GetSceneItemList", sceneName=scene))["sceneItems"]}
    for name, url, source in sources:
        if name in inputs:
            await obs.request("SetInputSettings", inputName=name, inputSettings={"url": url})
            if name in in_scene:
                continue
            item = await obs.request("CreateSceneItem", sceneName=scene, sourceName=name)
        else:
            item = await obs.request(
                "CreateInput",
                sceneName=scene,
                inputName=name,
                inputKind=BROWSER,
                inputSettings={
                    "url": url,
                    "width": max(1, round(source.w * width)),
                    "height": max(1, round(source.h * height)),
                },
            )
        await obs.request(
            "SetSceneItemTransform",
            sceneName=scene,
            sceneItemId=item["sceneItemId"],
            sceneItemTransform={"positionX": round(source.x * width), "positionY": round(source.y * height)},
        )
    return scene, not inputs


async def obs_state(server: Optional[ObsServer] = None) -> ObsState:
    """Asks OBS whether it lets Wingman in; changes nothing there."""
    server = server or find_server()
    ready = False
    try:
        async with connect(
            f"ws://127.0.0.1:{server.port}", open_timeout=TIMEOUT, close_timeout=1, max_size=None, proxy=None
        ) as socket:
            await _Session(socket).identify(server.password)
            ready = True
    except (WrongPassword, InvalidHandshake, InvalidMessage, ConnectionClosed, OSError, TimeoutError, KeyError, ValueError):
        pass
    return ObsState(ready=ready, switched_on=ready or server.enabled is True)


async def send_to_obs(sources: list[ObsSource], server: Optional[ObsServer] = None) -> ObsSendResult:
    """Shows these pages of the client in OBS. ValueError for a path that is none of its cockpit pages."""
    pages = [(name, clear_page_url(source.path), source) for name, source in _named(sources)]
    server = server or find_server()
    try:
        async with connect(
            f"ws://127.0.0.1:{server.port}", open_timeout=TIMEOUT, close_timeout=1, max_size=None, proxy=None
        ) as socket:
            obs = _Session(socket)
            await obs.identify(server.password)
            scene, first = await _place(obs, pages)
    except WrongPassword:
        return _not_sent("wrong_password")
    except (InvalidHandshake, InvalidMessage, OSError, TimeoutError) as error:
        if isinstance(error, ConnectionRefusedError) or not isinstance(error, TimeoutError):
            return _not_sent("server_off" if server.enabled is False else "not_running")
        return _failed(error)
    except (ObsError, ConnectionClosed, KeyError, ValueError) as error:
        return _failed(error)
    # OBS on a Mac draws nothing for the first browser source ever when it comes by remote control, until it starts anew
    # (seen with OBS 33.0.3).
    return ObsSendResult(status="sent", scene=scene, may_need_restart=first and platform.system() == "Darwin")


def _not_sent(status: str) -> ObsSendResult:
    return ObsSendResult(status=status, scene=None, may_need_restart=False)


def _failed(error: Exception) -> ObsSendResult:
    Printr().print(f"The cockpit was not sent to OBS: {error!r}", server_only=True)
    return _not_sent("failed")
