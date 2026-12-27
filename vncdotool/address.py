from __future__ import annotations

import ipaddress
import os
import re
import socket
from typing import Iterable
from urllib.parse import unquote, urlsplit

from . import websocket


VNC_URL_FORM = (
    "use vnc://[USER][:PASSWORD]@HOST[:PORT], with no path or query "
    "and any special character in USER or PASSWORD percent-encoded"
)

SERVER_URL = re.compile(r"(?:vnc|wss?)://.*", re.IGNORECASE | re.DOTALL)


def hide_logins(message: str, arguments: Iterable[str]) -> str:
    """Redact, wherever `message` repeats them, the server URLs in `arguments`."""
    for argument in arguments:
        match = SERVER_URL.search(argument)
        if match:
            url = match.group()
            # argparse reads -ws://HOST as -w with the value s://HOST, and
            # --downscale lowercases its value, so match less than the exact URL.
            hidden = websocket.redact(url)[1:]
            for quoted in (url, repr(url)[1:-1]):
                message = re.sub(re.escape(quoted[1:]), lambda _: hidden, message, flags=re.IGNORECASE)
    return message


def bad_address(server: str, reason: str) -> ValueError:
    return ValueError(f"{websocket.redact(server)} is not a server address: {reason}")


def split_vnc_url(server: str) -> tuple[str, str | None, str | None]:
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
        raise bad_address(server, VNC_URL_FORM) from None
    if not host or parts.path not in ("", "/") or parts.query or parts.fragment:
        raise bad_address(server, VNC_URL_FORM)

    host = websocket.bracket_ipv6(unquote(host))
    address = f"{host}::{5900 if port is None else port}"
    return address, unquote(parts.username or "") or None, unquote(parts.password or "") or None


def parse_server(server: str) -> tuple[websocket.AddressFamily, str, int]:
    server, _, _ = split_vnc_url(server)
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
    return f"{websocket.bracket_ipv6(host)}{sep}{port}"
