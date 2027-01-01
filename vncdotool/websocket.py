"""RFB over a WebSocket, as noVNC, websockify, Proxmox and Selenoid serve it.

The address is a URL rather than a host and port, because the session is
identified by the path and query string as often as by the port.
"""

from __future__ import annotations

import base64
import enum
import re
import socket
from functools import lru_cache
from typing import Any, Union, cast
from urllib.parse import unquote_to_bytes, urlsplit, urlunsplit

from twisted.internet.abstract import FileDescriptor
from twisted.internet.defer import Deferred
from twisted.internet.endpoints import HostnameEndpoint, wrapClientTLS
from twisted.internet.error import ConnectionDone, ConnectionLost
from twisted.internet.interfaces import (
    IProtocol,
    IReactorCore,
    IStreamClientEndpoint,
    ITCPTransport,
)
from twisted.internet.protocol import ClientFactory, Protocol
from twisted.internet.ssl import optionsForClientTLS
from twisted.python.failure import Failure


class Transport(enum.Enum):
    """Takes the place of a socket address family for a URL address."""

    WEBSOCKET = "websocket"


WEBSOCKET = Transport.WEBSOCKET

AddressFamily = Union[socket.AddressFamily, Transport]

DEFAULT_PORTS = {"ws": 80, "wss": 443}

REDACTED = "?<redacted>"

# Matches any string, including the addresses urlsplit raises on.
ADDRESS_PARTS = re.compile(
    r"([a-z][a-z0-9+.-]*://)?([^/?#]*)([^?#]*)(?:\?([^#]*))?(?:#(.*))?", re.IGNORECASE | re.DOTALL
)

# RFB is a byte stream, so the payload is always binary. Offering "base64"
# alongside it, as autobahn does by default, is refused outright by servers
# built on Go's x/net/websocket: its handshake rejects any client offering
# more than one subprotocol.
BINARY_SUBPROTOCOL = "binary"

ORIGIN_SCHEMES = {"ws": "http", "wss": "https"}


def is_websocket_url(server: str) -> bool:
    scheme, sep, _ = server.partition("://")
    return bool(sep) and scheme.lower() in DEFAULT_PORTS


def bracket_ipv6(host: str) -> str:
    """Restore the [] a URL needs around an IPv6 host, which urlsplit strips."""
    return f"[{host}]" if ":" in host else host


def parse_url(server: str) -> tuple[str, int]:
    """Split a ws:// or wss:// address into a normalised URL and its TCP port."""
    # urllib quotes the piece it could not parse, which may be part of a password.
    try:
        parts = urlsplit(server)
    except ValueError:
        raise ValueError("malformed URL") from None
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS:
        raise ValueError("not a ws:// or wss:// URL")
    if not parts.hostname:
        raise ValueError("missing host")
    try:
        port = parts.port or DEFAULT_PORTS[scheme]
    except ValueError:
        raise ValueError("port is not a number from 0 to 65535") from None

    login, at, _ = parts.netloc.rpartition("@")
    netloc = f"{login}{at}{bracket_ipv6(parts.hostname)}:{port}"
    # websockify and noVNC serve the root as a session of its own, and an
    # empty path is not a legal request-URI.
    path = parts.path or "/"
    return urlunsplit((scheme, netloc, path, parts.query, "")), port


def split_login(url: str) -> tuple[str, dict[str, str]]:
    """Move the login out of `url` and into the HTTP header that carries it."""
    parts = urlsplit(url)
    url = urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))
    username, password = parts.username or "", parts.password or ""
    if not username and not password:
        return url, {}
    # A non-UTF-8 byte in argv or the environment arrives as a lone surrogate.
    credentials = unquote_to_bytes(f"{username}:{password}".encode("utf-8", "surrogateescape"))
    return url, {"Authorization": "Basic " + base64.b64encode(credentials).decode("ascii")}


def http_origin(url: str) -> str:
    """The Origin header for `url`, which some servers reject a client without."""
    parts = urlsplit(url)
    scheme = ORIGIN_SCHEMES[parts.scheme.lower()]
    return f"{scheme}://{parts.netloc}"


def redact(address: str) -> str:
    """Hide a login, and a query string such as Selenoid's ?password=.

    An unescaped / ? or # in a password ends the host part early, so an @ after
    the host part hides the whole address: nothing says where the login ends.
    """
    match = ADDRESS_PARTS.fullmatch(address)
    assert match is not None
    scheme, authority, path, query, fragment = match.groups(default="")
    if "@" in path + query + fragment:
        return scheme + "<redacted>"
    login, at, host = authority.rpartition("@")
    return scheme + ("<redacted>@" if at else "") + host + path + (REDACTED if query else "")


@lru_cache(maxsize=None)
def _wrapping_factory_class() -> type:
    """The autobahn factory that tunnels a stream factory over a WebSocket."""
    import txaio
    from autobahn.twisted.websocket import (
        WrappingWebSocketClientFactory,
        WrappingWebSocketClientProtocol,
    )

    # autobahn logs the whole handshake, request-URI and query string included,
    # at debug. A logger given an explicit level is skipped by any later
    # set_global_log_level, so nothing can raise this one back into a leak.
    handshake_log = txaio.make_logger("info")  # type: ignore[attr-defined]

    class ClosingProtocol(WrappingWebSocketClientProtocol):
        _proto: Protocol
        transport: ITCPTransport
        log = handshake_log

        @property
        def dataBuffer(self) -> bytes:
            return cast(FileDescriptor, self.transport).dataBuffer

        @property
        def _tempDataLen(self) -> int:
            return cast(FileDescriptor, self.transport)._tempDataLen

        def loseConnection(self) -> None:
            # autobahn's sendClose raises before the WebSocket upgrade completes.
            if self.state == self.STATE_CONNECTING:
                self.transport.abortConnection()
                return
            # The wrapper closes with no status code, and autobahn then rejects
            # the peer's echo of it as an invalid close code 1005.
            self.sendClose(code=self.CLOSE_STATUS_CODE_NORMAL)

        def onCloseHandshakeTimeout(self) -> None:
            # autobahn allows 1 s from asking to close, then aborts, losing what
            # is still to be sent. This sends the rest before closing.
            self.closeHandshakeTimeoutCall = None
            # Over TLS, loseConnection waits for the server all over again.
            tcp = getattr(self.transport, "transport", self.transport)
            tcp.loseConnection()

        # portforward.ProxyClient registers a peer's transport as a producer.
        # Twisted calls producer.stopProducing() from connectionLost before
        # calling the protocol's own, so a producer missing one crashes
        # before that ever runs.
        stopProducing = loseConnection

        def onClose(self, wasClean: bool, code: int | None, reason: str | None) -> None:
            # The wrapper hands the wrapped protocol None, where every other
            # Twisted transport hands it a Failure.
            error = ConnectionDone() if wasClean else ConnectionLost(reason)
            self._proto.connectionLost(Failure(error))

    class ClosingFactory(WrappingWebSocketClientFactory):
        protocol = ClosingProtocol
        log = handshake_log

        def __init__(self, factory: ClientFactory[Any], url: str, **kwargs: Any) -> None:
            url, headers = split_login(url)
            super().__init__(factory, url, **kwargs)
            # Go's x/net/websocket, which Selenoid is built on, refuses a
            # handshake offering two subprotocols and one carrying no Origin
            # header. A browser always sends Origin, which is why noVNC
            # reaches these servers and a bare client does not.
            self._subprotocols = [BINARY_SUBPROTOCOL]
            self.setSessionParameters(
                url=url, origin=http_origin(url), protocols=self._subprotocols, headers=headers
            )
            # autobahn copies this into the Host header as it is.
            self.host = bracket_ipv6(self.host)

        def buildProtocol(self, addr: object) -> ClosingProtocol:
            proto = ClosingProtocol()
            proto.factory = self
            proto._proto = self._factory.buildProtocol(addr)
            proto._proto.transport = proto
            return proto

    return ClosingFactory


def connect(reactor: IReactorCore, factory: ClientFactory[Any], url: str) -> Deferred[IProtocol]:
    """Connect `factory` to `url`, tunnelling its byte stream over a WebSocket."""
    wrapping_factory = _wrapping_factory_class()

    parts = urlsplit(url)
    host = parts.hostname
    assert host is not None
    scheme = parts.scheme.lower()
    port = parts.port or DEFAULT_PORTS[scheme]

    endpoint: IStreamClientEndpoint = HostnameEndpoint(reactor, host, port)
    if scheme == "wss":
        # Verified against the platform trust store; SSL_CERT_FILE is how
        # OpenSSL is pointed at a private CA.
        endpoint = wrapClientTLS(optionsForClientTLS(host), endpoint)

    # A VNC stream is already compressed by its encoding, and permessage-deflate
    # is one more thing for a server to disagree about.
    tunnelled: Deferred[Any] = endpoint.connect(
        wrapping_factory(factory, url, reactor=reactor, enableCompression=False)
    )
    return tunnelled.addCallback(lambda tunnel: tunnel._proto)
