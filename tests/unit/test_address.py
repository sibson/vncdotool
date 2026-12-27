import socket
import unittest
from unittest import mock, skipUnless

from vncdotool import websocket
from vncdotool.address import VNC_URL_FORM, format_address, hide_logins, parse_server, split_vnc_url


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

    def test_a_non_numeric_display_names_the_address(self) -> None:
        with self.assertRaises(ValueError) as raised:
            parse_server("127.0.0.1:x")
        assert "127.0.0.1:x" in str(raised.exception)

    def test_a_non_numeric_port_names_the_address(self) -> None:
        with self.assertRaises(ValueError) as raised:
            parse_server("127.0.0.1::y")
        assert "127.0.0.1::y" in str(raised.exception)

    def test_a_display_before_a_port_is_rejected(self) -> None:
        for address in ("127.0.0.1:x:5901", "127.0.0.1:1:5901", "[::1]:x:5901"):
            with self.assertRaises(ValueError) as raised:
                parse_server(address)
            assert address in str(raised.exception), address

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

    def test_ipv6_trailing_garbage_is_rejected(self) -> None:
        with self.assertRaises(ValueError) as raised:
            parse_server("[::1]foo")
        assert "[::1]foo" in str(raised.exception)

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

    def test_websocket_error_redacts_query_and_keeps_reason(self) -> None:
        with self.assertRaises(ValueError) as raised:
            parse_server("ws://localhost:x/vnc?password=selenoid")
        message = str(raised.exception)
        assert "ws://localhost:x/vnc?<redacted>" in message
        assert "selenoid" not in message
        assert "port is not a number" in message

    def test_websocket_out_of_range_port_keeps_reason(self) -> None:
        with self.assertRaises(ValueError) as raised:
            parse_server("wss://h:99999/")
        message = str(raised.exception)
        assert "wss://h:99999/" in message
        assert "port is not a number from 0 to 65535" in message

    def test_malformed_websocket_urls_redact_query(self) -> None:
        for url in ("ws://[::1/vnc?password=selenoid", "ws:///vnc?password=selenoid"):
            with self.assertRaises(ValueError) as raised:
                parse_server(url)
            message = str(raised.exception)
            assert "selenoid" not in message, url
            assert "?<redacted>" in message, url


class TestSplitVncUrl(unittest.TestCase):

    def test_password_alone(self) -> None:
        assert split_vnc_url("vnc://:secret@127.0.0.1:5901") == ("127.0.0.1::5901", None, "secret")

    def test_username_and_password_are_percent_decoded(self) -> None:
        assert split_vnc_url("vnc://a%40b:p%2Fw%3A@h") == ("h::5900", "a@b", "p/w:")

    def test_empty_credentials_are_none_given(self) -> None:
        assert split_vnc_url("vnc://:@h:1") == ("h::1", None, None)

    def test_other_addresses_are_unchanged(self) -> None:
        for server in ("", "h:1", "[::1]::5901", "ws://u:p@h/x?password=y"):
            assert split_vnc_url(server) == (server, None, None)


class TestHideLogins(unittest.TestCase):

    def test_an_address_loses_its_login_and_the_rest_survives(self) -> None:
        assert hide_logins('unknown cmd "vnc://al:pw@h:1": try me@host') == (
            'unknown cmd "vnc://<redacted>@h:1": try me@host')

    def test_the_form_an_address_takes_survives(self) -> None:
        message = f"vnc://<redacted>@h is not a server address: {VNC_URL_FORM}"
        assert hide_logins(message) == message

    def test_an_address_inside_an_option_loses_its_login_and_query(self) -> None:
        assert hide_logins("what is --server=WSS://al:pw@h/x?password=y?") == (
            "what is --server=WSS://<redacted>@h/x?<redacted>?")

    def test_a_query_with_a_quote_in_it_is_hidden_whole(self) -> None:
        assert hide_logins("""not "ws://h/x?password=a'b".""") == 'not "ws://h/x?<redacted>".'

    def test_a_hidden_query_stays_as_it_is(self) -> None:
        assert hide_logins("ws://h/x?<redacted> is bad") == "ws://h/x?<redacted> is bad"

    def test_an_address_missing_its_first_letter_loses_its_login(self) -> None:
        assert hide_logins("invalid float value: 's://al:pw@h'") == "invalid float value: 's://<redacted>@h'"

    def test_an_address_read_as_the_verbose_option_loses_its_login(self) -> None:
        assert hide_logins("unrecognized arguments: -nc://al:pw@h") == "unrecognized arguments: -nc://<redacted>@h"

    def test_other_urls_are_unchanged(self) -> None:
        message = "me@example.com what? http://al:pw@h/a?b"
        assert hide_logins(message) == message


class ErrorHidesLogin:

    address: str

    def test_error_hides_the_login(self) -> None:
        with self.assertRaises(ValueError) as raised:
            parse_server(self.address)
        message = str(raised.exception)
        assert "is not a server address" in message
        for secret in ("alice", "hunter2", "zz"):
            assert secret not in message, message


ADDRESSES_WITH_A_LOGIN = {
    "websocket_bad_port": "ws://alice:hunter2zz@host:bad",
    "slash_in_password": "ws://alice:hunter2/zz@host/x",
    "question_mark_in_password": "ws://alice:hunter2?zz@host/x",
    "hash_in_password": "ws://alice:hunter2#zz@host/x",
    "bracket_in_password": "ws://alice:hunter2[zz@host/x",
    "nfkc_in_password": "ws://alice:hunter2\u2100zz@host/x",
    "other_scheme": "http://alice:hunter2zz@host",
    "vnc_bad_port": "vnc://alice:hunter2zz@host:bad",
    "vnc_no_host": "vnc://alice:hunter2zz@",
    "vnc_slash_in_password": "vnc://alice:hunter2/zz@host:1",
    "vnc_question_mark_in_password": "vnc://alice:hunter2?zz@host",
    "vnc_hash_in_password": "vnc://alice:hunter2#zz@host",
    "vnc_bracket_in_password": "vnc://alice:hunter2[zz@host",
    "vnc_nfkc_in_password": "vnc://alice:hunter2\u2100zz@host",
    "vnc_password_parameter": "vnc://host?VncUsername=alice&VncPassword=hunter2zz",
    "vnc_bad_ipv6": "vnc://alice:hunter2zz@[::x]:5901",
    "vnc_escaped_colon_in_host": "vnc://alice:hunter2zz@a%3Ab",
    "no_scheme": "alice:hunter2zz@host",
    "no_scheme_slash_in_password": "alice:hunter2/zz@host",
    "ipv6_brackets": "[alice:hunter2zz@host]",
}


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: "str | None"
) -> unittest.TestSuite:
    for name, address in ADDRESSES_WITH_A_LOGIN.items():
        case = type(f"TestErrorHidesLogin_{name}", (ErrorHidesLogin, unittest.TestCase), {"address": address})
        tests.addTests(loader.loadTestsFromTestCase(case))
    return tests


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
