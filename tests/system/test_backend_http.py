"""Connections to the backend are kept, and a dead one is never the user's problem."""

import socket
import threading
import time

import pytest
import requests

from services import backend_http

ANSWER = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nSet-Cookie: a=b\r\n\r\nok"


class Server:
    """Counts connections and requests. ``behave(connection, request)`` says
    what to do with the n-th request of the m-th connection, both from 1."""

    def __init__(self, behave=lambda connection, request: "answer"):
        self.behave, self.connections, self.requests = behave, 0, []
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._socket.getsockname()[1]}/x"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                connection, _ = self._socket.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._serve, args=(connection, self.connections), daemon=True).start()

    def _serve(self, connection, number):
        count = 0
        with connection:
            while True:
                data = b""
                while b"\r\n\r\n" not in data:
                    more = connection.recv(65536)
                    if not more:
                        return
                    data += more
                head, body = data.split(b"\r\n\r\n", 1)
                length = next(
                    (int(line.split(b":")[1]) for line in head.split(b"\r\n")
                     if line.lower().startswith(b"content-length")), 0)
                while len(body) < length:
                    body += connection.recv(65536)
                count += 1
                self.requests.append((number, head, body))
                action = self.behave(number, count)
                if action == "hang up":
                    return
                if action == "hang up late":
                    time.sleep(0.3)
                    return
                connection.sendall(ANSWER)
                if action == "answer and close":
                    return

    def close(self):
        self._socket.close()


@pytest.fixture
def server(monkeypatch):
    servers = []

    def start(*args):
        servers.append(Server(*args))
        return servers[-1]

    monkeypatch.setattr(backend_http, "_session", backend_http._new_session())
    yield start
    for one in servers:
        one.close()


def post(server, **kwargs):
    return backend_http.post(server.url, json={"a": 1}, timeout=5, **kwargs)


def test_requests_in_a_row_share_a_connection_and_nothing_else(server):
    one = server()
    for _ in range(4):
        assert post(one).text == "ok"
    assert one.connections == 1
    assert not any(b"Cookie" in head for _, head, _ in one.requests)


def test_a_connection_the_server_closed_is_opened_again(server):
    one = server(lambda _c, _r: "answer and close")
    for _ in range(3):
        assert post(one).text == "ok"
        time.sleep(0.05)
    assert one.connections == 3 and len(one.requests) == 3


def test_closed_at_the_very_moment_of_the_request(server):
    one = server(lambda connection, request: "hang up" if (connection, request) == (1, 2) else "answer")
    assert post(one).text == "ok"
    assert post(one).text == "ok"
    assert one.connections == 2
    assert one.requests[1][2] == one.requests[2][2] == b'{"a": 1}'


def test_a_file_is_sent_whole_the_second_time_too(server, tmp_path):
    one = server(lambda connection, request: "hang up" if (connection, request) == (1, 2) else "answer")
    recording = tmp_path / "a.wav"
    recording.write_bytes(b"sound" * 1000)
    post(one)
    with open(recording, "rb") as file:
        backend_http.post(one.url, files={"file": file}, timeout=5)
    assert one.requests[2][2].count(b"sound") == 1000


def test_a_new_connection_that_breaks_is_an_error_as_before(server):
    one = server(lambda _c, _r: "hang up")
    with pytest.raises(requests.ConnectionError):
        post(one)
    assert len(one.requests) == 1


def test_a_request_the_server_may_have_worked_on_is_not_sent_twice(server, monkeypatch):
    monkeypatch.setattr(backend_http, "RESEND_WITHIN_S", 0.1)
    one = server(lambda _c, request: "hang up late" if request == 2 else "answer")
    post(one)
    with pytest.raises(requests.ConnectionError):
        post(one)
    assert len(one.requests) == 2


@pytest.mark.parametrize("clock", [backend_http.MAX_IDLE_S + 1, -60])
def test_a_connection_from_long_ago_is_not_used(server, monkeypatch, clock):
    """Also after the clock was set back: how long it was idle is not known then."""
    one = server()
    post(one)
    now = time.time()
    monkeypatch.setattr(backend_http.time, "time", lambda: now + clock)
    assert post(one).text == "ok"
    assert one.connections == 2


def test_streams_and_other_requests_at_the_same_time(server):
    one = server()
    with post(one, stream=True) as response:
        assert post(one).text == "ok"
        assert response.content == b"ok"
    threads = [threading.Thread(target=post, args=(one,)) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(one.requests) == 22


def test_a_proxy_gets_the_same_rules():
    """On Windows requests also takes the proxy of the system settings."""
    manager = backend_http._new_session().get_adapter("https://api.example").proxy_manager_for("http://127.0.0.1:1")
    assert manager.pool_classes_by_scheme is backend_http._POOLS
