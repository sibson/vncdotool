import socket
import unittest
from unittest import mock, skipUnless

from vncdotool import websocket
from vncdotool.address import format_address, parse_server, split_credentials


class TestParseServer(unittest.TestCase):

    def test_default(self) -> None:
        family, host, port = parse_server('')
        assert family == socket.AF_INET
        assert host == '127.0.0.1'
        assert port == 5900

    def test_host_display(self) -> None:
        family, host, port = parse_server('10.11.12.13:10')
        assert family == socket.AF_INET
        assert host == '10.11.12.13'
        assert port == 5910

    def test_host_port(self) -> None:
        family, host, port = parse_server('10.11.12.13::4444')
        assert family == socket.AF_INET
        assert host == '10.11.12.13'
        assert port == 4444

    def test_just_host(self) -> None:
        family, host, port = parse_server('10.11.12.13')
        assert family == socket.AF_INET
        assert host == '10.11.12.13'
        assert port == 5900

    def test_just_display(self) -> None:
        family, host, port = parse_server(':10')
        assert family == socket.AF_INET
        assert host == '127.0.0.1'
        assert port == 5910

    def test_missing_display(self) -> None:
        with self.assertRaises(ValueError):
            parse_server(":")

    def test_missing_port(self) -> None:
        with self.assertRaises(ValueError):
            parse_server("::")

    def test_invalid(self) -> None:
        with self.assertRaises(ValueError):
            parse_server(":::")

    def test_just_port(self) -> None:
        family, host, port = parse_server('::1111')
        assert family == socket.AF_INET
        assert host == '127.0.0.1'
        assert port == 1111

    def test_ipv6_host_display(self) -> None:
        family, host, port = parse_server('[::1]:10')
        assert family == socket.AF_INET6
        assert host == '::1'
        assert port == 5910

    def test_ipv6_host_port(self) -> None:
        family, host, port = parse_server('[::1]::4444')
        assert family == socket.AF_INET6
        assert host == '::1'
        assert port == 4444

    def test_ipv6_just_host(self) -> None:
        family, host, port = parse_server('[::1]')
        assert family == socket.AF_INET6
        assert host == '::1'
        assert port == 5900

    def test_ipv6_broken(self) -> None:
        with self.assertRaises(ValueError):
            parse_server("[::1")

    @skipUnless(hasattr(socket, "AF_UNIX"), reason="AF_UNIX not supported by old Windows")
    @mock.patch("os.path.exists")
    def test_unix_socket(self, exists) -> None:
        exists.return_value = True
        family, host, port = parse_server('/some/path/unix.skt')
        assert family == socket.AF_UNIX
        assert host == '/some/path/unix.skt'
        assert port == 5900

    def test_dns_name(self) -> None:
        family, host, port = parse_server('localhost')
        assert family == socket.AF_UNSPEC
        assert host == 'localhost'
        assert port == 5900

    def test_websocket_url_keeps_path_and_query(self) -> None:
        family, host, port = parse_server(
            "ws://localhost:4444/vnc/c2ec57a?password=selenoid"
        )
        assert family == websocket.WEBSOCKET
        assert host == "ws://localhost:4444/vnc/c2ec57a?password=selenoid"
        assert port == 4444

    def test_websocket_url_default_port(self) -> None:
        family, host, port = parse_server("ws://example.com/websockify")
        assert family == websocket.WEBSOCKET
        assert host == "ws://example.com:80/websockify"
        assert port == 80

    def test_secure_websocket_url_default_port(self) -> None:
        family, host, port = parse_server("wss://example.com")
        assert family == websocket.WEBSOCKET
        assert host == "wss://example.com:443/"
        assert port == 443

    def test_vnc_url_number_is_a_port(self) -> None:
        assert parse_server("vnc://127.0.0.1:5901") == (socket.AF_INET, "127.0.0.1", 5901)

    def test_vnc_url_default_port(self) -> None:
        assert parse_server("VNC://example.com/") == (socket.AF_UNSPEC, "example.com", 5900)

    def test_vnc_url_ipv6(self) -> None:
        assert parse_server("vnc://:pw@[::1]:5901") == (socket.AF_INET6, "::1", 5901)


class TestSplitCredentials(unittest.TestCase):

    def test_password_alone(self) -> None:
        assert split_credentials("vnc://:secret@127.0.0.1:5901") == ("127.0.0.1::5901", None, "secret")

    def test_username_and_password_are_percent_decoded(self) -> None:
        assert split_credentials("vnc://a%40b:p%2Fw%3A@h") == ("h::5900", "a@b", "p/w:")

    def test_empty_credentials_are_none_given(self) -> None:
        assert split_credentials("vnc://:@h:1") == ("h::1", None, None)

    def test_other_addresses_are_unchanged(self) -> None:
        for server in ("", "h:1", "[::1]::5901", "ws://u:p@h/x?password=y"):
            assert split_credentials(server) == (server, None, None)

    def test_a_refused_url_does_not_repeat_its_password(self) -> None:
        for server in (
            "vnc://:hunter2/x@h:1", "vnc://:hunter2?x@h", "vnc://:hunter2#x@h", "vnc://:hunter2[@h",
            "vnc://:hunter2\u2100@h", "vnc://:hunter2@h:port", "vnc://:hunter2@", "vnc://h?VncPassword=hunter2",
        ):
            with self.assertRaises(ValueError) as raised:
                split_credentials(server)
            assert "hunter2" not in str(raised.exception), server
            assert raised.exception.__suppress_context__ or raised.exception.__context__ is None


class TestFormatAddress(unittest.TestCase):

    def test_host_and_port(self) -> None:
        assert format_address("10.11.12.13", 5900) == "10.11.12.13:5900"

    def test_websocket_url_query_is_hidden(self) -> None:
        formatted = format_address("ws://h:4444/vnc/s?password=secret", 4444)
        assert "secret" not in formatted
        assert formatted == "ws://h:4444/vnc/s?<redacted>"

    def test_ipv6_host_is_bracketed(self) -> None:
        assert format_address("::1", 5933, socket.AF_INET6) == "[::1]:5933"

    def test_unix_socket_is_its_path(self) -> None:
        assert format_address("/tmp/vnc.skt", 5900, getattr(socket, "AF_UNIX", None)) == "/tmp/vnc.skt"
