from __future__ import annotations

import ipaddress
import os
import socket
from urllib.parse import unquote, urlsplit

from . import websocket


VNC_URL_FORM = (
    "a vnc:// address is vnc://[USER][:PASSWORD]@HOST[:PORT], with no path or query "
    "and any special character in USER or PASSWORD percent-encoded"
)


def split_credentials(server: str) -> tuple[str, str | None, str | None]:
    """Split a vnc:// URL into a HOST::PORT address, a username and a password.

    Any other address is returned as it is, without credentials.
    """
    if not server.lower().startswith("vnc://"):
        return server, None, None

    try:
        parts = urlsplit(server)
        host, port = parts.hostname, parts.port
    except ValueError:
        # urllib quotes the part it rejects, which can be the password.
        raise ValueError(VNC_URL_FORM) from None
    if not host or parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError(VNC_URL_FORM)

    host = unquote(host)
    if ":" in host:
        host = f"[{host}]"
    address = f"{host}::{5900 if port is None else port}"
    return address, unquote(parts.username or "") or None, unquote(parts.password or "") or None


def parse_server(server: str) -> tuple[websocket.AddressFamily, str, int]:
    server, _, _ = split_credentials(server)
    if websocket.is_websocket_url(server):
        url, port = websocket.parse_url(server)
        return websocket.WEBSOCKET, url, port

    if server.startswith("["):
        host, sep, server = server[1:].partition("]")
        if not sep:
            raise ValueError(server)
        ipaddress.IPv6Address(host)
        split = server.split(":")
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
        port = int(split[2])
    elif len(split) == 2:  # :display
        port = int(split[1]) + 5900
    elif len(split) == 1:  # default
        port = 5900
    else:
        raise ValueError(server)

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
