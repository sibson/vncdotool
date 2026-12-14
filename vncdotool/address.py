from __future__ import annotations

import ipaddress
import os
import socket

from . import websocket


def parse_server(server: str) -> tuple[websocket.AddressFamily, str, int]:
    if websocket.is_websocket_url(server):
        try:
            url, port = websocket.parse_url(server)
        except ValueError as exc:
            redacted = websocket.redact(server)
            reason = str(exc)
            if reason and reason != server:
                raise ValueError(f"{redacted} is not a server address: {reason}") from None
            raise ValueError(f"{redacted} is not a server address") from None
        return websocket.WEBSOCKET, url, port

    if server.startswith("["):
        host, sep, rest = server[1:].partition("]")
        if not sep:
            raise ValueError(f"{server} is not a server address")
        try:
            ipaddress.IPv6Address(host)
        except ipaddress.AddressValueError as exc:
            raise ValueError(f"{server} is not a server address: {exc}") from None
        if rest and not rest.startswith(":"):
            raise ValueError(f"{server} is not a server address")
        split = rest.split(":")
        address_family = socket.AF_INET6
    else:
        split = server.split(":")
        if not split[0]:
            host = "127.0.0.1"
        else:
            host = split[0]

        if hasattr(socket, "AF_UNIX") and os.path.exists(host):
            address_family = socket.AF_UNIX
        else:
            try:
                ipaddress.IPv4Address(host)
            except ipaddress.AddressValueError:
                address_family = socket.AF_UNSPEC
            else:
                address_family = socket.AF_INET

    if len(split) == 3:  # ::port
        if split[1]:
            raise ValueError(f"{server} is not a server address")
        try:
            port = int(split[2])
        except ValueError:
            raise ValueError(f"{server} is not a server address: port is not a number") from None
    elif len(split) == 2:  # :display
        try:
            port = int(split[1]) + 5900
        except ValueError:
            raise ValueError(f"{server} is not a server address: display is not a number") from None
    elif len(split) == 1:  # default
        port = 5900
    else:
        raise ValueError(f"{server} is not a server address")

    return address_family, host, port


def format_address(
    host: str, port: int, family: websocket.AddressFamily | None = None, sep: str = ":"
) -> str:
    """Render a parsed address for a log line, with any URL credentials removed."""
    if websocket.is_websocket_url(host):
        return websocket.redact(host)
    if family is not None and family == getattr(socket, "AF_UNIX", None):
        return host
    if ":" in host:
        host = f"[{host}]"
    return f"{host}{sep}{port}"
