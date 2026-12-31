from __future__ import annotations

import logging
from typing import Any, TypeVar

from twisted.internet import reactor
from twisted.internet.address import IPv4Address, IPv6Address
from twisted.internet.defer import Deferred
from twisted.internet.endpoints import HostnameEndpoint, connectProtocol
from twisted.internet.protocol import Protocol
from twisted.internet.task import deferLater

from .rfb import RFBClient

TClient = TypeVar("TClient", bound=RFBClient)

log = logging.getLogger(__name__)

VERSION = (3, 889)
INPUT_WAIT_SECONDS = 3.0
WAKE_SECONDS = 2.0


def wake_if_stalled(client: RFBClient, handshake: Deferred[None]) -> None:
    if client._version_server == VERSION:
        reactor.callLater(WAKE_SECONDS, _wake, client, handshake)


def _wake(client: RFBClient, handshake: Deferred[None]) -> None:
    peer = client.transport.getPeer()
    if handshake.called or not isinstance(peer, (IPv4Address, IPv6Address)):
        return
    log.info(
        "macOS Screen Sharing has not answered for %gs since the login; "
        "opening a second connection to wake it",
        WAKE_SECONDS,
    )
    second: Deferred[Any] = connectProtocol(
        HostnameEndpoint(reactor, peer.host, peer.port), Protocol()
    )
    second.addCallbacks(
        lambda protocol: protocol.transport.loseConnection(),
        lambda reason: log.debug("wake-up connection failed: %s", reason.getErrorMessage()),
    )


def wait_for_input(client: TClient, seconds: float) -> TClient | Deferred[TClient]:
    if client._version_server != VERSION or seconds <= 0:
        return client
    log.info(
        "macOS Screen Sharing drops input as it starts sending the screen; waiting %gs", seconds
    )
    client.framebufferUpdateRequest(incremental=False)
    return deferLater(reactor, seconds, lambda: client)
