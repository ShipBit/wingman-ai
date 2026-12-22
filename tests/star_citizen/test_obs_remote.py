"""The cockpit sent to OBS over its remote control, against a small OBS of our own."""

import asyncio
import json
import socket
from contextlib import asynccontextmanager

import pytest
from websockets.asyncio.server import serve

from api.interface import ObsSource
from services import obs_remote
from services.obs_remote import ObsServer, find_server, obs_state, send_to_obs

SHIP = ObsSource(name="Ship", path="/panel/a/wingman:ship", x=0.25, y=0, w=0.5, h=1)
FUEL = ObsSource(name="Fuel", path="/panel/a/wingman:fuel", x=0, y=0.5, w=0.25, h=0.25)


class FakeObs:
    """Speaks as much of protocol 5 as is needed. `items`: the current scene, `inputs`: every browser source."""

    def __init__(self, password=""):
        self.password, self.inputs, self.items, self.moves = password, {}, [], {}

    async def talk(self, client):
        hello = {"rpcVersion": 1}
        if self.password:
            hello["authentication"] = {"salt": "s", "challenge": "c"}
        await client.send(json.dumps({"op": 0, "d": hello}))
        identify = json.loads(await client.recv())["d"]
        if self.password and identify["authentication"] != obs_remote._answer(self.password, "s", "c"):
            return await client.close(4009, "Authentication failed.")
        await client.send(json.dumps({"op": 2, "d": {"negotiatedRpcVersion": 1}}))
        async for message in client:
            request = json.loads(message)["d"]
            data = self.answer(request["requestType"], request["requestData"])
            await client.send(json.dumps({"op": 7, "d": {
                "requestId": request["requestId"], "requestStatus": {"result": True, "code": 100}, "responseData": data}}))

    def answer(self, kind, data):
        if kind == "CreateInput":
            self.inputs[data["inputName"]] = dict(data["inputSettings"])
            kind, data = "CreateSceneItem", {"sourceName": data["inputName"]}
        if kind == "CreateSceneItem":
            self.items.append(data["sourceName"])
            return {"sceneItemId": len(self.items)}
        if kind == "SetInputSettings":
            self.inputs[data["inputName"]].update(data["inputSettings"])
        if kind == "SetSceneItemTransform":
            t = data["sceneItemTransform"]
            self.moves[self.items[data["sceneItemId"] - 1]] = (t["positionX"], t["positionY"])
        return {
            "GetStudioModeEnabled": {"studioModeEnabled": False},
            "GetCurrentProgramScene": {"sceneName": "Live"},
            "GetVideoSettings": {"baseWidth": 2560, "baseHeight": 1440},
            "GetInputList": {"inputs": [{"inputName": name} for name in self.inputs]},
            "GetSceneItemList": {"sceneItems": [{"sourceName": name} for name in self.items]},
        }.get(kind, {})

    @asynccontextmanager
    async def running(self):
        async with serve(self.talk, "127.0.0.1", 0) as server:
            yield server.sockets[0].getsockname()[1]


def send(obs, *batches, password=""):
    async def run():
        async with obs.running() as port:
            return [await send_to_obs(list(batch), ObsServer(port, password, True)) for batch in batches]

    return asyncio.run(run())


def test_tiles_stand_on_the_canvas_as_in_the_cockpit():
    obs = FakeObs(password="secret")
    (result,) = send(obs, [SHIP, FUEL], password="secret")
    assert (result.status, result.scene) == ("sent", "Live")
    assert obs.inputs == {
        "Wingman Ship": {"url": "http://localhost:5173/panel/a/wingman:ship", "width": 1280, "height": 1440},
        "Wingman Fuel": {"url": "http://localhost:5173/panel/a/wingman:fuel", "width": 640, "height": 360},
    }
    assert obs.moves == {"Wingman Ship": (640, 0), "Wingman Fuel": (0, 720)}


def test_a_tile_sent_again_stays_where_the_streamer_put_it():
    obs = FakeObs()
    other = SHIP.model_copy(update={"path": "/panel/b/wingman:ship", "x": 0.0})
    send(obs, [SHIP], [other])
    assert obs.items == ["Wingman Ship"]
    assert obs.moves == {"Wingman Ship": (640, 0)}
    assert obs.inputs["Wingman Ship"]["url"].endswith("/panel/b/wingman:ship")


def test_two_tiles_of_one_name_both_show():
    obs = FakeObs()
    send(obs, [SHIP, SHIP.model_copy(update={"path": "/panel/a/mine"})])
    assert obs.items == ["Wingman Ship", "Wingman Ship 2"]


def test_a_wrong_password_and_a_server_that_does_not_run_are_told_apart():
    (result,) = send(FakeObs(password="secret"), [SHIP], password="old")
    assert result.status == "wrong_password"
    with socket.socket() as free:  # A port nobody listens on.
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    for enabled, status in ((False, "server_off"), (True, "not_running"), (None, "not_running")):
        assert asyncio.run(send_to_obs([SHIP], ObsServer(port, "", enabled))).status == status


@pytest.mark.parametrize("path", ["https://example.com", "/settings", "/panel/../settings"])
def test_only_cockpit_pages_go_to_obs(path):
    with pytest.raises(ValueError):
        asyncio.run(send_to_obs([SHIP.model_copy(update={"path": path})], ObsServer(1)))


def test_port_and_password_come_from_obs_s_own_settings(tmp_path):
    file = tmp_path / "config.json"
    file.write_text(json.dumps({"server_enabled": True, "auth_required": True, "server_password": "p", "server_port": 4460}))
    assert find_server([tmp_path / "none.json", file]) == ObsServer(4460, "p", True)
    file.write_text(json.dumps({"server_enabled": False, "auth_required": False, "server_password": "p"}))
    assert find_server([file]) == ObsServer(4455, "", False)
    assert find_server([]) == ObsServer(4455, "", None)


def test_the_hint_goes_once_obs_lets_wingman_in():
    async def run():
        async with FakeObs(password="secret").running() as port:
            return [await obs_state(ObsServer(port, password, True)) for password in ("secret", "old")]

    ready, refused = asyncio.run(run())
    assert (ready.ready, ready.switched_on) == (True, True)
    assert (refused.ready, refused.switched_on) == (False, True)
    # Port 1: nobody listens.
    assert [asyncio.run(obs_state(ObsServer(1, "", on))).switched_on for on in (False, None, True)] == [False, False, True]
