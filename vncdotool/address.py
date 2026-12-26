from __future__ import annotations

import ipaddress
import os
import socket

from . import websocket


def bad_address(server: str, reason: str) -> ValueError:
    return ValueError(f"{websocket.redact(server)} is not a server address: {reason}")


def parse_server(server: str) -> tuple[websocket.AddressFamily, str, int]:
    if websocket.is_websocket_url(server):
        try:
            url, port = websocket.parse_url(server)
        except ValueError as exc:
            raise bad_address(server, str(exc)) from None
        return websocket.WEBSOCKET, url, port

    if server.startswith("["):
        host, sep, rest = server[1:].partition("]")
        if not sep:
            raise bad_address(server, "no closing ]")
        try:
            ipaddress.IPv6Address(host)
        except ipaddress.AddressValueError:
            raise bad_address(server, "not an IPv6 address inside []") from None
        if rest and not rest.startswith(":"):
            raise bad_address(server, "only :display or ::port can follow ]")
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
            raise bad_address(server, "use host:display or host::port")
        try:
            port = int(split[2])
        except ValueError:
            raise bad_address(server, "port is not a number") from None
    elif len(split) == 2:  # :display
        try:
            port = int(split[1]) + 5900
        except ValueError:
            raise bad_address(server, "display is not a number") from None
    elif len(split) == 1:  # default
        port = 5900
    else:
        raise bad_address(server, "use host:display or host::port")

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
