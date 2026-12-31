from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from twisted.internet import reactor
from twisted.internet.address import IPv4Address, IPv6Address
from twisted.internet.defer import Deferred
from twisted.internet.endpoints import HostnameEndpoint, connectProtocol
from twisted.internet.protocol import Protocol

if TYPE_CHECKING:
    from .client import VNCDoToolClient

log = logging.getLogger(__name__)

VERSION = (3, 889)
INPUT_WAIT_SECONDS = 3.0
WAKE_SECONDS = 2.0


def wake_if_stalled(client: VNCDoToolClient) -> None:
    if client._version_server == VERSION:
        client.pause(WAKE_SECONDS).addCallback(_wake)


def _wake(client: VNCDoToolClient) -> None:
    peer = client.transport.getPeer()
    if client.handshake.called or not isinstance(peer, (IPv4Address, IPv6Address)):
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


def wait_for_input(client: VNCDoToolClient) -> VNCDoToolClient | Deferred[VNCDoToolClient]:
    if client._version_server != VERSION or client.factory.apple_input_wait <= 0:
        return client
    wait = client.factory.apple_input_wait
    log.info("macOS Screen Sharing drops input as it starts sending the screen; waiting %gs", wait)
    client.framebufferUpdateRequest(incremental=False)
    return client.pause(wait)
