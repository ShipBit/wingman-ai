"""One set of connections to the Wingman backend, kept open between requests.

One spoken turn is several requests: transcription, the decision model, the
model once or twice, the voice. Each used to open a connection of its own,
three trips to the server before the first byte of the request was on its way.

A kept connection can be dead without anybody telling us: the server closed it,
the PC slept, the network changed. So:

- One that was idle for longer than ``MAX_IDLE_S`` is not used again. That is
  long enough for a turn and short enough for the network to be the same.
- One the server closed in the meantime is noticed and opened again. If it
  closes at the very moment a request goes out, the request is sent once more
  on a new connection. The user sees none of it.
"""

import threading
import time
from http.client import RemoteDisconnected
from http.cookiejar import DefaultCookiePolicy

import requests
from requests.adapters import HTTPAdapter
from urllib3 import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import MaxRetryError, ProtocolError, ProxyError

MAX_IDLE_S = 20.0

RESEND_WITHIN_S = 1.0
"""A request on a kept connection that breaks sooner than this never reached
anybody. Later the server may have been working on it, and asking twice would
be charged twice."""

_CLOSED = (RemoteDisconnected, ConnectionResetError, ConnectionAbortedError, BrokenPipeError)

_call = threading.local()
"""``kept``: whether this thread's last request went out on a kept connection."""


class _NotTooOld:
    """A urllib3 pool that knows how long each connection has been idle."""

    def _get_conn(self, timeout=None):
        conn = super()._get_conn(timeout)
        idle = time.time() - getattr(conn, "idle_since", 0.0)
        # Wall clock: the monotonic one stands still while a Mac sleeps.
        if not 0 <= idle <= MAX_IDLE_S:
            conn.close()  # opens again by itself when it is used
        _call.kept = getattr(conn, "sock", None) is not None
        return conn

    def _put_conn(self, conn):
        if conn is not None:
            conn.idle_since = time.time()
        super()._put_conn(conn)


class _HttpPool(_NotTooOld, HTTPConnectionPool):
    pass


class _HttpsPool(_NotTooOld, HTTPSConnectionPool):
    pass


_POOLS = {"http": _HttpPool, "https": _HttpsPool}


class _Adapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = _POOLS

    def proxy_manager_for(self, *args, **kwargs):
        """Through a proxy, on Windows also the one of the system settings."""
        manager = super().proxy_manager_for(*args, **kwargs)
        manager.pool_classes_by_scheme = _POOLS
        return manager


def _new_session() -> requests.Session:
    session = requests.Session()
    for scheme in ("http://", "https://"):
        session.mount(scheme, _Adapter())
    # Every request stands alone, as it did without a session.
    session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
    return session


_session = _new_session()


def _closed_under_us(error: requests.ConnectionError) -> bool:
    cause = error.args[0] if error.args else None
    if isinstance(cause, MaxRetryError) and isinstance(cause.reason, ProxyError):
        return isinstance(cause.reason.original_error, _CLOSED)
    return isinstance(cause, ProtocolError) and any(isinstance(arg, _CLOSED) for arg in cause.args)


def post(url: str, *, timeout: float, stream: bool = False, **kwargs) -> requests.Response:
    """``requests.post`` on a kept connection."""
    request = _session.prepare_request(requests.Request("POST", url, **kwargs))
    # Proxies and certificates from the environment, which `send` leaves out.
    settings = _session.merge_environment_settings(request.url, {}, stream, None, None)
    _call.kept = False
    started = time.monotonic()
    try:
        return _session.send(request, timeout=timeout, **settings)
    except requests.ConnectionError as error:
        if not (
            _call.kept
            and _closed_under_us(error)
            and time.monotonic() - started < RESEND_WITHIN_S
        ):
            raise
    # Not from the same pool: what else is idle there may be just as dead.
    return _new_session().send(request, timeout=timeout, **settings)
