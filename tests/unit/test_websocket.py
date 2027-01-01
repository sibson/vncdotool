"""The ws:// and wss:// transport, without a reactor or a server."""

import base64
import unittest
from typing import Any
from unittest import mock

from twisted.internet.defer import succeed
from twisted.internet.testing import StringTransport

from vncdotool import client, websocket


class TestParseUrl(unittest.TestCase):
    def test_path_and_query_survive(self) -> None:
        url, port = websocket.parse_url("ws://localhost:4444/vnc/c2ec57a?password=selenoid")
        assert url == "ws://localhost:4444/vnc/c2ec57a?password=selenoid"
        assert port == 4444

    def test_empty_path_becomes_root(self) -> None:
        url, port = websocket.parse_url("ws://localhost:5942")
        assert url == "ws://localhost:5942/"

    def test_default_ports(self) -> None:
        assert websocket.parse_url("ws://h/x")[1] == 80
        assert websocket.parse_url("wss://h/x")[1] == 443

    def test_scheme_is_case_insensitive(self) -> None:
        url, _ = websocket.parse_url("WS://Localhost:5942/Path")
        assert url == "ws://localhost:5942/Path"

    def test_fragment_is_dropped(self) -> None:
        url, _ = websocket.parse_url("ws://h:1/p?q=1#frag")
        assert url == "ws://h:1/p?q=1"

    def test_ipv6_host_keeps_its_brackets(self) -> None:
        assert websocket.parse_url("ws://[::1]:5942/x") == ("ws://[::1]:5942/x", 5942)
        assert websocket.parse_url("wss://[2001:DB8::1]") == ("wss://[2001:db8::1]:443/", 443)

    def test_login_survives(self) -> None:
        url, _ = websocket.parse_url("ws://Al:p%40W@Host/x")
        assert url == "ws://Al:p%40W@host:80/x"

    def test_login_survives_beside_an_ipv6_host(self) -> None:
        url, _ = websocket.parse_url("ws://al:pw@[::1]:5942/x")
        assert url == "ws://al:pw@[::1]:5942/x"

    def test_hostless_url_rejected(self) -> None:
        with self.assertRaises(ValueError) as raised:
            websocket.parse_url("ws:///vnc?password=secret")
        assert "secret" not in str(raised.exception)

    def test_other_scheme_rejected(self) -> None:
        with self.assertRaises(ValueError):
            websocket.parse_url("http://h/vnc")


class TestSplitLogin(unittest.TestCase):
    def assert_login(self, url: str, credentials: str) -> None:
        stripped, headers = websocket.split_login(url)
        assert stripped == "ws://h:1/p?q=1"
        scheme, _, encoded = headers["Authorization"].partition(" ")
        assert scheme == "Basic"
        assert base64.b64decode(encoded).decode("utf-8") == credentials

    def test_username_and_password(self) -> None:
        self.assert_login("ws://al:pw@h:1/p?q=1", "al:pw")

    def test_percent_escapes_are_decoded(self) -> None:
        self.assert_login("ws://al:p%40%2F%C3%A9@h:1/p?q=1", "al:p@/\u00e9")

    def test_a_byte_that_is_not_utf8_is_sent_as_it_was_given(self) -> None:
        _, headers = websocket.split_login("ws://al:p\udcff@h:1/")
        assert base64.b64decode(headers["Authorization"].split()[1]) == b"al:p\xff"

    def test_only_the_first_colon_separates(self) -> None:
        self.assert_login("ws://al:p:w@h:1/p?q=1", "al:p:w")

    def test_username_alone_has_an_empty_password(self) -> None:
        self.assert_login("ws://al@h:1/p?q=1", "al:")

    def test_no_login_sends_no_header(self) -> None:
        for url in ("ws://h:1/p", "ws://@h:1/p", "ws://:@h:1/p"):
            assert websocket.split_login(url) == ("ws://h:1/p", {}), url


class TestIsWebsocketUrl(unittest.TestCase):
    def test_schemes(self) -> None:
        assert websocket.is_websocket_url("ws://h/x")
        assert websocket.is_websocket_url("WSS://h/x")
        assert not websocket.is_websocket_url("http://h/x")
        assert not websocket.is_websocket_url("127.0.0.1::5900")
        assert not websocket.is_websocket_url("/run/vnc.sock")


class TestRedact(unittest.TestCase):
    def test_query_is_replaced(self) -> None:
        assert websocket.redact("ws://h:1/vnc/s?password=x") == "ws://h:1/vnc/s?<redacted>"

    def test_malformed_url_query_is_replaced(self) -> None:
        assert websocket.redact("ws://[::1/vnc?password=x") == "ws://[::1/vnc?<redacted>"

    def test_login_is_replaced(self) -> None:
        assert websocket.redact("ws://alice:pw@h:x/vnc") == "ws://<redacted>@h:x/vnc"

    def test_an_at_sign_after_the_host_hides_the_address(self) -> None:
        assert websocket.redact("ws://alice:1/zz@h/x") == "ws://<redacted>"

    def test_url_without_query_is_unchanged(self) -> None:
        assert websocket.redact("ws://h:1/vnc/s") == "ws://h:1/vnc/s"

    def test_plain_address_is_unchanged(self) -> None:
        assert websocket.redact("10.11.12.13") == "10.11.12.13"


@mock.patch.object(websocket, "wrapClientTLS")
@mock.patch.object(websocket, "HostnameEndpoint")
class TestConnect(unittest.TestCase):
    """No reactor is started: both endpoint constructors are stand-ins."""

    def setUp(self) -> None:
        patch = mock.patch.object(websocket, "_wrapping_factory_class", return_value=mock.Mock())
        self.wrapping_factory = patch.start()
        self.addCleanup(patch.stop)

    def test_ws_connects_without_tls(self, endpoint, wrap_tls) -> None:
        websocket.connect(mock.Mock(), mock.Mock(), "ws://host:5942/vnc/s?token=1")

        endpoint.assert_called_once_with(mock.ANY, "host", 5942)
        wrap_tls.assert_not_called()
        endpoint.return_value.connect.assert_called_once()

    def test_ipv6_host_is_dialled_without_brackets(self, endpoint, wrap_tls) -> None:
        websocket.connect(mock.Mock(), mock.Mock(), "ws://[::1]:5942/vnc")

        endpoint.assert_called_once_with(mock.ANY, "::1", 5942)

    def test_wss_verifies_the_certificate_against_the_hostname(self, endpoint, wrap_tls) -> None:
        with mock.patch.object(websocket, "optionsForClientTLS") as options:
            websocket.connect(mock.Mock(), mock.Mock(), "wss://host:5943/vnc/s")

        options.assert_called_once_with("host")
        wrap_tls.assert_called_once_with(options.return_value, endpoint.return_value)
        wrap_tls.return_value.connect.assert_called_once()

    def test_url_reaches_the_websocket_factory(self, endpoint, wrap_tls) -> None:
        factory = mock.Mock()
        websocket.connect(mock.Mock(), factory, "ws://host:5942/vnc/s?token=1")

        wrapping = self.wrapping_factory.return_value
        assert wrapping.call_args.args == (factory, "ws://host:5942/vnc/s?token=1")


class TestHttpOrigin(unittest.TestCase):
    def test_ws_becomes_http(self) -> None:
        assert websocket.http_origin("ws://h:5942/vnc/s?q=1") == "http://h:5942"

    def test_wss_becomes_https(self) -> None:
        assert websocket.http_origin("wss://h:5943/vnc/s") == "https://h:5943"


class TestHandshakeOffer(unittest.TestCase):
    """Selenoid rejects two subprotocols, and rejects a missing Origin."""

    def setUp(self) -> None:
        self.factory_class = websocket._wrapping_factory_class()

    def build(self, url: str):
        return self.factory_class(mock.Mock(), url, reactor=mock.Mock(), enableCompression=False)

    def test_only_binary_is_offered(self) -> None:
        assert self.build("ws://h:5942/vnc/s").protocols == ["binary"]

    def test_origin_is_sent(self) -> None:
        assert self.build("ws://h:5942/vnc/s?password=x").origin == "http://h:5942"

    def test_ipv6_host_header_and_origin_are_bracketed(self) -> None:
        transport = StringTransport()
        self.build("ws://[::1]:5942/vnc").buildProtocol(None).makeConnection(transport)
        request = transport.value().decode("ascii").split("\r\n")
        assert "Host: [::1]:5942" in request
        assert "Origin: http://[::1]:5942" in request

    def test_login_is_sent_only_as_a_header(self) -> None:
        built = self.build("ws://al:pw@h:5942/vnc/s")
        assert built.headers == {"Authorization": "Basic YWw6cHc="}
        assert built.url == "ws://h:5942/vnc/s"
        assert built.origin == "http://h:5942"

    def test_wss_origin_is_https(self) -> None:
        assert self.build("wss://h:5943/vnc/s").origin == "https://h:5943"


class TestTunnel(unittest.TestCase):
    def build(self) -> Any:
        tunnel = websocket._wrapping_factory_class()(
            mock.Mock(), "ws://h:5942/vnc/s", reactor=mock.Mock(), enableCompression=False
        ).buildProtocol(None)
        tunnel.transport = mock.Mock(spec=["loseConnection", "abortConnection"])
        return tunnel

    def test_a_close_the_server_has_yet_to_answer_keeps_unsent_input(self) -> None:
        tunnel = self.build()
        tunnel.onCloseHandshakeTimeout()

        tunnel.transport.loseConnection.assert_called_once_with()
        tunnel.transport.abortConnection.assert_not_called()

    def test_what_the_socket_has_yet_to_send_shows_through(self) -> None:
        tunnel = self.build()
        tunnel.transport = mock.Mock(dataBuffer=b"sending", _tempDataLen=7)

        assert (tunnel.dataBuffer, tunnel._tempDataLen) == (b"sending", 7)

    def test_a_close_over_tls_waits_for_the_server_only_once(self) -> None:
        tunnel = self.build()
        tunnel.transport = mock.Mock()
        tunnel.onCloseHandshakeTimeout()

        tunnel.transport.transport.loseConnection.assert_called_once_with()
        tunnel.transport.loseConnection.assert_not_called()

    def test_losing_the_connection_before_the_upgrade_drops_the_socket(self) -> None:
        tunnel = self.build()
        tunnel.state = tunnel.STATE_CONNECTING

        tunnel.loseConnection()

        tunnel.transport.abortConnection.assert_called_once_with()

    @mock.patch.object(websocket, "HostnameEndpoint")
    def test_connect_fires_with_the_protocol_inside_the_tunnel(self, endpoint) -> None:
        tunnel = mock.Mock()
        endpoint.return_value.connect.return_value = succeed(tunnel)
        fired: list = []

        websocket.connect(mock.Mock(), mock.Mock(), "ws://h:5942/vnc/s").addCallback(fired.append)

        assert fired == [tunnel._proto]


class TestFactoryConnectDispatch(unittest.TestCase):
    @mock.patch.object(websocket, "connect")
    def test_websocket_family_hands_over_the_whole_url(self, connect) -> None:
        factory = mock.Mock()
        url = "ws://host:5942/vnc/s?password=x"

        client.factory_connect(factory, url, 5942, websocket.WEBSOCKET)

        assert connect.call_args.args[1:] == (factory, url)
